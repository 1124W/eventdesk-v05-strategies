"""Rebuild the read-only research ledger from the frozen model and original minute prices."""
import argparse
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import numpy as np

import backtest as bt


HERE = Path(__file__).resolve().parent
OUTPUTS = HERE.parents[2] / "outputs"
SPOT = "spot_walk_forward"
INDEX = "hibt_transfer"
DATABASE = HERE / "research_orders.sqlite"
SCHEMA = """
CREATE TABLE research_orders(
    id TEXT PRIMARY KEY, market TEXT NOT NULL, symbol TEXT NOT NULL,
    entry_time INTEGER NOT NULL, expire_time INTEGER NOT NULL,
    entry_price REAL, exit_price REAL, direction TEXT NOT NULL,
    amount REAL NOT NULL, duration_sec INTEGER NOT NULL, pnl REAL, outcome TEXT NOT NULL,
    regime TEXT NOT NULL, macro TEXT NOT NULL, candidate TEXT NOT NULL, strategy TEXT NOT NULL,
    params TEXT NOT NULL, model_cutoff TEXT NOT NULL, model_version TEXT NOT NULL, reason TEXT,
    UNIQUE(market,entry_time)
);
CREATE INDEX research_short ON research_orders(market,regime,entry_time);
CREATE INDEX research_macro ON research_orders(market,macro,entry_time);
CREATE INDEX research_result ON research_orders(market,outcome,entry_time);
CREATE INDEX research_direction ON research_orders(market,direction,entry_time);
"""


def read_report(name):
    return json.loads((HERE/name).read_text(encoding="utf-8"))


def exact_open(times, prices, stamp):
    index = times.searchsorted(stamp)
    return float(prices[index,1]) if index < len(times) and times[index] == stamp else None


def order_rows(market, data, model, times, prices, macro):
    directions = bt.policy(data, bt.lib.validate_model(model))
    ranges = macro["ranges"]
    starts = np.array([bt.millis(r["start"]) for r in ranges])
    ends = [bt.millis(r["end_exclusive"]) for r in ranges]
    for i in np.flatnonzero(directions):
        entry = int(data["t"][i])
        expiry = entry + bt.HORIZON
        cycle = int(np.searchsorted(starts, entry, side="right") - 1)
        if cycle < 0 or entry >= ends[cycle]:
            raise ValueError("The selected order falls outside the frozen long-cycle labels")
        regime = bt.lib.REGIMES[int(data["r"][i])]
        config = model["regimes"][regime]
        side = int(directions[i])
        entry_price = exact_open(times, prices, entry)
        exit_price = exact_open(times, prices, expiry)
        label = int(data["y"][i])
        reason = None
        if label == bt.io.UNKNOWN:
            outcome, pnl = "unknown", None
            reason = "结算窗口内缺少分钟行情，无法按研究口径计分。"
        else:
            if entry_price is None or exit_price is None or np.sign(exit_price-entry_price) != label:
                raise ValueError("Minute open prices do not reproduce the frozen 30-minute outcome")
            if label == 0:
                outcome, pnl = "tie", 0
            elif label == side:
                outcome, pnl = "win", bt.io.GAIN / 100
            else:
                outcome, pnl = "loss", -bt.io.STAKE / 100
        prefix = "HB" if market == INDEX else "BN"
        yield (f"{prefix}-{entry}", market, "BTCUSDT", entry, expiry, entry_price, exit_price,
               "up" if side > 0 else "down", bt.io.STAKE / 100, bt.lib.DURATION_SECONDS, pnl, outcome,
               regime, ranges[cycle]["state"], config["candidate"], config["strategy"],
               json.dumps(config["params"],sort_keys=True,separators=(",",":")), model["cutoff"],
               model["version"], reason)


def check_rows(db, where, values, expected):
    # Each included P&L value is an exact integer number of quarter units.
    totals = db.execute("""SELECT COUNT(*), COUNT(CASE WHEN direction='up' THEN 1 END),
        COUNT(CASE WHEN direction='down' THEN 1 END), COUNT(CASE WHEN outcome='win' THEN 1 END),
        COUNT(CASE WHEN outcome='loss' THEN 1 END), COUNT(CASE WHEN outcome='tie' THEN 1 END),
        COUNT(CASE WHEN outcome='unknown' THEN 1 END), COALESCE(SUM(pnl),0)
        FROM research_orders WHERE """ + where, values).fetchone()
    keys = ("orders","up","down","wins","losses","ties","unknown","net_u")
    if totals != tuple(expected[k] for k in keys):
        raise ValueError(f"Frozen report mismatch in {values}: {dict(zip(keys,totals))}")


def write_market(db, path, market, folds, macro):
    times, prices = bt.io.candles(path)
    data = bt.prepare(path, candles=(times,prices))
    for start, end, model, frozen in folds:
        sample = bt.period(data,bt.millis(start),bt.millis(end))
        rows = order_rows(market,sample,model,times,prices,macro)
        db.executemany("INSERT INTO research_orders VALUES("+",".join(["?"] * 20)+")", rows)
        check_rows(db,"market=? AND model_cutoff=?",(market,model["cutoff"]),frozen["all"]["model"])
    check_rows(db,"market=?",(market,),macro["all"])
    for cycle, expected in macro["cycles"].items():
        check_rows(db,"market=? AND macro=?",(market,cycle),expected)
    print(f"{market}: {macro['all']['orders']:,} orders reconciled", flush=True)


def build(spot_path, index_path, dest):
    spot = read_report("spot_results.json")
    index = read_report("index_results.json")
    macro = read_report("macro_results.json")
    summary = read_report("summary_web.json")
    inputs = {"spot":spot_path,"index":index_path,"index_daily":bt.DAILY_FILE,"model":bt.lib.MODEL_PATH,
              "spot_results":HERE/"spot_results.json","index_results":HERE/"index_results.json"}
    if any(bt.io.sha(path) != macro["hashes"][key] for key,path in inputs.items()):
        raise ValueError("Source prices, frozen model or research reports have changed")
    if summary["macro_sha256"] != bt.io.sha(HERE/"macro_results.json"):
        raise ValueError("Research summary and frozen cycle labels differ")
    dest = Path(dest)
    with tempfile.NamedTemporaryFile(prefix="orders-",suffix=".sqlite",dir=dest.parent,delete=False) as temp:
        building = Path(temp.name)
    try:
        with closing(sqlite3.connect(building)) as db, db:
            db.executescript(SCHEMA)
            spot_folds = [(f["start"], f["end"], f["model"], f["test"]) for f in spot["folds"]]
            write_market(db,spot_path,SPOT,spot_folds,macro[SPOT])
            index_fold = (index["start"], index["end"], bt.lib.load_model(), index["test"])
            write_market(db,index_path,INDEX,[index_fold],macro[INDEX])
            for market in (SPOT,INDEX):
                for regime, expected in summary[market]["regimes"].items():
                    check_rows(db,"market=? AND regime=?",(market,regime),expected)
            db.execute("ANALYZE")
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Research ledger integrity check failed")
        os.replace(building,dest)
    finally:
        building.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spot",type=Path,default=OUTPUTS/"binance_btc_research/BTCUSDT-spot-pretrain.csv.gz")
    parser.add_argument("--index",type=Path,default=OUTPUTS/"hibt_history/BTCUSDT-index-M1-recent.csv.gz")
    parser.add_argument("--output",type=Path,default=DATABASE)
    args = parser.parse_args()
    build(args.spot,args.index,args.output)
