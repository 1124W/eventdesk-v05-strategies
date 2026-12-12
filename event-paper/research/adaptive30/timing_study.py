"""Compare seven predeclared clocks, allowing each frozen 30m position to cross fold boundaries."""
import argparse
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import train_mix
from train_mix import compare, bt, np, mix
from strategies30 import entry_timing as clocks

HERE=Path(__file__).resolve().parent
SOURCE=compare.ROOT.parent/"outputs"
MODELS=("library","factor_mix")
SCHEMES=(*clocks.PRIMARY,*(s for s in clocks.SCHEMES if s not in clocks.PRIMARY))
LABELS={"library":"原分市况策略","factor_mix":"七因子权重组合"}


def prepared(path):
    sample=bt.prepare(path,get_facts=compare.adaptive.facts,ids=compare.IDS,cadence_ms=bt.lib.M5,price_legs=True)
    sample["x"]=train_mix.features(sample)
    return sample


def year_bounds(folds):
    return [(bt.millis(f["start"]),bt.millis(f["end"])) for f in folds]


def slice_mask(data,mask):
    return {k:v[mask] for k,v in data.items()}


def signals(part, model_type, policy):
    if model_type=="library":
        return bt.policy(part,{"regimes":policy},ids=compare.IDS)
    return train_mix.policy(part,{"regimes":policy})


