"""Chronological model selection, annual spot walk-forward and frozen HiBT transfer evaluation."""
import argparse
import csv
import json
import sys
from decimal import Decimal
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0,str(ROOT/"strategies30"))
sys.path.insert(0,str(ROOT/"research"/"v2"))
import library30 as lib
import study as io
import numpy as np

M, DAY, HORIZON = 60000, 86400000, lib.HORIZON
IDS=tuple(lib.CANDIDATES)
BOUNDARY=io.old.midnight("2026-11-01")


def prepare(path, *, candles=None, get_facts=lib.facts, ids=IDS, cadence_ms=HORIZON, price_legs=False):
    t, raw=io.candles(path) if candles is None else candles
    first=np.flatnonzero(t%lib.M5==0)
    first=first[first+4<len(t)]
    first=first[t[first+4]==t[first]+4*M]
    index=first[:,None]+np.arange(5)
    table=np.column_stack((raw[first,1],raw[index,2].max(axis=1),raw[index,3].min(axis=1),raw[first+4,4]))
    bars=[tuple(row) for row in table.tolist()]
    times=t[first]
    last=np.arange(lib.LOOKBACK-1,len(times))
    d=times[last]+lib.M5
    good=(d%cadence_ms==0)&(times[last]-times[last-lib.LOOKBACK+1]==(lib.LOOKBACK-1)*lib.M5)
    last,d=last[good],d[good]
    ix=np.searchsorted(t,d)
    label=np.full(len(d),io.UNKNOWN,dtype=np.int8)
    inside=np.flatnonzero(ix+30<len(t))
    kept=inside[(t[ix[inside]]==d[inside])&(t[ix[inside]+30]==d[inside]+HORIZON)]
    label[kept]=np.sign(raw[ix[kept]+30,1]-raw[ix[kept],1]).astype(np.int8)
    legs={}
    if price_legs:
        for name, offset in (("entry_px",0),("exit_px",HORIZON)):
            targets=d+offset
            pos=np.searchsorted(t,targets)
            valid=np.flatnonzero(pos<len(t))
            valid=valid[t[pos[valid]]==targets[valid]]
            px=np.full(len(d),np.nan)
            px[valid]=raw[pos[valid],1]
            legs[name]=px
    del raw, table, index
    states=np.empty(len(d),dtype=np.int8)
    choices=np.empty((len(d),len(ids)),dtype=np.int8)
    for n,i in enumerate(last):
        state, options=get_facts(bars[i-lib.LOOKBACK+1:i+1])
        states[n]=lib.REGIMES.index(state)
        choices[n]=[options[c] for c in ids]
    print(f"{path.name}: {len(t):,} M1, {len(bars):,} complete M5, {len(d):,} eligible {cadence_ms//M}m decisions",flush=True)
    return {"t":d,"y":label,"r":states,"s":choices,**legs}


def period(data,start,end):
    use=(data["t"]>=start)&(data["t"]+HORIZON<end)
    return {k:v[use] for k,v in data.items()}


def subset(data,regime):
    use=data["r"]==lib.REGIMES.index(regime)
    return {k:v[use] for k,v in data.items()}


def score(part,col,start,end):
    selected=part["s"][:,col]
    use=(selected!=0)&(part["y"]!=io.UNKNOWN)
    sides=selected[use]
    labels=part["y"][use]
    n=len(labels)
    if not n:
        return dict(settled=0,wins=0,losses=0,ties=0,rate=None,net_u=0.0,roi=None,lower=None)
    win=(sides==labels)&(labels!=0)
    loss=(sides!=labels)&(labels!=0)
    flow=.853*win-loss.astype(float)
    ev=float(flow.mean())
    days=(end-start)//DAY
    day=(part["t"][use]-start)//DAY
    resid=np.bincount(day,weights=flow-ev,minlength=days)
    se=float(np.std(resid,ddof=1)*np.sqrt(days)/n)
    decisive=int(win.sum()+loss.sum())
    return dict(settled=n,wins=int(win.sum()),losses=int(loss.sum()),ties=int((labels==0).sum()),
                rate=float(win.sum())/decisive if decisive else None,net_u=round(float(flow.sum())*250,2),roi=ev,lower=ev-se)


