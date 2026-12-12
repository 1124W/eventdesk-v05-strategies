import argparse
import pandas as pd
import numpy as np
from scipy.stats import binomtest
from plot_backtest_charts import plot_30m_bar_charts

# ================= 基础配置 =================
HORIZON_MIN = 30          # 合约到期周期（分钟）
COOLDOWN_MIN = 30         # 冷却期（分钟），30 表示严格无重叠持仓
PAYOUT_RATE = 0.85        # 30min 支付率 85%
BREAKEVEN = 1.0 / (1.0 + PAYOUT_RATE)  # 54.054%


# ================= 指标与特征工程（严格防未来函数） =================
def compute_adx(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low - close.shift(1)).abs(),
    ], axis=1).max(axis=1)

    atr = tr.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    plus_di = 100 * pd.Series(plus_dm, index=high.index).ewm(alpha=1 / period, min_periods=period, adjust=False).mean() / atr
    minus_di = 100 * pd.Series(minus_dm, index=high.index).ewm(alpha=1 / period, min_periods=period, adjust=False).mean() / atr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return dx.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()


def load_and_prepare(csv_path: str) -> pd.DataFrame:
    df = pd.read_csv(csv_path)
    df["dt"] = pd.to_datetime(df["datetime_utc"], utc=True)
    df = df.sort_values("dt").drop_duplicates(subset=["dt"]).set_index("dt")

    diffs = df["open_time"].diff().dropna()
    gap_cnt = int((diffs != 60_000).sum())
    if gap_cnt > 0:
        print(f"[警告] {csv_path} 存在 {gap_cnt} 处非 60 秒间隔，建议先补齐或按时间戳对齐结算价。")

    # 结算目标：t 时刻收盘价入场，t + 30 分钟收盘价结算
    df["fwd_ret_30m"] = df["close"].shift(-HORIZON_MIN) / df["close"] - 1.0

    # 纯历史滚动收益率
    df["ret_10m"] = df["close"] / df["close"].shift(10) - 1.0
    df["ret_30m"] = df["close"] / df["close"].shift(30) - 1.0

    # 过去 48 小时（2880 分钟）滚动 Z-Score
    r30_mean = df["ret_30m"].rolling(2880, min_periods=720).mean()
    r30_std = df["ret_30m"].rolling(2880, min_periods=720).std()
    df["z_30m"] = (df["ret_30m"] - r30_mean) / r30_std

    # 重采样 30m K 线（label='right', closed='left' 确保只在 K 线收盘后可见）
    df_30m = df[["open", "high", "low", "close"]].resample("30min", label="right", closed="left").agg({
        "open": "first", "high": "max", "low": "min", "close": "last"
    })
    df_30m["adx_30m"] = compute_adx(df_30m["high"], df_30m["low"], df_30m["close"], 14)

    sma20 = df_30m["close"].rolling(20).mean()
    std20 = df_30m["close"].rolling(20).std()
    df_30m["bbw_30m"] = (4.0 * std20) / sma20
    df_30m["bbw_pct"] = df_30m["bbw_30m"].rolling(100, min_periods=50).rank(pct=True)

    # 重采样 1h K 线计算大周期均线方向
    df_1h = df[["close"]].resample("60min", label="right", closed="left").last()
    df_1h["ema20_1h"] = df_1h["close"].ewm(span=20, adjust=False).mean()
    df_1h["ema20_slope"] = df_1h["ema20_1h"] - df_1h["ema20_1h"].shift(1)

    df = df.join(df_30m[["adx_30m", "bbw_pct"]], how="left")
    df = df.join(df_1h[["ema20_1h", "ema20_slope"]], how="left")
    df[["adx_30m", "bbw_pct", "ema20_1h", "ema20_slope"]] = df[["adx_30m", "bbw_pct", "ema20_1h", "ema20_slope"]].ffill()

    df["hour"] = df.index.hour
    df["month"] = df.index.strftime("%Y-%m")
    return df


# ================= 策略信号定义 =================
def build_signals(df: pd.DataFrame) -> dict:
    # S1: 震荡极值均值回归
    s1 = pd.Series(0, index=df.index, dtype=int)
    s1[(df["adx_30m"] < 25) & (df["z_30m"] > 1.8)] = -1
    s1[(df["adx_30m"] < 25) & (df["z_30m"] < -1.8)] = 1

    # S1_US: S1 叠加美盘及尾盘时段过滤 (UTC 14-23)
    s1_us = s1.where(df["hour"] >= 14, 0)

    # S2: 强趋势顺势回踩
    s2 = pd.Series(0, index=df.index, dtype=int)
    up_trend = (df["adx_30m"] > 25) & (df["close"] > df["ema20_1h"]) & (df["ema20_slope"] > 0)
    dn_trend = (df["adx_30m"] > 25) & (df["close"] < df["ema20_1h"]) & (df["ema20_slope"] < 0)
    s2[up_trend & (df["ret_10m"] < -0.002)] = 1
    s2[dn_trend & (df["ret_10m"] > 0.002)] = -1

    # S3: 波动率压缩突破（顺势）
    s3 = pd.Series(0, index=df.index, dtype=int)
    s3[(df["bbw_pct"] < 0.20) & (df["ret_10m"] > 0.0025)] = 1
    s3[(df["bbw_pct"] < 0.20) & (df["ret_10m"] < -0.0025)] = -1

    # S3_REV: 波动率压缩假突破（反向回归）
    s3_rev = -s3

    return {
        "S1_震荡极值回归": s1,
        "S1_美盘尾盘过滤": s1_us,
        "S2_强趋势回踩": s2,
        "S3_压缩突破": s3,
        "S3_反向假突破": s3_rev,
    }


