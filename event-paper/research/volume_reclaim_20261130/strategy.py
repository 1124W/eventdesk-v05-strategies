"""Frozen, causal M3 support/resistance volume-reclaim research signals."""
import numpy as np
import pandas as pd

M = 60_000
M3 = 3 * M


def aggregate_m3(minutes):
    """Only exact, complete UTC-aligned three-minute candles are retained."""
    t = minutes["open_time_ms"].to_numpy(dtype=np.int64)
    assert np.all(np.diff(t) > 0) and np.all(t % M == 0)
    first = np.flatnonzero(t % M3 == 0)
    first = first[first + 2 < len(t)]
    first = first[(t[first + 1] == t[first] + M) & (t[first + 2] == t[first] + 2*M)]
    ix = first[:, None] + np.arange(3)
    return pd.DataFrame({
        "t": t[first],
        "o": minutes["open"].to_numpy()[first],
        "h": minutes["high"].to_numpy()[ix].max(axis=1),
        "l": minutes["low"].to_numpy()[ix].min(axis=1),
        "c": minutes["close"].to_numpy()[first + 2],
        "v": minutes["volume"].to_numpy()[ix].sum(axis=1),
    })


def features(bars, p):
    """All rolling references exclude the current signal candle."""
    out = bars.copy()
    out["decision_ms"] = out.t + M3
    n = p["level_lookback_bars"]
    out["resistance"] = out.h.shift(1).rolling(n).max()
    out["support"] = out.l.shift(1).rolling(n).min()
    previous_close = out.c.shift(1)
    tr = pd.concat([out.h-out.l, (out.h-previous_close).abs(),
                    (out.l-previous_close).abs()], axis=1).max(axis=1)
    out["atr"] = tr.shift(1).rolling(p["atr_bars"]).mean()
    vm = out.v.shift(1).rolling(p["volume_lookback_bars"]).mean()
    out["volume_ratio"] = out.v / vm.where(vm > 0)
    out["width"] = out.resistance - out.support
    out["range"] = out.h - out.l
    out["body"] = (out.c-out.o).abs()
    out["upper_wick"] = out.h - np.maximum(out.o, out.c)
    out["lower_wick"] = np.minimum(out.o, out.c) - out.l
    out["body_fraction"] = out.body / out["range"].where(out["range"] > 0)
    required = max(n, p["atr_bars"]+1, p["volume_lookback_bars"])
    out["ready"] = ((out.t-out.t.shift(required) == required*M3)
                    & (out.atr > 0) & (vm > 0) & (out["range"] > 0))
    return out


def evaluate(f, p):
    """Sequential funnel for all decision bars, plus signed executable signals."""
    channel = f.width >= p["channel_width_atr_min"] * f.atr
    candle = ((f.body_fraction >= p["body_range_min"])
              & (f["range"] >= p["signal_range_atr_min"]*f.atr)
              & (f["range"] <= p["signal_range_atr_max"]*f.atr))
    volume = f.volume_ratio >= p["volume_multiple"]
    long_wick = ((f.lower_wick >= p["wick_range_min"]*f["range"])
                 & (f.lower_wick >= p["wick_body_multiple"]*f.body))
    short_wick = ((f.upper_wick >= p["wick_range_min"]*f["range"])
                  & (f.upper_wick >= p["wick_body_multiple"]*f.body))
    strong = ((f.body_fraction >= p["strong_body_range_min"])
              & (f.body >= p["strong_body_atr_min"]*f.atr))
    long_location = ((f.l <= f.support+p["touch_atr"]*f.atr)
                     & (f.c > f.support)
                     & (f.c <= f.support+p["edge_channel_fraction"]*f.width))
    short_location = ((f.h >= f.resistance-p["touch_atr"]*f.atr)
                      & (f.c < f.resistance)
                      & (f.c >= f.resistance-p["edge_channel_fraction"]*f.width))
    long_setup = long_location & (long_wick | (strong & (f.c > f.o)))
    short_setup = short_location & (short_wick | (strong & (f.c < f.o)))
    d = f.decision_ms.to_numpy()
    mod = (d//M) % 30
    distance = np.minimum(mod, 30-mod)
    clock = distance > p["exclude_node_minutes_inclusive"]
    stages = {}
    keep = f.ready.to_numpy().copy()
    stages["history_ready"] = keep.copy()
    for name, condition in (("channel", channel), ("candle", candle),
                            ("volume", volume), ("location_shape", long_setup ^ short_setup),
                            ("clock", clock)):
        keep &= np.asarray(condition)
        stages[name] = keep.copy()
    side = np.zeros(len(f), dtype=np.int8)
    side[keep & long_setup.to_numpy()] = 1
    side[keep & short_setup.to_numpy()] = -1
    return side, stages
