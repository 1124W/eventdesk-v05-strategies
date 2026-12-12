"""Train the pooled model, select the ETH coverage rule, then evaluate a frozen holdout."""
import argparse
import hashlib
import json
import tempfile
from collections import deque
from pathlib import Path
from uuid import uuid4

import lightgbm as lgb
import numpy as np
import pandas as pd
from scipy.stats import binomtest

from features import FEATURES, SYMBOLS

SEEDS = (7, 108, 209, 310, 411)
TAILS = np.geomspace(0.0015, 0.0065, 14)
HORIZON = pd.Timedelta(minutes=10)
TRADE_COLS = ["entry_time", "expiry_time", "direction", "score", "lower", "upper",
              "entry_price", "expiry_price", "tie", "win", "net_pnl", "cumulative_pnl", "drawdown"]


def utc_day(text):
    date = pd.to_datetime(text, utc=True)
    if pd.isna(date) or date != date.normalize():
        raise ValueError("Date boundaries must be UTC midnight")
    return date


def future_prices(close, horizon=HORIZON):
    """Match the clock instant even if intermediate minute bars are missing."""
    return close.reindex(close.index + horizon).to_numpy()


def read_assets(path, start, cut, end):
    assets = {}
    for sym in SYMBOLS:
        frame = pd.read_parquet(path, columns=["ts", "close", *FEATURES],
                                filters=[("symbol", "==", sym)])
        frame["ts"] = pd.to_datetime(frame.ts, utc=True, errors="raise")
        if frame.ts.isna().any() or not frame.ts.eq(frame.ts.dt.floor("min")).all():
            raise ValueError("ts must identify a unique UTC minute-close instant")
        frame = frame.set_index("ts").sort_index()
        rows = frame.loc[(frame.index >= start) & (frame.index < end)]
        if rows.index.has_duplicates or rows.empty:
            raise ValueError(f"Missing or duplicate bars for {sym}")
        if not np.isfinite(rows.close).all() or not rows.close.gt(0).all():
            raise ValueError(f"Invalid close for {sym}")
        if not (rows.index < cut).any():
            raise ValueError(f"No training bars for {sym}")
        assets[sym] = rows
    if not (assets["ETHUSDT"].index >= cut).any():
        raise ValueError("No ETH holdout bars in the requested period")
    return assets


def fit_scores(assets, cut, jobs, models=None, horizon=HORIZON):
    x_train, y_train, counts = [], [], {}
    eth_matrix, eth_usable = None, None
    for sym, bars in assets.items():
        x = bars[FEATURES].to_numpy(dtype=np.float32)
        usable = np.isfinite(x).all(axis=1)
        expiry = future_prices(bars.close, horizon)
        # An outcome resolving at the cut is already outside the training period.
        train = usable & (bars.index + horizon < cut) & np.isfinite(expiry)
        x_train.append(x[train])
        y_train.append((expiry[train] > bars.close.to_numpy()[train]).astype(np.uint8))
        counts[sym] = int(train.sum())
        if not counts[sym]:
            raise ValueError(f"No fully observed, purged training examples for {sym}")
        if sym == "ETHUSDT":
            eth_matrix, eth_usable = x, usable
    x_train = np.concatenate(x_train)
    y_train = np.concatenate(y_train)
    if np.unique(y_train).size != 2:
        raise ValueError("Pooled training labels need both classes")
    params = dict(objective="binary", learning_rate=0.02, max_depth=4, num_leaves=15,
                  min_data_in_leaf=8000, feature_fraction=0.5, bagging_fraction=0.7,
                  bagging_freq=1, lambda_l2=60, num_threads=jobs, deterministic=True,
                  force_col_wise=True, verbosity=-1)
    # Each fit and its histogram construction see only the purged training matrix.
    scores = np.full(len(eth_matrix), np.nan)
    total = np.zeros(len(eth_matrix))
    for seed in SEEDS:
        model = lgb.train({**params, "seed": seed}, lgb.Dataset(x_train, label=y_train,
                          feature_name=FEATURES), num_boost_round=600)
        if models is not None:
            models[f"model-{seed}.txt"] = model.model_to_string().encode("utf-8")
        for first in range(0, len(eth_matrix), 65_536):
            block = slice(first, first + 65_536)
            usable = eth_usable[block]
            if usable.any():
                total[block][usable] += model.predict(eth_matrix[block][usable], num_threads=jobs)
        print(f"Finished LightGBM seed {seed}", flush=True)
    scores[eth_usable] = total[eth_usable] / len(SEEDS)
    return scores, counts


