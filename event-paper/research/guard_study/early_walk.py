"""Earlier-market replication of the architecture. Never loads the later AQT weights."""
from pathlib import Path
import json, sys
import numpy as np
import lightgbm as lgb
import aqt_baseline as a
from supplemental import load, replay
from study import minute, g, save
from choose import record

FIRST, TRAIN, CUT, START, END = map(minute,("2023-01-01","2023-02-01","2024-03-01","2024-04-01","2025-01-01"))

def main(root,out):
    out.mkdir(parents=True,exist_ok=True)
    xx,yy=[],[]
    matches=[]
    indices={}
    checks={}
    for s in g.PAIRS:
        bars,index=load(root,s,FIRST,END)
        with np.errstate(divide="ignore",invalid="ignore"):
            x=a.features(bars).values
        valid=(bars.volume>0).to_numpy()
        # Use open[i+2] for entry, open[i+32] for expiry, both strictly before CUT.
        diff=index[32:CUT-FIRST]-index[2:CUT-FIRST-30]
        selected=(np.arange(len(diff))>=TRAIN-FIRST)&valid[:len(diff)]&np.isfinite(diff)
        xx.append(x[:len(diff)][selected])
        yy.append((diff[selected]>0).astype("int8"))
        checks[s]=dict(own_train=int(selected.sum()),total_train=sum(len(arr) for arr in yy),
                       missing_train_index=int(np.isnan(index[TRAIN-FIRST:CUT-FIRST]).sum()),
                       missing_test_index=int(np.isnan(index[START-FIRST:]).sum()))
        print(s,checks[s],flush=True)
        ds=lgb.Dataset(np.concatenate(xx),label=np.concatenate(yy),feature_name=a.aqt.FEATURES)
        b=lgb.train(dict(objective="binary",learning_rate=.02,max_depth=4,num_leaves=16,
                         min_data_in_leaf=8000,lambda_l2=60,feature_fraction=.5,
                         bagging_fraction=.7,bagging_freq=1,seed=7,verbosity=-1,
                         deterministic=True,force_col_wise=True,num_threads=6),ds,num_boost_round=600)
        pred=b.predict(x[CUT-FIRST:],num_threads=6)
        mask=valid[CUT-FIRST:]
        er=x[CUT-FIRST:,a.aqt.FEATURES.index("er60")]
        for i in range(START-CUT-1440,len(pred),1440):
            history=slice(i-28*1440,i)
            lo,hi=np.quantile(pred[history][mask[history]],[.0065,.9935])
            day=pred[i:i+1440]
            for j in i+np.flatnonzero(mask[i:i+1440]&((day<=lo)|(day>=hi))):
                p=float(pred[j])
                matches.append((CUT+int(j),-max(p,1-p),s,1 if p>=hi else -1,p,float(er[j])))
        indices[s]=index
        del bars,x,ds,b
    result=dict(checks=checks)
    for extra,key in enumerate(("standard","delayed")):
        orders,summary=replay(matches,indices,FIRST,START,END,extra)
        record(out,"early_"+key,orders)
        result[key]=summary
        print(key,{k:summary[k] for k in ("n","wins","dd","pnl","worst","block95")},flush=True)
    save(out/"early.json",result)

if __name__=="__main__":main(*map(Path,sys.argv[1:]))
