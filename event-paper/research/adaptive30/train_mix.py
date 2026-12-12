"""Fit seven shrinkage coefficients per regime, then test frozen weights on the HiBT snapshot."""
import argparse
from pathlib import Path

import compare
from compare import bt, np
from strategies30 import regime_mix as mix

HERE=Path(__file__).resolve().parent
PROTOCOL=HERE/"mix_protocol.md"
REPORT=HERE/"regime_mix.json"


def features(data):
    columns=[]
    for family in mix.FAMILIES:
        indices=[compare.IDS.index(name) for name in mix.MEMBERS[family]]
        columns.append(data["s"][:,indices].mean(axis=1))
    return np.column_stack(columns)


def coefficients(x,y):
    mask=np.abs(y)==1
    x,y=x[mask], (y[mask]>0).astype(float)
    weights=np.zeros(x.shape[1])
    penalty=max(1.,.005*len(y))
    for _ in range(30):
        prob=bt.io.sigmoid(x@weights)
        gradient=x.T@(prob-y)+penalty*weights
        hessian=x.T@((prob*(1-prob))[:,None]*x)+penalty*np.eye(x.shape[1])
        step=np.linalg.solve(hessian,gradient)
        weights-=step
        if np.max(abs(step))<1e-9:
            return weights
    raise ValueError("Factor fit did not converge")


def directions(x,weights):
    p=bt.io.sigmoid(x@weights)
    return np.where(p>=mix.THRESHOLD,1,np.where(p<=1-mix.THRESHOLD,-1,0)).astype(np.int8)


def edge(part,weights,start,end):
    side=directions(part["x"],weights)
    return bt.score({**part,"s":side[:,None]},0,start,end)


def fit(data,cut):
    start,validation_start=bt.io.shift_month(cut,-24),bt.io.shift_month(cut,-6)
    fit_set,validate=bt.period(data,start,validation_start),bt.period(data,validation_start,cut)
    policies={}
    for group in bt.lib.REGIMES:
        a,b=bt.subset(fit_set,group),bt.subset(validate,group)
        weights=coefficients(a["x"],a["y"])
        train,validation=edge(a,weights,start,validation_start),edge(b,weights,validation_start,cut)
        train_pass=train["settled"]>=160 and train["lower"]>0
        validation_pass=validation["settled"]>=50 and validation["lower"]>0
        total=sum(abs(weights))
        shares=weights/total if total else weights.copy()
        policies[group]=dict(enabled=bool(train_pass and validation_pass),weights=dict(zip(mix.FAMILIES,weights.tolist())),
            weight_shares=dict(zip(mix.FAMILIES,shares.tolist())),train_orders=train["settled"],validation_orders=validation["settled"],
            validation_win_rate=validation["rate"],training_fit=train,validation=validation)
    return mix.validate_model(dict(version=mix.VERSION,regimes=policies,families=list(mix.FAMILIES),threshold=mix.THRESHOLD,
                                   fit_start=bt.io.old.iso(start),validation_start=bt.io.old.iso(validation_start),cutoff=bt.io.old.iso(cut)))


def policy(data,model):
    sides=np.zeros(len(data["t"]),np.int8)
    for i,group in enumerate(bt.lib.REGIMES):
        row=model["regimes"][group]
        if row["enabled"]:
            mask=data["r"]==i
            sides[mask]=directions(data["x"][mask],np.array([row["weights"][f] for f in mix.FAMILIES]))
    return sides


def prepare(path):
    data=bt.prepare(path,get_facts=compare.adaptive.facts,ids=compare.IDS)
    data["x"]=features(data)
    return data


def train(path):
    prior=compare.read(bt.HERE/"spot_results.json")
    fingerprint=bt.io.sha(path)
    if fingerprint!=bt.lib.load_model()["source_sha256"]:
        raise ValueError("Unexpected BTC spot archive")
    data=prepare(path)
    parts, choices, benchmarks, folds=[], [], [], []
    for fold in prior["folds"]:
        start,end=(bt.millis(fold[k]) for k in ("start","end"))
        model=fit(data,start)
        sample=bt.period(data,start,end)
        chosen=policy(sample,model)
        old=bt.policy(sample,fold["model"],ids=compare.IDS)
        result=compare.compare_market(start,end,sample,chosen,old)
        if result["prior_policy"]["all"]["net_u"]!=fold["test"]["all"]["model"]["net_u"]:
            raise ValueError("Baseline failed to reconcile")
        folds.append({**result,"regime_policy":model["regimes"]})
        parts.append(sample)
        choices.append(chosen)
        benchmarks.append(old)
    pooled={k:np.concatenate([p[k] for p in parts]) for k in data}
    summary=compare.compare_market(folds[0]["start_ms"],folds[-1]["end_exclusive_ms"],pooled,
                                   np.concatenate(choices),np.concatenate(benchmarks))
    final=fit(data,bt.BOUNDARY)
    final.update(source_sha256=fingerprint,protocol_sha256=bt.io.sha(PROTOCOL))
    bt.io.write(mix.MODEL_PATH,final)
    report=dict(version=mix.VERSION,name="分市况七因子权重组合",symbol="BTCUSDT",duration_seconds=1800,stake_u=250,
                winning_payout=.853,method="每个家族两组参数的方向取平均，按牛熊震荡分别用18个月拟合七个带收缩的逻辑系数，后6个月独立准入。",
                weight_definition="占比为权重除以七个绝对值之和；负权重表示反向贡献。实际贡献为权重乘以当时因子方向。",
                price_basis="同一 BTC M1 开盘价代理入场与到期；缺价不评分。阈值固定，七期滚动向前。HiBT 窗口曾用于其他策略研究。",
                training_cutoff=final["cutoff"],threshold=mix.THRESHOLD,families=list(mix.FAMILIES),
                family_labels={name:compare.SOURCES[name][0] for name in mix.FAMILIES},
                regime_policy=final["regimes"],model_sha256=bt.io.sha(mix.MODEL_PATH),
                spot_walk_forward=summary,annual_folds=folds)
    bt.io.write(REPORT,report)


def transfer(path):
    report=compare.read(REPORT)
    model=mix.load_model()
    if (bt.io.sha(path)!=bt.io.SNAPSHOT_SHA or report["model_sha256"]!=bt.io.sha(mix.MODEL_PATH)
            or model["protocol_sha256"]!=bt.io.sha(PROTOCOL)):
        raise ValueError("Frozen transfer identifiers differ")
    old=compare.read(bt.HERE/"index_results.json")
    start,end=(bt.millis(old[k]) for k in ("start","end"))
    sample=bt.period(prepare(path),start,end)
    comparison=compare.compare_market(start,end,sample,policy(sample,model),bt.policy(sample,bt.lib.load_model(),ids=compare.IDS))
    if comparison["prior_policy"]["all"]["net_u"]!=old["test"]["all"]["model"]["net_u"]:
        raise ValueError("HiBT baseline failed to reconcile")
    bt.io.write(REPORT,{**report,"hibt_transfer":comparison,"hibt_sha256":bt.io.sha(path)})


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage",choices=["fit","transfer"])
    cli.add_argument("data",type=Path)
    args=cli.parse_args()
    (train if args.stage=="fit" else transfer)(args.data)