class Window:
    def __init__(self, eth, scores, start, end, horizon_minutes=10):
        self.horizon_minutes = horizon_minutes
        self.horizon = pd.Timedelta(minutes=horizon_minutes)
        inside = (eth.index >= start) & (eth.index < end)
        bars = eth.loc[inside]
        self.time = bars.index
        self.close = bars.close.to_numpy()
        self.expiry = future_prices(bars.close, self.horizon)
        self.score = np.asarray(scores, dtype=float)[inside].copy()
        self.dates = pd.date_range(start, end, freq="D", inclusive="left")
        boundaries = self.dates.append(pd.DatetimeIndex([end]))
        self.edges = self.time.searchsorted(boundaries)
        self.day_id = np.repeat(np.arange(len(self.dates)), np.diff(self.edges))
        self.minute = self.time.as_unit("s").asi8 // 60
        self.days = len(self.dates)
        self.daily_bars = np.diff(self.edges)
        self.daily_scores = np.bincount(self.day_id, weights=np.isfinite(self.score), minlength=self.days)
        self.censored = np.asarray(self.time+self.horizon >= end)

    def thresholds(self, lookback, tails):
        tails = np.asarray(tails)
        lower = np.full((self.days, len(tails)), np.nan)
        upper = lower.copy()
        for d in range(self.days):
            first = max(0, d - lookback)
            if np.count_nonzero(self.daily_scores[first:d]) < 10:
                continue
            history = self.score[self.edges[first]:self.edges[d]]
            history = history[np.isfinite(history)]
            if len(history) < 1000:
                continue
            lo, hi = np.split(np.quantile(history, np.r_[tails, 1-tails], method="linear"), 2)
            valid = lo < hi
            lower[d, valid], upper[d, valid] = lo[valid], hi[valid]
        return lower, upper

    def execute(self, lower, upper, cap=5):
        up = self.score >= upper[self.day_id]
        down = self.score <= lower[self.day_id]
        signal = up ^ down
        known = np.isfinite(self.expiry)
        # The execution simulator excludes entries with no defined settlement.
        candidates = np.flatnonzero(signal & known)
        opened, ignored = [], 0
        pending = deque()
        for i in candidates:
            now = self.minute[i]
            while pending and pending[0] <= now:
                pending.popleft()
            if len(pending) >= cap:
                ignored += 1
                continue
            opened.append(i)
            pending.append(now + self.horizon_minutes)
        idx = np.asarray(opened, dtype=int)
        move = self.expiry[idx]-self.close[idx]
        win = np.where(up[idx], move > 0, move < 0)
        audit = {"raw_signals": int(signal.sum()), "skipped_cap": ignored,
                 "skipped_end": int(np.count_nonzero(signal & self.censored)),
                 "skipped_missing_expiry": int(np.count_nonzero(signal & ~known & ~self.censored))}
        return idx, up[idx], win, audit


def calibration_grid(window):
    rows = []
    for lookback in (14, 28):
        lower, upper = window.thresholds(lookback, TAILS)
        for k, alpha in enumerate(TAILS):
            idx, _, win, _ = window.execute(lower[:, k], upper[:, k])
            n = len(idx)
            coverage = n / window.days
            rows.append({"lookback": lookback, "alpha": alpha, "trades": n, "wins": int(win.sum()),
                         "wr": win.mean() if n else np.nan, "trades_per_day": coverage,
                         "in_band": 10.2 <= coverage <= 12.0})
    return pd.DataFrame(rows)


def select_rule(grid):
    eligible = grid.loc[grid.in_band].copy()
    if eligible.empty:
        return None
    eligible["distance"] = (eligible.trades_per_day-11.1).abs()
    return eligible.sort_values(["wr", "distance", "lookback", "alpha"],
                                ascending=[False, True, True, True]).iloc[0]


def evaluate(window, lookback, alpha, payout, cost, cap=5):
    low, high = (item[:, 0] for item in window.thresholds(lookback, [alpha]))
    idx, up, win, audit = window.execute(low, high, cap=cap)
    n = len(idx)
    pnl = np.where(win, payout, -1.0) - cost
    equity = np.r_[0, pnl.cumsum()]
    drawdown = np.maximum.accumulate(equity) - equity
    trades = pd.DataFrame({
        "entry_time": window.time[idx], "expiry_time": window.time[idx]+window.horizon,
        "direction": np.where(up, "UP", "DOWN"), "score": window.score[idx],
        "lower": low[window.day_id[idx]], "upper": high[window.day_id[idx]],
        "entry_price": window.close[idx], "expiry_price": window.expiry[idx],
        "tie": window.expiry[idx] == window.close[idx], "win": win,
        "net_pnl": pnl, "cumulative_pnl": equity[1:], "drawdown": drawdown[1:],
    }, columns=TRADE_COLS)
    counts = np.bincount(window.day_id[idx], minlength=window.days)
    daily = pd.DataFrame({"date_utc": window.dates.strftime("%Y-%m-%d"),
                          "bars": window.daily_bars, "scored_bars": window.daily_scores.astype(int),
                          "lower": low, "upper": high, "trades": counts,
                          "wins": np.bincount(window.day_id[idx], weights=win, minlength=window.days).astype(int),
                          "pnl_by_entry_day": np.bincount(window.day_id[idx], weights=pnl, minlength=window.days)})
    wins = int(win.sum())
    ci = binomtest(wins,n).proportion_ci(method="wilson") if n else None
    stats = {"calendar_days": window.days, "bars": len(window.time),
             "scored_bars": int(window.daily_scores.sum()), "days_with_thresholds": int(np.isfinite(low).sum()),
             **audit, "trades": n, "wins": wins, "long": int(up.sum()), "short": int((~up).sum()),
             "ties": int(trades.tie.sum()), "trades_per_day": n / window.days,
             "win_rate": float(win.mean()) if n else None,
             "wilson95": [ci.low, ci.high] if ci else None, "net_ev_per_stake": float(pnl.mean()) if n else None,
             "net_pnl_stakes": float(equity[-1]), "max_drawdown_stakes": float(drawdown.max())}
    return trades, daily, stats


