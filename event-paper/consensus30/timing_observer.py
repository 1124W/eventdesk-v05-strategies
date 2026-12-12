"""Prospective BTC timing cohorts. Writes an independent research DB and never opens an account."""
import json
import sqlite3
import time
from contextlib import closing
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from pathlib import Path

from strategies30 import entry_timing, library30, regime_mix
from . import mix_observer

ARCHIVE = Path("/var/lib/arc-paper-history/hibt-seconds.sqlite")
SYMBOL = "BTCUSDT"
STAKE = 25_000
PAYOUT = 850
MODELS = ("library", "factor_mix")
MINUTE = 60_000
M5 = library30.M5
HORIZON = library30.HORIZON
# The archiver rechecks the live ledger's trailing 3 h every 5 min.
RECONCILE_MS = 3 * 3_600_000 + 10 * MINUTE
SCHEMA = """
CREATE TABLE IF NOT EXISTS evaluations(
  slot INTEGER PRIMARY KEY, evaluated_at INTEGER NOT NULL, status TEXT NOT NULL, error TEXT,
  scores TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS trades(
  model TEXT NOT NULL, scheme TEXT NOT NULL, slot INTEGER NOT NULL, evaluated_at INTEGER NOT NULL,
  model_version TEXT NOT NULL, regime TEXT NOT NULL, direction TEXT NOT NULL,
  stake_cents INTEGER NOT NULL, payout_per_mille INTEGER NOT NULL,
  entry_ms INTEGER NOT NULL, settlement_ms INTEGER NOT NULL, entry_tick_at INTEGER, exit_tick_at INTEGER,
  entry_price TEXT, exit_price TEXT, outcome TEXT NOT NULL DEFAULT 'pending', pnl_cents INTEGER,
  missing_leg TEXT, PRIMARY KEY(model,scheme,slot));
CREATE INDEX IF NOT EXISTS timing_pending ON trades(outcome,entry_ms);
"""


def score(slot):
    try:
        candles = mix_observer.fetch_bars(slot)
        _, error = library30.closed_window(candles, slot, cadence_ms=M5)
        if error:
            raise ValueError(error)
    except (OSError, HTTPException):
        return {}, "upstream_unavailable"
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, AttributeError):
        return {}, "missing_bars"
    try:
        result = {}
        for name, frozen in (("library", library30.load_model()), ("factor_mix", regime_mix.load_model())):
            raw = entry_timing.evaluate(candles, slot, frozen, "first_m5")
            if raw.get("regime") not in library30.REGIMES or raw.get("direction") not in (None, "up", "down"):
                raise ValueError("Invalid score")
            result[name] = {key: raw.get(key) for key in ("version", "regime", "direction", "reason", "probability_up")}
        if result["library"]["regime"] != result["factor_mix"]["regime"]:
            raise ValueError("Inconsistent regime")
        return result, None
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError):
        return {}, "model_unavailable"


