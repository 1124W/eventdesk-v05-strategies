"""Track prospective per-symbol consensus observations against the shared ledger's HiBT index ticks."""
import math
import sqlite3
from contextlib import closing, nullcontext
from decimal import Decimal, InvalidOperation
from pathlib import Path


RULE = "pair_logistic_1m_gbm_deeper_5m_0.60_unrestricted"
PAYOUT_PER_MILLE = 850
SYMBOLS = ("BTCUSDT", "ETHUSDT")
MINUTE = 60_000
GRACE = 15_000
STAKE_CENTS = 25_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS observation (
    symbol TEXT NOT NULL, signal_ms INTEGER NOT NULL, seen_ms INTEGER NOT NULL,
    model_version TEXT NOT NULL, direction TEXT NOT NULL CHECK(direction IN ('up','down')),
    p_logistic REAL NOT NULL, p_gbm REAL NOT NULL, payout_per_mille INTEGER NOT NULL,
    entry_ms INTEGER NOT NULL, settlement_ms INTEGER NOT NULL,
    entry_state TEXT NOT NULL DEFAULT 'pending', settlement_state TEXT NOT NULL DEFAULT 'pending',
    entry_price TEXT, entry_tick_ms INTEGER, entry_checked_ms INTEGER,
    settlement_price TEXT, settlement_tick_ms INTEGER, settlement_checked_ms INTEGER,
    outcome TEXT NOT NULL DEFAULT 'pending', pnl_cents INTEGER,
    PRIMARY KEY(symbol,signal_ms)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS pending_entries ON observation(entry_ms) WHERE entry_state='pending';
CREATE INDEX IF NOT EXISTS pending_settlements ON observation(settlement_ms) WHERE settlement_state='pending';
"""


def admit(db, snapshot, now):
    if not isinstance(snapshot, dict) or snapshot.get("id") != RULE or snapshot.get("status") != "ok":
        return 0
    signal = snapshot.get("evaluated_at")
    if type(signal) is not int or signal % MINUTE or not signal <= now < signal+MINUTE:
        return 0
    version, symbols = snapshot.get("model_version"), snapshot.get("symbols")
    if not isinstance(version,str) or not version or not isinstance(symbols,dict):
        return 0
    added=0
    for symbol in SYMBOLS:
        row=symbols.get(symbol)
        if not isinstance(row,dict) or row.get("reason")!="signal" or row.get("direction") not in ("up","down"):
            continue
        direction=row["direction"]
        probabilities=[row.get(k) for k in ("logistic_probability","gbm_probability")]
        if not all(type(p) in (int,float) and math.isfinite(p) and 0 <= p <= 1 for p in probabilities):
            continue
        directional=probabilities if direction=="up" else [1-p for p in probabilities]
        if min(directional)<.60:
            continue
        added+=db.execute("""INSERT INTO observation
            (symbol,signal_ms,seen_ms,model_version,direction,p_logistic,p_gbm,payout_per_mille,entry_ms,settlement_ms)
            VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(symbol,signal_ms) DO NOTHING""",
            (symbol,signal,now,version,direction,*probabilities,PAYOUT_PER_MILLE,signal+MINUTE,signal+31*MINUTE)).rowcount
    return added


def read_tick(source, symbol, target, now):
    if now > target+GRACE:
        return "capture_late", None, None
    state="missing_tick"
    if source is not None:
        try:
            row=source.execute("SELECT price,tick_at FROM tick WHERE symbol=? AND sec=?",(symbol,target//1000)).fetchone()
            if row:
                p, tick=Decimal(row[0]),row[1]
                if p.is_finite() and p>0 and type(tick) is int and tick//1000==target//1000 and tick<=now:
                    return "priced", str(p), tick
                state="invalid_tick"
        except (sqlite3.Error,InvalidOperation,TypeError):
            state="read_error"
    else:
        state="read_error"
    if now < target+GRACE:
        return "pending", None, None
    return state,None,None


def open_source(ledger_path):
    try:
        source=sqlite3.connect(Path(ledger_path).resolve().as_uri()+"?mode=ro",uri=True,timeout=1)
    except sqlite3.Error:
        return nullcontext(None)
    return closing(source)


def finalize(db, symbol, signal):
    entry_state,exit_state,entry,settlement,side,payout=db.execute("""SELECT entry_state,settlement_state,entry_price,
        settlement_price,direction,payout_per_mille FROM observation WHERE symbol=? AND signal_ms=?""",(symbol,signal)).fetchone()
    if "pending" in (entry_state,exit_state):
        return
    outcome,net="missing",None
    if entry_state==exit_state=="priced":
        move=(Decimal(settlement)-Decimal(entry))*(1 if side=="up" else -1)
        if move>0:
            outcome,net="win",(STAKE_CENTS*payout+500)//1000
        elif move<0:
            outcome,net="loss",-STAKE_CENTS
        else:
            outcome,net="tie",0
    db.execute("UPDATE observation SET outcome=?,pnl_cents=? WHERE symbol=? AND signal_ms=?",(outcome,net,symbol,signal))


def update(state_dir, ledger_path, snapshot, now_ms):
    """Call near each minute boundary, even when today's inference is unavailable. No remote I/O/orders."""
    if type(now_ms) is not int or now_ms<=0:
        raise ValueError("Expected Unix epoch milliseconds")
    directory=Path(state_dir)
    directory.mkdir(exist_ok=True,parents=True)
    target=directory/"forward.sqlite"
    if target.resolve()==Path(ledger_path).resolve():
        raise ValueError("Forward observations require an independent database")
    with closing(sqlite3.connect(target,timeout=4)) as db, db:
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            # 观察不入账户余额，只重算已确认获胜的收益。待定和缺价记录保留原状态。
            db.execute("""UPDATE observation SET payout_per_mille=?,
                pnl_cents=CASE WHEN outcome='win' THEN ? ELSE pnl_cents END
                WHERE payout_per_mille<>?""",
                       (PAYOUT_PER_MILLE, (STAKE_CENTS*PAYOUT_PER_MILLE+500)//1000, PAYOUT_PER_MILLE))
            db.execute("PRAGMA user_version=1")
        added=admit(db,snapshot,now_ms)
        due=db.execute("""SELECT symbol,signal_ms,entry_ms,'entry' FROM observation
                WHERE entry_state='pending' AND entry_ms<=?
                UNION ALL SELECT symbol,signal_ms,settlement_ms,'settlement' FROM observation
                WHERE settlement_state='pending' AND settlement_ms<=?""",(now_ms,now_ms)).fetchall()
        changes=0
        waiting=[]
        if due:
            with open_source(ledger_path) as ledger:
                for symbol,signal,when,phase in due:
                    state,px,tick=read_tick(ledger,symbol,when,now_ms)
                    if state=="pending":
                        waiting.append(when+GRACE)
                        continue
                    db.execute(f"""UPDATE observation SET {phase}_state=?,{phase}_price=?,{phase}_tick_ms=?,
                        {phase}_checked_ms=? WHERE symbol=? AND signal_ms=?""",(state,px,tick,now_ms,symbol,signal))
                    finalize(db,symbol,signal)
                    changes+=1
        deadline=min(waiting) if waiting else None
        return {"added":added,"legs_resolved":changes,"pending_quotes":len(waiting),
                "next_retry_ms":min(now_ms+1000,deadline) if waiting else None}
