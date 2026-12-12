"""BTC/ETH 的 10/30 分钟极值模拟策略。只在本分钟使用官方永续收盘价开单。"""
import csv
import hashlib
import json
import logging
import math
import threading
from decimal import Decimal
from pathlib import Path

from eth10_market import Market
from eth10_model import Frozen
from ledger import DAY, MINUTE, now_ms, strategy_stake_cents

KIND = "eth10_selective"
FROZEN = Path(__file__).resolve().parents[1] / "research" / KIND / "suite"
COMBINATIONS = tuple((s,h) for s in ("BTCUSDT","ETHUSDT") for h in (10,30))


def status(db, symbol, horizon, slot, state, **values):
    detail = dict(symbol=symbol, horizon_minutes=horizon, slot=slot, status=state,
                  score=None, direction=None, signal=None, lower=None, upper=None)
    detail.update(values)
    payload = json.dumps(detail, ensure_ascii=False, allow_nan=False)
    db.execute("""INSERT INTO extreme_prediction(symbol,horizon_minutes,slot,detail) VALUES(?,?,?,?)
        ON CONFLICT(symbol,horizon_minutes) DO UPDATE SET slot=excluded.slot,detail=excluded.detail
        WHERE extreme_prediction.slot<=excluded.slot""", (symbol,horizon,slot,payload))
    # 旧客户端仍能读取 ETH 10 分钟的结果。
    if symbol == "ETHUSDT" and horizon == 10:
        db.execute("""INSERT INTO eth10_checkpoint(id,slot,detail) VALUES(1,?,?)
            ON CONFLICT(id) DO UPDATE SET slot=excluded.slot,detail=excluded.detail
            WHERE eth10_checkpoint.slot<=excluded.slot""", (slot,payload))


