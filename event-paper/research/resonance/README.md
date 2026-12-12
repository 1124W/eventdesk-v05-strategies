# 三指标共振事件合约回测

核心策略位于 `../../server/resonance.py`。它使用标准库实现 Params、Vars、Events。运行以下命令需要 Python 3.10 或更高版本。以下路径按在本目录打开 PowerShell 编写。

```powershell
python fetch_inputs.py --end 2026-12-07 --days 365 --out .\inputs
python backtest.py --inputs .\inputs --windows 365 180 30 --out .\results.json --orders .\trades.csv
python trend.py --inputs .\inputs --out .\trend-fills.csv
python -m unittest test_backtest
```

下载器核对 Binance 官方逐月或逐日 ZIP 的 SHA-256，读取现货 BTCUSDT、ETHUSDT 的一分钟开高低收。HiBT 使用 `indexCandle` 的相应品种指数分钟 K 线。在旧时段，HiBT 接口一次可能仅返回一个点。下载器记录最后一个请求并结束批量抓取，报告中披露覆盖。此次运行额外使用了旧 HiBT BTC 指数快照，将下列参数加到下载命令可合并已有归档。需要同目录的 JSON 来源清单。

```text
--hibt-btc-seed "D:\事件合约生产开发_20261203\new_research\inputs\BTCUSDT-hibt-M1.csv"
```

冻结行情、各交易所来源和哈希值保存在 `D:\事件合约生产开发_20261203\new_research\resonance_20261207\inputs`。2026-12-08 按每单 10 USDT 复算的报告、逐笔明细及可重复运行的完整数据包保存在 `D:\弧线三指标共振_20261208`。复算时使用冻结行情，日后重新下载时 HiBT 批量查询起点可能变化。

## 口径

- 信号频率为 1 分钟。每根开盘时先结算到期仓，再根据前面已收盘的 K 线判断是否入场。当前 K 线收盘后才会进入指标。缺少连续 K 线时重新预热。10 分钟和 30 分钟使用独立仓位，每个市场、币种及期限至多一仓。
- 入场和到期均使用对应分钟开盘价作为参考成交价。Binance 现货用作跨市场历史对照，HiBT 指数对应服务器模拟策略。线上只有及时观察到的开盘报价才允许入场，断线期间不补开。回测没有逐笔推送时刻和买卖盘口，使用理论开盘价，不含额外手续费或滑点。
- 三指标共振事件合约固定每单 250 USDT，10 分钟猜对净赚 200 USDT（80%），30 分钟猜对净赚 212.50 USDT（85%）。猜错亏 250 USDT，同价返还本金。金额和单笔获利按服务器的整数分规则计算。缺少到期分钟行情时记为作废，截至统计时点尚未到期的订单计入 pending。
- 胜率分母为胜、负、平之和。净收益为已结算模拟盈亏之和，最大回撤为累计已结算盈亏从峰值到后续低点的最大差值。投入收益率是净收益除以已结算订单累计投入本金。统计窗口按入场时间划分，所有到期报价均早于统一截止时刻。
- 正式结果只使用开盘时可知的信息。无独立的开盘停牌或限价状态字段时，事后才能判定的整根 `Open == High == Low` 不参与正式入场决定。各行的 `flat_signal_count` 统计事后满足该条件的原始信号，`flat_candidate_count` 统计正式账本中的此类入场。`retrospective_flat` 用完整的一字柱标记重跑整个模拟仓位，以单独评估该过滤的影响。
- 常规趋势仓的平多、平空逻辑保留在核心的 `Events.on_open`。事件合约依各自到期分钟兑付。

如需更改指标或方向，在 JSON 文件中填写 `Params` 字段，例如 `{"CciLen": 20, "EnableShort": false}`，并在回测命令追加 `--params .\params.json`。事件合约的 `Lots` 固定为 10。

`trend.py` 输出独立常规趋势仓的逐笔开多、开空和平仓。它也接受单个冻结数据文件，例如 `--inputs .\inputs\hibt-BTCUSDT-1m.csv.gz`。有独立开盘成交限制记录时，用 `--blocked-opens` 提供该分钟的开盘时可知状态。
