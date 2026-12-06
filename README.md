# EventDesk v0.5.2 策略桌面版

这是供 Windows 使用的 30 分钟事件合约信号监控器，也是网站与桌面端重构的交接仓。启动后默认每分钟跟踪 BTC、ETH 的 MFPI L2，可在同一个窗口切换到原版 BTC 七因子。程序显示上一次成功评估、行情错误和最近的候选方向。最近候选是历史记录，当前方向只在信号有效期内显示。

[下载 Windows EXE](dist/EventDesk-Strategies-v0.5.2.exe) · [桌面入口](desktop/app.py) · [原版 v0.5 账本源码](legacy_v05/bridge_core.py)

## 交付范围

| 内容 | 位置和用途 |
| --- | --- |
| 桌面程序 v0.5.2 | `desktop/` 和 `dist/`。本次打包的 Windows EXE 读取公开行情、计算并展示信号。账户登录、提交订单和生产网站部署均在此版本范围之外。 |
| 原版 v0.5 的业务逻辑 | `legacy_v05/bridge_core.py` 是原样保留的桌面源码，包含快照解析、启动基线、SQLite 账本、重复信号和订单状态处理。`tests/test_v05_bridge_core.py` 保留原测试，只调整导入路径。原始整包及含浏览器会话采集与复用的旧 EXE 未收录。 |
| 与网站共用的策略 | `desktop/meeting_signal.py` 与 `desktop/meeting_signal_model.json` 对应后台冻结的 MFPI L2。七因子原版核心和权重在 `desktop/factor7_runtime/`。仓库保留运行这些策略所需的代码，完整网站是单独的系统。 |

## 两套策略怎样判断

| 策略 | 行情与节奏 | 条件 |
| --- | --- | --- |
| MFPI L2 原版，30 分钟 | Binance 现货 BTCUSDT、ETHUSDT。使用连续 2,000 根已收盘的 1 分钟 K 线，每分钟计算。 | 涨、跌各有独立评分。上一分钟评分 ≤ 0.60、本分钟 > 0.60 时视为上穿。仅一方上穿时产生该方向。双向同时上穿则跳过。收盘后最多 15 秒有效。 |
| 原版七因子，30 分钟 | HiBT 的 BTC/USDT 指数。使用 288 根连续的已收盘 5 分钟 K 线，在 5 分钟收盘后 1.25 秒至 45 秒内检查。 | 冻结模型启用牛市阶段。该阶段涨概率达到 0.55 或低至 0.45 时才有方向。熊市与震荡跳过。启动或行情恢复时先建立基线，防止提示旧候选。 |

MFPI 的模型标识是 `mfpi_l2_30m`。L2 是这份研究模型的名字，输入为现货 OHLCV。本次接入的冻结模型只输出 30 分钟预测。桌面端用公开交易所时间确认分钟收盘，扣除请求的不确定耗时。时钟明显不一致、历史 K 线缺口或超过窗口时，当分钟跳过。BTC 和 ETH 顺序检查，慢网络可能使后一个币种错过本分钟。

## 已核实的表现

历史回放区间为北京时间 2026-08-01 至 2026-12-01，不含结束日。回放用币安现货 1 分钟开盘价近似入场和到期价格，固定赢一笔赚 0.85R、输一笔亏 1R，每笔 250U，模拟零延迟。1R 为一笔本金。交易所真实成交价和赔率可能不同。原始训练结束日期未确认。

| MFPI L2 | 共同区间胜场 / 笔数 | 胜率 | 净收益 | 其中 11 月胜场 / 笔数 | 11 月胜率 |
| --- | ---: | ---: | ---: | ---: | ---: |
| BTC | 268 / 454 | 59.03% | +41.80R | 88 / 142 | 61.97% |
| ETH | 236 / 393 | 60.05% | +43.60R | 77 / 118 | 65.25% |

