# 弧线模拟盘

本分支新增 [Guard 精简主服部署](deploy/guard/README.md) 和 [回测报告](research/guard_study/README.md)。精简模式只运行带风控的 AQT 30 分钟模拟策略。新训练模型仅观察，自动开单默认关闭。请使用 `bash deploy/guard/deploy.sh`，下方为原版部署说明。

弧线模拟盘使用虚拟 USDT 模拟 BTC 和 ETH 事件合约交易。网页管理台、Android 和 iPhone 网页端可以登录同一个账户并共享模拟账本。本分支收录模拟交易、移动端、回测和部署模板。

## V7 主从集群

管理台的「主从集群」页展示已注册节点的在线状态、最近心跳、运行时间和版本。子节点首次上报后自动加入，离线后可从列表移除。主服务独立运行时可将 `ARC_CLUSTER_TOKEN` 留空。

本分支将 Master 7 和 Worker 7 适配为模拟盘监控版。模拟交易和策略在主服务运行，子节点只上报运行状态。详见 [Linux 部署与运维](../arc_linux.md) 和 [子节点说明](../event-paper-worker/README.md)。

## 本地运行

需要 Docker 和 Docker Compose。从本目录复制配置，然后在 `.env` 中为新的模拟账本设置唯一的 `ARC_INITIAL_PASSWORD`。首次启动后，用账户 `admin` 和所设密码登录。已有账本保留自己的密码。

```bash
cp .env.example .env
bash deploy.sh
```

- [网页管理台](http://127.0.0.1:8000/admin/)用于查看行情、订单、策略、新闻和研究报告。
- [iPhone 网页端](http://127.0.0.1:8000/ios/)可在本机预览。要在 iPhone 上安装，使用自己部署的 HTTPS 地址，在 Safari 中选「分享」→「添加到主屏幕」。
- Android 源码在 `android/`。在 `app` 和 `eventui` 的 `src/main/res/values/server.xml` 中，把示例地址改成自己的 HTTPS 模拟 API 入口。Android 使用系统信任的证书。可通过 Android Studio 构建，或在 `android/` 下运行 `./gradlew :eventui:assembleDebug`。

Docker 默认只向本机开放端口。Linux 服务和 HTTPS 反向代理模板在 `ops/`，Windows 部署模板在 `windows/`。使用模板部署前，按实际环境替换示例域名和地址，并配置证书及首次启动口令。需要对外提供网页时，设置 `ARC_ADMIN_ORIGIN` 和 `ARC_IOS_ORIGIN` 为实际 HTTPS 来源，并关闭 `ARC_ALLOW_HTTP` 和 `ARC_TRUST_DYNAMIC_ORIGIN`。

## 账户与自动开单

新账户的起始余额为 1,000,000 USDT，所有策略与手动单默认每笔 20 USDT。Guard 精简主服仅允许每笔 20 USDT 的 AQT 模拟单。旧订单保持原金额，普通版已保存的自定义金额继续生效。开仓时扣减可用余额，到期后由服务端一次性结算。

服务器在每个整点、半点读取 288 根已收盘的 BTC 指数五分钟线，按过去一天的走势选取在本地训练并冻结的规则和参数。规则触发后开立 30 分钟事件合约。重大新闻有独立的入场时机，合约同样持有 30 分钟。两类单共用账户开关、每仓金额及北京时间每日总上限。信号不足时可以全天空仓。暂停期间仍会采集行情和公告，重新启用后从新机会开始判断。研究配置和回测结果见[策略库研究结论](research/library30/研究结论.md)。

## 行情与历史

首页可切换币种、K 线周期，长按查看当根行情。买涨、买跌提交后可查看待入场及当前持仓。历史记录按入场时间筛选，在服务器按同一筛选条件统计笔数、胜负、平局、作废与净盈亏，再对明细分页。胜率按胜单数除以胜单和负单总数计算。

服务端读取 BTC/ETH 逐秒指数，用受理约一秒后目标秒的报价作为开仓价，以期满目标秒的报价比较涨跌。平局退款。当前模拟支付率为 BTC 85.3%、ETH 85.0%。若目标秒缺价且 15 秒等待窗口内仍无记录，本系统将该笔作废并退回模拟本金。此处属于模拟盘自己的缺价规则。

## 网页管理台与回测数据

管理台可切换品种、查看行情和盈亏、配置自动开单，并逐笔撤销手动模拟订单。待入场和持仓单撤销时退回本金，已平仓单撤销时冲回盈亏。新闻页保留公告、判定依据和对应模拟订单的统计。

[策略库研究结论](research/library30/研究结论.md)和模型源码随库提供。逐笔回测查询需要自行生成或配置研究 SQLite 文件。可用 `python research/library30/export_orders.py --help` 查看生成参数。运行产生的账本、本地 Android SDK 设置和签名材料保留在部署机器上。

## 策略研究与前瞻观察

策略页展示原规则库、分市况七因子配权和三种主要入场方式。历史回放每仓 250 U，使用入场和到期的 BTC 分钟开盘价。七个滚动区间在一条连续时间线上计算，持仓可以跨年。实际运行中，六个观察组独立维护持仓，使用从信号计算完成到模拟受理的时间以及 HiBT 目标秒报价。其结果单独记账。旧 Logistic＋GBM 仅显示参考信号，原微信通知程序 `ecq.service` 已停用。[择时检验口径](research/adaptive30/timing_protocol.md)

| 服务 | 调度及数据 |
|---|---|
| `arc-paper-consensus.timer` | 每分钟运行一次轻量进程。双模型使用原 60 个因子和原权重，有效期沿用原模型的 35 天。BTC 择时每根 M5 收盘后比较原规则库和七因子；每半小时另存完整权重快照。状态与研究账本在 `/var/lib/arc-paper-consensus/`。 |
| `arc-paper-index-archive.timer` | 每五分钟把交易账本中尚可读取的 BTC、ETH 每秒首条指数报价归入 `/var/lib/arc-paper-history/hibt-seconds.sqlite`。按币种与秒去重，价格保留原始精度，缺失秒留空。 |
| `arc-paper-daily-report.timer` | 北京时间 23:00 向配置的企业微信机器人发送 BTC、ETH 的已收盘指数走势、当日已结算盈亏和过去 24 小时盈亏。凭证由服务器的 `/etc/arc-paper/daily-report.env` 提供；用 `daily_market_report.py --dry-run` 可以预览上一期。 |
