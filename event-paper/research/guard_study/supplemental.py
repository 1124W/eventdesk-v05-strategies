"""Post-hoc historical comparison of frozen AQT 30m with Guard's risk and execution.

From event-paper/: python research/guard_study/supplemental.py DATA_DIR OUT_DIR
The later period was already examined by the time this comparison was designed.
"""
import argparse
import collections
import json
from pathlib import Path

import numpy as np
import pandas as pd

import aqt_baseline as base
from choose import confidence, profile, record
from study import BLIND, END, VALID, digest, g, save, stamp


def load(root, symbol, first, end):
    ticks = np.arange(first, end) * base.MINUTE
    parts = {}
    for kind in ("klines", "indexPriceKlines"):
        dfs = []
        for day in pd.date_range(stamp(first), stamp(end-1), freq="MS"):
            path = root / kind / f"{symbol}-1m-{day:%Y-%m}.csv"
            if digest(path) != path.with_suffix(".sha256").read_text().split()[0]:
                raise ValueError(f"Hash mismatch {path}")
            cols = ["open_time", "open"]
            if kind == "klines":
                cols.extend(["high", "low", "close", "volume", "count", "taker_buy_volume"])
            dfs.append(pd.read_csv(path, usecols=cols).set_index("open_time"))
        df = pd.concat(dfs, verify_integrity=True)
        if not df.index.is_monotonic_increasing or not df.index.isin(ticks).all():
            raise ValueError(f"Unexpected times for {symbol}/{kind}")
        if not np.isfinite(df.to_numpy()).all() or (df.open <= 0).any():
            raise ValueError(f"Invalid data for {symbol}/{kind}")
        parts[kind] = df.reindex(ticks)
    bars = parts["klines"].rename(columns={"count": "trades"})
    if bars.isna().any().any():
        raise ValueError(f"Incomplete perpetual bars for {symbol}")
    return bars, parts["indexPriceKlines"].open.to_numpy()


def lane(data, symbol, first, start, end, threads):
    df, index = load(data, symbol, first, end)
    with np.errstate(divide="ignore", invalid="ignore"):
        x = base.features(df)
    folder = base.ROOT / "research" / "aqt_selective" / f"{symbol}_30m"
    meta = json.loads((folder / "model_meta.json").read_text(encoding="utf8"))
    rule = meta["trigger"]
    assert rule["lookback_days"] == 28 and meta["horizon_min"] == 30
    prob = base.scores(folder, x, meta, threads)
    base.check_live(df, x, folder, prob)
    ready = (df.volume.to_numpy() > 0) & (np.arange(len(df)) >= base.aqt.WARMUP)
    er = x.er60.to_numpy()
    matches = []
    # The first executable entry may be based on the last closed bar of the warmup month.
    for j in range(start-first-1440, end-first, 1440):
        window = slice(j-28*1440, j)
        assert j >= 29*1440
        mask = ready[window]
        if (mask.sum() < rule["min_window_scores"]
                or mask.reshape(28,1440).any(axis=1).sum() < rule["min_history_days"]):
            raise ValueError("Insufficient warmup")
        lo, hi = np.quantile(prob[window][mask], [rule["alpha_each_tail"], rule["q_upper"]])
        if lo >= hi:
            continue
        today = prob[j:j+1440]
        active = ready[j:j+1440] & ((today <= lo) | (today >= hi))
        for i in j + np.flatnonzero(active):
            p = float(prob[i])
            matches.append((first+int(i), -max(p, 1-p), symbol, 1 if p >= hi else -1, p, float(er[i])))
    return index, matches


def replay(candidates, indices, first, start, end, extra):
    history, orders = [], []
    counters = collections.Counter()
    for minute, _, symbol, side, p, er in sorted(candidates):
        t = minute + 2 + extra  # candle open + 1m to close + 1m reservation
        if t < start or t + 30 >= end:
            continue
        reason = g.block_reason(t, history, active=bool(history and history[0][1] > t),
                                daily_loss_cents=500)  # frozen 1 U study
        if reason:
            counters[reason] += 1
            continue
        a = t-first
        entry, exit_price = indices[symbol][[a, a+30]]
        if not np.isfinite(entry):
            counters["missing_entry"] += 1
            continue
        if not np.isfinite(exit_price):
            raise ValueError(f"Unpriced expiry {symbol} {stamp(t+30)}")
        pnl = g.PAYOUT[30] if (exit_price-entry)*side > 0 else -100
        history = [(t, t+30, pnl)] + history[:19]
        orders.append(dict(entry_utc=str(stamp(t)), symbol=symbol, h=30, side=side, p=p,
                           er60=er, entry=float(entry), exit=float(exit_price),
                           pnl=pnl/100, minute=t, signal_bar_utc=str(stamp(minute))))
    result = profile(orders, start, end)
    result.update(block95=confidence(orders,start,end), skipped=dict(counters),
                  net_at_080=round(1.8*result["wins"]-result["n"],3))
    return orders, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    assert (g.PAYOUT[30],g.MAX_PER_DAY,g.LOSS_STAKES,g.PAUSE) == (85,16,5,120)
    for name, start, end in (("apr_aug",VALID,BLIND), ("sep_nov",BLIND,END)):
        first = start - 31*1440  # March and August are both 31 days.
        indices, candidates = {}, []
        result = dict(period=name, post_hoc=True, warmup=str(stamp(first)), index_gaps={})
        for symbol in g.PAIRS:
            index, matches = lane(args.data, symbol, first, start, end, args.threads)
            indices[symbol] = index
            result["index_gaps"][symbol] = int(np.isnan(index[start-first:]).sum())
            candidates.extend(matches)
        for extra, tag in enumerate(("standard","delayed")):
            orders, summary = replay(candidates,indices,first,start,end,extra)
            record(args.out, f"aqt_{name}_{tag}", orders)
            result[tag] = summary
            print(name, tag, {k:summary[k] for k in ("n","wins","wr","pnl","dd","worst","block95")}, flush=True)
        save(args.out/f"aqt_{name}.json",result)


if __name__ == "__main__":
    main()
