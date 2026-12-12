"""Add frozen-model ETH scores from completed UTC days to a portable release."""
import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
from features import FEATURES


def export(panel, frozen, end, *, allow_unselected=False):
    cut=pd.Timestamp(end,tz="UTC")
    today=pd.Timestamp.now(tz="UTC").normalize()
    if cut!=cut.normalize() or cut>today:
        raise ValueError("种子数据必须截止于已过去的 UTC 午夜")
    meta=(frozen/"summary.json").read_bytes()
    summary=json.loads(meta)
    if summary["status"]=="EVALUATED":
        lookback=summary["rule"]["lookback_days"]
    elif summary["status"]=="INFEASIBLE" and allow_unselected:
        # 仅缓存真实得分。不可行的组合没有任何交易阈值。
        lookback=28
    else:
        raise ValueError("没有可行冻结规则，不能制作预热数据")
    first=cut-pd.Timedelta(days=lookback)
    frame=pd.read_parquet(panel,columns=["symbol","ts",*FEATURES],filters=[("symbol","==",summary["symbol"])])
    frame["ts"]=pd.to_datetime(frame["ts"],utc=True)
    frame=frame.loc[frame.ts.ge(first)&frame.ts.lt(cut)].sort_values("ts")
    if frame.ts.duplicated().any() or not frame.ts.eq(frame.ts.dt.floor("min")).all():
        raise ValueError("ETH 预热面板的分钟不唯一或未对齐")
    valid=np.isfinite(frame[FEATURES].to_numpy(dtype=np.float32)).all(axis=1)
    frame=frame.loc[valid]
    if frame.ts.dt.normalize().nunique()<10 or len(frame)<1000:raise ValueError("近期真实历史评分不足")
    x=frame[FEATURES].to_numpy(dtype=np.float32)
    total=np.zeros(len(x))
    for seed in summary["model_seeds"]:
        name=f"model-{seed}.txt"
        digest=summary["model_sha256"][name]
        path=frozen/name
        raw=path.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=digest:raise ValueError("模型哈希不匹配")
        total+=lgb.Booster(model_str=raw.decode("utf-8")).predict(x,num_threads=4)
    if len(summary["model_sha256"])!=5:raise ValueError("要求五个冻结模型")
    result=pd.DataFrame({"slot":frame.ts.astype("datetime64[ms, UTC]").astype("int64"),"score":total/5})
    with tempfile.TemporaryDirectory(dir=frozen) as tmp:
        path=Path(tmp)/"score_seed.csv"
        result.to_csv(path,index=False)
        manifest={"model_sha256":hashlib.sha256(meta).hexdigest(),"file_sha256":hashlib.sha256(path.read_bytes()).hexdigest(),
                  "first":first.isoformat(),"end_exclusive":cut.isoformat(),"scores":len(result)}
        with Path(panel).open("rb") as source:
            manifest["input_panel_sha256"]=hashlib.file_digest(source,"sha256").hexdigest()
        desc=Path(tmp)/"score_seed.json"
        desc.write_text(json.dumps(manifest,indent=2),encoding="utf8")
        os.replace(path,frozen/path.name)
        os.replace(desc,frozen/desc.name)
    return manifest


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--panel",required=True,type=Path)
    p.add_argument("--frozen",required=True,type=Path)
    p.add_argument("--end",required=True,help="已完成自然日的右边界，如 2026-12-08")
    p.add_argument("--allow-unselected",action="store_true",help="为 INFEASIBLE 组合缓存评分用于展示")
    args=p.parse_args()
    print(json.dumps(export(args.panel,args.frozen,args.end,allow_unselected=args.allow_unselected),indent=2))
