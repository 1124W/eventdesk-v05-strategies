"""Reproducible fixed-rule replay. Writes evidence; never touches production."""
import hashlib
import html
import json
import math
import shutil
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import strategy

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = ROOT / "outputs/sr_volume_reclaim_20261130"
SOURCE = ROOT / "outputs/binance_history_followup_20261128/BTCUSDT-spot-1m-verified.csv.gz"
M, DAY = 60_000, 86_400_000
P = json.loads((HERE/"protocol.json").read_text(encoding="utf8"))
PARAMS = P["parameters"]
PERIOD = P["periods_beijing"]


def millis(s):
    return int(pd.Timestamp(s).timestamp()*1000)


START, END = millis(PERIOD["all_start"]), millis(PERIOD["end_exclusive"])
PUB = millis(PERIOD["publication_replay_start"])
DEV_END, VAL_END = millis(PERIOD["development_end"]), millis(PERIOD["validation_end"])


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda:f.read(8*1024*1024), b""):
            h.update(chunk)
    return h.hexdigest()


def bj(ms):
    return pd.Timestamp(ms, unit="ms", tz="UTC").tz_convert("Asia/Shanghai").isoformat()


def wilson(w, n):
    if n == 0:
        return None
    z = 1.959963984540054
    p = w/n
    mid = (p+z*z/(2*n))/(1+z*z/n)
    delta = z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/(1+z*z/n)
    return [mid-delta, mid+delta]


def metrics(trades, start, end):
    if len(trades):
        w = int((trades.outcome == "win").sum())
        l = int((trades.outcome == "loss").sum())
        tie = int((trades.outcome == "tie").sum())
        unknown = int((trades.outcome == "unknown").sum())
        money = trades.pnl_cents.fillna(0).to_numpy(dtype=np.int64)
        curve = np.r_[0, np.cumsum(money)]
        dd = int((np.maximum.accumulate(curve)-curve).max())
        longest = run = 0
        for x in trades.outcome:
            run = run+1 if x == "loss" else 0
            longest = max(longest, run)
        ups = int((trades.direction == "up").sum())
    else:
        w = l = tie = unknown = dd = longest = ups = 0
        money = np.array([], dtype=np.int64)
    decisive = w+l
    return {"orders": len(trades), "wins": w, "losses": l, "ties": tie,
            "unknown": unknown, "up": ups, "down": len(trades)-ups,
            "win_rate": w/decisive if decisive else None,
            "wilson95_descriptive": wilson(w, decisive),
            "net_u": float(money.sum())/100, "max_drawdown_u": dd/100,
            "max_loss_streak": longest,
            "daily_orders": len(trades)/((end-start)/DAY),
            "return_on_settled_stakes": float(money.sum())/(25000*(w+l+tie)) if w+l+tie else None,
            "break_even_bonus": l/w if w else None,
            "payout_sensitivity_u": {str(b): round(250*(w*b-l), 2) for b in P["capital"]["bonus_sensitivity"]}}


def macro_labels(minutes):
    # Need every minute in a UTC day for its daily bar to be eligible.
    t = minutes.open_time_ms.to_numpy()
    group = t//DAY
    daily = pd.DataFrame({"day": group, "close": minutes.close}).groupby("day").agg(
        close=("close", "last"), count=("close", "size"))
    daily = daily.reindex(np.arange(group[0], group[-1]+1))
    daily.loc[daily["count"] != 1440, "close"] = np.nan
    prev = daily.close.shift(1)
    avg = prev.rolling(200, min_periods=200).mean()
    labels = np.full(len(daily), "unknown", dtype=object)
    known = avg.notna().to_numpy()
    labels[known] = "transition"
    labels[(prev > 1.05*avg).to_numpy()] = "bull"
    labels[(prev < .95*avg).to_numpy()] = "bear"
    return dict(zip(map(int, daily.index), labels))


