"""Deterministic BTC index signal shared by the simulator and its historical replay."""
import json
import math
from functools import lru_cache
from pathlib import Path

STRATEGY_ID = "hibt-index-m1-v1"
DURATION_SECONDS = 300
MINUTE_MS = 60_000
COOLDOWN_MS = DURATION_SECONDS * 1000
DAILY_CAP = 200
LOOKBACK_BARS = 32
PAYOUT_PER_MILLE = 853
SYMBOL = "BTCUSDT"
MODEL_PATH = Path(__file__).with_name("strategy_model.json")
FEATURES = ("last_return", "return_5m", "return_15m", "distance_from_mean_12m")


def validate_model(model):
    if (model["strategy_id"] != STRATEGY_ID or model["symbol"] != SYMBOL
            or model["lookback"] != LOOKBACK_BARS or tuple(model["features"]) != FEATURES
            or model["duration_seconds"] != DURATION_SECONDS):
        raise ValueError("Model metadata does not match the signal implementation")
    if not .5 <= model["threshold"] <= 1 or len(model["coefficients"]) != 4:
        raise ValueError("Invalid strategy threshold or number of market regimes")
    for coefficients in model["coefficients"]:
        if len(coefficients) != len(FEATURES)+1 or not all(math.isfinite(v) for v in coefficients):
            raise ValueError("Invalid strategy coefficients")
    return model


@lru_cache(maxsize=1)
def load_model():
    with MODEL_PATH.open(encoding="utf-8") as stream:
        return validate_model(json.load(stream))


def features_from_logs(logs):
    """Input is 32 consecutive closed M1 log prices, in ascending time order."""
    if len(logs) != LOOKBACK_BARS:
        return None
    changes = [b - a for a, b in zip(logs, logs[1:])]
    squares = [r * r for r in changes]
    vol = math.sqrt(sum(squares) / len(squares))
    if not math.isfinite(vol) or vol < 1e-12:
        return None
    last = logs[-1]
    short_vol = math.sqrt(sum(squares[-6:]) / 6)
    path = sum(abs(r) for r in changes[-12:])
    efficiency = abs(last - logs[-13]) / path if path else 0
    regime = int(short_vol > 1.15 * vol) * 2 + int(efficiency > .45)
    values = (
        changes[-1] / vol,
        (last - logs[-6]) / (math.sqrt(5) * vol),
        (last - logs[-16]) / (math.sqrt(15) * vol),
        (last - sum(logs[-12:]) / 12) / (math.sqrt(4) * vol),
    )
    return regime, tuple(max(-4.0, min(4.0, value)) for value in values)


def forecast(features, model):
    regime, values = features
    bias, *weights = model["coefficients"][regime]
    score = bias + sum(w * x for w, x in zip(weights, values))
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, score))))


def allowed(decision_ms, last_signal_ms, orders_today, daily_cap):
    return (decision_ms % MINUTE_MS == 0 and orders_today >= 0 and (daily_cap <= 0 or orders_today < daily_cap)
            and (last_signal_ms is None or decision_ms - last_signal_ms >= COOLDOWN_MS))


def direction(p_up, threshold):
    """Probability is conditional on a decisive outcome. Ties return the stake."""
    if p_up >= threshold:
        return "up"
    if 1.0 - p_up >= threshold:
        return "down"
    return None


def choose_signal(candles_by_symbol, decision_ms, last_signal_ms=None, orders_today=0,
                  daily_cap=DAILY_CAP, config=None):
    """Return one (symbol, direction), or None when throttled, incomplete or below threshold."""
    if not allowed(decision_ms, last_signal_ms, orders_today, daily_cap):
        return None
    rows = candles_by_symbol.get(SYMBOL, ())
    try:
        # Never treat a partially formed bar as an observation, even if the caller sends it.
        closed = [bar for bar in rows if int(bar["time"]) < decision_ms][-LOOKBACK_BARS:]
        if len(closed) != LOOKBACK_BARS:
            return None
        first = decision_ms - LOOKBACK_BARS * MINUTE_MS
        if any(int(bar["time"]) != first + i * MINUTE_MS for i, bar in enumerate(closed)):
            return None
        features = features_from_logs([math.log(float(row["close"])) for row in closed])
    except (ValueError, TypeError, OverflowError, KeyError):
        return None
    if features is None:
        return None
    model = load_model() if config is None else config
    pick = direction(forecast(features, model), model["threshold"])
    return (SYMBOL, pick) if pick else None