def select(train,cut, *, candidates=lib.CANDIDATES, version=lib.VERSION):
    first=io.shift_month(cut,-24)
    val=io.shift_month(cut,-6)
    fit,verify=period(train,first,val),period(train,val,cut)
    stats,model={},{}
    for regime in lib.REGIMES:
        a,b=subset(fit,regime),subset(verify,regime)
        rows={c:dict(fit=score(a,i,first,val),validation=score(b,i,val,cut)) for i,c in enumerate(candidates)}
        eligible=[c for c in candidates if rows[c]["fit"]["settled"]>=160 and rows[c]["fit"]["lower"]>0]
        winner=max(eligible,key=lambda c:rows[c]["fit"]["lower"]) if eligible else None
        checked=rows[winner]["validation"] if winner else None
        ok=(checked and checked["settled"]>=50 and checked["lower"]>0)
        candidate=winner if ok else "cash"
        family,params=candidates.get(candidate,("cash",{}))
        model[regime]=dict(candidate=candidate,confidence=checked["rate"] if ok else None,
                           train_candidate=winner,validation_n=checked["settled"] if checked else 0,
                           strategy=family,params=params)
        stats[regime]=rows
    return dict(version=version,regimes=model,fit_start=io.old.iso(first),validation_start=io.old.iso(val),
                cutoff=io.old.iso(cut)),stats


def policy(part,model, *, ids=IDS):
    s=np.zeros(len(part["t"]),dtype=np.int8)
    for group,regime in enumerate(lib.REGIMES):
        candidate=model["regimes"][regime]["candidate"]
        if candidate!="cash":
            use=part["r"]==group
            s[use]=part["s"][use,ids.index(candidate)]
    return s


def panel(part,s):
    def metrics(t,y,side):
        out=io.one_panel(t,y,side)
        out["cash"]=io.summarize(t,y,np.zeros(len(t),dtype=np.int8))
        out["opportunities"]=len(t)
        out["flat"]=int((side==0).sum())
        return out
    by={}
    for i,name in enumerate(lib.REGIMES):
        mask=part["r"]==i
        by[name]=metrics(part["t"][mask],part["y"][mask],s[mask])
    return dict(all=metrics(part["t"],part["y"],s),regimes=by)


def web_summary(model, transfer, require_macro=False):
    def row(result):
        metrics=result["model"]
        keys=("orders","up","down","wins","losses","ties","unknown","win_rate","net_u","max_drawdown_u","max_loss_streak")
        return dict(opportunities=result["opportunities"],flat=result["flat"],
                    **{k:metrics[k] for k in keys},
                    benchmarks_u={k:result[k]["net_u"] for k in ("cash","same_times_up","same_times_down","all_grid_up","all_grid_down")})
    def series(start,end,record):
        return dict(start=start,end_exclusive=end,all=row(record["all"]),
                    regimes={g:row(record["regimes"][g]) for g in lib.REGIMES})
    spot=json.loads((HERE/"spot_results.json").read_text(encoding="utf-8"))
    summary=dict(version=lib.VERSION,model_sha256=io.sha(lib.MODEL_PATH),regime_policy=model["regimes"],
                kind="historical_research",symbol="BTCUSDT",duration_seconds=1800,stake_u=250,winning_payout=.853,
                method="过去24小时M5识别短周期市况，每整半小时有一个机会；近18个月筛选、随后6个月验证，再向前测试。",
                price_basis="开仓和到期均以对应分钟开盘价代理；胜率按有胜负订单，金额单位U。",
                spot_walk_forward=series(spot["folds"][0]["start"],spot["folds"][-1]["end"],spot["all"]),
                hibt_transfer=series(transfer["start"],transfer["end"],transfer["test"]))
    path=HERE/"macro_results.json"
    macro=json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    hashes=macro.get("hashes",{})
    inputs={"model":lib.MODEL_PATH,"spot_results":HERE/"spot_results.json","index_results":HERE/"index_results.json"}
    if not all(hashes.get(k)==io.sha(p) for k,p in inputs.items()):
        if require_macro:
            raise ValueError("Regenerate the 200-day report for the current model and frozen results")
        return summary
    fields=("opportunities","flat","orders","up","down","wins","losses","ties","unknown","win_rate","net_u",
            "max_drawdown_u","max_loss_streak","coverage_minutes","distinct_utc_days_with_opportunities")
    for market in ("spot_walk_forward","hibt_transfer"):
        source=macro[market]
        target=summary[market]
        if source["start"]!=target["start"] or source["end_exclusive"]!=target["end_exclusive"]:
            raise ValueError("Long- and short-cycle report periods do not match")
        target["macro_cycles"]={key:{field:row[field] for field in fields}
                                for key,row in {"all":source["all"],**source["cycles"]}.items()}
    summary["macro_method"]="按同一市场最近 200 个连续 UTC 日收盘价计算均线。前一日收盘高于均线 5% 为长期牛市，低于均线 5% 为长期熊市，之间为过渡期。每日北京时间 08:00 更新，缺任一所需日线归为周期未知。该分组用于查看同一批订单在不同长期周期的表现。"
    summary["macro_sha256"]=io.sha(path)
    return summary


