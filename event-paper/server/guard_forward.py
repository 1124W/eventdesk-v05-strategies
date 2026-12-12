"""Read-only paper/observation report. Never modifies or submits orders."""
import argparse
import json
from decimal import Decimal
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from guard_engine import block_reason, direction, PAIRS, PAYOUT, LOSS_STAKES

MIN = 60000

def metrics(results):
    gain=peak=dd=losing=worst=0
    for pnl in results:
        gain+=pnl
        peak=max(peak,gain)
        dd=max(dd,peak-gain)
        losing=losing+1 if pnl<0 else 0
        worst=max(losing,worst)
    return {"笔数":len(results),"胜率%":round(sum(v>0 for v in results)*100/len(results),2) if results else None,
            "净盈亏U":gain/100,"最大回撤U":dd/100,"最长连亏":worst}


def report(db):
    model=json.loads(Path(__file__).with_name("guard_model.json").read_bytes())
    data={}
    for slot,s,raw in db.execute("SELECT slot,symbol,detail FROM guard_observations ORDER BY slot,symbol"):
        data.setdefault(slot//MIN,{})[s]=json.loads(raw)
    if not data:return {"状态":"等待首次完整分钟记录"}
    first,end=min(data),max(data)
    paper=[row[0] for row in db.execute("""SELECT pnl FROM orders WHERE auto_kind='guard_selective'
            AND status IN ('win','loss') AND entry_time BETWEEN ? AND ? ORDER BY entry_time""",
            (first*MIN,end*MIN))]
    actual=metrics(paper)
    history=[]
    results=[]
    ready=0
    unknown=None
    for t,items in data.items():
        if not all(s in items and items[s].get("on_time") and items[s].get("entry_text")
                   and items[s].get("shadow_score") is not None for s in PAIRS):
            continue
        ready+=1
        if unknown or t+30>end:
            continue
        candidates=[]
        for s in PAIRS:
            r=items[s]
            p=r["shadow_score"]
            side=direction(p,0,model["policy"])  # locked all-regimes model
            if side:candidates.append((-abs(p-.5),s,side))
        if not candidates:continue
        _,s,side=min(candidates)
        # Pre-upgrade observations were recorded at 1 U. Never reprice those old rows.
        stake=items[s].get("stake_cents",100)
        if block_reason(t,history,bool(history and t<history[0][1]),daily_loss_cents=stake*LOSS_STAKES):
            continue
        expiry=data.get(t+30,{}).get(s,{}).get("entry_text")
        if not expiry:
            unknown=iso(t+30)
            continue
        win=(Decimal(expiry)-Decimal(items[s]["entry_text"]))*side>0
        pnl=(stake*PAYOUT[30]+50)//100 if win else -stake
        history=[(t,t+30,pnl)]+history[:19]
        results.append(pnl)
    return {"首条UTC":iso(first),"末条UTC":iso(end),"双币准时且评分完整分钟":ready,
            "时段总分钟":end-first+1,"AQT实际已结模拟单":actual,
            "影子模型独立回放_含自动开关关闭期":metrics(results),
            "影子回放因到期缺价停止于UTC":unknown,
            "说明":"影子回放按记录时本金计算，旧版 1 U，新版 20 U。只用准时信号，独立模拟风控和 0.85 净赔率，近 100 天首笔视作空仓，不会修改账本。"}

def iso(t):
    return datetime.fromtimestamp(t*60,timezone.utc).isoformat()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--db",type=Path,default=Path("/data/paper/ledger.sqlite"))
    path=parser.parse_args().db.resolve()
    with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True) as con:
        con.execute("BEGIN")
        print(json.dumps(report(con),ensure_ascii=False,indent=2))