def threshold(db, slot, model):
    day = slot // DAY * DAY
    cached = db.execute("SELECT lower,upper,history_days,history_scores FROM eth10_thresholds WHERE model=? AND day=?",
                        (model.key,day)).fetchone()
    if cached:
        return tuple(cached)
    scores = db.execute("SELECT slot,score FROM eth10_scores WHERE model=? AND slot>=? AND slot<?",
                        (model.key, day-model.lookback*DAY, day)).fetchall()
    days = len({r[0]//DAY for r in scores})
    values = sorted(r[1] for r in scores)
    count = len(values)

    def quantile(p):
        index = p * (count-1)
        lo = int(index)
        return values[lo] + (index-lo)*(values[min(lo+1,count-1)]-values[lo])

    lower = upper = None
    if days >= 10 and count >= 1000:
        left, right = quantile(model.alpha), quantile(1-model.alpha)
        if left < right:
            lower, upper = left, right
    db.execute("INSERT INTO eth10_thresholds(model,day,lower,upper,history_days,history_scores) VALUES(?,?,?,?,?,?)",
               (model.key,day,lower,upper,days,count))
    db.execute("DELETE FROM eth10_scores WHERE slot<?", (day-30*DAY,))
    return lower, upper, days, count


def settle(ledger, db, symbol, slot, price):
    close = Decimal(price)
    if not close.is_finite() or close <= 0:
        raise ValueError("永续合约收盘价无效")
    orders = db.execute("""SELECT * FROM orders WHERE auto_kind=? AND symbol=? AND
        expire_time=? AND status='open'""", (KIND,symbol,slot)).fetchall()
    for order in orders:
        entered = Decimal(order["entry_price"])
        win = close != entered and (close > entered) == (order["direction"] == "up")
        pnl = (order["amount"]*order["payout"]+500)//1000 if win else -order["amount"]
        ledger.settle(db, order, "win" if win else "loss", pnl, {"price":price, "tick_at":slot},
                      reason="同价按策略规则计亏" if close == entered else "")


def admit(ledger, db, model, slot, price, side, details, now, account):
    symbol, horizon = model.symbol, model.horizon
    # 也按原策略标识及入场时间匹配，兼容原 ETH10 的旧 client_id。
    existing = db.execute("""SELECT 1 FROM orders WHERE auto_kind=? AND symbol=? AND
        duration_sec=? AND entry_time=? LIMIT 1""", (KIND,symbol,horizon*60,slot)).fetchone()
    if existing:
        return "already_opened"
    active = db.execute("SELECT COUNT(*) FROM orders WHERE auto_kind=? AND status IN ('pending','open')",(KIND,)).fetchone()[0]
    if active >= 5:
        return "position"
    budget = ledger.auto_budget(db,account,now)
    if budget.get("drawdown_halted"):
        return "drawdown_halt"
    if ledger.daily_cap_reached(budget):
        return "daily_cap"
    amount = strategy_stake_cents(account, KIND)
    if account["available"] < amount:
        return "balance"
    duration = horizon * 60
    order = ledger.insert_order(db, symbol, side, amount, duration,
                                f"{KIND}:{symbol}:{duration}:{slot}", "auto",now,entry_ms=slot,
                                eth10_close=True, auto_kind=KIND)
    signal = dict(details, decision_time=slot, market_source="币安 USDT 本位永续合约",
                  price_basis=symbol+" 一分钟收盘价", symbol=symbol, horizon_minutes=horizon,
                  direction=side, summary="10min/30min极值 · 五模型尾部分位数", duration_sec=duration)
    db.execute("""UPDATE orders SET status='open',auto_kind=?,strategy_id=?,signal_time=?,entry_price=?,
               entry_quote_time=?,signal_json=? WHERE id=?""", (KIND,KIND,slot,price,slot,json.dumps(signal,ensure_ascii=False),order["id"]))
    return "order"


def record(ledger, model, slot, price, score, clock=now_ms):
    if not math.isfinite(score) or not 0 <= score <= 1:
        raise ValueError("冻结模型得分无效")
    with ledger.connection(write=True) as db:
        now = clock()
        # 即使账户总开关关闭，当前币种的到期单也继续按原时点结算。
        settle(ledger, db, model.symbol, slot, price)
        if db.execute("INSERT OR IGNORE INTO eth10_scores(model,slot,score) VALUES(?,?,?)",
                      (model.key,slot,score)).rowcount == 0:
            return
        lower, upper, days, count = threshold(db,slot,model) if model.feasible else (None,None,None,None)
        side = None
        if lower is not None:
            if score >= upper:
                side = "up"
            elif score <= lower:
                side = "down"
        details = dict(model_sha256=model.key, score=score, direction=("up" if score>.5 else "down" if score<.5 else None),
                       signal=side, close_price=price, lower=lower, upper=upper, history_days=days,
                       history_scores=count, lookback_days=model.lookback, alpha_each_tail=model.alpha)
        account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
        if not model.feasible:
            outcome = "infeasible"
        elif lower is None:
            outcome = "warming"
        elif not (account["eth10_selective_enabled"] and account["auto_enabled"] and account["next_auto_at"]):
            outcome = "ready"
        elif not slot <= now < slot+MINUTE or slot < account["eth10_selective_since"]:
            outcome = "missed_close"
        elif side is None:
            outcome = "no_signal"
        else:
            outcome = admit(ledger, db, model, slot, price, side, details, now, account)
        status(db, model.symbol, model.horizon, slot, outcome, **details)
    # 分数历史包含离线预热，不能事后直接当成实时信号。只在本次判定事务成功后记录穿轨结果。
    if side is not None:
        logging.info("极值实时穿轨 symbol=%s horizon_min=%s slot_ms=%s direction=%s result=%s delay_ms=%s",
                     model.symbol, model.horizon, slot, side, outcome, now-slot)


def recover(ledger, feed, clock=now_ms):
    with ledger.connection() as db:
        targets = db.execute("""SELECT DISTINCT symbol,expire_time FROM orders WHERE auto_kind=?
            AND status='open' AND expire_time<=? ORDER BY expire_time,symbol LIMIT 10""", (KIND,clock())).fetchall()
    if not targets:
        return
    exchange = feed.server_time()
    for symbol, target in targets:
        if exchange >= target:
            try:
                price = feed.bars(symbol,target,1)[-1]["close_text"]
                with ledger.connection(write=True) as db:
                    settle(ledger, db, symbol, target, price)
            except (OSError, ValueError, KeyError):
                logging.warning("极值到期行情稍后重试 %s @ %s",symbol,target,exc_info=True)


def seed_scores(ledger, model, folder, today):
    """仅导入本币种、本期限冻结模型的已结束 UTC 日得分，不回填订单。"""
    path = folder / "score_seed.json"
    if not path.exists():
        return
    manifest = json.loads(path.read_bytes())
    if manifest["model_sha256"] != model.key:
        raise ValueError("预热得分与冻结模型版本不符")
    data = (folder / "score_seed.csv").read_bytes()
    if hashlib.sha256(data).hexdigest() != manifest["file_sha256"]:
        raise ValueError("预热得分摘要不符")
    rows = []
    seen = set()
    for row in csv.DictReader(data.decode("ascii").splitlines()):
        stamp, score = int(row["slot"]), float(row["score"])
        if stamp % MINUTE or stamp in seen or not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError("预热分钟或概率无效")
        seen.add(stamp)
        if today-28*DAY <= stamp < today:
            rows.append((model.key,stamp,score))
    if len(seen) != manifest["scores"]:
        raise ValueError("预热文件分钟总数不符")
    with ledger.connection(write=True) as db:
        saved = db.executemany("INSERT OR IGNORE INTO eth10_scores(model,slot,score) VALUES(?,?,?)",rows)
        if saved.rowcount:
            db.execute("""DELETE FROM eth10_thresholds WHERE model=? AND day=?
                AND lower IS NULL AND upper IS NULL""", (model.key,today))


class Worker:
    def __init__(self, ledger, feed=None, folder=FROZEN, clock=now_ms):
        self.ledger, self.clock, self.folder = ledger, clock, folder
        self.feed = feed if feed is not None else Market(clock)
        self.models = {}

    def load(self, symbol, horizon, slot):
        directory = self.folder / f"{symbol}-{horizon}"
        summary = directory / "summary.json"
        if not summary.is_file():
            self.models.pop((symbol,horizon),None)
            return None
        seed = directory / "score_seed.json"
        signature = (summary.stat().st_mtime_ns,seed.stat().st_mtime_ns if seed.exists() else None)
        cached = self.models.get((symbol,horizon))
        if cached is None or cached[0] != signature:
            model = Frozen(directory,summary.read_bytes())
            if (model.symbol,model.horizon) != (symbol,horizon):
                raise ValueError("发布目录与冻结模型的币种、期限不一致")
            seed_scores(self.ledger,model,directory,slot//DAY*DAY)
            self.models[(symbol,horizon)] = (signature,model)
        return self.models[(symbol,horizon)][1]

    def note(self, symbol, horizon, slot, state, **values):
        with self.ledger.connection(write=True) as db:
            status(db,symbol,horizon,slot,state,**values)

    def once(self, slot):
        with self.ledger.connection() as db:
            done = {(r[0],r[1]): json.loads(r[2]) for r in db.execute(
                "SELECT symbol,horizon_minutes,detail FROM extreme_prediction WHERE slot=?", (slot,))}
        models = []
        finished = True
        for symbol, horizon in COMBINATIONS:
            try:
                model = self.load(symbol,horizon,slot)
            except (ValueError,OSError,TypeError,KeyError):
                logging.exception("极值冻结文件未通过验证 %s %s",symbol,horizon)
                self.note(symbol,horizon,slot,"model_unavailable",detail="冻结模型或预热文件校验失败")
                finished = False
                continue
            if model is None:
                self.note(symbol,horizon,slot,"research_pending",detail="等待此组合冻结研究")
                continue
            previous = done.get((symbol,horizon),{})
            if previous.get("score") is not None and previous.get("model_sha256") == model.key:
                continue
            models.append(model)
        if not models:
            return finished
        symbols = sorted({m.symbol for m in models})
        try:
            prices, errors = self.feed.minutes(slot,symbols)
        except Exception as ex:
            prices, errors = {}, {s:ex for s in symbols}
        # 先归还两个品种本分钟已经到期的本金，再统一执行四组模拟开仓。
        with self.ledger.connection(write=True) as db:
            for symbol, (price,_) in prices.items():
                settle(self.ledger,db,symbol,slot,price)
        for model in models:
            s, h = model.symbol, model.horizon
            if s in errors:
                self.note(s,h,slot,"data_unavailable",detail=str(errors[s])[:180])
                finished = False
                continue
            price, vector = prices[s]
            if vector is None:
                self.note(s,h,slot,"warming",detail="积累连续 15 个收盘分钟的聚合成交")
                continue
            try:
                record(self.ledger,model,slot,price,model.predict(vector),self.clock)
            except (ValueError,ArithmeticError) as ex:
                self.note(s,h,slot,"data_unavailable",detail=str(ex)[:180])
                finished = False
        return finished

    def run(self, stopping):
        done = None
        while not stopping.is_set():
            slot = self.clock()//MINUTE*MINUTE
            try:
                recover(self.ledger,self.feed,self.clock)
            except Exception:
                logging.exception("极值到期价暂无法读取，已保留原持仓")
            try:
                if slot != done and self.once(slot):
                    done = slot
            except Exception:
                logging.exception("极值策略本轮暂未完成")
            stopping.wait(min(10,max(.25,(slot+MINUTE-self.clock())/1000)))


def start(ledger,stopping):
    worker = Worker(ledger)
    threading.Thread(target=worker.run,args=(stopping,),daemon=True,name="extreme-paper").start()
