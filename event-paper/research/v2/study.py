"""Two stages. Fit never opens HiBT. Evaluate reuses the frozen artifact and a pinned HiBT snapshot."""
import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import train_strategy as old
import strategy as v1

M, DAY = 60_000, 86_400_000
BJ = timezone(timedelta(hours=8))
STAKE, GAIN = 25000, 21325  # cents
THRESHOLD = 1/1.853 + .01
SNAPSHOT_SHA = "95cd100cb3405d0ab91050f3ae79cbc80739cef3c3690ce3809932e398529059"
V1_SHA = "717d5f7aec00a3ccf42ce40c97d25e60c7f8cb84fb48cf11b6a2f8afb06cf227"
TEST_START = old.midnight("2026-11-25")
TEST_END = int(datetime(2026,11,26,9,1,tzinfo=BJ).timestamp()*1000)
UNKNOWN = 2


def sha(path):
    with path.open("rb") as f:
        result = hashlib.sha256()
        for chunk in iter(lambda:f.read(1048576), b""):
            result.update(chunk)
    return result.hexdigest()


def write(path,obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2)+"\n", encoding="utf-8")
    os.replace(tmp,path)


def candles(path):
    with gzip.open(path,"rt",encoding="utf-8-sig",newline="") as f:
        names = next(csv.reader(f))
        idx = [names.index(k) for k in ("time","open","high","low","close")]
        raw = np.loadtxt(f, usecols=idx,delimiter=",",ndmin=2)
    t = raw[:,0].astype(np.int64)
    if (not np.isfinite(raw).all() or (raw[:,1:]<=0).any() or np.any(raw[:,0]!=t)
            or np.any(t%M) or np.any(np.diff(t)<=0)
            or np.any(raw[:,2]<np.maximum(raw[:,1],raw[:,4])) or np.any(raw[:,3]>np.minimum(raw[:,1],raw[:,4]))):
        raise ValueError("Invalid, duplicate or nonmonotonic M1 candle")
    return t, raw


def prepare(path):
    t, raw = candles(path)
    last = np.arange(31,len(t),dtype=np.int64)
    d = t[last]+M
    keep = (d%(10*M)==0) & (t[last]-t[last-31]==31*M)
    last,d = last[keep],d[keep]
    # Complete forward interval is checked independently of eligibility to avoid selection on future bars.
    y = np.full(len(last), UNKNOWN, dtype=np.int8)
    available = np.flatnonzero(last+6<len(t))
    ok = available[t[last[available]+6] == d[available]+5*M]
    y[ok] = np.sign(raw[last[ok]+6,1]-raw[last[ok]+1,1]).astype(np.int8)
    log_h,log_l,log_c = [np.log(raw[:,j]) for j in (2,3,4)]
    del raw
    x = np.zeros((len(last),4))
    group = np.zeros(len(last),dtype=np.int8)
    usable = np.zeros(len(last),dtype=bool)
    for start in range(0,len(last),8192):
        batch = slice(start,start+8192)
        ends=last[batch]
        ix=ends[:,None]+np.arange(-31,1)
        c=log_c[ix]
        r=np.diff(c,axis=1)
        vol=np.sqrt(np.mean(r*r,axis=1))
        usable[batch]=vol>1e-12
        scale=np.maximum(vol,1e-12)
        path12=np.abs(r[:,-12:]).sum(axis=1)
        drift=np.abs(c[:,-1]-c[:,-13])
        group[batch]=2*(np.sqrt(np.mean(r[:,-6:]**2,axis=1))>1.15*vol).astype(np.int8)+(drift>.45*path12)
        x[batch,0] = np.clip(r[:,-1]/scale,-4,4)
        x[batch,1] = np.clip((c[:,-1]-c[:,-6])/(math.sqrt(5)*scale),-4,4)
        close=c[:,-1]
        for col,h,l in [(2,log_h[ends],log_l[ends]),
                        (3, log_h[ix[:,-12:]].max(axis=1), log_l[ix[:,-12:]].min(axis=1))]:
            x[batch,col]=np.divide(2*close-h-l,h-l,out=np.zeros(len(ends)),where=h>l)
    return dict(t=d[usable], x=x[usable], g=group[usable], y=y[usable])


