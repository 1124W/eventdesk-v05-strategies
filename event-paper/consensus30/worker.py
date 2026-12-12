"""Evaluate the archived consensus weights once and publish a read-only observation."""
import argparse
import json
import logging
import os
import sqlite3
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from . import forward
from .features import MINUTE, build_features
from .market_input import fetch_inputs
from .model import DAY, RULE, THRESHOLD, evaluate, load
from . import mix_observer, timing_observer


def now_ms():
    return time.time_ns() // 1_000_000


def write_snapshot(path, snapshot):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(snapshot, file, ensure_ascii=False, allow_nan=False)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def observe(state, stamp):
    snapshot = dict(id=RULE, threshold=THRESHOLD, interval_seconds=60, evaluated_at=stamp,
                    source="币安现货、永续溢价指数与已公布资金费率", status="error", symbols={})
    try:
        model = load(Path(__file__).with_name("model.json"))
        valid_until = model["training_cutoff_ms"] + model["max_age_days"] * DAY
        snapshot.update(model_version=model["model_version"], training_cutoff_ms=model["training_cutoff_ms"],
                        valid_until_ms=valid_until)
        if not model["training_cutoff_ms"] <= stamp <= valid_until:
            snapshot["error"] = "model_out_of_validity"
            return snapshot
        spot, premium, funding = fetch_inputs(stamp, state/"market-cache")
        features = build_features(spot, premium, funding, stamp)
        snapshot.update(symbols=evaluate(model, features, stamp), status="ok")
    except (KeyError, ValueError, OSError, TypeError, IndexError, ArithmeticError) as exc:
        snapshot["error"] = type(exc).__name__
        logging.warning("No paired observation for %s (%s)", stamp, type(exc).__name__)
    return snapshot


def advance(state, ledger, snapshot=None):
    # Poll only an existing observation whose ledger quote is currently due.
    try:
        result = forward.update(state, ledger, snapshot, now_ms())
        while result["pending_quotes"]:
            delay = (result["next_retry_ms"] - now_ms())/1000
            time.sleep(max(0.02, min(delay, 1)))
            result = forward.update(state, ledger, None, now_ms())
    except Exception:
        logging.exception("Forward observation recording failed")


def forward_summary(state):
    uri = (state/"forward.sqlite").resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        rows = db.execute("SELECT outcome, count(*), sum(pnl_cents) FROM observation GROUP BY outcome").fetchall()
    counts = {outcome: n for outcome, n, _ in rows}
    wins, losses = counts.get("win", 0), counts.get("loss", 0)
    return dict(total=sum(counts.values()), pending=counts.get("pending", 0), wins=wins, losses=losses,
                ties=counts.get("tie", 0), missing=counts.get("missing", 0),
                win_rate=wins/(wins+losses) if wins+losses else None,
                pnl_cents=sum(pnl or 0 for _, _, pnl in rows) if wins+losses+counts.get("tie",0) else None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/arc-paper-consensus"))
    parser.add_argument("--ledger", type=Path, default=Path("/var/lib/arc-paper/ledger.sqlite"))
    parser.add_argument("--archive", type=Path, default=timing_observer.ARCHIVE)
    args = parser.parse_args(argv)
    args.state_dir.mkdir(exist_ok=True, parents=True)
    stamp = now_ms() // MINUTE * MINUTE
    with ThreadPoolExecutor(max_workers=3) as pool:
        comparison = pool.submit(mix_observer.refresh, args.state_dir, now_ms())
        timing = pool.submit(timing_observer.refresh, args.state_dir, now_ms(), args.archive)
        job = pool.submit(observe, args.state_dir, stamp)
        advance(args.state_dir, args.ledger)
        snapshot = job.result()
        for name, task in (("Half-hour factor", comparison), ("Entry timing", timing)):
            try:
                task.result()
            except Exception:
                logging.exception("%s observation failed", name)
    advance(args.state_dir, args.ledger, snapshot)
    try:
        snapshot["forward"] = forward_summary(args.state_dir)
    except sqlite3.Error:
        logging.exception("Forward observation summary unavailable")
    write_snapshot(args.state_dir/"latest.json", snapshot)
    print(f"Minute {stamp} observation={snapshot['status']}")


if __name__ == "__main__":
    main()