按共同回放区间的 BTC 总收益，MFPI L2 在比较的八种策略中列第一。ETH 上 L1 的净收益更高，达 +65.25R。后台 MFPI 自 12 月 5 日起运行，截至北京时间 2026-12-06 16:03，已结算的前向模拟单只有三笔，BTC 两负、ETH 一胜。当前前向样本不足以给策略排名。

## 七因子最近为什么安静

- **服务器模拟账本。** 北京时间 2026-12-06 16:03 检查时，自动运行和七因子均已启用。过去 24 小时记录的 124 次七因子评估中，66 次熊市、58 次震荡，原因均为 `no_validated_edge`。最近一笔七因子模拟单是 12 月 2 日 04:15。该统计覆盖实际记录的评估。
- **原版桌面配置。** 检查时本机 v0.5/v0.5.1 共用的已保存信号来源为 `hibt`，表示 HiBT 跟单。切到七因子才会走模型。用原版运行环境单独访问 HiBT 公开行情时收到了 HTTP 403。旧界面在下一次轮询离开窗口时可能把它盖成“等待”。新版会保留错误，直到一次完整评估成功。
- **模型复核。** 用本地 HiBT 历史数据回放 3,285 个完整检查点，出现 27 个候选，3 涨、24 跌。另有 3,007 次市况未启用、251 次概率未达阈值。历史回放确认模型仍能产生方向。

## 给接手实盘接入的开发者

从 `desktop/mfpi_source.py` 的 `MfpiSource(symbol).fetch()` 和 `desktop/seven_source.py` 的 `SevenFactorSource().fetch()` 读取信号。两者都返回 `symbol`、`direction`、`reason`、`decision_ms`、`valid_until_ms` 和 `period_minutes`。时间戳以 Unix 毫秒计。`valid_until_ms` 是信号可以使用的截止时间，和合约最终结算时间是两个字段。

1. **信号到订单意图。** 为七因子显式记录策略版本。把有效方向、币种、周期、决策时刻和有效期传给订单服务。MFPI 在同一窗口重复读取时可返回同一方向。对每个目标账户按策略版本、币种、周期和决策时刻持久去重，再核实信号未过期。
2. **网站和桌面职责。** 网页发起和查询计划，桌面继续展示公开信号。执行方维护订单持久状态。原版 `Engine` 接受两种旧快照格式，MFPI 的输出需要映射。旧核心的 `broker(order, amount)` 是可替换回调，已包含提交前登记和响应不确定的状态。多账户并行与重启恢复需要在新服务中单独验证。
3. **平台执行和对账。** 使用平台为该账户、该事件合约产品授权的交易 API。按平台文档确认产品、权限、周期、官方报价、签名与订单查询。在测试环境覆盖超时、重复请求、重启和部分账户失败。响应不确定时按客户订单号或官方回执查单，再决定后续动作。此仓没有验证币安或 HiBT 的 10/30 分钟事件合约交易 API，也未包含生产凭据。

## 在 Windows 运行和构建

在仓库根目录用 PowerShell 执行。已在 Python 3.11 验证。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m desktop.app
```

运行全套离线回归、打包单文件 EXE，然后验证打包后的两个模型。自检报告包含每个模型的 SHA-256 及固定样本预测。

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm EventDesk-Strategies.spec
$report = Join-Path $env:TEMP "eventdesk-self-test.json"
$check = Start-Process -FilePath ".\dist\EventDesk-Strategies-v0.5.2.exe" -ArgumentList ('--self-test "' + $report + '"') -Wait -PassThru
$check.ExitCode
Get-Content -Raw -Encoding UTF8 -LiteralPath $report
```

本次发布的 EXE SHA-256 为 `66a4bc28f70f85d621d7db81d13e8ea2c682eb9c48eec838a80beb7e4bdcc1a4`。可用 `Get-FileHash .\dist\EventDesk-Strategies-v0.5.2.exe` 核对。北京时间 2026-12-06 16:11，从本机按桌面实际读取顺序检查币安公开行情，BTC、ETH 均在同一窗口完成首次评估，均为 `no_cross`。
