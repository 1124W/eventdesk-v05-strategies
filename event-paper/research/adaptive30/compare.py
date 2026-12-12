"""Fit exclusively on Binance, then transfer the locked artifact to the pinned HiBT snapshot."""
import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE.parent / "library30"))
import backtest as bt
from strategies30 import adaptive30 as adaptive
import numpy as np

IDS = tuple(adaptive.CANDIDATES)
SOURCES = {
    "trend": ("双均线趋势", "https://github.com/QuantConnect/Lean/blob/master/Algorithm.CSharp/MovingAverageCrossAlgorithm.cs"),
    "breakout": ("价格通道突破", "https://www.backtrader.com/recipes/indicators/donchian/donchian/"),
    "reversion": ("价格偏离均值回归", "https://github.com/freqtrade/freqtrade-strategies/blob/main/user_data/strategies/berlinguyinca/BbandRsi.py"),
    "momentum": ("波动调整时间序列动量", "https://www.aqr.com/insights/research/journal-article/time-series-momentum"),
    "williams_reentry": ("Williams %R 退出极值", "https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/williams-r"),
    "keltner_break": ("Keltner 波动通道突破", "https://www.tradingview.com/support/solutions/43000644929/"),
    "wick_reversal": ("长影线反转", "https://workplace.schwab.com/story/ways-traders-spot-rallys-potential-end"),
}
RESULT = HERE / "comparison.json"
PROTOCOL = HERE / "protocol.md"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def metrics(data, sides):
    def summarize(mask):
        t, y, s = data["t"][mask], data["y"][mask], sides[mask]
        return dict(opportunities=len(t), flat=int(np.count_nonzero(s == 0)), **bt.io.summarize(t, y, s))
    return dict(all=summarize(slice(None)), regimes={
        name: summarize(data["r"] == i) for i, name in enumerate(bt.lib.REGIMES)
    })


def compare_market(start, end, part, sides, baseline):
    return dict(start=bt.io.old.iso(start), end_exclusive=bt.io.old.iso(end), start_ms=start, end_exclusive_ms=end,
                opportunities=len(part["t"]), selected=metrics(part, sides), prior_policy=metrics(part, baseline),
                cash=metrics(part, np.zeros_like(sides)))


def candidate_profiles(data):
    return {name: metrics(data, data["s"][:, i]) for i, name in enumerate(IDS)}


def fit(spot):
    old_study = read(bt.HERE / "spot_results.json")
    old_model = bt.lib.load_model()
    fingerprint = bt.io.sha(spot)
    if old_model["source_sha256"] != fingerprint:
        raise ValueError("Expected the archive used by the baseline")
    data = bt.prepare(spot, get_facts=adaptive.facts, ids=IDS)
    folds, parts, choices, baselines = [], [], [], []
    for old_fold in old_study["folds"]:
        start, end = (bt.millis(old_fold[k]) for k in ("start", "end"))
        model, _ = bt.select(data, start, candidates=adaptive.CANDIDATES, version=adaptive.VERSION)
        test = bt.period(data, start, end)
        chosen = bt.policy(test, model, ids=IDS)
        baseline = bt.policy(test, old_fold["model"], ids=IDS)
        result = compare_market(start, end, test, chosen, baseline)
        if result["prior_policy"]["all"]["net_u"] != old_fold["test"]["all"]["model"]["net_u"]:
            raise ValueError("Prior annual results did not reconcile")
        folds.append({**result, "regime_policy": model["regimes"]})
        parts.append(test)
        choices.append(chosen)
        baselines.append(baseline)
    pooled = {k: np.concatenate([p[k] for p in parts]) for k in data}
    summary = compare_market(folds[0]["start_ms"], folds[-1]["end_exclusive_ms"], pooled,
                             np.concatenate(choices), np.concatenate(baselines))
    final, evidence = bt.select(data, bt.BOUNDARY, candidates=adaptive.CANDIDATES, version=adaptive.VERSION)
    final.update(source_sha256=fingerprint, protocol_sha256=bt.io.sha(PROTOCOL))
    bt.io.write(adaptive.MODEL_PATH, adaptive.validate_model(final))
    candidates = []
    profiles = candidate_profiles(pooled)
    for name, (family, params) in adaptive.CANDIDATES.items():
        label, url = SOURCES[family]
        candidates.append(dict(id=name, family=family, params=params, label=label, source_url=url,
                               spot_walk_forward=profiles[name]))
    bt.io.write(RESULT, dict(version=adaptive.VERSION, symbol="BTCUSDT", duration_seconds=1800, stake_u=250,
        winning_payout=.853, method="各短周期市况先按18个月训练选择参数，再用后6个月独立验证；七个年初冻结的组合均向前回放。各固定候选共用这些期间与机会。",
        price_basis="BTC M1 开盘价代理入场及到期；固定 30 分钟。未计额外执行费用。",
        sources={key: dict(label=label,url=url) for key,(label,url) in SOURCES.items()},
        model_sha256=bt.io.sha(adaptive.MODEL_PATH), spot_sha256=fingerprint, regime_policy=final["regimes"],
        validation_by_regime=evidence, spot_walk_forward=summary, annual_folds=folds, candidates=candidates))


def transfer(index):
    snapshot_sha = bt.io.sha(index)
    model = adaptive.load_model()
    report = read(RESULT)
    if snapshot_sha != bt.io.SNAPSHOT_SHA or report["model_sha256"] != bt.io.sha(adaptive.MODEL_PATH):
        raise ValueError("Transfer requires the pinned BTC index and frozen model")
    if model["protocol_sha256"] != bt.io.sha(PROTOCOL):
        raise ValueError("Protocol differs from the frozen fit")
    old = read(bt.HERE / "index_results.json")
    start, end = (bt.millis(old[k]) for k in ("start", "end"))
    sample = bt.period(bt.prepare(index, get_facts=adaptive.facts, ids=IDS), start, end)
    summary = compare_market(start, end, sample, bt.policy(sample, model, ids=IDS),
                             bt.policy(sample, bt.lib.load_model(), ids=IDS))
    if summary["prior_policy"]["all"]["net_u"] != old["test"]["all"]["model"]["net_u"]:
        raise ValueError("Prior HiBT P&L did not reconcile")
    profiles = candidate_profiles(sample)
    for row in report["candidates"]:
        row["hibt_transfer"] = profiles[row["id"]]
    report.update(hibt_transfer=summary, hibt_sha256=snapshot_sha)
    bt.io.write(RESULT, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["fit", "transfer"])
    parser.add_argument("data", type=Path)
    args = parser.parse_args()
    (fit if args.stage == "fit" else transfer)(args.data)
