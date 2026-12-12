"""Freeze validation selection before the separate blind evaluation."""
import csv, json, math, sys
from pathlib import Path
from itertools import product
import numpy as np
from study import g, stamp, digest, save, VALID, BLIND, END

def rows(data, policy, start, end, extra=0):
    matches=[]
    for s in g.PAIRS:
        for h in policy["horizons"]:
            p, er, index = data[s+str(h)]
            for i in np.flatnonzero(np.maximum(p,1-p)>=policy["threshold"]):
                t = start + int(i)-300 + 2 + extra
                if t < start or t+h >= end: continue
                side=g.direction(p[i],er[i],policy)
                if not side: continue
                matches.append((t,-abs(float(p[i])-.5),s,h,side,float(p[i]),float(er[i])))
    last=[]
    orders=[]
    for t,_,s,h,side,p,er in sorted(matches):
        if last and last[0][1]>t: continue
        # This frozen study uses a 1 U stake and a 5 U stop.
        if g.block_reason(t,last,daily_loss_cents=500): continue
        a=t-start+300
        index=data[s+str(h)][2]
        entry,exit=index[a],index[a+h]
        if not np.isfinite(entry):continue
        # Never select using an unavailable future label. Halt at a missing expiry.
        if not np.isfinite(exit):raise ValueError("Missing expiry — investigate before continuing")
        pnl = g.PAYOUT[h] if (exit-entry)*side>0 else -100
        last=[(t,t+h,pnl)]+last[:19]
        orders.append(dict(entry_utc=str(stamp(t)),symbol=s,h=h,side=side,p=p,er60=er,
                           entry=float(entry),exit=float(exit),pnl=pnl/100,minute=t))
    return orders

def summarise(orders):
    values=[o["pnl"] for o in orders]
    n=len(values)
    balance=peak=dd=streak=worst=0
    for value in values:
        balance+=value
        peak=max(balance,peak)
        dd=max(peak-balance,dd)
        streak=streak+1 if value<0 else 0
        worst=max(streak,worst)
    wins=sum(x>0 for x in values)
    return dict(n=n,wins=wins,wr=round(wins/max(1,n),5),pnl=round(balance,3),
                dd=round(dd,3),worst=worst,ev=round(balance/max(1,n),6))

def profile(orders,start,end):
    res=summarise(orders)
    daily=np.zeros((end-start)//1440)
    for o in orders: daily[(o["minute"]-start)//1440]+=o["pnl"]
    # HAC estimate on daily P&L, 6 lags and Bartlett weights; validation ranking only.
    x=daily-daily.mean()
    var=x@x+sum(2*(1-k/7)*(x[k:]@x[:-k]) for k in range(1,7))
    res["rank"]=round(res["pnl"]-1.645*math.sqrt(max(0,var)),6)
    groups={"month":lambda o:o["entry_utc"][:7],"pair":lambda o:o["symbol"],
            "horizon":lambda o:str(o["h"]),"side":lambda o:"up" if o["side"]>0 else "down",
            "regime":lambda o:"range" if abs(o["er60"])<.2 else "trend" if abs(o["er60"])>=.35 else "mixed"}
    for key,fn in groups.items():
        res[key]={g:summarise([o for o in orders if fn(o)==g]) for g in sorted({fn(o) for o in orders})}
    return res

def confidence(orders,start,end):
    # Fixed-seed 7-day circular block resampling of observed daily contributions.
    count=(end-start)//1440
    daily=np.zeros((count,3))
    for o in orders:daily[(o["minute"]-start)//1440]+=[o["pnl"],1,int(o["pnl"]>0)]
    starts=np.random.default_rng(12345).integers(count,size=(5000,math.ceil(count/7),1))
    indices=((starts+np.arange(7))%count).reshape(5000,-1)[:,:count]
    samp=daily[indices].sum(axis=1)
    good=samp[:,1]>0
    return {k:np.quantile(samp[good,j]/samp[good,1],[.025,.975]).round(6).tolist()
            for k,j in [("ev",0),("win_rate",2)]} if good.any() else {}

def record(out,name,orders):
    with (out/(name+"_orders.csv")).open("w",encoding="utf8",newline="") as file:
        if orders:
            w=csv.DictWriter(file,fieldnames=orders[0].keys())
            w.writeheader()
            w.writerows(orders)

def run(out,action):
    blind=action=="test"
    if action not in ("select","test"):raise ValueError(action)
    start,end=(BLIND,END) if blind else (VALID,BLIND)
    name="blind" if blind else "valid"
    data=dict(np.load(out/(name+".npz")))
    if not blind:
        if (out/"lock.json").exists():raise RuntimeError("Model locked")
        candidates=[]
        for windows,threshold,mode in product([[10],[30],[10,30]],[.56,.58,.60,.62],["all","brake","range","trend"]):
            policy=dict(horizons=windows,threshold=threshold,mode=mode)
            profile0=profile(rows(data,policy,start,end),start,end)
            candidates.append(dict(policy=policy,report=profile0))
        save(out/"candidates.json",candidates)
        ranked=[r for r in candidates if r["report"]["n"]>=300 and len(r["report"]["month"])==5]
        chosen=max(ranked,key=lambda r:r["report"]["rank"])
        model=json.loads((out/"fitted.json").read_text())
        model["policy"]=chosen["policy"]
        save(out/"guard_model.json",model)
        save(out/"lock.json",{p:digest(out/p) for p in ("guard_model.json","candidates.json","fit10.txt","fit30.txt")})
    else:
        if (out/"blind.json").exists():raise RuntimeError("Blind result already written")
        for p,expected in json.loads((out/"lock.json").read_text()).items():
            if digest(out/p)!=expected:raise ValueError(p)
        model=json.loads((out/"guard_model.json").read_text())
    policy=model["policy"]
    orders=rows(data,policy,start,end)
    record(out,name,orders)
    result=profile(orders,start,end)
    result.update(policy=policy,block95=confidence(orders,start,end),
                  extra_delay=summarise(rows(data,policy,start,end,1)),
                  net_at_080=round(1.8*result["wins"]-result["n"],3))
    result["pass"]=bool(result["n"]>=150 and result["block95"]["ev"][0]>0 and result["extra_delay"]["pnl"]>0)
    save(out/(name+".json"),result)
    print(json.dumps(result,indent=2))

if __name__=="__main__":run(Path(sys.argv[2]),sys.argv[1])
