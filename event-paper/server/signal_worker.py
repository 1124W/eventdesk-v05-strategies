"""Run a single BTC decision on fresh, closed index candles at each minute boundary."""
import hashlib
import json
import logging
import math

import strategy
from closed_feed import ClosedIndexFeed
from ledger import AUTO_COOLDOWN, AUTO_DURATION, DEFAULT_TARGET, ENTRY_WINDOW, MINUTE, STRATEGY_ID, next_minute, now_ms


def load_parameters():
    raw = strategy.MODEL_PATH.read_bytes()
    model = strategy.validate_model(json.loads(raw.decode("utf-8")))
    if (strategy.STRATEGY_ID != STRATEGY_ID or strategy.SYMBOL != "BTCUSDT" or strategy.DURATION_SECONDS != AUTO_DURATION
            or strategy.COOLDOWN_MS != AUTO_COOLDOWN or strategy.DAILY_CAP != DEFAULT_TARGET):
        raise ValueError("Strategy model metadata does not match the execution policy")
    return model, hashlib.sha256(raw).hexdigest()


def closed_window(response, decision):
    if response["stale"] or response["fetched_at"] < decision:
        return None
    rows = [r for r in response["bars"] if r["time"] < decision][-strategy.LOOKBACK_BARS:]
    if len(rows) != strategy.LOOKBACK_BARS:
        return None
    first = decision - len(rows) * MINUTE
    for i, row in enumerate(rows):
        if row["time"] != first + i * MINUTE:
            return None
        if any(not math.isfinite(row[k]) or row[k] <= 0 for k in ("open", "high", "low", "close")):
            return None
    return rows


def evaluate_once(ledger, cache, stopping, clock=now_ms, model_reader=load_parameters):
    budget = ledger.claim_strategy_minute()
    if budget is None:
        return
    decision = budget["decision"]
    try:
        model, digest = model_reader()
    except (OSError, ValueError, KeyError, TypeError):
        logging.exception("BTC strategy parameters unavailable")
        return ledger.finish_strategy_minute(decision, skip="model_unavailable")
    try:
        response = cache.get("BTCUSDT", "M1", strategy.LOOKBACK_BARS, start=decision - MINUTE)
        rows = closed_window(response, decision)
    except Exception:
        logging.exception("BTC strategy could not obtain a fresh closed candle window")
        rows = None
    if rows is None:
        return ledger.finish_strategy_minute(decision, model_sha256=digest, skip="missing_bars")
    try:
        signal = strategy.choose_signal({"BTCUSDT": rows}, decision, budget["last_signal_ms"],
                                        budget["orders_today"], budget["daily_cap"], config=model)
    except (ValueError, TypeError, KeyError, OverflowError, IndexError):
        logging.exception("BTC strategy evaluation failed")
        return ledger.finish_strategy_minute(decision, model_sha256=digest, skip="model_unavailable")
    if signal:
        # Adjacent decision slots can be exactly five minutes apart while HTTP latency varies.
        # Wait outside SQLite so the two orders are also at least five minutes apart in real time.
        ready = ledger.earliest_signal_submission(budget["last_created"])
        if ready < decision + ENTRY_WINDOW and ready > clock():
            stopping.wait(max(0, ready - clock()) / 1000)
    if stopping.is_set():
        return ledger.finish_strategy_minute(decision, model_sha256=digest, skip="interrupted")
    return ledger.finish_strategy_minute(decision, signal, digest)


def run_strategy(ledger, stopping):
    cache = ClosedIndexFeed()
    cache.start(stopping)
    while not stopping.is_set():
        cycle = now_ms()
        decision = cycle // MINUTE * MINUTE
        # Allow the exchange to publish the previous minute's final update.
        if stopping.wait(max(0, decision + 750 - cycle) / 1000):
            return
        try:
            evaluate_once(ledger, cache, stopping)
        except Exception:
            logging.exception("BTC strategy scan failed")
        stopping.wait(max(0.05, (next_minute(cycle) - now_ms()) / 1000))
