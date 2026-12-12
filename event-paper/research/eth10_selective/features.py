"""Causal, explicitly reconstructed feature blocks for the ETH 10-minute study."""
import numpy as np
import pandas as pd

SYMBOLS = ("BTCUSDT", "ETHUSDT")
WINDOWS = (3, 5, 15, 30, 60, 240)
RATIOS = ("count_long_short_ratio", "count_toptrader_long_short_ratio",
          "sum_toptrader_long_short_ratio", "sum_taker_long_short_vol_ratio")
BUCKETS = ("all", "small", "medium", "large", "late")
FEATURES = (
    ["a_body", "a_range", "a_upper_wick", "a_lower_wick", "a_position"]
    + [f"a_{name}_{w}" for w in WINDOWS for name in
       ("ret", "vol", "position", "sma_gap", "volume_ratio", "rsi")]
    + [f"b_{name}_{w}" for w in (1, 5, 15, 60) for name in
       ("imb", "trade_size", "divergence")]
    + [f"d2_z_{name}" for name in RATIOS] + ["d2_global_change_60"]
    + [f"e_{bucket}_{w}" for w in (1, 15) for bucket in BUCKETS]
    + ["fg_day_sin", "fg_day_cos", "fg_week_sin", "fg_week_cos", "fg_peer_ret_5",
       "fg_peer_ret_60", "fg_peer_imb_15"]
)


def ratio(numerator, denominator, neutral=0.0):
    result = numerator / denominator.replace(0, np.nan)
    return result.mask(denominator.eq(0) & numerator.notna(), neutral)


def one_asset(minutes, metrics):
    """Minute index is the decision instant (open time + 60 s), always UTC."""
    b = minutes.asfreq("min")
    close, opening, high, low = (b[col] for col in ("close", "open", "high", "low"))
    ret = close.pct_change(fill_method=None)
    out = {
        "a_body": close / opening - 1, "a_range": high / low - 1,
        "a_upper_wick": (high - np.maximum(opening, close)) / opening,
        "a_lower_wick": (np.minimum(opening, close) - low) / opening,
        "a_position": ratio(close-low, high-low, 0.5),
    }
    for w in WINDOWS:
        recent_low, recent_high = low.rolling(w).min(), high.rolling(w).max()
        out[f"a_ret_{w}"] = close.pct_change(w, fill_method=None)
        out[f"a_vol_{w}"] = ret.rolling(w).std(ddof=0)
        out[f"a_position_{w}"] = ratio(close-recent_low, recent_high-recent_low, 0.5)
        out[f"a_sma_gap_{w}"] = close / close.rolling(w).mean() - 1
        out[f"a_volume_ratio_{w}"] = ratio(b.quote, b.quote.rolling(w).mean(), 1)
        out[f"a_rsi_{w}"] = ratio(ret.clip(lower=0).rolling(w).sum(),
                                   ret.abs().rolling(w).sum(), 0.5)
    for w in (1, 5, 15, 60):
        turnover = b.quote.rolling(w).sum()
        imbalance = ratio((2*b.taker_quote-b.quote).rolling(w).sum(), turnover)
        out[f"b_imb_{w}"] = imbalance
        out[f"b_trade_size_{w}"] = np.log1p(ratio(turnover, b["count"].rolling(w).sum()))
        out[f"b_divergence_{w}"] = np.sign(close.pct_change(w, fill_method=None)) - imbalance

    # Timestamped at the publication instant. A boundary observation is first usable
    # on the following minute. Missing publications are never filled from the future.
    aligned = metrics.sort_index().reindex(b.index - pd.Timedelta(seconds=1), method="ffill")
    aligned.index = b.index
    logged = np.log(aligned[list(RATIOS)].where(aligned[list(RATIOS)] > 0))
    for name in RATIOS:
        history = logged[name].rolling(1440, min_periods=240)
        out[f"d2_z_{name}"] = ratio(logged[name] - history.mean(), history.std(ddof=0))
    out["d2_global_change_60"] = logged[RATIOS[0]].diff(60)

    for w in (1, 15):
        for bucket in BUCKETS:
            out[f"e_{bucket}_{w}"] = ratio(b[f"net_{bucket}"].rolling(w).sum(),
                                           b[f"gross_{bucket}"].rolling(w).sum())
    minute = b.index.hour * 60 + b.index.minute
    for name, phase in (("day", minute / 1440), ("week", (b.index.dayofweek + minute/1440) / 7)):
        out[f"fg_{name}_sin"] = np.sin(2*np.pi*phase)
        out[f"fg_{name}_cos"] = np.cos(2*np.pi*phase)
    features = pd.DataFrame(out, index=b.index).astype("float32")
    features.insert(0, "close", close)
    return features


def make_panel(bars, metrics):
    frames = {sym: one_asset(bars[sym], metrics[sym]) for sym in SYMBOLS}
    result = []
    for sym, other in (SYMBOLS, SYMBOLS[::-1]):
        frame = frames[sym].copy()
        frame[["fg_peer_ret_5", "fg_peer_ret_60", "fg_peer_imb_15"]] = (
            frames[other][["a_ret_5", "a_ret_60", "b_imb_15"]].reindex(frame.index).to_numpy())
        frame = frame.loc[frame.close.notna(), ["close", *FEATURES]]
        frame.insert(0, "symbol", sym)
        result.append(frame.rename_axis("ts").reset_index())
    return pd.concat(result, ignore_index=True)
