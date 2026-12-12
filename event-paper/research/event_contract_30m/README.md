# 30min 事件合约多策略回测与柱状图工具包

## 文件说明
- `backtest_30m_event_contract.py`：主回测脚本（内置防未来函数特征、30min 无重叠冷却期、二项显著性检验、时段/月度拆解，并自动调用绘图）。
- `plot_backtest_charts.py`：双联柱状图绘制模块（策略胜率对比 vs 54.05% 盈亏线 + S1 按 UTC 时段拆解）。
- `requirements.txt`：Python 依赖清单。
- `backtest_30m_baseline.png`：基于 2026 年 1–2 月数据的示例回测柱状图。
- `backtest_30m_summary.csv`：基于 2026 年 1–2 月数据的回测汇总表。

## 快速运行
1. 安装依赖：
   ```bash
   pip install -r requirements.txt
   ```
2. 将 `BTCUSDT_index_1m.csv` 和 `ETHUSDT_index_1m.csv` 放到同目录，直接运行：
   ```bash
   python backtest_30m_event_contract.py
   ```
3. 如需指定其他路径（例如合并后的 1 年历史数据）：
   ```bash
   python backtest_30m_event_contract.py --btc path/to/btc_1y.csv --eth path/to/eth_1y.csv --chart result_1y.png
   ```
