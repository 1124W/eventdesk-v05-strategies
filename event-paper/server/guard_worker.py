"""AQT 30m paper execution with a separate, non-trading Guard shadow score."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
import hashlib
import json
import logging
import math
import threading

import aqt_infer as aq
import guard_engine as g
from ledger import DAY, MINUTE, Problem, now_ms, strategy_stake_cents

ROOT = Path(__file__).resolve().parents[1]
KIND = "guard_selective"
BASIS = "币安指数 1m 开盘价"
SHADOW_HASH = "63d01636fbaee6ef09c2dfe40483a00f9e2df59cabfe19d3b19b368605485604"
RELEASE_HASH = "1dd975f32ee7c36a7d2cf73ef0a75f5daccc408dc33dd8d6a4d48ee918a137bc"


def feed(symbol, first, count, index=False):
    endpoint = "indexPriceKlines" if index else "klines"
    params = {"pair" if index else "symbol": symbol, "interval":"1m", "startTime":first,
              "endTime":first+count*MINUTE-1, "limit":count}
    with urlopen("https://fapi.binance.com/fapi/v1/"+endpoint+"?"+urlencode(params),timeout=6) as response:
        result = json.load(response)
    if (not isinstance(result,list) or len(result)!=count
            or any(int(row[0])!=first+i*MINUTE for i,row in enumerate(result))):
        raise ValueError("分钟行情缺口或当前指数尚未发布")
    return result


def price_at(fetch,symbol,slot):
    row = fetch(symbol,slot,1,True)[0]
    price = Decimal(str(row[1]))
    if int(row[0])!=slot or not price.is_finite() or price<=0 or not math.isfinite(float(price)):
        raise ValueError("无效指数价或时间不匹配")
    return str(price)


def shadow_model():
    raw = (ROOT/"server/guard_model.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() not in (SHADOW_HASH, RELEASE_HASH):
        raise ValueError("观察模型校验失败")
    m = json.loads(raw)
    if m["features"]!=g.FEATURES or m["policy"]["horizons"]!=[30]:
        raise ValueError("观察模型版本不匹配")
    return m["trees"]["30"]


class Lane:
    """Maintain a continuous bar buffer and a daily, causal score distribution."""
    def __init__(self,ledger,symbol,fetch):
        self.ledger,self.symbol,self.fetch = ledger,symbol,fetch
        self.runner=aq.Runner(str(ROOT/"research/aqt_selective"/(symbol+"_30m")))
        if self.runner.model.symbol!=symbol or self.runner.model.horizon!=30:
            raise ValueError("AQT 版本不匹配")
        self.rows=[]
        self.book=self.runner.book
        self.last=None
        self.day=None

    def prepare(self,ts):
        day=ts//DAY
        if self.day==day:
            return
        begin=(day-28)*DAY
        if self.day is None:
            with self.ledger.connection() as db:
                for t,p in db.execute("SELECT ts,score FROM guard_scores WHERE symbol=? AND ts BETWEEN ? AND ?",
                                      (self.symbol,begin,ts)):
                    if p is not None:self.book.add(t,p)
        self.book.scores={t:p for t,p in self.book.scores.items() if begin<=t<=ts}
        self.book._cache.clear()
        # Only a contiguous prefix may advance the cursor. Recompute the signal bar.
        self.last=begin-MINUTE
        while self.last+MINUTE<ts and self.last+MINUTE in self.book.scores:
            self.last+=MINUTE
        self.day=day

    def evaluate(self,slot,shadow):
        ts=slot-2*MINUTE  # signal candle closed one full minute before simulated entry
        self.prepare(ts)
        start=min(self.last+MINUTE,ts)
        first=start-aq.RECOMMENDED_HISTORY*MINUTE
        if not self.rows or self.rows[0][0]>first or self.rows[-1][0]<first-MINUTE:
            self.rows=[]
        cursor=int(self.rows[-1][0])+MINUTE if self.rows else first
        while cursor<=ts:
            length=min(1000,(ts-cursor)//MINUTE+1)
            data=self.fetch(self.symbol,cursor,length)
            if len(data)!=length or any(int(b[0])!=cursor+i*MINUTE for i,b in enumerate(data)):
                raise ValueError("永续分钟线不连续")
            for row in data:
                op,hi,lo,cl,v,buy=map(float,(row[1],row[2],row[3],row[4],row[5],row[9]))
                if not (0<lo<=min(op,cl)<=max(op,cl)<=hi and 0<=buy<=v and
                        all(map(math.isfinite,(op,hi,lo,cl,v,buy))) and int(row[8])>=0):
                    raise ValueError("永续行情取值异常")
            self.rows.extend(data)
            cursor+=length*MINUTE
        self.rows=self.rows[-((ts-first)//MINUTE+1):]
        if self.rows[-1][0]!=ts or self.rows[0][0]!=first:
            raise ValueError("行情时间异常")
        bars=[aq.Bar.from_binance(row) for row in self.rows]
        pending=[]
        for _,vec,ex in aq.feature_rows(bars,start=aq.RECOMMENDED_HISTORY,with_regime=False):
            p=self.runner.model.score(vec)[0] if ex["ready"] else None
            if p is not None:
                if not math.isfinite(p) or not 0<=p<=1: raise ValueError("模型评分无效")
                self.book.add(ex["ts"],p)
            pending.append((self.symbol,ex["ts"],p))
            if len(pending)>=500 or ex["ts"]==ts:
                with self.ledger.connection(write=True) as db:
                    db.executemany("INSERT OR REPLACE INTO guard_scores VALUES(?,?,?)",pending)
                    if len(pending)>1 or ts%DAY==0:
                        db.execute("DELETE FROM guard_scores WHERE symbol=? AND ts<?",(self.symbol,ts-31*DAY))
                self.last=ex["ts"]
                pending=[]
        self.rows=self.rows[-(aq.RECOMMENDED_HISTORY+1):]
        if p is None or ex["ts"]!=ts or ex["f_gap"]: raise ValueError("信号分钟无效")
        lo,hi=self.book.thresholds(ts//DAY)
        if not (0<=lo<hi<=1): raise ValueError("分位数预热未完成")
        direction=aq.decide(p,ex,self.book,filters=None)
        signal={"SHORT":"down","LONG":"up",None:None}[direction]
        # No shadow value can change a decision or the allocation order.
        shadow_score=None
        if shadow is not None:
            try:
                shadow_score=g.score(shadow,g.inputs(self.symbol,self.rows))
            except ValueError:
                pass
        return dict(symbol=self.symbol,score=p,signal=signal,lower=lo,upper=hi,
                    shadow_score=shadow_score,signal_bar=ts,horizon_minutes=30,slot=slot,
                    status="no_signal",detail="未达 AQT 阈值",price_basis=BASIS)


class Worker:
    def __init__(self,ledger,fetch=feed,clock=now_ms):
        self.ledger,self.fetch,self.clock=ledger,fetch,clock
        with ledger.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS guard_scores(
                symbol TEXT,ts INTEGER,score REAL,PRIMARY KEY(symbol,ts)) WITHOUT ROWID""")
            db.execute("""CREATE TABLE IF NOT EXISTS guard_observations(
                slot INTEGER,symbol TEXT,detail TEXT,PRIMARY KEY(slot,symbol)) WITHOUT ROWID""")
        self.lanes={}
        self.shadow=shadow_model()

    def recover(self,slot):
        with self.ledger.connection() as db:
            due=db.execute("""SELECT id,symbol,expire_time FROM orders WHERE auto_kind=? AND
                status='open' AND expire_time<=? ORDER BY expire_time LIMIT 4""",(KIND,slot)).fetchall()
        for oid,symbol,expiry in due:
            try:
                text=price_at(self.fetch,symbol,expiry)
                with self.ledger.connection(write=True) as db:
                    o=db.execute("SELECT * FROM orders WHERE id=? AND status='open'",(oid,)).fetchone()
                    if o is None:continue
                    diff=Decimal(text)-Decimal(o["entry_price"])
                    win=diff!=0 and (diff>0)==(o["direction"]=="up")
                    profit=(o["amount"]*o["payout"]+500)//1000 if win else -o["amount"]
                    self.ledger.settle(db,o,"win" if win else "loss",profit,
                                       {"price":text,"tick_at":expiry,"basis":BASIS},
                                       reason="平价计亏" if diff==0 else "")
            except Exception:
                logging.exception("Guard 待核验原到期指数 %s %d",symbol,expiry)

    def evaluate(self,symbol,slot):
        if symbol not in self.lanes:self.lanes[symbol]=Lane(self.ledger,symbol,self.fetch)
        r=self.lanes[symbol].evaluate(slot,self.shadow)
        price=price_at(self.fetch,symbol,slot)
        r.update(index_price=float(price),entry_text=price)
        return r

    def save(self,slot,results):
        with self.ledger.connection(write=True) as db:
            now=self.clock()
            acct=db.execute("SELECT * FROM account WHERE id=1").fetchone()
            stake=strategy_stake_cents(acct,KIND)
            enabled=(acct["guard_selective_enabled"] and acct["auto_enabled"] and
                     acct["next_auto_at"] and acct["guard_selective_since"]<=slot)
            if db.execute("SELECT 1 FROM guard_observations WHERE slot=? LIMIT 1",(slot,)).fetchone():
                return
            usable=all(r["status"]!="data_unavailable" for r in results)
            for r in sorted(results,key=lambda v:(-abs(v.get("score",.5)-.5),v["symbol"])):
                symbol=r["symbol"]
                r["stake_cents"]=stake
                if r.get("signal"):
                    reason=self.ledger.guard_risk(db,now)["blocked"]
                    if not usable:r.update(status="risk",detail="双币行情未齐")
                    elif not slot<=now<slot+15000:r.update(status="expired",detail="错过入场窗口")
                    elif not enabled:r.update(status="disabled",detail="模拟开仓未启用")
                    elif reason:r.update(status="risk",detail=reason)
                    else:
                        try:
                            order=self.ledger.insert_order(db,symbol,r["signal"],stake,1800,
                                    f"{KIND}:{symbol}:1800:{slot}","auto",now,entry_ms=slot,
                                    guard_close=True,auto_kind=KIND)
                        except Problem as e:
                            r.update(status="risk",detail=str(e))
                        else:
                            r.update(status="order",detail="AQT 30 分钟模拟开仓",direction=r["signal"],
                                     summary="AQT 30 分钟 · Guard 风控")
                            db.execute("""UPDATE orders SET status='open',entry_price=?,entry_quote_time=?,
                                entry_price_basis=?,signal_time=?,strategy_id=?,signal_json=?
                                WHERE id=? AND status='pending'""",
                                (r["entry_text"],slot,BASIS,slot-MINUTE,KIND,json.dumps(r,ensure_ascii=False),order["id"]))
                r["on_time"]=slot<=now<slot+15000
                payload=json.dumps(r,ensure_ascii=False,allow_nan=False)
                db.execute("INSERT INTO guard_observations VALUES(?,?,?)",(slot,symbol,payload))
                db.execute("""INSERT INTO guard_prediction VALUES(?,30,?,?)
                    ON CONFLICT(symbol,horizon_minutes) DO UPDATE SET slot=excluded.slot,detail=excluded.detail
                    WHERE excluded.slot>=guard_prediction.slot""",(symbol,slot,payload))
            db.execute("DELETE FROM guard_observations WHERE slot<?",(slot-100*DAY,))

    def tick(self,slot):
        self.recover(slot)
        with self.ledger.connection() as db:
            if db.execute("SELECT 1 FROM guard_observations WHERE slot=? LIMIT 1",(slot,)).fetchone():return
            if not self.ledger.guard_only and not db.execute("SELECT guard_selective_enabled FROM account").fetchone()[0]:
                return
        results=[]
        with ThreadPoolExecutor(2) as pool:
            work={s:pool.submit(self.evaluate,s,slot) for s in g.PAIRS}
            for s,job in work.items():
                try:results.append(job.result())
                except Exception:
                    logging.exception("Guard 缺少完整行情 %s",s)
                    results.append(dict(symbol=s,status="data_unavailable",detail="缺少完整分钟行情，暂停新增"))
        self.save(slot,results)


def start(ledger,stopping):
    def run():
        worker=None
        while not stopping.is_set():
            now=now_ms()
            slot=now//MINUTE*MINUTE
            if now-slot<1800:
                stopping.wait((slot+1800-now)/1000)
                continue
            try:
                if worker is None:worker=Worker(ledger)
                worker.tick(slot)
            except Exception:
                logging.exception("Guard 初始化或分钟回放失败")
            stopping.wait(max(.25,min(60,(slot+MINUTE+1800-now_ms())/1000)))
    threading.Thread(target=run,daemon=True,name="guard-paper").start()