def replay(f, side, minutes, labels, horizon, lag=0):
    d = f.decision_ms.to_numpy()
    eligible = np.flatnonzero((side != 0) & (d >= START) & (d+(horizon+lag)*M < END))
    chosen, blocked = [], 0
    available = -1
    for i in eligible:
        if d[i] < available:
            blocked += 1
            continue
        chosen.append(i)
        available = d[i]+(horizon+lag)*M
    chosen = np.array(chosen, dtype=np.int64)
    entry = d[chosen]+lag*M
    expiry = entry+horizon*M
    t, price = minutes.open_time_ms.to_numpy(), minutes.open.to_numpy()
    entry_ix, exit_ix = np.searchsorted(t, entry), np.searchsorted(t, expiry)
    assert np.all(entry_ix < len(t)) and np.all(exit_ix < len(t))
    entry_exists, exit_exists = t[entry_ix] == entry, t[exit_ix] == expiry
    path_known = entry_exists & exit_exists & (exit_ix-entry_ix == horizon)
    ep = np.where(entry_exists, price[entry_ix], np.nan)
    xp = np.where(exit_exists, price[exit_ix], np.nan)
    change = np.sign(xp-ep)
    outcomes = np.full(len(chosen), "unknown", dtype=object)
    outcomes[path_known & (change == 0)] = "tie"
    outcomes[path_known & (change == side[chosen])] = "win"
    outcomes[path_known & (change != side[chosen]) & (change != 0)] = "loss"
    pnl = np.select([outcomes == "win", outcomes == "loss", outcomes == "tie"],
                    [21325, -25000, 0], default=np.nan)
    results = pd.DataFrame({"signal_open_ms": f.t.to_numpy()[chosen],
        "decision_ms": d[chosen], "entry_ms": entry, "expiry_ms": expiry,
        "direction": np.where(side[chosen] == 1, "up", "down"),
        "entry_price": ep, "expiry_price": xp, "outcome": outcomes,
        "pnl_cents": pnl, "pnl_u": pnl/100, "stake_u": 250,
        "horizon_minutes": horizon, "execution_lag_minutes": lag,
        "macro_regime": [labels.get(int(x//DAY), "unknown") for x in entry],
        "path_complete": path_known})
    for column in ("support", "resistance", "atr", "volume_ratio", "body_fraction", "upper_wick", "lower_wick"):
        results[column] = f[column].to_numpy()[chosen]
    for column in ("signal_open_ms", "decision_ms", "entry_ms", "expiry_ms"):
        results[column.replace("_ms", "_beijing")] = [bj(x) for x in results[column]]
    if len(results) > 1:
        assert np.all(results.decision_ms.to_numpy()[1:] >= results.expiry_ms.to_numpy()[:-1])
    return results, {"eligible_signals": len(eligible), "blocked_by_position": blocked,
                     "admitted": len(chosen), "end_excluded_signals": int(((side != 0) & (d >= START)
                       & (d < END) & (d+(horizon+lag)*M >= END)).sum())}


def same_time_comparators(trades):
    known = trades.path_complete.to_numpy()
    change = np.sign(trades.expiry_price.to_numpy()-trades.entry_price.to_numpy())
    out = {}
    for name, sign in (("always_long", 1), ("always_short", -1)):
        w = int((known & (change == sign)).sum())
        l = int((known & (change == -sign)).sum())
        out[name] = {"wins": w, "losses": l, "win_rate": w/(w+l) if w+l else None,
                     "net_u": (21325*w-25000*l)/100}
    return out


def week_bootstrap(trades, start, end):
    # Include zero-trade calendar weeks. Resample joint win/loss counts as clusters.
    epoch_monday = millis("1970-01-05T00:00:00+08:00")
    a, b = (start-epoch_monday)//(7*DAY), (end-1-epoch_monday)//(7*DAY)
    weeks = np.arange(a, b+1)
    group = (trades.entry_ms.to_numpy()-epoch_monday)//(7*DAY)-a
    counts = np.zeros((len(weeks), 2), dtype=np.int64)
    for j, kind in enumerate(("win", "loss")):
        np.add.at(counts[:, j], group, (trades.outcome == kind).astype(int))
    draws = np.random.default_rng(20261130).integers(0, len(weeks), size=(2000, len(weeks)))
    samples = counts[draws].sum(axis=1)
    denom = samples.sum(axis=1)
    valid = denom > 0
    rates = samples[valid, 0]/denom[valid]
    profits = (21325*samples[:, 0]-25000*samples[:, 1])/100
    return {"calendar_weeks": len(weeks), "draws": 2000, "seed": 20261130,
            "win_rate_percentile95": list(map(float, np.quantile(rates, [.025, .975]))) if len(rates) else None,
            "net_u_percentile95": list(map(float, np.quantile(profits, [.025, .975]))),
            "positive_net_fraction": float((profits > 0).mean())}


def panels(trades):
    windows = {"development_2018_2019": (START, DEV_END),
        "validation_2020_2022": (DEV_END, VAL_END),
        "late_2023_onward": (VAL_END, END),
        "publication_after": (PUB, END),
        "november_2026": (millis("2026-11-01T00:00:00+08:00"), END)}
    result = {"all": metrics(trades, START, END), "periods": {}, "years": {}, "regimes": {},
              "same_times_comparators": same_time_comparators(trades)}
    for name, (a, b) in windows.items():
        subset = trades[(trades.entry_ms >= a) & (trades.entry_ms < b)]
        result["periods"][name] = {"start": bj(a), "end_exclusive": bj(b), **metrics(subset, a, b)}
        if name == "publication_after":
            result["publication_week_cluster_bootstrap"] = week_bootstrap(subset, a, b)
            result["publication_comparators"] = same_time_comparators(subset)
    for year in range(2018, 2027):
        a, b = millis(f"{year}-01-01T00:00:00+08:00"), min(END, millis(f"{year+1}-01-01T00:00:00+08:00"))
        result["years"][str(year)] = metrics(trades[(trades.entry_ms >= a) & (trades.entry_ms < b)], a, b)
    for state in ("bull", "bear", "transition", "unknown"):
        result["regimes"][state] = metrics(trades[trades.macro_regime == state], START, END)
        result["regimes"][state]["daily_orders"] = None  # Regime exposure days are not measured here.
    return result


def check_invariants(minutes, bars, f, side):
    # Causality: append future values must never revise a prefix signal/feature.
    checks = []
    for size in (300, 5001, len(bars)-100):
        prefix = strategy.features(bars.iloc[:size], PARAMS)
        signs, _ = strategy.evaluate(prefix, PARAMS)
        assert np.array_equal(side[:size], signs)
        for c in ("support", "resistance", "atr", "volume_ratio"):
            assert np.allclose(f[c].to_numpy()[:size], prefix[c], equal_nan=True)
        checks.append(size)
    # Exact M3 aggregation and historical reference values at deterministic examples.
    candidates = np.flatnonzero(side != 0)
    sampled = candidates[np.linspace(0, len(candidates)-1, min(60, len(candidates))).astype(int)]
    t = minutes.open_time_ms.to_numpy()
    for i in sampled:
        past = bars.iloc[i-60:i]
        assert np.isclose(f.resistance.iloc[i], past.h.max())
        assert np.isclose(f.support.iloc[i], past.l.min())
        assert np.isclose(f.volume_ratio.iloc[i], bars.v.iloc[i]/bars.v.iloc[i-5:i].mean())
        k = np.searchsorted(t, bars.t.iloc[i])
        source = minutes.iloc[k:k+3]
        assert np.array_equal(source.open_time_ms.to_numpy(), np.arange(bars.t.iloc[i], bars.t.iloc[i]+3*M, M))
        assert np.isclose(bars.v.iloc[i], source.volume.sum())
    # Inject a missing minute: the corresponding M3 must not survive.
    small = minutes.iloc[:100].copy()
    drop_t = small.open_time_ms.iloc[10]
    incomplete_bar = drop_t//(3*M)*(3*M)
    damaged = strategy.aggregate_m3(small.drop(small.index[10]))
    assert incomplete_bar not in set(damaged.t)
    return {"prefix_sizes_equal": checks, "feature_samples_checked": len(sampled),
            "incomplete_m3_removed": True, "single_position_assertions": True}


def write_csv(df, path):
    df.to_csv(path, index=False, encoding="utf-8-sig", float_format="%.15g")


def report(result):
    esc = html.escape
    labels = {"development_2018_2019":"早段 2018–2019（未选参）", "validation_2020_2022":"中段 2020–2022（未选参）",
        "late_2023_onward":"后段 2023 至截止", "publication_after":"发布后 2026-08-27 至截止", "november_2026":"2026年11月 至截止",
        "bull":"牛市", "bear":"熊市", "transition":"过渡期", "unknown":"市况未知",
        "always_long":"同一时点始终买涨", "always_short":"同一时点始终买跌",
        "history_ready":"回看完整，量价有效", "channel":"通道宽度合格", "candle":"波幅、实体合格",
        "volume":"放量合格", "location_shape":"关键位+形态+收盘确认", "clock":"避开整半点后信号数", "all_m3_decisions":"期间全部完整M3决策"}
    config_labels = {"baseline":"基线", "lag1":"晚1分钟成交", "level30":"关键位回看30根", "level120":"关键位回看120根",
        "volume125":"放量阈值1.25倍", "volume175":"放量阈值1.75倍", "node_exact_only":"仅排除00/30分", "no_node_filter":"取消整半点过滤"}
    for name in result["models"]:
        base, h = name.rsplit("_", 1)
        labels[name] = config_labels[base]+" · "+h.replace("m", "分钟")
    def num(v):
        return "—" if v is None else f"{v:,.2f}"
    def rate(v):
        return "—" if v is None else f"{100*v:.2f}%"
    def rows(mapping):
        return "".join(f"<tr><td>{esc(labels.get(k,k))}</td><td>{v['orders']:,}</td><td>{v['wins']}/{v['losses']}/{v['ties']}</td><td>{v['unknown']}</td><td>{rate(v['win_rate'])}</td><td>{num(v['net_u'])}</td><td>{num(v['max_drawdown_u'])}</td></tr>" for k,v in mapping.items())
    def table(mapping):
        return "<table><thead><tr><th>分组</th><th>订单</th><th>胜/负/平</th><th>缺价</th><th>胜率</th><th>盈亏 U</th><th>回撤 U</th></tr></thead><tbody>"+rows(mapping)+"</tbody></table>"
    summaries = {f"基线{h}分钟":result["models"][f"baseline_{h}m"]["all"] for h in (10,30)}
    publication = {f"基线{h}分钟":result["models"][f"baseline_{h}m"]["periods"]["publication_after"] for h in (10,30)}
    parts = ["<!doctype html><html lang='zh-CN'><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>",
      "<title>关键位放量反转策略：数字化与历史回测</title><style>body{font:16px/1.7 system-ui,'Microsoft YaHei',sans-serif;color:#17273c;background:#f2f5f8;margin:0}main{max-width:1140px;margin:32px auto;padding:32px;background:white;border-radius:16px}h1,h2,h3{line-height:1.4}h2{margin-top:36px}table{border-collapse:collapse;width:100%;font-size:14px;margin:16px 0;display:block;overflow:auto}th,td{text-align:right;padding:9px 14px;border-bottom:1px solid #dce3eb;white-space:nowrap}th:first-child,td:first-child{text-align:left}th{background:#eaf0f6}a{color:#1560b2}.callout{padding:18px;background:#f0f5fb;border-left:4px solid #3267a8}code{font-size:14px}small{color:#536277}</style><main>",
      "<h1>关键位放量反转 · M3 收盘确认</h1><p>研究日期：2026-11-30。素材：币安广场“酷酷的腾事件的神”，2026-08-26 20:40 北京时间截图。基线及敏感性在首次计算收益前写入 protocol.json；未按历史收益选最高参数。</p>",
      "<div class='callout'>这是对自然语言的一种可计算解释，无法还原作者的主观画线或实际胜率。主测原文的10分钟事件合约，30分钟为对照。研究结果没有部署到自动开单系统。</div>",
      "<h2>研究判断</h2><p><strong>当前数字化版本未通过稳定盈利验证。</strong>10分钟基线长期亏损，胜率52.93%，低于85.3%净奖金所需的53.97%盈亏平衡线。30分钟长期虽盈利，但2023年以来累计亏损17,301 U，2024、2025年均为负，历史总盈利主要来自较早年份。发布后两种期限都未盈利，不能据长期总收益上线。</p>",
      "<p>10分钟基线日均约1.99单；30分钟约1.93单，不属于高频模型。晚1分钟成交的10分钟版本发布后179单胜率55.87%、盈利1,575 U，但全历史仍亏29,692.25 U，暂不能据近期小样本确认延迟有稳定优势。整半点过滤在本次固定代理规则中也未展示稳定改善；全部预设对照在下方保留。</p>",
      "<h2>数字化规则</h2><table><tr><th>原话</th><th>本次模型定义（数值均由我们拟定）</th></tr>",
      "<tr><td>关键压力/支撑</td><td>此前60根完整M3最高价R、最低价S；当前K线不参与</td></tr>",
      "<tr><td>位置到、收盘确认</td><td>做多：低点≤S+0.15ATR，收盘&gt;S且仍在通道下35%；做空完全镜像</td></tr>",
      "<tr><td>长影线/大实体</td><td>反转侧影线≥全幅40%且≥实体1.5倍；或方向实体≥全幅60%且≥0.8ATR</td></tr>",
      "<tr><td>量明显放大</td><td>当前BTC成交量≥此前5根M3均量1.5倍</td></tr>",
      "<tr><td>插针、磨盘、中间位不做</td><td>实体占幅≥15%，全幅0.8–3ATR，通道宽≥4ATR；收盘限两侧35%</td></tr>",
      "<tr><td>整点/半小时少做</td><td>入场检查点距00/30分钟须&gt;3分钟；排除00/03/27/30/33/57</td></tr>",
      "<tr><td>收完再下单</td><td>M3收盘后，用同刻M1开盘价入场，到期用入场后10/30分钟M1开盘价</td></tr></table>",
      "<p>ATR为此前14根M3真实波幅的算术均值；成交量比较与ATR均排除当前K线。当前与回看窗口的每根M1必须连续；缺失行情不补造，订单路径缺失标unknown且仍占仓。只持一仓，每仓250 U，不复投，到期同刻可重新入场。</p>",
      "<h2>全历史基线</h2><p>北京时间2018-01-01 00:00 至2026-11-28 08:00（结束不含）。胜率=胜/(胜+负)；胜单净奖金假设85.3%即+213.25 U，负单−250 U，平退本金。不是已核实的10分钟实际奖金。</p>", table(summaries),
      "<h2>素材发布后的历史回放</h2><p>北京时间2026-08-27 00:00 至2026-11-28 08:00。这是本次事后制定规则的历史回放，不能称真实前瞻或独立实盘样本。</p>",table(publication)]
    for h in (10,30):
        group = result["models"][f"baseline_{h}m"]
        bt = group["publication_week_cluster_bootstrap"]
        interval = bt["win_rate_percentile95"]
        parts += [f"<h2>{h}分钟：时间稳定性与牛熊分组</h2>",
          table(group["periods"]), table(group["years"]), table(group["regimes"]),
          f"<p>发布后按{bt['calendar_weeks']}个自然周聚类，固定种子抽样2,000次（保留无单周和首尾不满周），胜率95%百分位区间：{rate(interval[0]) if interval else '—'}–{rate(interval[1]) if interval else '—'}；对应盈亏区间{num(bt['net_u_percentile95'][0])}至{num(bt['net_u_percentile95'][1])} U。此区间描述样本不确定性，不是未来收益承诺。牛熊分组只用于分析，不参与开单决策；此前连续200个完整UTC日收盘均线，上下5%区分牛熊，中间为过渡期。由于严格的完整日要求，超过一半订单市况未知；牛熊子集不能代表全部历史，也未据其盈利改成只做某个市况。</p>"]
        payout_rows = {key: value for key,value in group["periods"]["publication_after"]["payout_sensitivity_u"].items()}
        parts += ["<h3>发布后奖金敏感性</h3><table><tr><th>胜单净奖金率</th><th>盈亏平衡胜率</th><th>实际历史盈亏 U</th></tr>"+
          "".join(f"<tr><td>{100*float(k):.1f}%</td><td>{100/(1+float(k)):.2f}%</td><td>{num(v)}</td></tr>" for k,v in payout_rows.items())+"</table>"]
        parts += ["<h3>同一开仓时点的方向对照</h3><table><tr><th>方向规则</th><th>胜率</th><th>发布后盈亏 U</th></tr>"+
          "".join(f"<tr><td>{esc(labels.get(k,k))}</td><td>{rate(v['win_rate'])}</td><td>{num(v['net_u'])}</td></tr>" for k,v in group["publication_comparators"].items())+"</table>"]
    parts += ["<h2>预先列出的敏感性：全部公布，不据此选参</h2>",
      "<h3>全历史</h3>", table({k:v["all"] for k,v in result["models"].items()}),
      "<h3>素材发布后</h3>",
      table({k:v["periods"]["publication_after"] for k,v in result["models"].items()}),
      "<h2>信号筛选与开仓限制</h2><p>下表每行是在上一步基础上继续筛选的剩余数；不同到期时间使用同一信号，持仓占用导致实际订单数不同。</p><table><tr><th>累计通过阶段</th><th>历史决策数</th></tr>"+
      "".join(f"<tr><td>{esc(labels.get(k,k))}</td><td>{v:,}</td></tr>" for k,v in result["baseline_funnel"].items())+"</table>",
      "<p>基线开仓限制：<code>"+esc(json.dumps(result["models"]["baseline_10m"]["admission"], ensure_ascii=False))+"</code></p>",
      "<h2>数据与适用边界</h2><ul><li>币安现货BTCUSDT真实成交量和分钟价格代理，源文件4,872,733根，缺口8,627分钟，重复0。并非HiBT实际秒级成交/结算数据，不能把结果直接当目标平台胜率。本次范围为BTC，未计算ETH。</li>"
      "<li>回放起点2018年；此前数据只作预热/均线。数据末根北京时间2026-11-28 07:59，没有推测28日之后行情。</li>"
      "<li>M3总量无法证明量发生在冲高回落时；全幅/实体过滤也不能精确复现秒级快速插针。滚动高低点不能代替作者全部主观判断。</li>"
      "<li>即刻M1开盘代理假定零信号计算/网络时延；额外公布晚1分钟成交且从成交时起持有完整到期时长的压力测试。等待这1分钟期间也预留仓位，不接受其他信号。</li>"
      "<li>盈亏只计算已知订单，缺价不假设赚亏；回撤从零收益曲线累计，未计平台费用/额度/延迟等执行影响。出现缺价时最长连亏只是已知结果下限。没有将历史回放写入主账户账本。</li>"
      "<li>按时间展示早段2018–2019、中段2020–2022、后段2023以后。所有数值参数是2026-11-30事后建立，本次未训练或收益选参，因此不把回放包装成已验证的AI最优模型。</li></ul>",
      "<h2>核验与复算文件</h2><p>独立复核4组主CSV共25,479笔订单的原始入场/到期价、路径完整性、胜负、汇总和单仓间隔；另抽26个信号，用Decimal独立计算M3、关键位、ATR、量比和入场规则，未发现不一致。前缀截断信号一致性和缺分钟聚合检查也通过。</p><ul><li><a href='results.json'>全部分组统计与参数/代码哈希</a></li><li><a href='protocol.json'>首次回测前冻结的规则</a></li><li><a href='verification.json'>独立核验记录与逐笔文件哈希</a></li><li><a href='signals.csv.gz'>基线全部有效信号及特征（压缩CSV）</a></li><li><a href='source_strategy.png'>原始策略截图</a></li>"]
    for k in result["trade_files"]:
        parts += [f"<li><a href='{esc(k)}'>{esc(k)}</a></li>"]
    parts += ["</ul><small>代码位置：event-paper/research/volume_reclaim_20261130；运行 python backtest.py 可复算。完整源行情哈希及代码哈希见results.json。</small></main></html>"]
    (OUT/"策略数字化与回测报告.html").write_text("\n".join(parts), encoding="utf8")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    print("Loading verified source M1 with actual volume...", flush=True)
    actual_hash = sha(SOURCE)
    assert actual_hash == "d06fe12c8c1798642ecbdbd20d1d4ecf023e69b43b492763ac731fa3aca3e2f1"
    minutes = pd.read_csv(SOURCE, usecols=["open_time_ms","open","high","low","close","volume"])
    bars = strategy.aggregate_m3(minutes)
    labels = macro_labels(minutes)
    print(f"Loaded {len(minutes):,} M1; {len(bars):,} complete M3", flush=True)
    f = strategy.features(bars, PARAMS)
    side, stages = strategy.evaluate(f, PARAMS)
    checks = check_invariants(minutes, bars, f, side)
    keep = (f.decision_ms >= START) & (f.decision_ms < END)
    funnel = {"all_m3_decisions": int(keep.sum()), **{k:int((v & keep).sum()) for k,v in stages.items()}}
    good = (side != 0) & keep
    signals = f.loc[good, ["t","decision_ms","o","h","l","c","v","support","resistance","atr","volume_ratio","body_fraction"]].copy()
    signals["direction"] = np.where(side[good] == 1,"up","down")
    signals.to_csv(OUT/"signals.csv.gz", index=False, float_format="%.10g", compression="gzip")
    result = {"strategy_id": P["strategy_id"], "protocol": P, "data": {
        "source": str(SOURCE), "sha256":actual_hash,"rows":len(minutes),
        "first_beijing":bj(int(minutes.open_time_ms.iloc[0])),"last_beijing":bj(int(minutes.open_time_ms.iloc[-1])),
        "missing_minutes":int(((np.diff(minutes.open_time_ms.to_numpy())//M)-1).sum()),
        "duplicates":int(minutes.open_time_ms.duplicated().sum())},
        "code_hashes":{n:sha(HERE/n) for n in ("protocol.json","strategy.py","backtest.py")},
        "invariant_checks":checks,"baseline_funnel":funnel,"models":{},"trade_files":[]}
    configs = [(f"baseline_{h}m", PARAMS, h, 0) for h in (10,30)]
    configs += [(f"lag1_{h}m", PARAMS, h, 1) for h in (10,30)]
    for name, diff in P["prespecified_comparisons"]["one_at_a_time_variants"].items():
        configs += [(f"{name}_{h}m", {**PARAMS, **diff}, h, 0) for h in (10,30)]
    active_p = PARAMS
    for name, params, horizon, lag in configs:
        if params != active_p:
            f = strategy.features(bars, params)
            side, _ = strategy.evaluate(f, params)
            active_p = params
        trades, admission = replay(f, side, minutes, labels, horizon, lag)
        group = panels(trades)
        group["admission"], group["parameters"] = admission, params
        result["models"][name] = group
        filename = f"orders_{name}.csv"
        write_csv(trades, OUT/filename)
        result["trade_files"].append(filename)
        s = group["all"]
        pub = group["periods"]["publication_after"]
        print(f"{name}: {s['orders']} orders; win={s['win_rate']:.4%}; pnl={s['net_u']:,.2f}; "
              f"publication {pub['orders']} / {pub['win_rate']:.4%} / {pub['net_u']:,.2f}", flush=True)
    shutil.copyfile(HERE/"protocol.json", OUT/"protocol.json")
    (OUT/"results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8")
    report(result)
    print(f"Complete: {OUT}", flush=True)


if __name__ == "__main__":
    main()
