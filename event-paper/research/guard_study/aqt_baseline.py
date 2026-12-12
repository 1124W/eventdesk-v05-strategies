"""Replay the frozen AQT weights on development data only.

Run from event-paper/: python research/guard_study/aqt_baseline.py DATA_DIR
Only the JSON summary is written to stdout. No account, order or network calls.
Requires numpy, pandas and LightGBM. The original 20 model files are unchanged.
"""
from __future__ import annotations

import argparse
from collections import deque
import json
from pathlib import Path
import sys

import lightgbm as lgb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))
import aqt_infer as aqt  # noqa: E402

SYMBOLS = ("BTCUSDT", "ETHUSDT")
MINUTE = 60000
DAY = 1440 * MINUTE
WARMUP, START, STOP = (pd.Timestamp(t, tz="UTC").value // 10**6 for t in
                       ("2026-03-01", "2026-04-01", "2026-09-01"))
PAYOUT = 0.80
CAPS = (1, 2, 3, 5)


def features(df):
    """Vectorized server/aqt_infer.feature_rows, using only closed perpetual bars."""
    o, h, l, c, v, n, tb = (df[col] for col in
                           ("open", "high", "low", "close", "volume", "trades", "taker_buy_volume"))
    lc = np.log(c)
    r = lc.diff()
    sig = r.rolling(60).std().replace(0, np.nan)
    f = {}
    for w in aqt.RET_LAGS:
        f[f"rz{w}"] = lc.diff(w) / (sig * np.sqrt(w))
    for w in aqt.RSI_WINDOWS:
        gain, loss = (x.clip(lower=0).ewm(alpha=1 / w, adjust=False).mean()
                      for x in (c.diff(), -c.diff()))
        f[f"rsi{w}"] = gain / (gain + loss) * 2 - 1
    for w in aqt.RANGE_WINDOWS:
        low = l.rolling(w).min()
        f[f"rp{w}"] = (c - low) / (h.rolling(w).max() - low)
    for w in aqt.EMA_WINDOWS:
        f[f"ema{w}"] = (c / c.ewm(span=w, adjust=False).mean() - 1) / sig
    span = (h - l).replace(0, np.nan)
    sd = c.rolling(20).std()
    f.update(lsig60=np.log(sig), vr10_60=np.log(r.rolling(10).std() / sig),
             vr60_1440=np.log(sig / r.rolling(1440).std()),
             body=((c - o) / span).fillna(0), upw=((h - np.maximum(o, c)) / span).fillna(0),
             low_w=((np.minimum(o, c) - l) / span).fillna(0), hl=(h - l) / c / sig,
             bbp20=(c - c.rolling(20).mean()) / (2 * sd), bbw20=np.log(sd / c / sig))
    signed = 2 * tb - v
    size = v / n.replace(0, np.nan)
    vm60, vm1440 = v.rolling(60).mean(), v.rolling(1440).mean()
    for w in (30, 60):
        f[f"er{w}"] = lc.diff(w) / r.abs().rolling(w).sum()
    for w in (1, 5, 15, 60):
        f[f"imb{w}"] = signed.rolling(w).sum() / v.rolling(w).sum()
    for w in (15, 60):
        f[f"flow{w}"] = signed.rolling(w).sum() / (w * vm1440 + aqt.EPS)
    f.update(lvol1=np.log((v + aqt.EPS) / (vm60 + aqt.EPS)),
             lvol60=np.log((vm60 + aqt.EPS) / (vm1440 + aqt.EPS)),
             ltr=np.log((n + 1) / (n.rolling(60).mean() + 1)),
             lsize=np.log(size / size.rolling(1440, min_periods=720).mean()),
             div15=f["imb15"] - np.tanh(f["rz15"]))
    t = df.index.to_numpy()
    for key, val, period in (("tod", t // MINUTE % 1440, 1440),
                             ("dow", (t // DAY + 4) % 7, 7),
                             ("moh", t // MINUTE % 60, 60)):
        phase = (2 * np.pi) * val / period
        f[key + "_s"], f[key + "_c"] = np.sin(phase), np.cos(phase)
    return pd.DataFrame(f, columns=aqt.FEATURES).astype("float32").replace([np.inf, -np.inf], np.nan)


def scores(folder, x, meta, threads):
    if meta["features"] != aqt.FEATURES:
        raise ValueError("AQT feature order mismatch")
    mat = x.fillna(dict(zip(aqt.FEATURES, meta["medians"]))).to_numpy(dtype="float32")
    result = np.zeros(len(x))
    for seed in meta["seeds"]:
        raw = (folder / f"model-{seed}.txt").read_text(encoding="utf-8")
        booster = lgb.Booster(model_str=raw)
        if booster.feature_name() != aqt.FEATURES:
            raise ValueError("Unexpected booster feature names")
        result += booster.predict(mat, num_threads=threads)
    return result / len(meta["seeds"])


def check_live(df, x, folder, prob):
    """Catch indexing or formula drift against the existing pure Python implementation."""
    model = aqt.AqtModel(str(folder))
    samples = np.linspace(13000, len(x) - 1, 10, dtype=int)
    for i in samples:
        chunk = df.iloc[i - 12999:i + 1]
        cols = ["open", "high", "low", "close", "volume", "trades", "taker_buy_volume"]
        bars = [aqt.Bar(*r) for r in chunk[cols].itertuples(name=None)]
        vec, _ = aqt.features_last(bars, with_regime=False)
        np.testing.assert_allclose(x.iloc[i].values, vec, atol=2e-5, rtol=2e-5)
        np.testing.assert_allclose(prob[i], model.score(vec)[0], atol=1e-6, rtol=0)


def signals(df, x, prob, meta):
    rule = meta["trigger"]
    ready = (df.volume.to_numpy() > 0) & (np.arange(len(df)) >= aqt.WARMUP)
    direction = np.zeros(len(df), dtype=np.int8)
    # One threshold pair per UTC signal day, excluding all scores for that day.
    for j in range((START - WARMUP) // MINUTE, len(df), 1440):
        window = slice(j - 1440 * rule["lookback_days"], j)
        hist = prob[window][ready[window]]
        if (len(hist) < rule["min_window_scores"] or
                ready[window].reshape(-1, 1440).any(axis=1).sum() < rule["min_history_days"]):
            continue
        lo, hi = np.quantile(hist, [rule["alpha_each_tail"], rule["q_upper"]])
        if lo < hi:
            today = prob[j:j + 1440]
            direction[j:j + 1440] = np.where(today >= hi, 1, np.where(today <= lo, -1, 0))
    direction[~ready] = 0
    h = meta["horizon_min"]
    i = np.flatnonzero(direction)
    i = i[i + 1 + h < len(df)]
    idx = df["index_open"].to_numpy()
    delta = idx[i + 1 + h] - idx[i + 1]
    er = x.er60.to_numpy()[i]
    if not np.isfinite(er).all():
        raise ValueError("Missing ER60 in evaluation")
    months = pd.to_datetime(df.index[i + 1], unit="ms", utc=True).strftime("%Y-%m")
    return pd.DataFrame(dict(entry=i + 1, month=months, side=direction[i], er=er,
                             win=delta * direction[i] > 0, tie=delta == 0,
                             priced_entry=np.isfinite(idx[i + 1]), priced_exit=np.isfinite(idx[i + 1 + h]),
                             regime=np.select([np.abs(er) < .20, np.abs(er) < .35],
                                              ["range", "transition"], default="trend")))


def admit(frame, horizon, cap, guard):
    """Apply the position cap independently per instrument and horizon as in aqt_worker."""
    active = deque()
    accepted = []
    for row in frame.itertuples():
        if not row.priced_entry:
            continue
        if guard and row.er * row.side <= -.35:
            continue
        while active and active[0] <= row.entry:
            active.popleft()
        if len(active) < cap:
            accepted.append(row.Index)
            active.append(row.entry + horizon)
    return frame.loc[accepted]


def metrics(frame):
    wins = int(frame.win.sum())
    total = len(frame)
    curve = np.r_[0., np.cumsum(np.where(frame.win, PAYOUT, -1.))]
    run = streak = 0
    for won in frame.win:
        run = 0 if won else run + 1
        streak = max(streak, run)
    return dict(trades=total, wins=wins, win_rate=round(wins / total, 6) if total else None,
                pnl=round(float(curve[-1]), 2),
                max_dd=round(float(np.max(np.maximum.accumulate(curve) - curve)), 2),
                max_losses=streak)


def delayed_result(df, frame, horizon):
    """Delay both entry and expiry by one full minute, omitting cross-boundary outcomes."""
    late = frame.entry.to_numpy() + 1
    idx = df["index_open"].to_numpy()
    valid = late + horizon < len(df)
    valid &= np.isfinite(idx[late]) & np.isfinite(idx[np.minimum(late + horizon, len(idx) - 1)])
    late = late[valid]
    delta = idx[late + horizon] - idx[late]
    return metrics(frame[valid].assign(win=delta * frame.side.to_numpy()[valid] > 0))


def combined(frames, cap):
    """Pool simultaneous settlements. Resample joint daily wins and counts as paired blocks."""
    trades = pd.concat(frames, ignore_index=True)
    pnl = np.where(trades.win, PAYOUT, -1.)
    ticks = np.bincount(trades.expiry, weights=pnl)
    equity = np.cumsum(ticks)
    dd = (np.maximum.accumulate(equity) - equity).max()
    counts = len(trades)
    n = (STOP - START) // DAY
    day = (trades.expiry - (START - WARMUP) // MINUTE) // 1440
    total = np.bincount(day, minlength=n)
    won = np.bincount(day, weights=trades.win.astype(int), minlength=n)
    rng = np.random.default_rng(20261212)
    starts = rng.integers(n, size=(5000, (n + 6) // 7, 1))
    block = ((starts + np.arange(7)) % n).reshape(5000, -1)[:, :n]
    rates = won[block].sum(axis=1) / total[block].sum(axis=1)
    return dict(trades=counts, wins=int(trades.win.sum()), win_rate=round(float(trades.win.mean()), 6),
                pnl=round(float(pnl.sum()), 2), max_dd=round(float(dd), 2),
                fixed_lane_budget_pnl=round(float(pnl.sum() / cap), 3),
                fixed_lane_budget_dd=round(float(dd / cap), 3),
                pnl_over_dd=round(float(pnl.sum()/dd), 3) if dd else None,
                block_95=np.quantile(rates, [.025, .975]).round(6).tolist())


def load(root, symbol):
    def months(series, cols):
        frames = []
        for m in range(3, 9):
            file = root / series / f"{symbol}-1m-2026-{m:02}.csv"
            with file.open("rb") as fh:
                skip = 0 if fh.read(1).isdigit() else 1
            frame = pd.read_csv(file, header=None, skiprows=skip, usecols=list(cols))
            frame = frame.rename(columns=cols).set_index("ts")
            frames.append(frame)
        df = pd.concat(frames)
        if not np.isfinite(df.values).all():
            raise ValueError(f"Non-finite input in {series}/{symbol}")
        expected = np.arange(WARMUP, STOP, MINUTE)
        if not np.array_equal(df.index.values, expected):
            if (series != "indexPriceKlines" or not df.index.is_unique
                    or not df.index.is_monotonic_increasing or not df.index.isin(expected).all()):
                raise ValueError(f"Unexpected timestamps: {series}/{symbol}")
            # Index gaps must never be filled from future prices (or interpolated).
            df = df.reindex(expected)
        return df

    df = months("klines", {0: "ts", 1: "open", 2: "high", 3: "low", 4: "close",
                            5: "volume", 8: "trades", 9: "taker_buy_volume"})
    df["index_open"] = months("indexPriceKlines", {0: "ts", 1: "index_open"})["index_open"]
    if (df[["open", "high", "low", "close", "index_open"]] <= 0).any().any():
        raise ValueError("Non-positive price")
    return df


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--threads", type=int, default=3)
    args = parser.parse_args()
    report = dict(protocol="AQT frozen 5-seed replay; not a blind test",
                  utc="2026-04-01 through 2026-08-31 signal and expiry, March warmup",
                  pricing="next index open to +h index open, ties lose; delayed_1m shifts both prices",
                  gaps="skip missing index entry, count occupancy until expiry even if expiry price is missing, exclude unpriced outcomes",
                  missing_index_minutes={},
                  regime="absolute signed ER60 <.20 range, >=.35 trend, else transition",
                  guard="skip signals against trends with |ER60| >= .35",
                  stake=1, payout=PAYOUT, capacity="per symbol and horizon", lanes={})
    pooled = {}
    for symbol in SYMBOLS:
        df = load(args.data, symbol)
        report["missing_index_minutes"][symbol] = int(df.index_open.isna().sum())
        with np.errstate(divide="ignore", invalid="ignore"):
            x = features(df)
        for h in (10, 30):
            lane = f"{symbol}_{h}m"
            folder = ROOT / "research" / "aqt_selective" / lane
            meta = json.loads((folder / "model_meta.json").read_text(encoding="utf-8"))
            prob = scores(folder, x, meta, args.threads)
            check_live(df, x, folder, prob)
            sig = signals(df, x, prob, meta)
            results = {}
            for guard in (False, True):
                for cap in CAPS:
                    trades = admit(sig, h, cap, guard)
                    missing = int((~trades.priced_exit).sum())
                    trades = trades[trades.priced_exit]
                    key = ("guard" if guard else "raw") + str(cap)
                    pooled.setdefault(key, []).append(trades.assign(expiry=trades.entry + h))
                    results[key] = {**metrics(trades), "ties": int(trades.tie.sum()),
                                    "missing_expiry": missing,
                                    "delayed_1m": delayed_result(df, trades, h),
                                    "monthly": {m: metrics(t) for m, t in trades.groupby("month")},
                                    "by_regime": {r: metrics(t) for r, t in trades.groupby("regime")}}
            report["lanes"][lane] = dict(signals=len(sig), missing_entry=int((~sig.priced_entry).sum()),
                                         policies=results)
            print("Verified", lane, "signals", len(sig), file=sys.stderr, flush=True)
    report["combined"] = {k: combined(v, int(k[-1])) for k, v in pooled.items()}
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
