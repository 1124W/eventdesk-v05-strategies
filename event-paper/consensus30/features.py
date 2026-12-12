"""Single-minute inputs of the frozen Logistic + GBM model, using Binance raw rows."""
import math
from datetime import datetime, timezone
from typing import NamedTuple

MINUTE = 60_000
SYMBOLS = ("BTCUSDT", "ETHUSDT")
BASE_FEATURES = [
    "ret_1", "ret_2", "ret_3", "ret_5", "ret_10", "ret_15", "ret_30", "ret_60",
    "imb", "imb_ma5", "imb_ma15", "imb_ma60", "imb_std15", "imb_std60",
    "vol_z15", "vol_z60", "cnt_z15", "cnt_z60", "ticket_z60", "rv_15", "rv_60",
    "rv_ratio", "clv", "amihud_z60", "hour_sin", "hour_cos", "ret_5_smooth", "ret_15_smooth",
    "ret_120", "ret_240", "ret_480", "rv_240", "rv_ratio_long", "dist_hi", "dist_lo",
    "streak", "dow_sin", "dow_cos",
]
PAIR_FEATURES = [
    "norm_ret_15", "norm_ret_30", "norm_ret_60", "trend_efficiency_60", "range_position_120",
    "flow_momentum_15", "flow_slope_5_60", "volatility_acceleration", "relative_norm_ret_60",
    "peer_ret_60", "peer_imb_ma15", "peer_rv_ratio",
]
PREMIUM_FEATURES = [
    "premium_close_bps", "premium_mean15_bps", "premium_mean60_bps", "premium_deviation60_bps",
    "premium_slope15_60_bps", "premium_std60_bps",
]
FUNDING_FEATURES = ["funding_rate_bps", "funding_delta_bps", "funding_mean3_bps", "funding_age_hours"]
FEATURES = BASE_FEATURES + PAIR_FEATURES + PREMIUM_FEATURES + FUNDING_FEATURES


def timestamp(value):
    number = float(value)
    if not math.isfinite(number) or not number.is_integer():
        raise ValueError("Expected integer exchange milliseconds")
    return int(number)


def mean(numbers):
    return math.fsum(numbers) / len(numbers)


def std(numbers):
    if min(numbers) == max(numbers):
        return 0.
    average = mean(numbers)
    return math.sqrt(math.fsum((n - average) ** 2 for n in numbers) / (len(numbers) - 1))


def ratio(value, denominator):
    if denominator == 0:
        raise ValueError("Undefined model input (zero denominator)")
    return value / denominator


def zscore(values):
    return ratio(values[-1] - mean(values), std(values))


def ordered_minutes(rows, start, end):
    selected = []
    for row in rows:
        stamp = timestamp(row[0])
        if (start is None or stamp >= start) and stamp + MINUTE <= end:
            selected.append((stamp, row))
    selected.sort(key=lambda item: item[0])
    if (not selected or selected[-1][0] != end - MINUTE
            or (start is not None and selected[0][0] != start)
            or any(stamp != end - (len(selected) - i) * MINUTE for i, (stamp, _) in enumerate(selected))):
        raise ValueError("Expected unique, continuous completed minutes through signal minus one minute")
    return [row for _, row in selected]


class Bar(NamedTuple):
    high: float
    low: float
    close: float
    volume: float
    quote: float
    trades: float
    taker: float


def prices(raw, signed):
    opened, high, low, close = map(float, raw[1:5])
    if (not all(map(math.isfinite, (opened, high, low, close))) or
            (not signed and low <= 0) or high < max(opened, close) or low > min(opened, close)):
        raise ValueError("Invalid OHLC inputs")
    return high, low, close


def spot_inputs(raw, signal):
    rows = ordered_minutes(raw, None, signal)
    if len(rows) < 600:
        raise ValueError("At least 600 completed spot minutes required")
    bars = []
    for row in rows:
        high, low, close = prices(row, signed=False)
        volume, quote, trades, taker = (float(row[i]) for i in (5, 7, 8, 9))
        if not all(math.isfinite(n) and n >= 0 for n in (volume, quote, trades, taker)):
            raise ValueError("Invalid spot volume or order flow")
        bars.append(Bar(high, low, close, volume, quote, trades, taker))
    logs = [math.log(b.close) for b in bars]
    minute_returns = [(new - old) * 10_000 for old, new in zip(logs, logs[1:])]
    latest = bars[-1]
    result = {f"ret_{p}": (logs[-1] - logs[-1-p]) * 10_000
              for p in (1, 2, 3, 5, 10, 15, 30, 60, 120, 240, 480)}
    last60 = bars[-60:]
    imbalance = [ratio(2*b.taker - b.volume, b.volume) for b in last60]
    result["imb"] = imbalance[-1]
    for p in (5, 15, 60):
        result[f"imb_ma{p}"] = mean(imbalance[-p:])
    for p in (15, 60):
        result[f"imb_std{p}"] = std(imbalance[-p:])
        result[f"vol_z{p}"] = zscore([b.volume for b in last60[-p:]])
        result[f"cnt_z{p}"] = zscore([b.trades for b in last60[-p:]])
    result["ticket_z60"] = zscore([ratio(b.quote, b.trades) for b in last60])
    for p in (15, 60, 240):
        result[f"rv_{p}"] = std(minute_returns[-p:])
    result["rv_ratio"] = ratio(result["rv_15"], result["rv_60"])
    result["rv_ratio_long"] = ratio(result["rv_60"], result["rv_240"])
    result["clv"] = ratio(latest.close - latest.low, latest.high - latest.low) - .5
    impact = [ratio(abs(ret), b.quote / 1_000_000) for ret, b in zip(minute_returns[-60:], last60)]
    result["amihud_z60"] = zscore(impact)
    last_bar = datetime.fromtimestamp((signal-MINUTE) / 1000, timezone.utc)
    hour_angle = math.tau * (last_bar.hour + last_bar.minute / 60) / 24
    dow_angle = math.tau * last_bar.weekday() / 7
    result["hour_sin"], result["hour_cos"] = math.sin(hour_angle), math.cos(hour_angle)
    result["dow_sin"], result["dow_cos"] = math.sin(dow_angle), math.cos(dow_angle)
    for p in (5, 15):
        result[f"ret_{p}_smooth"] = mean(minute_returns[-p:])
    result["dist_hi"] = (latest.close / max(b.high for b in bars[-120:]) - 1) * 10_000
    result["dist_lo"] = (latest.close / min(b.low for b in bars[-120:]) - 1) * 10_000
    rising = minute_returns[-1] > 0
    streak = 0
    for ret in reversed(minute_returns):
        if (ret > 0) != rising:
            break
        streak += 1
    if streak >= len(bars) - 1:
        raise ValueError("Current streak has no observed start")
    result["streak"] = float(streak if rising else -streak)
    return result


