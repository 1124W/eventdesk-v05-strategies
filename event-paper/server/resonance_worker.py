"""HiBT 指数分钟开盘模拟。信号、开盘和到期价格均来自同品种的原生 M1。"""
import asyncio
import inspect
import json
import logging
import threading
import time
from dataclasses import asdict
from decimal import Decimal

import websockets

from ledger import MINUTE, Problem, SYMBOLS, now_ms, paper_resonance_params, strategy_stake_cents
from hibt_pricing import MINUTE_OPEN, previous_close
from market import CandleCache, WS_URL
from resonance import Events


KIND = "resonance"
MODEL = "boll_cci_macd_ma_m1"
TERMS = (600, 1800)


def _config(account):
    if account["resonance_enabled"] and account["auto_enabled"] and account["next_auto_at"]:
        return account["resonance_since"], paper_resonance_params(account["resonance_params"])
    return None


def _read_config(ledger):
    with ledger.connection() as db:
        return _config(db.execute("SELECT * FROM account WHERE id=1").fetchone())


def _settle(ledger, db, symbol, target, quote):
    # 已在写事务内重新读取持仓，暂停策略和重新连接均可继续结算。
    rows = db.execute("""SELECT * FROM orders WHERE auto_kind=? AND symbol=?
                         AND status='open' AND expire_time=?""", (KIND, symbol, target)).fetchall()
    for row in rows:
        ledger.apply_index_quote(db, row, quote)


def _record(ledger, symbol, slot, stamp, received, price, last_price, config, direction, clock=now_ms):
    with ledger.connection(write=True) as db:
        now = clock()
        # 先结算同一开盘时刻到期的持单，释放保证金后才能考虑本根信号。
        _settle(ledger, db, symbol, slot, {"price":str(price), "tick_at":slot, "basis":MINUTE_OPEN})
        account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
        if not config or _config(account) != config or slot < config[0]:
            return
        checkpoint = db.execute("SELECT slot FROM resonance_checkpoint WHERE symbol=?", (symbol,)).fetchone()
        if checkpoint and slot <= checkpoint["slot"]:
            return
        detail = {"slot": slot, "checked_at": now, "direction": direction, "orders": {}}
        # 第一秒收到的交易所实时快照才可入场；当前指数若已离开开盘价，不补填旧价。
        # 交易所时间与本机可有小幅偏移。验真依赖已收到的实时包而非预测未来价格。
        if not (slot <= stamp < slot+1000 and abs(received-stamp) <= 2000 and
                0 <= now-received < 1000 and slot-2000 <= now < slot+2000):
            detail["status"] = "missed_open"
        elif last_price != price:
            detail["status"] = "price_moved"
        elif direction is None:
            detail["status"] = "no_signal"
        else:
            remaining = ledger.auto_budget(db, account, now)
            left = 0 if remaining.get("drawdown_halted") else ((remaining["daily_cap"] - remaining["orders_today"]) if remaining["daily_cap"] > 0 else 10**9)
            amount = strategy_stake_cents(account, KIND)
            params = {**asdict(config[1]), "Lots": amount / 100}
            available = account["available"]
            for term in TERMS:
                active = db.execute("""SELECT 1 FROM orders WHERE auto_kind=? AND symbol=? AND duration_sec=?
                    AND status IN ('open','pending') LIMIT 1""", (KIND, symbol, term)).fetchone()
                if active or left <= 0 or available < amount:
                    detail["orders"][str(term)] = "position" if active else "daily_cap" if left <= 0 else "balance"
                    continue
                signal = {"strategy_id": MODEL, "decision_time": slot, "bar_time": slot-MINUTE,
                          "market_source": "HiBT USDT 指数", "price_basis": "HiBT M1 原生开盘价",
                          "symbol": symbol, "interval": "M1", "direction": direction, "duration_sec": term,
                          "params": params, "summary": f"三指标共振与均线交叉 · {term//60} 分钟模拟"}
                key = f"{KIND}:{symbol}:{term}:{slot}"
                order = ledger.insert_order(db, symbol, direction, amount, term, key, "auto", now,
                                            entry_ms=slot, resonance_open=True, auto_kind=KIND)
                db.execute("""UPDATE orders SET status='open',auto_kind=?,signal_time=?,strategy_id=?,
                    signal_json=?,entry_price=?,entry_quote_time=?,entry_price_basis=? WHERE id=?""",
                           (KIND, slot, MODEL, json.dumps(signal,ensure_ascii=False), str(price), stamp, MINUTE_OPEN, order["id"]))
                detail["orders"][str(term)] = "order"
                left -= 1
                available -= amount
            detail["status"] = "order" if "order" in detail["orders"].values() else "skipped"
        db.execute("""INSERT INTO resonance_checkpoint(symbol,slot,detail) VALUES(?,?,?)
            ON CONFLICT(symbol) DO UPDATE SET slot=excluded.slot,detail=excluded.detail""",
                   (symbol,slot,json.dumps(detail,separators=(",",":"))))