MACRO_STATES = ("bull", "bear", "transition", "unknown")
DAILY_FILE = HERE/"macro_hibt_daily.csv"


def daily_from_minutes(t, raw):
    # The exact last M1 close exists independently of intraday gaps.
    last = np.flatnonzero(t % DAY == DAY-M)
    return {int(t[i]//DAY):Decimal(str(raw[i,4])) for i in last}


def macro_labels(daily, start, end):
    labels = {}
    for day in range(start//DAY, (end-1)//DAY+1):
        prior = [daily.get(i) for i in range(day-200, day)]
        if any(p is None for p in prior):
            labels[day] = "unknown"
            continue
        price, avg = prior[-1], sum(prior)/200
        if price > Decimal("1.05")*avg:
            labels[day] = "bull"
        elif price < Decimal("0.95")*avg:
            labels[day] = "bear"
        else:
            labels[day] = "transition"
    return labels


def macro_panel(t, y, side, labels, start, end):
    states = np.array([labels[int(day)] for day in t//DAY])
    coverage = {key:0 for key in MACRO_STATES}
    ranges = []
    for day in range(start//DAY, (end-1)//DAY+1):
        left, right = max(start,day*DAY), min(end,(day+1)*DAY)
        state = labels[day]
        coverage[state] += right-left
        if ranges and ranges[-1]["state"] == state:
            ranges[-1]["end_exclusive"] = io.old.iso(right)
        else:
            ranges.append({"state":state, "start":io.old.iso(left), "end_exclusive":io.old.iso(right)})
    def measure(mask, covered):
        times, labels_, choices = t[mask], y[mask], side[mask]
        stats = io.summarize(times, labels_, choices)
        stats.update(coverage_minutes=covered//M, opportunities=len(times), flat=int((choices==0).sum()),
                     distinct_utc_days_with_opportunities=len(np.unique(times//DAY)),
                     first_opportunity=io.old.iso(int(times[0])) if len(times) else None,
                     last_opportunity=io.old.iso(int(times[-1])) if len(times) else None)
        return stats
    levels = {state:measure(states==state, coverage[state]) for state in MACRO_STATES}
    overall = measure(np.ones(len(t),dtype=bool), end-start)
    for key in ("opportunities","flat","orders","wins","losses","ties","unknown","net_u","coverage_minutes"):
        if sum(row[key] for row in levels.values()) != overall[key]:
            raise ValueError(f"Macro partition failed to reconcile {key}")
    return dict(start=io.old.iso(start), end_exclusive=io.old.iso(end), all=overall, cycles=levels, ranges=ranges)


def millis(iso):
    return int(datetime.fromisoformat(iso).timestamp()*1000)


def freeze_daily():
    from market import CandleCache
    last_open = io.TEST_END//DAY*DAY-DAY
    rows = CandleCache.fetch("BTCUSDT","D1",last_open)
    rows = [row for row in rows if last_open-209*DAY <= row["time"] <= last_open]
    if [row["time"] for row in rows] != list(range(last_open-209*DAY,last_open+DAY,DAY)):
        raise ValueError("Official HiBT daily index did not return 210 consecutive completed UTC days")
    temp = DAILY_FILE.with_suffix(".tmp")
    with temp.open("w",encoding="utf-8",newline="") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(["open_time_ms_utc","close"])
        writer.writerows((r["time"],r["close"]) for r in rows)
    temp.replace(DAILY_FILE)


def reconcile(panel, frozen_test):
    if panel["all"]["opportunities"]!=frozen_test["opportunities"] or panel["all"]["flat"]!=frozen_test["flat"]:
        raise ValueError("Opportunity/flat totals differ from the frozen report")
    for key in ("orders","wins","losses","ties","unknown","up","down","net_u","win_rate","first","last"):
        if panel["all"][key] != frozen_test["model"][key]:
            raise ValueError(f"Frozen trade results differ at {key}")


def macro_study(spot_path, index_path):
    spot_saved = json.loads((HERE/"spot_results.json").read_text(encoding="utf-8"))
    transfer = json.loads((HERE/"index_results.json").read_text(encoding="utf-8"))
    model = lib.load_model()
    if (io.sha(spot_path)!=model["source_sha256"] or io.sha(index_path)!=transfer["index_sha256"]
            or io.sha(lib.MODEL_PATH)!=transfer["model_sha256"] or io.sha(HERE/"protocol.md")!=model["protocol_sha256"]):
        raise ValueError("Input or model hash differs from the frozen research files")
    candles = io.candles(spot_path)
    daily = daily_from_minutes(*candles)
    data = prepare(spot_path,candles=candles)
    del candles
    start, end = millis(spot_saved["folds"][0]["start"]), millis(spot_saved["folds"][-1]["end"])
    labels = macro_labels(daily,start,end)
    parts, results = [], []
    for fold in spot_saved["folds"]:
        a, b = millis(fold["start"]), millis(fold["end"])
        sample = period(data,a,b)
        selection = policy(sample,lib.validate_model(fold["model"]))
        parts.append((sample["t"],sample["y"],selection))
        section = macro_panel(*parts[-1],labels,a,b)
        reconcile(section,fold["test"]["all"])
        results.append(section)
    pooled = [np.concatenate(col) for col in zip(*parts)]
    spot = macro_panel(*pooled,labels,start,end)
    reconcile(spot,spot_saved["all"]["all"])
    with DAILY_FILE.open(encoding="utf-8",newline="") as f:
        index_days = {int(row["open_time_ms_utc"])//DAY:Decimal(row["close"]) for row in csv.DictReader(f)}
    index_candles = io.candles(index_path)
    minute_closes = daily_from_minutes(*index_candles)
    crosscheck = [{"utc_open_ms":day*DAY,"daily_close":str(index_days[day]),"m1_close":str(close),
                   "difference":str(index_days[day]-close)}
                  for day,close in minute_closes.items() if day in index_days]
    if not crosscheck:
        raise ValueError("Official daily and M1 snapshots do not overlap")
    a,b=millis(transfer["start"]),millis(transfer["end"])
    sample = period(prepare(index_path,candles=index_candles),a,b)
    index = macro_panel(sample["t"],sample["y"],policy(sample,model),macro_labels(index_days,a,b),a,b)
    reconcile(index,transfer["test"]["all"])
    report = dict(method={"day":"UTC 00:00–24:00; changes at 08:00 Asia/Shanghai", "daily_close_minutes":"exact 23:59 UTC M1 close",
                         "mean":"200 consecutive calendar closes ending on prior UTC day",
                         "bull":"previous close > 1.05 * SMA200", "bear":"previous close < 0.95 * SMA200",
                         "transition":"inclusive band [0.95, 1.05]", "unknown":"one or more required daily closes missing",
                         "outcome_unknown":"selected trade without complete minute price path",
                         "coverage_minutes":"wall-clock time in test window, including warm-up and missing intraday signals"},
                  hashes={"spot":io.sha(spot_path),"index":io.sha(index_path),"index_daily":io.sha(DAILY_FILE),
                          "spot_results":io.sha(HERE/"spot_results.json"),"index_results":io.sha(HERE/"index_results.json"),
                          "model":io.sha(lib.MODEL_PATH)},
                  hibt_daily_source={"endpoint":"https://fapi.hibt0.com/open-api/v2/market/indexCandle",
                                     "symbol":"btc_usdt", "type":"D1","limit":500,"start":io.TEST_END//DAY*DAY-DAY,
                                     "first_open_ms_utc":min(index_days)*DAY,"last_open_ms_utc":max(index_days)*DAY,
                                     "count":len(index_days),"m1_crosscheck":crosscheck},
                  spot_walk_forward=spot, spot_folds=results, hibt_transfer=index)
    io.write(HERE/"macro_results.json",report)
    io.write(HERE/"summary_web.json",web_summary(model,transfer,require_macro=True))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=("fit","evaluate","macro","web-summary"))
    parser.add_argument("data",type=Path,nargs="?")
    parser.add_argument("--index",type=Path,help="Pinned HiBT M1 snapshot for the macro stage")
    parser.add_argument("--refresh-macro-daily",action="store_true",help="Re-read completed HiBT D1 closes for the macro stage")
    args=parser.parse_args()
    if args.stage=="web-summary":
        transfer=json.loads((HERE/"index_results.json").read_text(encoding="utf-8"))
        io.write(HERE/"summary_web.json",web_summary(lib.load_model(),transfer,require_macro=True))
        return
    if args.data is None:
        parser.error("a candle data file is required")
    if args.stage=="macro":
        if args.index is None:
            parser.error("macro requires --index")
        if args.refresh_macro_daily:
            freeze_daily()
        macro_study(args.data,args.index)
    elif args.stage=="fit":
        data=prepare(args.data)
        folds=[]
        parts=[]
        selected=[]
        for yr in range(2020,2027):
            start=io.old.midnight(f"{yr}-01-01")
            end=min(io.old.midnight(f"{yr+1}-01-01"),BOUNDARY)
            model,_=select(data,start)
            test=period(data,start,end)
            sides=policy(test,model)
            folds.append(dict(start=io.old.iso(start),end=io.old.iso(end),model=model,test=panel(test,sides)))
            parts.append(test)
            selected.append(sides)
        pooled={k:np.concatenate([part[k] for part in parts]) for k in data}
        final,selection=select(data,BOUNDARY)
        final.update(source_sha256=io.sha(args.data),protocol_sha256=io.sha(HERE/"protocol.md"))
        lib.validate_model(final)
        io.write(lib.MODEL_PATH,final)
        io.write(HERE/"spot_results.json",dict(folds=folds,all=panel(pooled,np.concatenate(selected)),
                                               final_candidate_evidence=selection,model_sha256=io.sha(lib.MODEL_PATH)))
    else:
        if io.sha(args.data)!=io.SNAPSHOT_SHA:
            raise ValueError("Wrong HiBT snapshot")
        model=lib.load_model()
        if model["protocol_sha256"]!=io.sha(HERE/"protocol.md"):
            raise ValueError("Model/protocol mismatch")
        data=prepare(args.data)
        start=int(datetime(2026,11,16,9,1,tzinfo=io.BJ).timestamp()*1000)
        test=period(data,start,io.TEST_END)
        s=policy(test,model)
        transfer=dict(start=io.old.iso(start),end=io.old.iso(io.TEST_END),
                      model_sha256=io.sha(lib.MODEL_PATH),index_sha256=io.SNAPSHOT_SHA,test=panel(test,s))
        io.write(HERE/"index_results.json",transfer)
        io.write(HERE/"summary_web.json",web_summary(model, transfer))


if __name__=="__main__":
    main()
