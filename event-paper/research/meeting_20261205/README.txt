12月5日会议策略研究

研究目标
把会议中反转在单边行情中失效、每分钟检查、BTC与ETH独立研究、训练测试分离的讨论转成可重复实验。
会议时间点、明确假设和全部规则见 protocol.json；先冻结协议，再生成预测和统计结果。

原始指标
在用户下载目录找到 Tradingview-MFPI.txt，已按哈希复制到研究输出的 inputs/Tradingview-MFPI.pine。
原文件是53列输入、4个固定线性概率模型。原训练来源未知，不把其历史收益称为样本外收益。
没有凭图形中的前向弧线推断未来价格；实盘柱内闪动信号改为收盘后判断。
EMA/RMA等实现经过因果与独立公式检查，仍缺TradingView导出值，不能认证逐值完全一致。

入口
python -m unittest discover -s event-paper/research/meeting_20261205 -p test_causality.py -v
python -B event-paper/research/meeting_20261205/run_study.py prepare
python -B event-paper/research/meeting_20261205/run_study.py train
python -B event-paper/research/meeting_20261205/run_study.py evaluate
python -B event-paper/research/meeting_20261205/audit_study.py
python -B event-paper/research/meeting_20261205/build_report.py

研究程序使用本地已有的 outputs/threshold_research_20261201/_ml_deps，不改变全局Python依赖。
修改规则时另建研究版本；准备阶段会核对冻结协议，拒绝覆盖为不同参数。
不要覆盖原始输入、旧研究结果和生产模型。完整数据源路径写在协议中。

输出
outputs/meeting_strategy_20261205/12月5日会议策略研究.html
outputs/meeting_strategy_20261205/orders.csv
outputs/meeting_strategy_20261205/results.json
outputs/meeting_strategy_20261205/folds.json
outputs/meeting_strategy_20261205/models/
outputs/meeting_strategy_20261205/audit.json

统计边界
共同对照期为北京时间2026-08-01至2026-12-01，结束不含。
BTC另做2020年起原参数历史重放；ETH较长重放仅从2026-06起。
每仓250U，10分钟净奖金80%，30分钟85%，平局退本金。价格为币安现货分钟开盘价代理。
delay0与delay1分别执行，均以实际入场加10/30分钟到期；不是强行匹配同一组订单。
每个run_id是独立实验。CSV包含共同期和较长历史的重复对照，不得全表累计成账户盈利。
小样本、零订单、缺价和未通过的比较都保留。缺价不插值，盈亏保留NULL。
月报按入场月份归属；全期收益曲线按实际结算时间累计。

本轮结论
预设的MFPI过滤主试验没有整体超过原参数；ETH30分钟独立森林值得继续观察，但订单集中，仍需前瞻验证。
未将本轮模型连接到生产开单、真实交易账户或服务器自动策略。