def run(panel, start, cut, end, out, payout=0.8, cost=0.0, jobs=4):
    if not start < cut < end:
        raise ValueError("Expected train-start < cut < end")
    if not np.isfinite([payout,cost]).all() or payout <= 0 or cost < 0 or jobs < 1:
        raise ValueError("Require finite payout > 0, cost >= 0 and jobs >= 1")
    assets = read_assets(panel, start, cut, end)
    models = {}
    scores, counts = fit_scores(assets, cut, jobs, models)
    assets = {symbol: bars[["close"]].copy() for symbol, bars in assets.items()}
    eth = assets["ETHUSDT"]
    grid = calibration_grid(Window(eth, scores, start, cut))
    selected = select_rule(grid)
    data_spans = {sym: {"first_close": frame.index[0].isoformat(), "last_close": frame.index[-1].isoformat(),
                        "minute_bars": len(frame),
                        "missing_minutes_in_requested_period": int((end-start)/pd.Timedelta(minutes=1))-len(frame)}
                  for sym, frame in assets.items()}
    summary = {"symbol": "ETHUSDT", "horizon_minutes": 10, "concurrency": 5, "stake": 1,
               "payout": payout, "round_trip_cost_per_stake": cost, "break_even": (1+cost)/(1+payout),
               "train_start": start.isoformat(), "cut": cut.isoformat(), "end_exclusive": end.isoformat(),
               "model_seeds": list(SEEDS), "data_spans": data_spans,
               "training_rows": counts, "feature_count": len(FEATURES),
               "input_panel": str(Path(panel).resolve()), "feature_version": "reconstructed-75-v1",
               "status": "INFEASIBLE", "rule": None, "holdout": None}
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    run_dir = out / ("run-" + pd.Timestamp.now(tz="UTC").strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8])
    with tempfile.TemporaryDirectory(dir=out, prefix=".preparing-") as tmp:
        stage = Path(tmp) / "result"
        stage.mkdir()
        grid.to_csv(stage/"training_grid.csv", index=False)
        if selected is not None:
            summary["model_sha256"] = {name: hashlib.sha256(blob).hexdigest()
                                       for name, blob in models.items()}
            for name, blob in models.items():
                (stage / name).write_bytes(blob)
            lookback, alpha = int(selected.lookback), float(selected.alpha)
            # Fresh score history at the freeze boundary (paper algorithm 4).
            trades, daily, stats = evaluate(Window(eth, scores, cut, end), lookback, alpha, payout, cost)
            summary.update(status="EVALUATED", rule={"lookback_days": lookback, "alpha_each_tail": alpha,
                           "training_wr": float(selected.wr), "training_trades_per_day": float(selected.trades_per_day)},
                           holdout=stats)
            trades.to_csv(stage/"trades.csv", index=False)
            daily.to_csv(stage/"daily.csv", index=False)
        (stage/"summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8")
        stage.rename(run_dir)
    return run_dir, summary


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--panel", type=Path, required=True)
    p.add_argument("--train-start", type=utc_day, required=True)
    p.add_argument("--cut", type=utc_day, required=True)
    p.add_argument("--end", type=utc_day, required=True, help="Exclusive UTC calendar boundary")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--payout", type=float, default=0.8)
    p.add_argument("--cost", type=float, default=0.0, help="Round-trip cost per unit stake")
    p.add_argument("--jobs", type=int, default=4)
    args = p.parse_args()
    result, summary = run(args.panel, args.train_start, args.cut, args.end, args.out,
                          args.payout, args.cost, args.jobs)
    print(summary["status"], result)
    print(json.dumps(summary["holdout"], indent=2, allow_nan=False))