class MinuteStream:
    """历史数据仅供预热；入场需要同一连接上的上一根末秒和下一根首次更新。"""
    def __init__(self, ledger, symbol, config, clock=now_ms):
        self.ledger, self.symbol, self.config, self.clock = ledger, symbol, config, clock
        self.events = Events(config[1])
        self.forming = None
        self.push = 0

    def seed(self, bars):
        for bar in bars:
            self.events.on_close(bar["time"], bar["open"], bar["high"], bar["low"], bar["close"])

    def observe(self, row, stamp):
        received = self.clock()
        if not isinstance(row, list) or len(row) != 5 or type(stamp) is not int:
            raise ValueError("HiBT 实时分钟格式错误")
        slot = int(row[4])
        if slot % MINUTE or not slot <= stamp < slot+MINUTE or stamp <= self.push:
            return
        values = tuple(Decimal(str(price)) for price in row[:4])
        if any(not n.is_finite() or n <= 0 for n in values):
            raise ValueError("HiBT 实时分钟价格错误")
        previous = self.forming
        if previous and previous[0] != slot:
            if previous[0] != slot-MINUTE or self.push < slot-1000:
                raise ValueError("HiBT 分钟线有缺口，重新预热")
            current = self.events.on_close(previous[0],*previous[1])
            if current.ready:
                _record(self.ledger,self.symbol,slot,stamp,received,values[0],values[3],self.config,
                        self.events.event_direction(slot),self.clock)
        self.forming = slot, values
        self.push = stamp


def _fallback(ledger, cache, now):
    # 恢复已入账订单时可读历史；此函数只结算，绝不补开历史信号。
    with ledger.connection() as db:
        due = db.execute("""SELECT DISTINCT symbol,expire_time FROM orders
            WHERE auto_kind=? AND status='open' AND expire_time<=? ORDER BY expire_time LIMIT 8""",
                         (KIND,now-2_000)).fetchall()
    for row in due:
        symbol, target = row["symbol"], row["expire_time"]
        # 500 根分钟线窗口中给目标前后都留足空间，交易所连续缺数分钟时亦能核实。
        end = min(now//MINUTE*MINUTE, target+240*MINUTE)
        packet = cache.get(symbol,"M1",500,start=end)
        if packet["stale"]:
            continue
        prices = {r["time"]:r["open"] for r in packet["bars"]}
        if target in prices:
            price = Decimal(str(prices[target]))
            if not price.is_finite() or price <= 0:
                raise ValueError("到期分钟开盘价无效")
            quote = {"price":str(price), "tick_at":target, "basis":MINUTE_OPEN}
        else:
            # 到期分钟可能仍在发布。等后续一分钟出现，且紧邻上一根有收盘价才能补价。
            if not prices or max(prices)<=target:
                continue
            quote = previous_close(packet["bars"],target)
            if quote is None:
                continue
        with ledger.connection(write=True) as db:
            _settle(ledger,db,symbol,target,quote)


async def _consume(stream, stopping):
    topic = stream.symbol[:3].lower()+"_usdt.indexCandle.M1"
    options = {"open_timeout":8,"close_timeout":2,"ping_interval":20,"ping_timeout":10}
    if "proxy" in inspect.signature(websockets.connect).parameters:
        options["proxy"] = None
    async with websockets.connect(WS_URL,**options) as ws:
        await ws.send(json.dumps({"event":"sub","topic":topic}))
        next_poll = 0.0
        while not stopping.is_set():
            if time.monotonic() >= next_poll:
                if _read_config(stream.ledger) != stream.config:
                    return
                next_poll = time.monotonic()+3
            msg = json.loads(await asyncio.wait_for(ws.recv(),timeout=12))
            if msg.get("type") == topic:
                stream.observe(msg["data"],msg["ts"])
            elif msg.get("type") == "error":
                raise ValueError("HiBT 拒绝分钟订阅")


def _symbol_loop(ledger, symbol, stopping):
    cache = CandleCache()
    while not stopping.is_set():
        try:
            config = _read_config(ledger)
            if config:
                boundary = now_ms()//MINUTE*MINUTE
                packet = cache.get(symbol,"M1",500,start=boundary-MINUTE)
                if packet["stale"]:
                    raise ValueError("HiBT 预热行情过期")
                bars = [b for b in packet["bars"] if b["time"] < boundary]
                if not bars or bars[-1]["time"] != boundary-MINUTE:
                    raise ValueError("缺少上一根已收盘的 HiBT 分钟")
                stream = MinuteStream(ledger,symbol,config)
                stream.seed(bars)
                asyncio.run(_consume(stream,stopping))
        except Exception:
            logging.exception("共振策略 %s 分钟行情中断；跳过断线分钟",symbol)
        stopping.wait(3)


def _settlement_loop(ledger, stopping):
    cache = CandleCache()
    while not stopping.is_set():
        try:
            _fallback(ledger,cache,now_ms())
        except (OSError, ValueError, ArithmeticError, Problem):
            logging.warning("共振策略暂无法核实 HiBT 到期分钟，稍后重试")
        except Exception:
            logging.exception("共振策略结算失败")
        stopping.wait(10)


def start(ledger, stopping):
    for symbol in SYMBOLS:
        threading.Thread(target=_symbol_loop,args=(ledger,symbol,stopping),name="resonance-"+symbol,daemon=True).start()
    threading.Thread(target=_settlement_loop,args=(ledger,stopping),name="resonance-expiry",daemon=True).start()
