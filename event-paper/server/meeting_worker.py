"""Forward-only BTC/ETH simulation from closed Binance spot minutes.

Prices are public market data.  The account writer below only uses the local
paper ledger, with one independently reserved position per instrument.
"""
import json
import logging
import math
import sqlite3
import threading
import time
from contextlib import closing
from decimal import Decimal
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from automation import MEETING, PERIOD, decision_dict, encoded
from ledger import MINUTE, SYMBOLS, now_ms, strategy_stake_cents
from meeting_signal import MODEL_ID, MODEL_SHA256, THRESHOLD, predict


BASES = ("https://data-api.binance.vision", "https://api.binance.com")
HISTORY = 2000
WINDOW_MS = 15_000
PRICE_SOURCE = "币安现货目标秒官方 1 秒 K 线开盘价；零成交秒采用该根 K 线的官方沿用价"
SPOT_TRADE_BASIS = "币安现货 1 秒 K 线开盘价（当秒首笔成交）"
SPOT_EMPTY_BASIS = "币安现货 1 秒 K 线开盘价（零成交秒，官方沿用价）"
_rate_lock = threading.Lock()
_retry_until = 0.0


def retry_delay(header, fallback, now):
    try:
        seconds = float(header)
    except (ValueError, TypeError):
        try:
            seconds = parsedate_to_datetime(header).timestamp() - now
        except (ValueError, TypeError, OverflowError, AttributeError):
            seconds = fallback
    return max(1, seconds) if math.isfinite(seconds) else fallback


def public_data(path, query=None):
    global _retry_until
    route = path + ("?" + urlencode(query) if query else "")
    last_error = None
    for base in BASES:
        with _rate_lock:
            if time.monotonic() < _retry_until:
                raise OSError("Waiting for Binance Retry-After")
        request = Request(base + route, headers={"User-Agent": "ArcPaper-MFPI/1", "Accept": "application/json",
                                                 "Cache-Control": "no-cache"})
        try:
            start = now_ms()
            with urlopen(request, timeout=4) as response:
                result = json.loads(response.read(1_000_001))
            if path == "/api/v3/time":
                stamp = result.get("serverTime") if isinstance(result, dict) else None
                if type(stamp) is not int or not start-1500 <= stamp <= now_ms()+500:
                    raise ValueError("Stale Binance clock response")
            return result
        except HTTPError as exc:
            if exc.code in (418, 429):
                delay = retry_delay(exc.headers.get("Retry-After"), 120 if exc.code==418 else 60, time.time())
                with _rate_lock:
                    _retry_until = max(_retry_until, time.monotonic()+delay)
                raise
            last_error = exc
        except (ValueError, OSError) as exc:
            last_error = exc
    raise OSError("Binance public market data unavailable") from last_error


