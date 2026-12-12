"""Independent, standard-library-only audit of the frozen reclaim backtest.

Does not import strategy.py or backtest.py. Reads the original gzip independently,
checks every price leg of the four primary ledgers, and reconstructs sampled M3
signals using Decimal arithmetic. Run only after all ledgers have been exported.
"""
import collections
import csv
import gzip
import hashlib
import json
import platform
import sys
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "outputs/sr_volume_reclaim_20261130"
SOURCE = ROOT / "outputs/binance_history_followup_20261128/BTCUSDT-spot-1m-verified.csv.gz"
MODELS = ("baseline_10m", "baseline_30m", "lag1_10m", "lag1_30m")
MINUTE = 60_000
M3 = 180_000
DAY = 86_400_000


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(8 * 1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def audit():
    results_path = OUT / "results.json"
    results = json.loads(results_path.read_text(encoding="utf-8"))
    ledgers = {
        model: list(csv.DictReader((OUT / ("orders_" + model + ".csv")).open(
            encoding="utf-8-sig", newline="")))
        for model in MODELS
    }
    failures = []
    checks = collections.Counter()

    def check(condition, category, detail):
        checks[category] += 1
        if not condition:
            failures.append({"check": category, "detail": detail})

    periods = results["protocol"]["periods_beijing"]
    start_ms = int(datetime.fromisoformat(periods["all_start"]).timestamp() * 1000)
    end_ms = int(datetime.fromisoformat(periods["end_exclusive"]).timestamp() * 1000)
    summaries = {}
    samples = []
    for model, rows in ledgers.items():
        counts = collections.Counter(row["outcome"] for row in rows)
        equity = peak = drawdown = 0
        loss_run = max_loss_run = 0
        previous_expiry = None
        for number, row in enumerate(rows):
            label = model + ":" + str(number)
            entry, expiry = int(row["entry_ms"]), int(row["expiry_ms"])
            decision, signal = int(row["decision_ms"]), int(row["signal_open_ms"])
            check(previous_expiry is None or entry >= previous_expiry,
                  "single_position", label)
            check(expiry - entry == int(row["horizon_minutes"]) * MINUTE,
                  "contract_duration", label)
            check(entry - decision == int(row["execution_lag_minutes"]) * MINUTE,
                  "execution_delay", label)
            check(decision - signal == M3 and decision % M3 == 0,
                  "closed_m3_alignment", label)
            check(min(decision % (30 * MINUTE), 30 * MINUTE - decision % (30 * MINUTE)) > 3 * MINUTE,
                  "clock_filter", label)
            check(start_ms <= entry and expiry < end_ms,
                  "research_boundaries", label)
            check(D(row["stake_u"]) == 250, "fixed_stake", label)
            cents = {"win": 21325, "loss": -25000, "tie": 0, "unknown": 0}[row["outcome"]]
            check(int(row["pnl_cents"]) == cents and D(row["pnl_u"]) * 100 == cents,
                  "payout_accounting", label)
            equity += cents
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
            loss_run = loss_run + 1 if row["outcome"] == "loss" else 0
            max_loss_run = max(max_loss_run, loss_run)
            previous_expiry = expiry
        summary = dict(orders=len(rows), wins=counts["win"], losses=counts["loss"],
                       ties=counts["tie"], unknown=counts["unknown"], net_u=equity / 100,
                       max_drawdown_u=drawdown / 100, max_loss_streak=max_loss_run)
        for key, value in summary.items():
            check(results["models"][model]["all"][key] == value,
                  "full_summary_matches", model + ":" + key)
        summaries[model] = summary
        for year in range(2018, 2027):
            selected = [row for row in rows if row["entry_beijing"].startswith(str(year))]
            net = sum(int(row["pnl_cents"]) for row in selected) / 100
            counts_year = collections.Counter(row["outcome"] for row in selected)
            expected = results["models"][model]["years"][str(year)]
            check(expected["orders"] == len(selected) and expected["net_u"] == net
                  and all(expected[key] == counts_year[outcome]
                          for key, outcome in (("wins", "win"), ("losses", "loss"),
                                               ("ties", "tie"), ("unknown", "unknown"))),
                  "annual_summary_matches", model + ":" + str(year))
            if model == "baseline_10m" and selected:
                samples.append(selected[len(selected) // 2])
        samples.extend((rows[0], rows[-1]))
        samples.extend([row for row in rows if row["outcome"] in ("tie", "unknown")][:2])
    for regime in ("bull", "bear", "transition"):
        selected = [row for row in ledgers["baseline_10m"] if row["macro_regime"] == regime]
        if selected:
            samples.append(selected[-1])
    samples = list({(row["signal_open_ms"], row["entry_ms"], row["horizon_minutes"]): row
                    for row in samples}.values())
    wanted = {int(row[column]) for rows in ledgers.values() for row in rows
              for column in ("entry_ms", "expiry_ms")}
    for row in samples:
        signal = int(row["signal_open_ms"])
        wanted.update(range(signal - 60 * M3, signal + M3, MINUTE))
    points = {}
    gaps = []
    previous = first = last = None
    row_count = duplicate_count = reverse_count = off_minute_count = bad_close_count = 0
    daily_close = {}
    daily_count = collections.Counter()
    with gzip.open(SOURCE, "rt", newline="") as source:
        reader = csv.reader(source)
        next(reader)
        for values in reader:
            timestamp = int(values[0])
            row_count += 1
            if first is None:
                first = timestamp
            last = timestamp
            off_minute_count += timestamp % MINUTE != 0
            bad_close_count += int(values[6]) != timestamp + MINUTE - 1
            daily_count[timestamp // DAY] += 1
            if timestamp % DAY == DAY - MINUTE:
                daily_close[timestamp // DAY] = D(values[4])
            if timestamp in wanted:
                points[timestamp] = [D(values[index]) for index in range(1, 6)]
            if previous is not None:
                duplicate_count += timestamp == previous
                reverse_count += timestamp < previous
                if timestamp - previous > MINUTE:
                    gaps.append((previous + MINUTE, timestamp - MINUTE))
            previous = timestamp
    missing_count = sum((right - left) // MINUTE + 1 for left, right in gaps)
    source_summary = dict(bytes=SOURCE.stat().st_size, sha256=digest(SOURCE), rows=row_count,
                          first_ms=first, last_ms=last, duplicates=duplicate_count,
                          reverse_rows=reverse_count, off_minute_rows=off_minute_count,
                          bad_close_boundaries=bad_close_count, missing_minutes=missing_count,
                          gap_ranges=len(gaps))
    manifest = json.loads((SOURCE.parent / "final.json").read_text(encoding="utf-8"))
    check(source_summary["sha256"] == manifest["sha256"], "source_manifest", "sha256")
    check(source_summary["sha256"] == results["data"]["sha256"],
          "result_source_hash_matches", "sha256")
    check(row_count == manifest["standard_rows"], "source_manifest", "rows")
    check(missing_count == manifest["missing_minutes"] and len(gaps) == manifest["missing_ranges"],
          "source_manifest", "gaps")
    check(duplicate_count == reverse_count == off_minute_count == bad_close_count == 0,
          "source_integrity", "timestamp order and boundaries")
    for model, rows in ledgers.items():
        for number, row in enumerate(rows):
            label = model + ":" + str(number)
            entry, expiry = int(row["entry_ms"]), int(row["expiry_ms"])
            complete = (not any(left <= expiry and right >= entry for left, right in gaps)
                        and entry in points and expiry in points)
            check((row["path_complete"] == "True") == complete, "raw_path_continuity", label)
            if not complete:
                check(row["outcome"] == "unknown", "raw_outcome", label)
                continue
            entry_price, expiry_price = points[entry][0], points[expiry][0]
            check(D(row["entry_price"]) == entry_price and D(row["expiry_price"]) == expiry_price,
                  "raw_price_legs", label)
            outcome = ("tie" if entry_price == expiry_price else "win"
                       if ((expiry_price > entry_price) == (row["direction"] == "up")) else "loss")
            check(row["outcome"] == outcome, "raw_outcome", label)

    def bar(timestamp):
        minutes = [points[timestamp + index * MINUTE] for index in range(3)]
        return (minutes[0][0], max(value[1] for value in minutes),
                min(value[2] for value in minutes), minutes[-1][3],
                sum(value[4] for value in minutes))

    sample_results = []
    for row in samples:
        signal = int(row["signal_open_ms"])
        bars = [bar(timestamp) for timestamp in range(signal - 60 * M3, signal + M3, M3)]
        open_, high, low, close, volume = bars[-1]
        support = min(value[2] for value in bars[:-1])
        resistance = max(value[1] for value in bars[:-1])
        tr = [max(bars[index][1] - bars[index][2], abs(bars[index][1] - bars[index - 1][3]),
                  abs(bars[index][2] - bars[index - 1][3])) for index in range(46, 60)]
        atr = sum(tr) / 14
        volume_ratio = volume / (sum(value[4] for value in bars[-6:-1]) / 5)
        body, range_ = abs(close - open_), high - low
        upper, lower = high - max(open_, close), min(open_, close) - low
        width = resistance - support
        common = (width >= 4 * atr and body >= D(".15") * range_
                  and D(".8") * atr <= range_ <= 3 * atr and volume_ratio >= D("1.5"))
        long = (low <= support + D(".15") * atr and close > support
                and close <= support + D(".35") * width
                and ((lower >= D(".4") * range_ and lower >= D("1.5") * body)
                     or (close > open_ and body >= D(".6") * range_ and body >= D(".8") * atr)))
        short = (high >= resistance - D(".15") * atr and close < resistance
                 and close >= resistance - D(".35") * width
                 and ((upper >= D(".4") * range_ and upper >= D("1.5") * body)
                      or (close < open_ and body >= D(".6") * range_ and body >= D(".8") * atr)))
        check(common and (long != short) and (long == (row["direction"] == "up")),
              "sample_signal_predicates", row["entry_beijing"])
        for field, value in (("support", support), ("resistance", resistance), ("atr", atr),
                             ("volume_ratio", volume_ratio), ("body_fraction", body / range_),
                             ("upper_wick", upper), ("lower_wick", lower)):
            check(abs(D(row[field]) - value) < max(D("0.000000001"), abs(value) * D("0.000000000001")),
                  "sample_decimal_features", field + ":" + row["entry_beijing"])
        day = int(row["entry_ms"]) // DAY
        prior = [daily_close.get(index) for index in range(day - 200, day)]
        if all(value is not None and daily_count[index] == 1440
               for index, value in zip(range(day - 200, day), prior)):
            average = sum(prior) / 200
            regime = ("bull" if prior[-1] > D("1.05") * average else "bear"
                      if prior[-1] < D(".95") * average else "transition")
        else:
            regime = "unknown"
        check(row["macro_regime"] == regime, "sample_macro_regime", row["entry_beijing"])
        sample_results.append(dict(entry_beijing=row["entry_beijing"],
                                   decision_beijing=row["decision_beijing"],
                                   direction=row["direction"], horizon_minutes=int(row["horizon_minutes"]),
                                   execution_lag_minutes=int(row["execution_lag_minutes"]),
                                   outcome=row["outcome"], macro_regime=row["macro_regime"],
                                   support=str(support), resistance=str(resistance), atr=str(atr),
                                   volume_ratio=str(volume_ratio)))
    paths = [Path(__file__).resolve(), results_path,
             Path(__file__).resolve().parent / "protocol.json",
             Path(__file__).resolve().parent / "strategy.py",
             Path(__file__).resolve().parent / "backtest.py",
             OUT / "protocol.json"]
    paths.extend(OUT / ("orders_" + model + ".csv") for model in MODELS)
    for name, expected in results["code_hashes"].items():
        check(digest(Path(__file__).resolve().parent / name) == expected,
              "result_code_hashes_match", name)
    report = dict(status="passed" if not failures else "failed",
                  verification_method="Independent standard-library and Decimal audit; no strategy/backtest imports",
                  verified_at_utc=datetime.now(timezone.utc).isoformat(),
                  python=platform.python_version(), source=source_summary,
                  primary_ledgers=summaries,
                  all_orders_source_prices_recomputed=sum(len(rows) for rows in ledgers.values()),
                  sample_count=len(samples), samples=sample_results,
                  check_counts=dict(checks), total_checks=sum(checks.values()),
                  error_count=len(failures), errors=failures,
                  sha256={str(path.relative_to(ROOT)).replace("\\", "/"): digest(path) for path in paths},
                  limitations=["Checks implementation against frozen protocol, not original author's discretionary trades",
                               "Uses spot M1 proxies and assumed 85.3% bonus; does not verify target-platform execution",
                               "Price/path checks cover all four primary ledgers; full signal feature reconstruction uses stated samples"])
    (OUT / "verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "orders": report["all_orders_source_prices_recomputed"],
                      "samples": len(samples), "checks": report["total_checks"],
                      "errors": failures[:20]}, ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(audit())
