"""Archive the trading ledger's first HiBT index quote per second for timing research."""
import argparse
import sqlite3
import time
from contextlib import closing
from pathlib import Path


def collect(source, target, now_ms):
    source, target = Path(source).resolve(), Path(target).resolve()
    if source == target:
        raise ValueError("Research archive needs a separate database")
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(target.as_uri()+"?mode=rwc", uri=True, timeout=5)) as db:
        db.execute("ATTACH DATABASE ? AS live", (source.as_uri()+"?mode=ro",))
        db.execute("""CREATE TABLE IF NOT EXISTS tick(
            symbol TEXT NOT NULL, sec INTEGER NOT NULL, tick_at INTEGER NOT NULL,
            price TEXT NOT NULL, PRIMARY KEY(symbol,sec)) WITHOUT ROWID""")
        # Reconcile the source's entire retained window on every run, including late arrivals.
        # A reader can count coverage or locate gaps directly on the unique second keys.
        with db:
            result = db.execute("""INSERT OR IGNORE INTO main.tick(symbol, sec, tick_at, price)
                SELECT s.symbol, s.sec, s.tick_at, s.price FROM live.tick AS s
                WHERE s.symbol IN ('BTCUSDT','ETHUSDT') AND s.sec < ?
                AND s.tick_at BETWEEN s.sec*1000 AND s.sec*1000+999
                AND NOT EXISTS (SELECT 1 FROM main.tick AS d WHERE d.symbol=s.symbol AND d.sec=s.sec)""",
                (now_ms//1000,))
            return result.rowcount


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("/var/lib/arc-paper/ledger.sqlite"))
    parser.add_argument("--target", type=Path, default=Path("/var/lib/arc-paper-history/hibt-seconds.sqlite"))
    args = parser.parse_args()
    print("Archived index quotes:", collect(args.source,args.target,time.time_ns()//1_000_000))
