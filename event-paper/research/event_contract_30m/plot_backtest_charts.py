import numpy as np
import matplotlib.pyplot as plt

plt.rcParams["axes.unicode_minus"] = False


def plot_30m_bar_charts(summary_df, session_stats, breakeven=54.05, output_path="backtest_30m_baseline.png"):
    """
    绘制 30m 事件合约回测双联柱状图：
    左图：各策略在 BTCUSDT / ETHUSDT 上的非重叠胜率 vs 盈亏平衡线
    右图：S1 震荡极值回归在不同 UTC 交易时段的胜率拆解
    """
    fig, axes = plt.subplots(1, 2, figsize=(14, 5.5))

    # --- 左图：策略胜率对比 ---
    strategy_map = [
        ("S1_震荡极值回归", "S1: Extreme MR"),
        ("S1_美盘尾盘过滤", "S1: US+Late"),
        ("S2_强趋势回踩", "S2: Trend Pullback"),
        ("S3_压缩突破", "S3: Vol Breakout"),
        ("S3_反向假突破", "S3: Fakeout MR"),
        ("S4_双币极值共振", "S4: Dual Resonance"),
    ]

    labels = [lbl for _, lbl in strategy_map]
    btc_wrs = []
    eth_wrs = []
    for key, _ in strategy_map:
        b_row = summary_df[(summary_df["Asset"] == "BTC") & (summary_df["Strategy"] == key)]
        e_row = summary_df[(summary_df["Asset"] == "ETH") & (summary_df["Strategy"] == key)]
        btc_wrs.append(float(b_row["WR_Raw"].iloc[0]) * 100 if len(b_row) else 0.0)
        eth_wrs.append(float(e_row["WR_Raw"].iloc[0]) * 100 if len(e_row) else 0.0)

    x = np.arange(len(labels))
    w = 0.36
    b1 = axes[0].bar(x - w / 2, btc_wrs, w, label="BTCUSDT", color="#F7931A", alpha=0.88)
    b2 = axes[0].bar(x + w / 2, eth_wrs, w, label="ETHUSDT", color="#627EEA", alpha=0.88)
    axes[0].axhline(breakeven, color="red", linestyle="--", linewidth=1.5, label=f"Breakeven ({breakeven:.2f}%)")

    axes[0].set_xticks(x)
    axes[0].set_xticklabels(labels, rotation=18, ha="right", fontsize=9)
    axes[0].set_ylim(40, max(65, max(btc_wrs + eth_wrs) + 4))
    axes[0].set_ylabel("Win Rate (%)")
    axes[0].set_title("30m Event Contract Strategies (Non-Overlapping)")
    axes[0].legend(fontsize=8)
    axes[0].grid(axis="y", linestyle=":", alpha=0.5)

    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            axes[0].text(
                bar.get_x() + bar.get_width() / 2,
                h + 0.4,
                f"{h:.1f}%",
                ha="center",
                va="bottom",
                fontsize=7.5,
            )

    # --- 右图：S1 按 UTC 交易时段拆解 ---
    sessions_order = ["Asia (00-07)", "Europe (08-13)", "US (14-20)", "Late (21-23)"]
    sessions_labels = ["Asia\n(00-07)", "Europe\n(08-13)", "US\n(14-20)", "Late\n(21-23)"]

    btc_s = [float(session_stats["BTC"].loc[s, "mean"]) * 100 if s in session_stats["BTC"].index else 0.0 for s in sessions_order]
    eth_s = [float(session_stats["ETH"].loc[s, "mean"]) * 100 if s in session_stats["ETH"].index else 0.0 for s in sessions_order]

    x2 = np.arange(len(sessions_labels))
    b3 = axes[1].bar(x2 - w / 2, btc_s, w, label="BTCUSDT (S1)", color="#F7931A", alpha=0.88)
    b4 = axes[1].bar(x2 + w / 2, eth_s, w, label="ETHUSDT (S1)", color="#627EEA", alpha=0.88)
    axes[1].axhline(breakeven, color="red", linestyle="--", linewidth=1.5, label=f"Breakeven ({breakeven:.2f}%)")

    axes[1].set_xticks(x2)
    axes[1].set_xticklabels(sessions_labels, fontsize=9)
    axes[1].set_ylim(40, max(75, max(btc_s + eth_s) + 5))
    axes[1].set_ylabel("Win Rate (%)")
    axes[1].set_title("S1 (Extreme MR) Win Rate by UTC Session")
    axes[1].legend(fontsize=8)
    axes[1].grid(axis="y", linestyle=":", alpha=0.5)

    for bars in (b3, b4):
        for bar in bars:
            h = bar.get_height()
            axes[1].text(
                bar.get_x() + bar.get_width() / 2,
                h + 0.5,
                f"{h:.1f}%",
                ha="center",
                va="bottom",
                fontsize=8,
            )

    plt.tight_layout()
    plt.savefig(output_path, dpi=150)
    plt.close(fig)
    print(f"柱状图已保存至: {output_path}")
