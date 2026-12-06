"""Frozen MFPI L2, 30-minute forecasts from consecutive closed spot candles."""
import hashlib
import json
import math
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path


MINUTE = 60_000
MIN_BARS = 1442  # Both the current and previous score need a 1441-minute history.
THRESHOLD = 0.60
MODEL_ID = "mfpi_l2_30m"
MODEL_SHA256 = "5c1f2727a53fc1408be8111f637981c3d3864936be47fec6a959b8b05604e081"
RANGE_WINDOWS = (15, 30, 60, 90, 120, 240, 480, 1440)
MA_WINDOWS = (10, 20, 30, 45, 60, 120)
RSI_WINDOWS = (10, 14, 20)
PRICE_FIELDS = ("open", "high", "low", "close", "volume")


@lru_cache(maxsize=1)
def _model():
    payload = Path(__file__).with_name("meeting_signal_model.json").read_bytes()
    if hashlib.sha256(payload).hexdigest() != MODEL_SHA256:
        raise ValueError("MFPI coefficient file checksum differs from the audited research artifact")
    return json.loads(payload)


def _bars(rows, boundary):
    if not isinstance(boundary, int) or boundary <= 0 or boundary % MINUTE:
        raise ValueError("Decision time must be a positive minute boundary in milliseconds")
    if len(rows) < MIN_BARS:
        raise ValueError("Insufficient closed-minute history")

    columns = [[] for _ in PRICE_FIELDS]
    first = boundary - len(rows) * MINUTE
    for index, row in enumerate(rows):
        if isinstance(row, Mapping):
            stamp = row.get("open_ms", row.get("time"))
            values = [row[field] for field in PRICE_FIELDS]
        else:
            if len(row) < 6:
                raise ValueError("Incomplete M1 OHLCV fields")
            stamp, *values = row[:6]
        if isinstance(stamp, bool) or stamp != first + index * MINUTE:
            raise ValueError("Missing, duplicated, out-of-order or unclosed minute")
        o, h, l, c, v = map(float, values)
        if not all(map(math.isfinite, (o, h, l, c, v))):
            raise ValueError("Non-finite M1 OHLCV")
        if not (0 < l <= min(o, c) <= max(o, c) <= h and v >= 0):
            raise ValueError("Invalid M1 OHLCV range")
        for column, value in zip(columns, (o, h, l, c, v)):
            column.append(value)
    return columns


def _smoothed_pair(values, period, wilder=False):
    """Last two EMA values; seed Wilder's RMA with its first period's average."""
    if wilder:
        alpha = 1 / period
        value = math.fsum(values[:period]) / period
        remaining = values[period:]
    else:
        alpha = 2 / (period + 1)
        value = values[0]
        remaining = values[1:]
    for sample in remaining:
        previous = value
        value = (1 - alpha) * value + alpha * sample
    return previous, value


def _features(columns):
    opens, highs, lows, closes, volumes = columns
    deltas = [b - a for a, b in zip(closes, closes[1:])]
    gains = [max(change, 0.0) for change in deltas]
    losses = [max(-change, 0.0) for change in deltas]
    tr = [highs[0] - lows[0]] + [
        max(h - l, abs(h - prev), abs(l - prev))
        for h, l, prev in zip(highs[1:], lows[1:], closes)
    ]
    ma = {n: _smoothed_pair(closes, n) for n in MA_WINDOWS}
    rsi_up = {n: _smoothed_pair(gains, n, wilder=True) for n in RSI_WINDOWS}
    rsi_down = {n: _smoothed_pair(losses, n, wilder=True) for n in RSI_WINDOWS}
    atr = _smoothed_pair(tr, 14, wilder=True)
    for offset, end in enumerate((len(closes) - 1, len(closes))):
        o, h, l, c, v = (series[end - 1] for series in columns)
        features = {}
        for n in RANGE_WINDOWS:
            hh, ll = max(highs[end-n:end]), min(lows[end-n:end])
            features["rp" + str(n)] = (c - ll) / (hh - ll + 1e-10)
            features["cvrh" + str(n)] = c / hh - 1
            features["cvrl" + str(n)] = c / ll - 1
        for n in MA_WINDOWS:
            sma, ema = math.fsum(closes[end-n:end]) / n, ma[n][offset]
            features["csg" + str(n)] = (c - sma) / sma
            features["ceg" + str(n)] = (c - ema) / ema
        for n in RSI_WINDOWS:
            gain, loss = rsi_up[n][offset], rsi_down[n][offset]
            if not (gain or loss):
                raise ValueError("RSI undefined on constant close history")
            rsi = 100 if not loss else 100 - 100 / (1 + gain / loss)
            features["r" + str(n)] = rsi
            features["rn" + str(n)] = (rsi - 50) / 50
        for n in (5, 10, 20):
            features["mom" + str(n)] = c / closes[end-1-n] - 1
        for n in (10, 30):
            recent = closes[end-n-1:end]
            returns = [b / a - 1 for a, b in zip(recent, recent[1:])]
            mean = math.fsum(returns) / n
            features["v" + str(n)] = math.sqrt(math.fsum((r - mean)**2 for r in returns) / n)
        features["vr"] = v / (math.fsum(volumes[end-10:end]) / 10 + 1e-10)
        features["ar"] = atr[offset] / c
        features["us"] = (h - max(o, c)) / (o + 1e-10)
        features["ls"] = (min(o, c) - l) / (o + 1e-10)
        features["bd"] = c / o - 1
        features["hlr"] = h / l - 1
        yield features


def _scores(features, model):
    scaled = [(features[name] - mean) / scale for name, mean, scale in
              zip(model["feature_names"], model["means"], model["scales"])]
    if not all(map(math.isfinite, scaled)):
        raise ValueError("Non-finite MFPI input")
    scores = []
    for label in ("p_30m_up", "p_30m_down"):
        index = model["heads"].index(label)
        logit = model["bias"][index] + sum(x * w for x, w in zip(scaled, model["weights"][index]))
        scores.append(1 / (1 + math.exp(-min(max(logit, -700), 700))))
    return scores


def classify(previous_up, previous_down, up, down):
    buy = previous_up <= THRESHOLD < up
    sell = previous_down <= THRESHOLD < down
    if buy and sell:
        return 0, "collision"
    if buy:
        return 1, "up_cross"
    if sell:
        return -1, "down_cross"
    return 0, "no_cross"


def predict(bars, as_of_ms):
    """Return the latest closed-minute decision, including the two independent scores.

    bars is one asset's time-ordered closed M1 OHLCV in Binance native array form
    (open timestamp in ms and first five OHLCV fields), or a list of dicts with
    open_ms/time and open/high/low/close/volume. as_of_ms is the expected exact
    closing boundary. No persistence, I/O to market services or trade execution.
    """
    previous, current = _features(_bars(bars, as_of_ms))
    model = _model()
    previous_up, previous_down = _scores(previous, model)
    up, down = _scores(current, model)
    direction, reason = classify(previous_up, previous_down, up, down)
    return {"decision_ms": as_of_ms, "model": MODEL_ID, "direction": direction,
            "up_score": up, "down_score": down, "previous_up": previous_up,
            "previous_down": previous_down, "reason": reason, "threshold": THRESHOLD}
