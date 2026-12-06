# 事件合约平台能力审计（第一阶段）

审计日期：2026-12-06。判定规则：只有在该产品**官方接口文档**里找到的能力才标为“已证实”，并附文档地址。第三方文章、SDK、用户帖子不算。缺文档的一律标 **UNVERIFIED**，只用 `execution/mock_exchange.py` 的模拟适配器验收，**未编写任何真实端点**。

## 结论

| 平台 / 产品 | 下单 | API Key 权限 | 查单 | 测试网 | 客户订单号幂等 | 10 分钟周期 |
| --- | --- | --- | --- | --- | --- | --- |
| 币安事件合约（App 内 10m/30m/1h/1d 涨跌） | UNVERIFIED | UNVERIFIED | UNVERIFIED | UNVERIFIED | UNVERIFIED | UNVERIFIED（仅见非官方用户帖） |
| HiBT 事件合约 | UNVERIFIED | UNVERIFIED | UNVERIFIED | UNVERIFIED | UNVERIFIED | UNVERIFIED |

两家事件合约都**没有**找到官方交易接口文档，所以 `execution/` 里只有 `MockExchange`。

## 币安

- 官方文档站 <https://developers.binance.com/> 的产品目录包括现货、U 本位/币本位合约、期权（EAPI）和 Web3 钱包预测市场（`w3w_prediction`）。没有找到 App 内“事件合约”产品的下单、权限或查单文档。
- **不要混淆**：Web3 钱包预测市场是链上订单簿产品，按搜索索引转述，使用钱包地址、wei 计价和 SAS 授权（如 <https://developers.binance.com/docs/w3w_prediction/trading/place-order>）。这与 USDT 计价的 10/30 分钟涨跌事件合约不是同一产品。另外，该页面是需要 JavaScript 的单页应用，从本审计环境请求只得到 HTTP 202 和空正文，**未能直接阅读**，因此也不作为任何已证实项。期权和合约接口同样不是事件合约。
- 10m/30m/1h/1d 周期只在 Binance Square 用户帖中出现，属于非官方来源。
- 待补：币安官方提供的事件合约交易 API 文档或书面答复（端点、所需 Key 权限、按客户订单号查单、重复客户订单号的行为、测试环境）。

## HiBT

- 官方 OpenAPI 文档：<https://apidoc.hibt.co/hibt-openapi-en/llms.txt>（索引），全文 <https://apidoc.hibt.co/hibt-openapi-en/llms-full.txt>，中文全文 <https://apidoc.hibt.co/hibt-openapi-cn/llms-full.txt>。文档只有三部分：现货交易、永续合约交易、现货交易（做市商）。中英文全文都没有事件合约、涨跌预测或 10/30 分钟周期的内容。中文文档里的“事件”一词只出现在永续订单的 `action`（订单事件）和 WebSocket 错误码中。
- 文档里**已证实但不属于事件合约**的能力，仅供参考，执行层不使用：
  - 现货下单 `POST /v1/trade/order`，当前委托 `POST /v1/trade/openOrder`；永续开仓 `POST /v2/order/open`，未完成订单 `GET /v2/order/unFinish`。
  - Key 权限：文档要求每个 API Key 创建时分配权限，错误码含 `220013 No query permissions`、`220014 No trading permissions`。没有事件合约权限。
  - 客户订单号：现货与做市商的订单响应含 `clOrdId`（Customer Custom Order ID）。没有说明重复客户订单号会被拒。
- 公共行情（与桌面七因子取数相关）：现货 K 线 `POST /v1/market/kline`（无需鉴权，5 次/秒）；永续 K 线 `GET /v2/market/candle`；永续指数价格 `GET /v2/market/index`。文档没有字面叫“指数 K 线”的端点。
- 待补：HiBT 事件合约的官方交易 API 文档（下单、权限、按客户订单号查单、幂等、测试环境）。

## 对执行层的影响

- `OrderExecutor` 的 `max_submit_attempts` 默认为 1：平台确认无此单后也不重发。只有某平台官方文档保证“客户订单号唯一、重复号被拒”后，才可以为该平台调大。
- `not_found_grace_ms`（查无此单后的可见延迟窗口）默认 2000 ms，要按平台文档或实测调整。
- 拿到官方文档后，新增的真实适配器须实现 `execution/adapters.py` 的 `ExchangeAdapter`，并把平台状态映射到 `open/settled/cancelled/rejected`。