class SpotFeed:
    def __init__(self, fetch=public_data, clock=now_ms, archive=None):
        self.fetch = fetch
        self.clock = clock
        self.archive = Path(archive).resolve() if archive else None
        self.minutes = {}

    def closed(self, symbol, slot):
        requested_at = self.clock()
        exchange_time = int(self.fetch("/api/v3/time")["serverTime"])
        received_at = self.clock()
        if (not slot <= exchange_time < slot + MINUTE or exchange_time > received_at+500
                or exchange_time < requested_at-1500):
            raise ValueError("Market clock and minute boundary disagree")
        first = slot - HISTORY * MINUTE
        kept = [row for row in self.minutes.get(symbol, []) if first <= row[0] < slot]
        if not kept or kept[0][0] != first:
            kept = []
        start = kept[-1][0] + MINUTE if kept else first
        while start < slot:
            stop = min(start + 1000 * MINUTE, slot)
            rows = self.fetch("/api/v3/klines", {"symbol": symbol, "interval": "1m",
                              "startTime": start, "endTime": stop - 1, "limit": 1000})
            if not isinstance(rows, list) or len(rows) != (stop - start) // MINUTE:
                raise ValueError("Incomplete closed M1 coverage")
            for index, row in enumerate(rows):
                if (not isinstance(row, list) or len(row) < 9 or row[0] != start + index*MINUTE
                        or row[6] != row[0]+MINUTE-1 or row[6] >= exchange_time):
                    raise ValueError("Invalid or still-forming M1 bar")
                kept.append(row[:6])
            start = stop
        self.minutes[symbol] = kept
        return kept

    @staticmethod
    def _quote(row, target_ms):
        if not isinstance(row, (list,tuple)) or len(row) < 9:
            raise ValueError("Invalid target-second response")
        if row[0] != target_ms or row[6] != target_ms + 999 or type(row[8]) is not int or row[8] < 0:
            raise ValueError("Target second mismatch")
        price = Decimal(str(row[1]))
        if not price.is_finite() or price <= 0:
            raise ValueError("Invalid target-second price")
        if row[8] == 0:
            # 仅接受该秒正式发布的无成交 K 线；行情返回空数组并不等于零成交。
            if any(Decimal(str(row[i])) != price for i in (2,3,4)) or any(Decimal(str(row[i])) != 0 for i in (5,7)):
                raise ValueError("Inconsistent official zero-trade bar")
        return {"price":str(price), "tick_at":target_ms,
                "basis":SPOT_TRADE_BASIS if row[8] else SPOT_EMPTY_BASIS}

    def target_quote(self, symbol, target_ms, now):
        if symbol not in SYMBOLS or type(target_ms) is not int or target_ms % 1000:
            raise ValueError("Invalid target second")
        if now < target_ms + 1500:
            raise ValueError("Target second still forming")
        if self.archive is not None and self.archive.is_file():
            try:
                with closing(sqlite3.connect(self.archive.as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
                    row = db.execute("""SELECT sec*1000,open,high,low,close,volume,close_ms,quote_volume,trades
                        FROM spot_second WHERE symbol=? AND sec=? AND source IN (?,?)
                        AND observed_ms>close_ms""",
                        (symbol,target_ms//1000,*(base+"/api/v3/klines" for base in BASES))).fetchone()
                if row is not None:
                    return self._quote(row, target_ms)
            except (sqlite3.Error, ArithmeticError, ValueError):
                # 归档读取失败时按同一市场、同一目标秒向币安核验。
                pass
        rows = self.fetch("/api/v3/klines", {"symbol": symbol, "interval":"1s",
                          "startTime":target_ms, "endTime":target_ms+999, "limit":1})
        if not isinstance(rows, list) or len(rows) != 1:
            raise ValueError("Official target-second bar unavailable")
        return self._quote(rows[0], target_ms)

    def target_price(self, symbol, target_ms, now):
        return self.target_quote(symbol, target_ms, now)["price"]


def observation_report(db, account, engine, now):
    observations = {}
    for symbol in SYMBOLS:
        row = db.execute("""SELECT * FROM automation_decision WHERE kind=? AND event_key=?
                            ORDER BY decision_time DESC LIMIT 1""", (MEETING, symbol)).fetchone()
        observations[symbol] = decision_dict(row)
    return {"enabled": engine.kind_active(account, MEETING), "enabled_since": account["meeting_mfpi_since"],
            "strategy_id": MODEL_ID, "threshold": THRESHOLD, "interval_sec": 60, "duration_sec": 1800,
            "observations": observations, "price_basis": PRICE_SOURCE, "next_check": (now//MINUTE+1)*MINUTE}


def reserve(engine, db, account, details, now):
    ledger = engine.ledger
    symbol = details["symbol"]
    amount = strategy_stake_cents(account, MEETING)
    if account["available"] < amount:
        return "balance", None
    budget = ledger.auto_budget(db, account, now)
    if budget.get("drawdown_halted"):
        return "drawdown_halt", None
    if ledger.daily_cap_reached(budget):
        return "daily_cap", None
    if db.execute("""SELECT 1 FROM orders WHERE symbol=? AND auto_kind=?
                     AND status IN ('open','pending') LIMIT 1""", (symbol, MEETING)).fetchone():
        return "position", None
    # Complete inference, acquire the writer lock and then reserve a *future*
    # target second. Target opens are learned independently after reservation.
    target = (now // 1000 + 2) * 1000
    details["target_entry_ms"] = target
    client_id = f"{MEETING}:{symbol}:{details['decision_time']}"
    order = ledger.insert_order(db, symbol, details["direction"], amount, PERIOD//1000,
                                client_id, "auto", now, entry_ms=target, forward_spot=True, auto_kind=MEETING)
    db.execute("""UPDATE orders SET auto_kind=?,signal_time=?,strategy_id=?,model_sha256=?,signal_json=?
                  WHERE id=?""", (MEETING, details["decision_time"], MODEL_ID, MODEL_SHA256,
                                  encoded(details), order["id"]))
    return "order", order["id"]


def record(engine, symbol, slot, forecast, bars, error=None):
    details = {"symbol": symbol, "decision_time": slot, "bar_time": slot - MINUTE, "bars": bars,
               "interval": "M1", "duration_sec": 1800, "strategy_id": MODEL_ID, "model_sha256": MODEL_SHA256,
               "threshold": THRESHOLD, "market_source": "Binance 现货已收盘 M1", "price_basis": PRICE_SOURCE,
               "summary": "MFPI L2 · 30 分钟模拟预测", "direction": None}
    if forecast is not None:
        if forecast["model"] != MODEL_ID or forecast["decision_ms"] != slot:
            raise ValueError("Incorrect forecast or minute")
        if forecast["direction"] not in (-1, 0, 1):
            raise ValueError("Unknown direction")
        details["direction"] = {1: "up", -1: "down", 0: None}[forecast["direction"]]
        for field in ("up_score", "down_score", "previous_up", "previous_down"):
            score = forecast[field]
            if not math.isfinite(score) or not 0 <= score <= 1:
                raise ValueError("Invalid MFPI score")
            details[field] = score
        details["reason"] = forecast["reason"]
        details["confidence"] = (details["up_score"] if details["direction"] == "up" else
                                 details["down_score"] if details["direction"] == "down" else None)
    key = symbol + ":" + str(slot)
    with engine.ledger.connection(write=True) as db:
        now = engine.clock()
        account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
        if not engine.kind_active(account, MEETING):
            return "paused"
        if db.execute("SELECT 1 FROM automation_decision WHERE kind=? AND key=?", (MEETING, key)).fetchone():
            return "duplicate"
        order_id = None
        if error:
            status = error
        elif slot < max(engine.boot, account["meeting_mfpi_since"]):
            status = "baseline"
        elif not slot <= now < slot + WINDOW_MS:
            status = "late"
        elif details["direction"]:
            status, order_id = reserve(engine, db, account, details, now)
        else:
            status = "no_signal"
        db.execute("""INSERT INTO automation_decision(kind,key,event_key,decision_time,checked_at,status,details,order_id)
                      VALUES(?,?,?,?,?,?,?,?)""", (MEETING, key, symbol, slot, now, status, encoded(details), order_id))
        return status


def settle_due(engine, feed, symbol):
    now = engine.clock()
    with engine.ledger.connection() as db:
        due = db.execute("""SELECT id,status,CASE WHEN status='pending' THEN entry_time ELSE expire_time END AS target
                            FROM orders WHERE auto_kind=? AND symbol=? AND status IN ('pending','open')
                            ORDER BY target LIMIT 4""", (MEETING, symbol)).fetchall()
    next_check = 30.0
    for prior in due:
        wait = (prior["target"]+1500-now)/1000
        if wait > 0:
            next_check = min(next_check, wait)
            continue
        quote = feed.target_quote(symbol, prior["target"], now)
        with engine.ledger.connection(write=True) as db:
            row = db.execute("SELECT * FROM orders WHERE id=? AND status=?",
                             (prior["id"], prior["status"])).fetchone()
            if row is None:
                continue
            if row["status"] == "pending":
                db.execute("UPDATE orders SET status='open',entry_price=?,entry_quote_time=?,entry_price_basis=? WHERE id=?",
                           (quote["price"],quote["tick_at"],quote["basis"],row["id"]))
            else:
                price, entry = Decimal(quote["price"]), Decimal(row["entry_price"])
                if price == entry:
                    status, pnl = "tie", 0
                elif (price > entry) == (row["direction"] == "up"):
                    status, pnl = "win", (row["amount"]*row["payout"]+500)//1000
                else:
                    status, pnl = "loss", -row["amount"]
                engine.ledger.settle(db, row, status, pnl, quote)
        next_check = 0.5  # on restart the expiry can already be due after a delayed entry fill
    return next_check


def symbol_loop(engine, symbol, stopping):
    archive = Path(engine.ledger.filename).resolve().parent.parent / "history" / "binance-spot-seconds.sqlite"
    feed = SpotFeed(clock=engine.clock, archive=archive)
    finished = None
    next_quote_check = 0
    next_config_check = 0
    while not stopping.is_set():
        try:
            now = engine.clock()
            slot = now//MINUTE*MINUTE
            if slot != finished and now >= slot+400 and time.monotonic() >= next_config_check:
                with engine.ledger.connection() as db:
                    account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
                if not engine.kind_active(account, MEETING):
                    next_config_check = time.monotonic()+5
                else:
                    try:
                        bars = feed.closed(symbol, slot)
                    except (OSError, ValueError, KeyError, TypeError):
                        if engine.clock() >= slot+WINDOW_MS-2_000:
                            record(engine, symbol, slot, None, 0, "missing_bars")
                            finished = slot
                        else:
                            stopping.wait(1)
                    else:
                        try:
                            forecast = predict(bars, slot)
                        except (ValueError, KeyError, OSError, ArithmeticError):
                            record(engine, symbol, slot, None, len(bars), "model_unavailable")
                        else:
                            if record(engine, symbol, slot, forecast, len(bars)) == "order":
                                next_quote_check = 0
                        finished = slot
            if time.monotonic() >= next_quote_check:
                try:
                    wait = settle_due(engine, feed, symbol)
                except (OSError, ValueError, ArithmeticError, KeyError, TypeError):
                    wait = 5.0
                next_quote_check = time.monotonic()+wait
        except Exception:
            logging.exception("Meeting paper worker iteration failed for %s", symbol)
            stopping.wait(2)
        stopping.wait(.5)


def start(engine, stopping):
    for symbol in SYMBOLS:
        threading.Thread(target=symbol_loop, args=(engine, symbol, stopping),
                         name="paper-mfpi-"+symbol, daemon=True).start()