def shift_month(date, months):
    dt=datetime.fromtimestamp(date/1000,BJ)
    n=dt.year*12+dt.month-1+months
    return int(datetime(n//12,n%12+1,1,tzinfo=BJ).timestamp()*1000)


def segment(data,start,end):
    # Exclude labels ending at or beyond the right edge of the segment.
    mask=(data["t"]>=start)&(data["t"]+5*M<end)
    return {k:v[mask] for k,v in data.items()}


def sigmoid(z):
    return 1/(1+np.exp(-np.clip(z,-30,30)))


def solve(x,y,prior,penalty):
    w=prior.copy()
    for _ in range(25):
        p=sigmoid(x@w)
        gradient=x.T@(p-y)+penalty*(w-prior)
        hessian=x.T@(x*(p*(1-p))[:,None])+penalty*np.eye(len(w))
        step=np.linalg.solve(hessian,gradient)
        w-=step
        if max(abs(step))<1e-9:
            break
    return w


def predict(part,model):
    weights=np.asarray(model["weights"])[part["g"]]
    score=np.einsum("ij,ij->i",weights,part["x"])
    return sigmoid(model["slope"]*score)


def fit(data,cutoff):
    start,cal=shift_month(cutoff,-24),shift_month(cutoff,-3)
    learn,calibrate=segment(data,start,cal),segment(data,cal,cutoff)
    lab=learn["y"]
    use=np.abs(lab)==1
    x,y,g=learn["x"][use],(lab[use]>0).astype(float),learn["g"][use]
    if len(y)<1000:
        raise ValueError("Too few pre-cutoff training examples")
    base=solve(x,y,np.zeros(4),len(y)*.005)
    weights=np.asarray([solve(x[g==k],y[g==k],base,250) for k in range(4)])
    labels=calibrate["y"]
    complete=np.abs(labels)==1
    z=np.einsum("ij,ij->i",weights[calibrate["g"][complete]],calibrate["x"][complete])
    target=(labels[complete]>0).astype(float)
    slope=1.0
    for _ in range(25):
        p=sigmoid(slope*z)
        grad=np.dot(p-target,z)+25*(slope-1.0)
        hessian=np.dot(p*(1-p),z*z)+25
        new=float(np.clip(slope-grad/hessian,0,1))
        if abs(new-slope)<1e-9:
            break
        slope=new
    return dict(weights=weights.tolist(),slope=slope,threshold=THRESHOLD,
                train_start=old.iso(start),calibration_start=old.iso(cal),cutoff=old.iso(cutoff),
                train_labels=len(y),calibration_labels=len(target),
                train_regime_counts=np.bincount(g,minlength=4).tolist())


def sides(probs,threshold):
    return np.where(probs>=threshold,1,np.where(probs<=1-threshold,-1,0))


def summarize(t,y,s):
    use=s!=0
    t,y,s=t[use],y[use],s[use]
    good=y!=UNKNOWN
    wins=(s*y==1)&good
    losses=(s*y==-1)&good
    pnl=wins.astype(np.int64)*GAIN-losses.astype(np.int64)*STAKE
    eq=np.concatenate(([0],np.cumsum(pnl)))
    positive=int(wins.sum())
    negative=int(losses.sum())
    streak=maximum=0
    for hit in losses:
        streak=streak+1 if hit else 0
        maximum=max(streak,maximum)
    return dict(orders=len(t),up=int((s>0).sum()),down=int((s<0).sum()),wins=positive,losses=negative,
                ties=int((y==0).sum()),unknown=int((~good).sum()),
                win_rate=positive/(positive+negative) if positive+negative else None,
                net_u=int(eq[-1])/100,net_per_order_u=int(eq[-1])/(100*good.sum()) if np.any(good) else None,
                max_drawdown_u=int(np.max(np.maximum.accumulate(eq)-eq))/100,max_loss_streak=maximum,
                first=old.iso(int(t[0])) if len(t) else None,last=old.iso(int(t[-1])) if len(t) else None)


def one_panel(t,labels,selection):
    # All baselines in this panel see identical timestamps and settlement availability.
    return {name:summarize(t,labels,sides) for name,sides in (
        ("model",selection),("same_times_up",(selection!=0).astype(int)),
        ("same_times_down",-(selection!=0).astype(int)),
        ("all_grid_up",np.ones(len(t),int)),("all_grid_down",-np.ones(len(t),int)))}


def fit_stage(path):
    data=prepare(path)
    folds=[]
    all_t,all_y,all_s=[],[],[]
    for year in range(2020,2027):
        cut=old.midnight(f"{year}-01-01")
        end=old.midnight(f"{year+1}-01-01") if year<2026 else old.midnight("2026-11-01")
        model=fit(data,cut)
        test=segment(data,cut,end)
        p=predict(test,model)
        sel=sides(p,THRESHOLD)
        folds.append(dict(start=old.iso(cut),end=old.iso(end),eligible=len(sel),slope=model["slope"],
                          stats=one_panel(test["t"],test["y"],sel)))
        all_t.append(test["t"]); all_y.append(test["y"]); all_s.append(sel)
    total=one_panel(np.concatenate(all_t),np.concatenate(all_y),np.concatenate(all_s))
    model=fit(data,old.midnight("2026-11-01"))
    model.update(protocol_sha256=sha(HERE/"protocol.md"),source_sha256=sha(path))
    write(HERE/"model.json",model)
    write(HERE/"spot_validation.json",dict(folds=folds,all=total,protocol_sha256=model["protocol_sha256"]))


def legacy(part,start,end):
    ts,probs,labels=old.probabilities(part,v1.load_model(),start,end)
    model=v1.load_model()
    t,p,y=np.asarray(ts,dtype=np.int64),np.asarray(probs),np.asarray(labels,dtype=np.int8)
    raw=sides(p,model["threshold"])
    actual=np.zeros(len(t),dtype=np.int8)
    day_id=-1
    quota=0
    last=None
    for i,when in enumerate(t.tolist()):
        day=(when+8*3600000)//DAY
        if day!=day_id:
            day_id,quota=day,0
        if raw[i] and v1.allowed(when,last,quota,v1.DAILY_CAP):
            actual[i]=raw[i]
            last,quota=when,quota+1
    return t,p,y,raw,actual


def diagnostics(t,p,raw,s):
    used=np.flatnonzero(s)
    return dict(minutes=len(p),min_p_up=float(p.min()),median_p_up=float(np.median(p)),max_p_up=float(p.max()),
                raw_up=int((raw>0).sum()),raw_down=int((raw<0).sum()),raw_skip=int((raw==0).sum()),
                cap_reached=old.iso(int(t[used[143]])) if len(used)>=144 else None)


def ts_panel(data,v1data,model,start,end):
    part=segment(data,start,end)
    t,y=part["t"],part["y"]
    p=predict(part,model)
    sel=sides(p,model["threshold"])
    vt,vp,vy,raw,actual=legacy(v1data,start,end)
    def section(grid,legacy_rows):
        mask=grid
        a=actual[legacy_rows]
        return dict(grid=len(t[mask]),v2=one_panel(t[mask],y[mask],sel[mask]),
                    v2_max_direction_probability=float(np.maximum(p[mask],1-p[mask]).max()),
                    v1=summarize(vt[legacy_rows],vy[legacy_rows],a),
                    v1_up_same_times=summarize(vt[legacy_rows],vy[legacy_rows],(a!=0).astype(int)),
                    v1_down_same_times=summarize(vt[legacy_rows],vy[legacy_rows],-(a!=0).astype(int)))
    daily=[]
    for day in range(start,end,DAY):
        grid=(t>=day)&(t<day+DAY)
        old_rows=(vt>=day)&(vt<day+DAY)
        row=section(grid,old_rows)
        row["date"]=old.iso(day)[:10]
        row["v1_score"]=diagnostics(vt[old_rows],vp[old_rows],raw[old_rows],actual[old_rows])
        daily.append(row)
    total=section(np.ones(len(t),dtype=bool),np.ones(len(vt),dtype=bool))
    return dict(start=old.iso(start),end=old.iso(end),total=total,daily=daily)


def evaluate(path):
    if sha(path)!=SNAPSHOT_SHA or sha(v1.MODEL_PATH)!=V1_SHA:
        raise ValueError("Input snapshot or frozen v1 model hash differs")
    model=json.loads((HERE/"model.json").read_text(encoding="utf-8"))
    if model["protocol_sha256"]!=sha(HERE/"protocol.md") or model["threshold"]!=THRESHOLD:
        raise ValueError("Frozen candidate does not match the evaluation protocol")
    data=prepare(path)
    v1data=old.dataset(path,limit=TEST_END)
    dates=[old.midnight("2026-11-17"),old.midnight("2026-11-21"),old.midnight("2026-11-23"),TEST_START,TEST_END]
    result={name:ts_panel(data,v1data,model,a,b) for name,a,b in
            zip(("known_train","known_validation","known_test","new_test"),dates,dates[1:])}
    write(HERE/"index_evaluation.json",dict(model_sha256=sha(HERE/"model.json"),index_sha256=SNAPSHOT_SHA,
                                           v1_sha256=V1_SHA,periods=result))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=("fit","evaluate"))
    parser.add_argument("data",type=Path,help="spot file for fit; pinned HiBT snapshot for evaluate")
    args=parser.parse_args()
    if args.stage=="fit":
        fit_stage(args.data)
    else:
        evaluate(args.data)