def admit(t,side,scheme):
    offset=clocks.GRID_OFFSETS.get(scheme)
    valid=np.ones(len(t),dtype=bool) if offset is None else (t//bt.M)%30==offset
    raw_indices=np.flatnonzero(valid & (side!=0))
    accepted=np.zeros(len(t),dtype=bool)
    occupied_until=0
    for ix in raw_indices:
        stamp=int(t[ix])
        if stamp<occupied_until:
            continue
        accepted[ix]=True
        occupied_until=stamp+bt.HORIZON
    entered=t[accepted]
    if len(entered)>1 and np.any(np.diff(entered)<bt.HORIZON):
        raise ValueError("Overlapping 30m positions")
    return valid, accepted, valid & (side!=0) & ~accepted


def metric(t,y,side,valid,accepted,blocked,mask,start,end):
    active=accepted & mask
    selected=t[active]
    result=bt.io.summarize(selected,y[active],side[active])
    n=int(np.count_nonzero(mask & valid))
    return {**result,"opportunities":n,"flat":n-result["orders"],
            "orders_per_day":result["orders"]/((end-start)/bt.DAY),
            "max_concurrent":int(result["orders"]>0),"blocked_by_position":int(np.count_nonzero(mask & blocked))}


def summaries(db, market, model_type, data, side, folds):
    t,y=data["t"],data["y"]
    start,end=folds[0][0],folds[-1][1]
    periods=np.searchsorted(np.array([b for _,b in folds]),t,side="right")
    strategies=[]
    for scheme in SCHEMES:
        valid,accepted,blocked=admit(t,side,scheme)
        def stats(mask,a=start,b=end):
            return metric(t,y,side,valid,accepted,blocked,mask,a,b)
        all_rows=stats(np.ones(len(t),bool))
        annual=[]
        for i,(a,b) in enumerate(folds):
            year=bt.io.old.iso(a)[:4]
            annual.append({"year":int(year),**stats(periods==i,a,b)})
        if market=="spot":
            starts=t[accepted]
            carries=sum(int(np.any((starts<cut) & (starts+bt.HORIZON>cut))) for _,cut in folds[:-1])
            all_rows.update(positive_years=sum(row["net_u"]>0 for row in annual),years_with_orders=sum(row["orders"]>0 for row in annual),
                            years_tested=len(annual),worst_year_u=min(r["net_u"] for r in annual),
                            annual_boundary_carry=carries)
        else:
            all_rows.update(positive_years=None,years_with_orders=None,years_tested=None,worst_year_u=None)
        offset=clocks.GRID_OFFSETS.get(scheme)
        label=f":{offset:02d} / :{offset+30:02d}" if offset is not None else "每5分钟首次信号"
        strategies.append(dict(id=scheme,label=label,offset_minutes=offset,primary=scheme in clocks.PRIMARY,all=all_rows,
                               regimes={name:stats(data["r"]==i) for i,name in enumerate(bt.lib.REGIMES)},
                               annual=annual if market=="spot" else []))
        if db is not None:
            def records():
                for idx in np.flatnonzero(accepted):
                    px1,px2=data["entry_px"][idx],data["exit_px"][idx]
                    stamp=int(t[idx]); outcome=int(y[idx]); direction=int(side[idx])
                    pnl=None if outcome==bt.io.UNKNOWN else 0 if outcome==0 else 21325 if direction==outcome else -25000
                    yield (market,model_type,scheme,stamp,stamp+bt.HORIZON,direction,bt.lib.REGIMES[data["r"][idx]],
                           folds[periods[idx]][0] if market=="spot" else bt.BOUNDARY,
                           float(px1) if np.isfinite(px1) else None,float(px2) if np.isfinite(px2) else None,pnl)
            db.executemany("INSERT INTO timing_trades VALUES(?,?,?,?,?,?,?,?,?,?,?)",records())
    return dict(start=bt.io.old.iso(start),end_exclusive=bt.io.old.iso(end),start_ms=start,end_exclusive_ms=end,schemes=strategies)


def verify(part,sides,expected,idx,mask):
    times=part["t"][mask]
    baseline=bt.io.summarize(times,part["y"][mask],sides[mask])
    for key in ("orders","wins","losses","ties","unknown","net_u","win_rate","max_drawdown_u","up","down"):
        if baseline[key]!=expected[key]:
            raise ValueError(f"Frozen baseline does not reproduce at {idx}, {key}: {baseline[key]} vs {expected[key]}")
    return baseline


def spot_results(path,db):
    source_hash=bt.io.sha(path)
    if source_hash!=bt.lib.load_model()["source_sha256"] or source_hash!=mix.load_model()["source_sha256"]:
        raise ValueError("Unexpected spot archive")
    previous=compare.read(bt.HERE/"spot_results.json")["folds"]
    mix_folds=compare.read(train_mix.REPORT)["annual_folds"]
    folds=year_bounds(previous)
    part=bt.period(prepared(path),folds[0][0],folds[-1][1])
    results={}
    for model_type in MODELS:
        sides=np.zeros(len(part["t"]),dtype=np.int8)
        checked=[]
        for i,(start,end) in enumerate(folds):
            mask=(part["t"]>=start)&(part["t"]<end)
            sample=slice_mask(part,mask)
            if model_type=="library":
                model=previous[i]["model"]
                if bt.millis(model["cutoff"])!=start:
                    raise ValueError("Unexpected original fold freeze date")
                chosen=signals(sample,model_type,model["regimes"])
                expected=previous[i]["test"]["all"]["model"]
            else:
                if (mix_folds[i]["start_ms"],mix_folds[i]["end_exclusive_ms"])!=(start,end):
                    raise ValueError("Unexpected mixture fold dates")
                chosen=signals(sample,model_type,mix_folds[i]["regime_policy"])
                expected=mix_folds[i]["selected"]["all"]
            checked.append(verify(sample,chosen,expected,i,(sample["t"]%bt.HORIZON==0)&(sample["t"]+bt.HORIZON<end)))
            sides[mask]=chosen
        results[model_type]=summaries(db,"spot",model_type,part,sides,folds)
        results[model_type]["prior_annual_grid_reconciliation"]=checked
    return results


def transfer_results(path,db):
    if bt.io.sha(path)!=bt.io.SNAPSHOT_SHA:
        raise ValueError("Unexpected HiBT archive")
    old=compare.read(bt.HERE/"index_results.json")
    start,end=bt.millis(old["start"]),bt.millis(old["end"])
    data=bt.period(prepared(path),start,end)
    prior_mix=compare.read(train_mix.REPORT)["hibt_transfer"]["selected"]["all"]
    results={}
    for model_type,model,old_result in (("library",bt.lib.load_model(),old["test"]["all"]["model"]),
                                        ("factor_mix",mix.load_model(),prior_mix)):
        sides=signals(data,model_type,model["regimes"])
        verify(data,sides,old_result,model_type,data["t"]%bt.HORIZON==0)
        results[model_type]=summaries(db,"hibt",model_type,data,sides,[(start,end)])
    return results


def run(db):
    spot_path=SOURCE/"binance_btc_research/BTCUSDT-spot-pretrain.csv.gz"
    hibt_path=SOURCE/"hibt_history/BTCUSDT-index-M1-recent.csv.gz"
    spot=spot_results(spot_path,db)
    target=transfer_results(hibt_path,db)
    return dict(version=clocks.VERSION,symbol="BTCUSDT",duration_seconds=1800,stake_u=250,winning_payout=.853,
        fixed_offset_minutes=15,method="沿用每期原冻结参数；每次仅取最近288根已收盘M5。原整半点、:15/:45和空仓时每5分钟首个信号是预设主对照。其余固定相位列作敏感性检查。",
        price_basis="入场和30分钟后到期使用BTC对应M1开盘价代理，缺价及中间缺口不评分；未验证执行延迟与目标秒。",
        capital_rule="各方案分别只允许一笔250U仓位，到期后可立即重入。跨年时持仓延续并按入场期归属，缺价仓也锁仓完整30分钟。",
        frequency_basis="开单数除以全区间自然日数（含预热、缺数据和空仓时段）。",
        protocol_sha256=bt.io.sha(HERE/"timing_protocol.md"),spot_sha256=bt.io.sha(spot_path),hibt_sha256=bt.io.sha(hibt_path),
        models=[dict(id=m,label=LABELS[m],spot_walk_forward=spot[m],hibt_transfer=target[m]) for m in MODELS])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--orders",type=Path,help="Additionally produce a read-only per-trade SQLite artifact")
    args=parser.parse_args()
    if args.orders:
        args.orders.parent.mkdir(exist_ok=True,parents=True)
        with tempfile.NamedTemporaryFile(dir=args.orders.parent,suffix=".sqlite",delete=False) as f:
            temp=Path(f.name)
        try:
            with closing(sqlite3.connect(temp)) as db,db:
                db.execute("""CREATE TABLE timing_trades(market TEXT,model TEXT,scheme TEXT,entry_ms INTEGER,settlement_ms INTEGER,
                    direction INTEGER,regime TEXT,model_cutoff_ms INTEGER,entry_price REAL,settlement_price REAL,pnl_cents INTEGER,
                    PRIMARY KEY(market,model,scheme,entry_ms)) WITHOUT ROWID""")
                report=run(db)
                for model in report["models"]:
                    for market, report_key in (("spot","spot_walk_forward"),("hibt","hibt_transfer")):
                        for scheme in model[report_key]["schemes"]:
                            counts=db.execute("""SELECT count(*),sum(pnl_cents IS NULL),coalesce(sum(pnl_cents),0) FROM timing_trades
                                 WHERE market=? AND model=? AND scheme=?""",(market,model["id"],scheme["id"])).fetchone()
                            stats=scheme["all"]
                            if (counts[0],counts[1] or 0,counts[2])!=(stats["orders"],stats["unknown"],round(stats["net_u"]*100)):
                                raise ValueError("Per-order artifact failed to reconcile")
            temp.replace(args.orders)
        finally:
            temp.unlink(missing_ok=True)
    else:
        report=run(None)
    bt.io.write(HERE/"timing_comparison.json",report)


if __name__=="__main__":
    main()
