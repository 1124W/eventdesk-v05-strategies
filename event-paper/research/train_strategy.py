"""Fit on earlier data, choose on chronological validation, then score one frozen holdout."""
import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import strategy as policy

BJ = timezone(timedelta(hours=8))
M = policy.MINUTE_MS
DAY = 1440 * M
STAKE_CENTS = 25000
WIN_CENTS = (STAKE_CENTS * policy.PAYOUT_PER_MILLE + 500) // 1000
THRESHOLDS = (.500, .510, .520, .530, .540, .550, .560)
PRETRAIN_WEIGHT = .02
UNKNOWN = 2


def midnight(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=BJ).timestamp() * 1000)


VALIDATION = midnight("2026-09-26")
HOLDOUT = midnight("2026-10-31")
END = midnight("2026-11-25")


def iso(ts):
    return datetime.fromtimestamp(ts / 1000, BJ).isoformat(timespec="minutes")


def read_input(path):
    opener = gzip.open if path.suffix == ".gz" else open
    digest = hashlib.sha256()
    with opener(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    with opener(path, "rt", encoding="utf-8-sig", newline="") as f:
        names = next(csv.reader(f))
        columns = [names.index(n) for n in ("time", "open", "close")]
        data = np.loadtxt(f, usecols=columns, delimiter=",", ndmin=2)
    times = data[:, 0].astype(np.int64)
    if (len(times) < 38 or np.any(data[:, 0] != times) or np.any(times % M)
            or np.any(np.diff(times) <= 0) or not np.isfinite(data).all() or np.any(data[:, 1:] <= 0)):
        raise ValueError(f"Invalid timestamps, chronological order or prices in {path}")
    return times, data[:, 1], data[:, 2], digest.hexdigest()


def dataset(path, early=False, limit=END):
    times, opens, closes, digest = read_input(path)
    start = int(times[0] // DAY * DAY - 8 * 3600000)
    if start + DAY <= times[0]:
        start += DAY
    n = int(np.searchsorted(times, limit))
    times, opens = times[:n], opens[:n]
    if n < 38:
        raise ValueError(f"Too little data before the cutoff in {path}")
    logs = np.fromiter(map(math.log, closes[:n]), dtype=float, count=n)
    # i indexes the last closed candle. d is the following minute, never part of the features.
    i = np.arange(policy.LOOKBACK_BARS - 1, n, dtype=np.int64)
    d = times[i] + M
    good = (d < limit) & (times[i] - times[i - policy.LOOKBACK_BARS + 1] == (policy.LOOKBACK_BARS - 1) * M)
    if early:
        good &= d % (15 * M) == 0
    i, d = i[good], d[good]
    values = np.empty((len(i), 5))
    regimes = np.empty(len(i), dtype=np.int8)
    valid = np.ones(len(i), dtype=bool)
    for k, last in enumerate(i):
        f = policy.features_from_logs(logs[last-policy.LOOKBACK_BARS+1:last+1].tolist())
        if f is None:
            valid[k] = False
        else:
            regimes[k], features = f
            values[k] = (1.0, *features)
    i, d, values, regimes = i[valid], d[valid], values[valid], regimes[valid]
    expiry_offset = 1 + policy.DURATION_SECONDS // 60
    label = np.full(len(i), UNKNOWN, dtype=np.int8)
    in_bounds = np.where(i + expiry_offset < len(times))[0]
    # With strictly increasing, minute-aligned timestamps this checks the entire execution interval.
    resolved = in_bounds[times[i[in_bounds] + expiry_offset] == d[in_bounds] + policy.DURATION_SECONDS * 1000]
    label[resolved] = np.sign(opens[i[resolved]+expiry_offset] - opens[i[resolved]+1]).astype(np.int8)
    meta = dict(file=path.name, decompressed_sha256=digest, bars=n,
                first=iso(int(times[0])), last=iso(int(times[-1])),
                missing_between_endpoints=int((times[-1]-times[0])//M+1-n),
                eligible_feature_rows=len(i))
    print(f"{path.name}: {n:,} candles, {len(i):,} eligible feature windows", flush=True)
    return dict(ts=d, x=values, group=regimes, label=label, meta=meta, start=start)


def fit_sample(data, start, end, stride):
    t, y = data["ts"], data["label"]
    use = (t >= start) & (t + policy.COOLDOWN_MS < end) & (t % (stride*M) == 0) & (np.abs(y) == 1)
    return data["x"][use], (y[use] > 0).astype(float), data["group"][use]


def logistic(hx, hy, px, py, prior, penalty):
    coef = prior.copy()
    p_weight = PRETRAIN_WEIGHT * len(hy) / len(py) if len(py) else 0
    inputs = [(hx, hy, 1.0)]
    if p_weight:
        inputs.append((px, py, p_weight))
    for _ in range(16):
        grad = penalty * (coef - prior)
        hessian = np.eye(len(coef)) * penalty
        for x, y, weight in inputs:
            p = 1 / (1 + np.exp(-np.clip(x @ coef, -30, 30)))
            grad += weight * (x.T @ (p-y))
            hessian += weight * (x.T @ (x * (p * (1-p))[:, None]))
        delta = np.linalg.solve(hessian, grad)
        coef -= delta
        if np.max(np.abs(delta)) < 1e-9:
            break
    return coef


def fit(train, prior_sample, train_end):
    x, y, groups = train
    px, py, pg = prior_sample if prior_sample is not None else (x[:0], y[:0], groups[:0])
    center = logistic(x, y, px, py, np.zeros(5), 100.0)
    by_group = []
    counts = []
    for g in range(4):
        use, pre = groups == g, pg == g
        counts.append(int(use.sum()))
        by_group.append(logistic(x[use], y[use], px[pre], py[pre], center, 350.0).tolist())
    return dict(strategy_id=policy.STRATEGY_ID, symbol=policy.SYMBOL,
                lookback=policy.LOOKBACK_BARS, duration_seconds=policy.DURATION_SECONDS,
                features=list(policy.FEATURES), coefficients=by_group, global_coefficients=center.tolist(),
                training_regime_counts=counts, early_spot_weight_per_index=PRETRAIN_WEIGHT if len(py) else 0,
                training_end_exclusive=iso(train_end))


def choose_periods(data):
    """Use only closed-window availability, before fitting or calculating any returns."""
    times = data["ts"]
    day_starts, counts = np.unique((times + 8*3600000)//DAY*DAY - 8*3600000, return_counts=True)
    complete = set(day_starts[counts >= .95*1440].tolist())
    long_coverage = (sum(day < VALIDATION for day in complete),
                     sum(VALIDATION <= day < HOLDOUT for day in complete),
                     sum(HOLDOUT <= day < END for day in complete))
    if all(n >= required for n, required in zip(long_coverage, (30,24,20))):
        return data["start"], VALIDATION, HOLDOUT, "long"
    days = 0
    while END-(days+1)*DAY in complete:
        days += 1
    if days < 7:
        raise ValueError(f"Only {days} trailing full coverage days; at least seven required")
    tail = max(2, days//5)
    return END-days*DAY, END-2*tail*DAY, END-tail*DAY, "short"


def probabilities(data, model, start, end):
    # Shares the production scorer. Features were generated via the same closed-window function.
    use = (data["ts"] >= start) & (data["ts"] + policy.COOLDOWN_MS < end)
    times = data["ts"][use].tolist()
    x = data["x"][use, 1:].tolist()
    groups = data["group"][use].tolist()
    p = [policy.forecast((g, row), model) for g, row in zip(groups, x)]
    return times, p, data["label"][use].tolist()


def simulate(predictions, start, end, threshold):
    times, scores, labels = predictions
    previous = None
    day_num = -1
    orders_today = 0
    wins = losses = ties = missing = equity = peak = drawdown = streak = max_streak = up = 0
    days = (end-start) // DAY
    day_pnl = np.zeros(days, dtype=np.int64)
    day_n = np.zeros(days, dtype=np.int64)
    for ts, score, actual in zip(times, scores, labels):
        day = (ts-start) // DAY
        if day != day_num:
            day_num, orders_today = day, 0
        if not policy.allowed(ts, previous, orders_today, policy.DAILY_CAP):
            continue
        direction = policy.direction(score, threshold)
        if direction is None:
            continue
        previous, orders_today = ts, orders_today + 1
        up += direction == "up"
        if actual == UNKNOWN:
            # The signal consumed its cooldown and quota, even when the proxy cannot settle it.
            missing += 1
            streak = 0
            continue
        day_n[day] += 1
        if actual == 0:
            ties += 1
            change = 0
            streak = 0
        elif (actual > 0) == (direction == "up"):
            wins += 1
            change = WIN_CENTS
            streak = 0
        else:
            losses += 1
            change = -STAKE_CENTS
            streak += 1
            max_streak = max(max_streak, streak)
        equity += change
        day_pnl[day] += change
        peak = max(peak, equity)
        drawdown = max(drawdown, peak-equity)
    completed = wins+losses+ties
    ev = equity / (STAKE_CENTS*completed) if completed else None
    # Daily cluster adjustment preserves within-day dependencies and variable daily trade counts.
    score = None
    if completed and days > 1:
        centered = day_pnl / STAKE_CENTS - ev*day_n
        se = np.std(centered, ddof=1) * math.sqrt(days) / completed
        score = float(ev - se)
    return dict(start=iso(start), end_exclusive=iso(end), calendar_days=days, opened=completed+missing,
                settled_proxy=completed, unscorable=missing, wins=wins, losses=losses, ties=ties,
                up=up, down=completed+missing-up, orders_per_day=round((completed+missing)/days, 3),
                win_rate_decisive=wins/(wins+losses) if wins+losses else None,
                net_u=equity/100, gross_gain_u=wins*WIN_CENTS/100, gross_loss_u=losses*STAKE_CENTS/100,
                net_per_250u=equity/(100*completed) if completed else None, roi_on_stakes=ev,
                max_drawdown_u=drawdown/100, max_loss_streak=max_streak,
                positive_days=int((day_pnl>0).sum()), active_days=int((day_n>0).sum()),
                selection_score=score)


def write(path, result):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)+"\n", encoding="utf-8")
    os.replace(temporary, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, type=Path, help="HiBT BTC index M1 CSV[.gz]")
    parser.add_argument("--pretrain", type=Path, help="Earlier BTC spot M1 CSV[.gz]; labels remain source-local")
    parser.add_argument("--model", type=Path, default=policy.MODEL_PATH)
    parser.add_argument("--report", type=Path, default=Path(__file__).with_name("strategy_results.json"))
    args = parser.parse_args()
    data = dataset(args.data)
    start, validation, holdout, split = choose_periods(data)
    print("Availability-only split:", split, iso(start), iso(validation), iso(holdout), iso(END), flush=True)
    train = fit_sample(data, start, validation, 5)
    if len(train[1]) < (2000 if split == "long" else 500):
        raise ValueError("Insufficient decisive HiBT training labels")
    variants = [("index_only", None)]
    pre_meta = None
    if args.pretrain:
        pre = dataset(args.pretrain, early=True, limit=start)
        spot = fit_sample(pre, 0, start, 15)
        if not len(spot[1]):
            raise ValueError("No eligible pretraining anchors")
        pre_meta = dict(pre["meta"], decisive_15m_anchors=len(spot[1]), cutoff_exclusive=iso(start))
        variants.append(("index_plus_early_spot", spot))
        del pre
    candidates = []
    models = {}
    for variant, prior in variants:
        model = models[variant] = fit(train, prior, validation)
        predictions = probabilities(data, model, validation, holdout)
        for threshold in THRESHOLDS:
            metrics = simulate(predictions, validation, holdout, threshold)
            candidates.append(dict(variant=variant, threshold=threshold, validation=metrics))
    # Participation is required for the paper simulator. Use a predeclared 20 settled orders/day
    # minimum, then rank by the daily-cluster-adjusted per-stake return; prefer HiBT alone on ties.
    eligible = [c for c in candidates if c["validation"]["settled_proxy"] >= 20*((holdout-validation)//DAY)]
    if not eligible:
        raise ValueError("No candidate met the predeclared activity floor")
    best = max(eligible, key=lambda c: (c["validation"]["selection_score"], c["variant"]=="index_only"))
    model = models[best["variant"]]
    model.update(threshold=best["threshold"], variant=best["variant"], validation_end_exclusive=iso(holdout))
    # Freeze variant, weights and threshold before scoring the held-out period.
    write(args.model, model)
    result = dict(data=data["meta"], early_spot=pre_meta, split=split, training_decisive_5m_anchors=len(train[1]),
                  selected=best["variant"], threshold=best["threshold"],
                  model_sha256=hashlib.sha256(args.model.read_bytes()).hexdigest(), validation_candidates=candidates)
    result["train"] = simulate(probabilities(data, model, start, validation), start, validation, model["threshold"])
    result["validation"] = best["validation"]
    result["holdout"] = simulate(probabilities(data, model, holdout, END), holdout, END, model["threshold"])
    write(args.report, result)
    print(json.dumps({k:result[k] for k in ("selected","threshold","train","validation","holdout")}, indent=2), flush=True)


if __name__ == "__main__":
    main()