def pair_inputs(current, peer):
    sigma = max(1e-6, current["rv_60"])
    result = {f"norm_ret_{p}": current[f"ret_{p}"] / (sigma * math.sqrt(p)) for p in (15, 30, 60)}
    width = current["dist_lo"] - current["dist_hi"]
    pair_sigma = math.hypot(sigma, max(1e-6, peer["rv_60"]))
    result.update(
        trend_efficiency_60=abs(result["norm_ret_60"]),
        range_position_120=current["dist_lo"] / width - .5 if abs(width) > 1e-6 else 0.,
        flow_momentum_15=current["imb_ma15"] * result["norm_ret_15"],
        flow_slope_5_60=current["imb_ma5"] - current["imb_ma60"],
        volatility_acceleration=current["rv_ratio"] - current["rv_ratio_long"],
        relative_norm_ret_60=(current["ret_60"] - peer["ret_60"]) / (pair_sigma * math.sqrt(60)),
        peer_ret_60=peer["ret_60"], peer_imb_ma15=peer["imb_ma15"], peer_rv_ratio=peer["rv_ratio"],
    )
    return result


def derivative_inputs(premium, funding, symbol, signal):
    rows = ordered_minutes(premium, signal - 60 * MINUTE, signal)
    values = [prices(r, signed=True)[2] * 10_000 for r in rows]
    short, long = mean(values[-15:]), mean(values)
    result = dict(zip(PREMIUM_FEATURES,
                      (values[-1], short, long, values[-1] - long, short - long, std(values))))
    observations = []
    for row in funding:
        if row["symbol"] != symbol:
            raise ValueError("Unexpected realized funding symbol")
        stamp = timestamp(row["fundingTime"])
        if stamp + MINUTE <= signal:
            rate = float(row["fundingRate"]) * 10_000
            if not math.isfinite(rate):
                raise ValueError("Invalid realized funding rate")
            observations.append((stamp, rate))
    observations.sort()
    if len(observations) < 3 or any(a[0] == b[0] for a, b in zip(observations, observations[1:])):
        raise ValueError("Expected three or more unique published funding observations")
    age = (signal - observations[-1][0] - MINUTE) / 3_600_000
    if not 0 <= age <= 24:
        raise ValueError("Funding older than 24 hours")
    rates = [v for _, v in observations[-3:]]
    result.update(zip(FUNDING_FEATURES, (rates[-1], rates[-1] - rates[-2], mean(rates), age)))
    return result


def build_features(spot, premium, funding, signal_ms):
    """Return both 60-field vectors at a closed minute, or reject the entire pair."""
    if isinstance(signal_ms, bool) or int(signal_ms) != signal_ms or signal_ms % MINUTE:
        raise ValueError("Expected exact minute boundary for signal_ms")
    signal = int(signal_ms)
    if any(set(mapping) != set(SYMBOLS) for mapping in (spot, premium, funding)):
        raise ValueError("Both BTCUSDT and ETHUSDT inputs are required")
    try:
        base = {symbol: spot_inputs(spot[symbol], signal) for symbol in SYMBOLS}
        result = {}
        for symbol, peer in (SYMBOLS, SYMBOLS[::-1]):
            fields = {**base[symbol], **pair_inputs(base[symbol], base[peer]),
                      **derivative_inputs(premium[symbol], funding[symbol], symbol, signal)}
            if not all(math.isfinite(v) for v in fields.values()):
                raise ValueError("Nonfinite historical input")
            result[symbol] = {name: fields[name] for name in FEATURES}
        return result
    except (KeyError, TypeError, IndexError, OverflowError) as exc:
        raise ValueError("Malformed Binance market observations") from exc