# ================= 回测引擎（无重叠冷却期） =================
def run_backtest(df: pd.DataFrame, signal: pd.Series, cooldown: int = COOLDOWN_MIN):
    sig = signal.values
    fwd = df["fwd_ret_30m"].values
    hours = df["hour"].values
    months = df["month"].values
    n = len(df)

    trades = []
    i = 0
    while i < n - HORIZON_MIN:
        s = sig[i]
        if s != 0 and not np.isnan(fwd[i]):
            win = (fwd[i] > 0) if s == 1 else (fwd[i] < 0)
            trades.append((i, s, win, hours[i], months[i]))
            i += cooldown
        else:
            i += 1

    if not trades:
        return None

    tdf = pd.DataFrame(trades, columns=["idx", "sig", "win", "hour", "month"])
    total = len(tdf)
    wins = int(tdf["win"].sum())
    wr = wins / total
    edge = wr - BREAKEVEN
    pval = binomtest(wins, total, BREAKEVEN, alternative="greater").pvalue
    pnl = wins * PAYOUT_RATE - (total - wins) * 1.0

    max_cl, cur_cl = 0, 0
    for w in tdf["win"]:
        if not w:
            cur_cl += 1
            max_cl = max(max_cl, cur_cl)
        else:
            cur_cl = 0

    return {
        "Trades": total,
        "WR": wr,
        "Edge": edge,
        "p_val": pval,
        "PnL_Units": pnl,
        "Max_CL": max_cl,
        "tdf": tdf,
    }


def session_label(h: int) -> str:
    if 0 <= h <= 7:
        return "Asia (00-07)"
    elif 8 <= h <= 13:
        return "Europe (08-13)"
    elif 14 <= h <= 20:
        return "US (14-20)"
    return "Late (21-23)"


def main():
    parser = argparse.ArgumentParser(description="30m 事件合约多策略无重叠回测与绘图工具")
    parser.add_argument("--btc", default="BTCUSDT_index_1m.csv", help="BTC 1m 指数 K 线 CSV 路径")
    parser.add_argument("--eth", default="ETHUSDT_index_1m.csv", help="ETH 1m 指数 K 线 CSV 路径")
    parser.add_argument("--chart", default="backtest_30m_baseline.png", help="输出柱状图路径")
    parser.add_argument("--out-csv", default="backtest_30m_summary.csv", help="输出汇总 CSV 路径")
    args = parser.parse_args()

    print("正在加载数据并计算防未来函数特征...")
    btc_df = load_and_prepare(args.btc)
    eth_df = load_and_prepare(args.eth)

    btc_sigs = build_signals(btc_df)
    eth_sigs = build_signals(eth_df)

    # S4: 双币极值共振
    common_idx = btc_df.index.intersection(eth_df.index)
    s4 = pd.Series(0, index=common_idx, dtype=int)
    s4[(btc_sigs["S1_震荡极值回归"].loc[common_idx] == 1) & (eth_sigs["S1_震荡极值回归"].loc[common_idx] == 1)] = 1
    s4[(btc_sigs["S1_震荡极值回归"].loc[common_idx] == -1) & (eth_sigs["S1_震荡极值回归"].loc[common_idx] == -1)] = -1

    btc_sigs["S4_双币极值共振"] = s4.reindex(btc_df.index, fill_value=0)
    eth_sigs["S4_双币极值共振"] = s4.reindex(eth_df.index, fill_value=0)

    summary = []
    detail_store = {}
    for asset, df_a, sigs in [("BTC", btc_df, btc_sigs), ("ETH", eth_df, eth_sigs)]:
        for name, sig in sigs.items():
            res = run_backtest(df_a, sig, cooldown=COOLDOWN_MIN)
            if res:
                summary.append({
                    "Asset": asset,
                    "Strategy": name,
                    "Trades": res["Trades"],
                    "WR_Raw": res["WR"],
                    "WR": f"{res['WR']:.2%}",
                    "Edge": f"{res['Edge']:+.2%}",
                    "p_val": f"{res['p_val']:.4f}",
                    "PnL": f"{res['PnL_Units']:+.2f}",
                    "Max_CL": res["Max_CL"],
                })
                detail_store[(asset, name)] = res["tdf"]

    summary_df = pd.DataFrame(summary)
    print("\n================ 30m 事件合约回测总表（盈亏线 54.05%） ================")
    print(summary_df.drop(columns=["WR_Raw"]).to_string(index=False))
    summary_df.drop(columns=["WR_Raw"]).to_csv(args.out_csv, index=False, encoding="utf-8-sig")
    print(f"\n汇总结果已保存至: {args.out_csv}")

    # 计算 S1 时段拆解并绘图
    session_stats = {}
    for asset in ("BTC", "ETH"):
        tdf = detail_store[(asset, "S1_震荡极值回归")].copy()
        tdf["session"] = tdf["hour"].apply(session_label)
        session_stats[asset] = tdf.groupby("session")["win"].agg(["count", "mean"])

    plot_30m_bar_charts(summary_df, session_stats, breakeven=BREAKEVEN * 100, output_path=args.chart)

    for key in [("ETH", "S1_震荡极值回归"), ("ETH", "S3_反向假突破")]:
        if key in detail_store:
            tdf = detail_store[key].copy()
            tdf["session"] = tdf["hour"].apply(session_label)
            print(f"\n--- {key[0]} {key[1]} | 按 UTC 时段拆解 ---")
            print(tdf.groupby("session")["win"].agg(["count", "mean"]))
            print(f"\n--- {key[0]} {key[1]} | 按月度拆解 ---")
            print(tdf.groupby("month")["win"].agg(["count", "mean"]))


if __name__ == "__main__":
    main()
