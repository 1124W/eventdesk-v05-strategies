"""Train on past labels only. A separate command opens the holdout after lock."""
from pathlib import Path
import hashlib, json, math, sys
import numpy as np
import pandas as pd
import lightgbm as lgb

SERVER = Path(__file__).resolve().parents[2]/"server"
sys.path.insert(0,str(SERVER))
import guard_engine as g

def minute(day):
    return pd.Timestamp(day,tz="UTC").value//60_000_000_000

START, VALID, BLIND, END = map(minute, ("2025-01-01","2026-04-01","2026-09-01","2026-12-01"))
def stamp(t):
    return pd.Timestamp(t*60000,unit="ms",tz="UTC")

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def save(path, obj):
    path.write_text(json.dumps(obj,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n",encoding="utf8")

def load(root,symbol,start,end):
    dates = pd.date_range(stamp(start)-pd.offsets.MonthBegin(1),stamp(end-1),freq="MS")
    arrays = {}
    for kind in ("klines","indexPriceKlines"):
        chunks=[]
        for date in dates:
            path=root/kind/f"{symbol}-1m-{date:%Y-%m}.csv"
            if digest(path)!=path.with_suffix(".sha256").read_text().split()[0]:
                raise ValueError(f"Hash mismatch {path}")
            use=["open_time","open"]
            if kind=="klines":
                use+=["high","low","close","volume","taker_buy_volume"]
            c=pd.read_csv(path,usecols=use)
            if (c.open_time%60000!=0).any() or not c.open_time.is_monotonic_increasing:
                raise ValueError(f"Invalid timestamp {path}")
            chunks.append(c.set_index(c.open_time//60000).drop(columns="open_time"))
        full=pd.concat(chunks,verify_integrity=True).reindex(range(start-300,end))
        arrays[kind]=full
    bars=arrays["klines"]
    # Never forward-fill missing or zero-volume candles. Gate the entire rolling window.
    bars.loc[bars.volume<=0,:]=np.nan
    return bars,arrays["indexPriceKlines"].open

def features(df,s):
    c=df.close
    r=np.log(c/c.shift())
    v=df.volume
    signed=2*df.taker_buy_volume-v
    sigma=np.sqrt((r*r).rolling(60).mean())+1e-9
    phase=2*math.pi*(df.index%1440)/1440
    f=[int(s=='ETHUSDT')+0*c,np.sin(phase),np.cos(phase),sigma,r/sigma,
       (c/df.open-1)/sigma, signed/v, v/v.rolling(60).mean()]
    for w in g.WINDOWS:
        move=np.log(c/c.shift(w))
        floor=df.low.rolling(w).min()
        f.extend([move/(sigma*math.sqrt(w)),move/(r.abs().rolling(w).sum()+1e-9),
                  (c-floor)/(df.high.rolling(w).max()-floor+1e-9),
                  signed.rolling(w).sum()/v.rolling(w).sum(),
                  np.sqrt((r*r).rolling(w).mean())/sigma,(c/c.rolling(w).mean()-1)/sigma])
    x=np.column_stack(f).astype("float32")
    x[df.volume.rolling(241).count().values!=241]=np.nan
    return x

def export(booster):
    trees=[]
    for tree in booster.dump_model()["tree_info"]:
        nodes=[]
        def walk(n):
            i=len(nodes)
            nodes.append(None)
            if "leaf_value" in n:
                nodes[i]=[n["leaf_value"]]
            else:
                assert n["decision_type"]=="<="
                nodes[i]=[n["split_feature"],n["threshold"],walk(n["left_child"]),walk(n["right_child"])]
            return i
        walk(tree["tree_structure"])
        trees.append(nodes)
    return trees

def check(c, symbol, x, scores, trees):
    # Compare the standard-library production feature + predictor to vectorized training.
    for i in np.linspace(300,len(c)-2,40,dtype=int):
        if not np.isfinite(x[i]).all():continue
        block=c.iloc[i-240:i+1]
        bars=[[t*60000,b.open,b.high,b.low,b.close,b.volume,0,0,0,b.taker_buy_volume]
              for t,b in zip(block.index,block.itertuples())]
        live=g.inputs(symbol,bars)
        np.testing.assert_allclose(live,x[i],rtol=1e-5,atol=2e-6)
        assert abs(g.score(trees,live)-scores[i])<1e-10

def fit(root,out):
    data={}
    for s in g.PAIRS:
        bars,index=load(root,s,START,BLIND)
        print(s,"index gaps:",int(index.isna().sum()),flush=True)
        data[s]=(bars,index,features(bars,s))
    model={"features":g.FEATURES,"trees":{},"version":1,"train_end_exclusive":"2026-04-01",
           "validation_end_exclusive":"2026-09-01","signal_to_entry_minutes":1}
    matrix={}
    for h in (10,30):
        xx=[]; yy=[]
        for s,(bars,idx,x) in data.items():
            # Bar i is closed at i+1. Reserve one full extra minute. No boundary-crossing labels.
            delta=idx.shift(-2-h)-idx.shift(-2)
            mask=(bars.index>=START)&(bars.index+2+h<VALID)&delta.notna().values&np.isfinite(x).all(axis=1)
            xx.append(x[mask])
            yy.append((delta.values[mask]>0).astype("int8"))
        print("training",h,[len(a) for a in xx],flush=True)
        mat=lgb.Dataset(np.concatenate(xx),label=np.concatenate(yy),feature_name=g.FEATURES)
        booster=lgb.train(dict(objective="binary",learning_rate=0.035,num_leaves=12,max_depth=4,
                            min_data_in_leaf=3500,feature_fraction=0.75,lambda_l2=45,
                            num_threads=6,seed=702,deterministic=True,force_col_wise=True,verbosity=-1),
                          mat,num_boost_round=240)
        trees=export(booster)
        model["trees"][str(h)]=trees
        booster.save_model(str(out/f"fit{h}.txt"))
        for s,(bars,idx,x) in data.items():
            cut=VALID-START
            pred=booster.predict(x[cut:],num_threads=6)
            pred[~np.isfinite(x[cut:]).all(axis=1)]=np.nan
            check(bars.iloc[cut:],s,x[cut:],pred,trees)
            matrix[(s,h)]=(pred,x[cut:,g.FEATURES.index("er60")],idx.values[cut:])
            print(s,h,"quantiles",np.quantile(pred,[.001,.01,.99,.999]),flush=True)
        del mat,xx,yy,booster
    save(out/"fitted.json",model)
    write_arrays(out/"valid.npz",matrix)

def write_arrays(path,matrix):
    np.savez(path,**{s+str(h):np.array(v) for (s,h),v in matrix.items()})

def holdout(root,out):
    lock=json.loads((out/"lock.json").read_text())
    for name,value in lock.items():
        if digest(out/name)!=value: raise ValueError("changed after lock: "+name)
    if (out/"blind.npz").exists(): raise RuntimeError("Blind data already generated")
    m=json.loads((out/"guard_model.json").read_text())
    matrix={}
    for s in g.PAIRS:
        bars,index=load(root,s,BLIND,END)
        print(s,"blind index gaps",int(index.isna().sum()))
        x=features(bars,s)
        for h in (10,30):
            b=lgb.Booster(model_file=str(out/f"fit{h}.txt"))
            assert export(b)==m["trees"][str(h)]
            scores=b.predict(x,num_threads=6)
            scores[~np.isfinite(x).all(axis=1)]=np.nan
            check(bars,s,x,scores,m["trees"][str(h)])
            matrix[(s,h)]=(scores,x[:,g.FEATURES.index("er60")],index.values)
    write_arrays(out/"blind.npz",matrix)

if __name__=="__main__":
    action,root,out=sys.argv[1:]
    out=Path(out)
    out.mkdir(exist_ok=True)
    if action=="train":
        if (out/"lock.json").exists(): raise RuntimeError("Locked")
        fit(Path(root),out)
    elif action=="blind":
        holdout(Path(root),out)
    else: raise ValueError(action)