def observe(db, slot, scores, evaluated):
    # All six cohorts receive the same decision completion instant. The account uses now+1000.
    entry = evaluated + 1000
    for model, signal in scores.items():
        side = signal["direction"]
        if not side:
            continue
        for scheme in entry_timing.PRIMARY:
            if not entry_timing.eligible_time(slot, scheme):
                continue
            previous = db.execute("""SELECT settlement_ms FROM trades WHERE model=? AND scheme=?
                                     ORDER BY slot DESC LIMIT 1""", (model, scheme)).fetchone()
            # Positions occupy [entry_ms,settlement_ms). Milliseconds determine overlap, even
            # when two target times fall in the same exchange second. Settlement availability is independent.
            if previous and entry < previous[0]:
                continue
            db.execute("""INSERT INTO trades(model,scheme,slot,evaluated_at,model_version,regime,direction,
                           stake_cents,payout_per_mille,entry_ms,settlement_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                       (model, scheme, slot, evaluated, signal["version"], signal["regime"], side,
                        STAKE, PAYOUT, entry, entry+HORIZON))


def quote(archive, target, now):
    sec = target // 1000
    if sec >= now // 1000:
        return None
    row = archive.execute("SELECT tick_at,price FROM tick WHERE symbol=? AND sec=?", (SYMBOL, sec)).fetchone()
    if row:
        try:
            price = Decimal(row[1])
            if type(row[0]) is int and row[0]//1000 == sec and price.is_finite() and price > 0:
                return row[0], str(price)
        except (TypeError, InvalidOperation):
            pass
    return None


def resolve(db, archive, watermark, now):
    pending = db.execute("SELECT * FROM trades WHERE outcome='pending' AND entry_ms<=?", (now,)).fetchall()
    for trade in pending:
        evidence = {}
        missing = []
        for leg, target_col, price_col, tick_col in (
                ("entry", "entry_ms", "entry_price", "entry_tick_at"),
                ("exit", "settlement_ms", "exit_price", "exit_tick_at")):
            price, tick = trade[price_col], trade[tick_col]
            if price is None:
                target = trade[target_col]
                match = quote(archive, target, now)
                if match:
                    tick, price = match
                elif watermark is not None and watermark > target//1000 and now >= target + RECONCILE_MS:
                    missing.append(leg)
            evidence[leg] = (tick, price)
        entry_tick, first = evidence["entry"]
        exit_tick, last = evidence["exit"]
        outcome, pnl = "pending", None
        if first is not None and last is not None:
            begin, end = Decimal(first), Decimal(last)
            if begin == end:
                outcome, pnl = "tie", 0
            elif (end > begin) == (trade["direction"] == "up"):
                outcome, pnl = "win", (trade["stake_cents"]*trade["payout_per_mille"]+500)//1000
            else:
                outcome, pnl = "loss", -trade["stake_cents"]
        elif ((first is not None or "entry" in missing) and (last is not None or "exit" in missing)):
            outcome = "missing"
        db.execute("""UPDATE trades SET entry_tick_at=?,entry_price=?,exit_tick_at=?,exit_price=?,
                      outcome=?,pnl_cents=?,missing_leg=? WHERE model=? AND scheme=? AND slot=?""",
                   (entry_tick, first, exit_tick, last, outcome, pnl, "+".join(missing) or None,
                    trade["model"], trade["scheme"], trade["slot"]))


def settle_archive(db, archive_path, now):
    try:
        uri = Path(archive_path).resolve().as_uri()+"?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as source:
            source.execute("BEGIN")
            row = source.execute("SELECT sec FROM tick WHERE symbol=? ORDER BY sec DESC LIMIT 1", (SYMBOL,)).fetchone()
            watermark = row[0] if row else None
            resolve(db, source, watermark, now)
        fresh = watermark is not None and now//1000 - watermark <= 600
        return "ok" if fresh else "lagging", watermark
    except (sqlite3.Error, OSError):
        return "unavailable", None


def summary(db, now, archive_status, watermark):
    latest = db.execute("SELECT slot,evaluated_at,status,error FROM evaluations ORDER BY slot DESC LIMIT 1").fetchone()
    groups = db.execute("""SELECT model,scheme,outcome,count(*) AS n,sum(pnl_cents) AS cents
                            FROM trades GROUP BY model,scheme,outcome""").fetchall()
    series = []
    for model in MODELS:
        for scheme in entry_timing.PRIMARY:
            subset = [r for r in groups if r["model"] == model and r["scheme"] == scheme]
            counts = {r["outcome"]: r["n"] for r in subset}
            known = counts.get("win", 0) + counts.get("loss", 0)
            pnl = sum(r["cents"] or 0 for r in subset) if known + counts.get("tie", 0) else None
            last = db.execute("""SELECT slot,evaluated_at,entry_ms,settlement_ms,direction,outcome,
                                 entry_tick_at,exit_tick_at,entry_price,exit_price,pnl_cents,missing_leg
                                 FROM trades WHERE model=? AND scheme=? ORDER BY slot DESC LIMIT 1""",
                              (model, scheme)).fetchone()
            series.append(dict(model=model, scheme=scheme, trades=sum(counts.values()), pending=counts.get("pending", 0),
                               wins=counts.get("win", 0), losses=counts.get("loss", 0), ties=counts.get("tie", 0),
                               missing=counts.get("missing", 0), pnl_cents=pnl,
                               win_rate=counts.get("win", 0)/known if known else None,
                               last_trade=dict(last) if last else None))
    return dict(version=entry_timing.VERSION, observation_only=True, symbol=SYMBOL, updated_at=now,
                last_evaluation=dict(latest) if latest else None, archive_status=archive_status,
                archive_last_sec=watermark, series=series)


def refresh(state_dir, now_ms, archive_path=ARCHIVE):
    """Called once per minute. Missed entry windows are not backfilled; exact prices may arrive later."""
    if type(now_ms) is not int or now_ms <= 0:
        raise ValueError("Expected current milliseconds")
    started = time.monotonic_ns()
    def current():
        return now_ms + (time.monotonic_ns()-started)//1_000_000
    state = Path(state_dir)
    state.mkdir(parents=True, exist_ok=True)
    path = state/"timing_forward.sqlite"
    if path.resolve() == Path(archive_path).resolve():
        raise ValueError("Separate research and archive databases required")
    slot = now_ms//M5*M5
    with closing(sqlite3.connect(path, timeout=20)) as db:
        db.row_factory = sqlite3.Row
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            # 30 分钟观察按原有各笔本金重算胜单，与本轮观察在同一事务内提交。
            db.execute("""UPDATE trades SET payout_per_mille=?,
                pnl_cents=CASE WHEN outcome='win' THEN (stake_cents*?+500)/1000 ELSE pnl_cents END
                WHERE payout_per_mille<>?""", (PAYOUT, PAYOUT, PAYOUT))
            db.execute("PRAGMA user_version=1")
        latest = db.execute("SELECT MAX(slot) FROM evaluations").fetchone()[0]
        if (latest is None or slot > latest) and current()-slot < MINUTE:
            scores, error = score(slot)
            evaluated = current()
            status = "late" if evaluated-slot >= MINUTE else "error" if error else "ok"
            db.execute("INSERT INTO evaluations VALUES(?,?,?,?,?)",
                       (slot, evaluated, status, error, json.dumps(scores, allow_nan=False)))
            if status == "ok":
                observe(db, slot, scores, evaluated)
        archive_status, watermark = settle_archive(db, archive_path, current())
        db.commit()
        # Publish under a writer lock after the state is durable. An interruption can only
        # delay the projection; the next call rereads all admissions and their exact prices.
        db.execute("BEGIN IMMEDIATE")
        out = summary(db, current(), archive_status, watermark)
        mix_observer.publish(state/"timing_latest.json", json.dumps(out, allow_nan=False, separators=(",", ":")))
        db.commit()
    return out
