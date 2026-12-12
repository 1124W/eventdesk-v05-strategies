"""Nonoverlapping November transfer: native HiBT closed M5, independent official M1 endpoint checks."""
import argparse
import csv
import gzip
import io
import time
from pathlib import Path

import requests
import timing_study as study
from timing_study import bt, clocks, compare, mix, np, train_mix
from check_consensus import URL, price

HERE=Path(__file__).resolve().parent
ARCHIVE=study.SOURCE/"hibt_history/early_nov_202611"
START=bt.io.old.midnight("2026-11-01")
END=bt.io.old.midnight("2026-11-16")+9*60*bt.M
BEGIN=START-288*bt.lib.M5
M5=ARCHIVE/"BTCUSDT-index-M5.csv.gz"
M1=ARCHIVE/"BTCUSDT-index-execution-M1.csv.gz"
MANIFEST=ARCHIVE/"manifest.json"
REPORT=HERE/"timing_early_nov.json"


def request(session,period,stamp,count):
    for attempt in range(4):
        try:
            response=session.get(URL,params=dict(symbol="btc_usdt",type=period,start=stamp,limit=count),timeout=(6,15))
            if response.status_code==429:
                time.sleep(max(2**attempt,int(response.headers.get("Retry-After","1"))))
                continue
            response.raise_for_status()
            reply=response.json()
            if reply.get("code")!=0 or not isinstance(reply.get("data"),list):
                raise ValueError("Invalid HiBT candle response")
            return reply["data"]
        except (requests.Timeout,requests.ConnectionError):
            if attempt==3:
                raise
            time.sleep(1+attempt)
    raise RuntimeError("Rate limit persisted")


def decode_rows(raw):
    bars={}
    for row in raw:
        if len(row)!=5:
            raise ValueError("Unexpected public index candle")
        o,h,l,c=map(price,row[:4])
        stamp=int(row[4])
        if stamp in bars or not l<=min(o,c)<=max(o,c)<=h:
            raise ValueError("Unexpected duplicate or inconsistent prices")
        bars[stamp]=(o,h,l,c)
    return bars


def write_candles(path,bars):
    path.parent.mkdir(exist_ok=True,parents=True)
    csv_out=io.StringIO(newline="")
    writer=csv.writer(csv_out,lineterminator="\n")
    writer.writerow(("time","open","high","low","close"))
    writer.writerows((stamp,*bars[stamp]) for stamp in sorted(bars))
    temp=path.with_suffix(".tmp")
    temp.write_bytes(gzip.compress(csv_out.getvalue().encode("ascii"),mtime=0))
    temp.replace(path)


def read_candles(path):
    with gzip.open(path,"rt",encoding="ascii",newline="") as source:
        return {int(r["time"]):tuple(price(r[k]) for k in ("open","high","low","close")) for r in csv.DictReader(source)}


def fetch_m5():
    with requests.Session() as session:
        payload=request(session,"M5",END-bt.lib.M5,5000)
    mapped={k:v for k,v in decode_rows(payload).items() if BEGIN<=k<END}
    if set(mapped)!=set(range(BEGIN,END,bt.lib.M5)):
        raise ValueError("Official M5 grid is not complete for the requested history")
    write_candles(M5,mapped)
    return mapped


def prepare(source):
    timeline=sorted(source)
    if timeline!=list(range(BEGIN,END,bt.lib.M5)):
        raise ValueError("Expected full canonical M5 grid")
    bars=[tuple(float(v) for v in source[t]) for t in timeline]
    t=np.arange(START,END-bt.HORIZON,bt.lib.M5,dtype=np.int64)
    regimes,features,entries,exits=[],[],[],[]
    for stamp in t:
        pos=(int(stamp)-BEGIN)//bt.lib.M5
        state,choices=compare.adaptive.facts(bars[pos-bt.lib.LOOKBACK:pos])
        regimes.append(bt.lib.REGIMES.index(state))
        features.append([choices[c] for c in compare.IDS])
        entries.append(bars[pos][0])
        exits.append(bars[pos+bt.HORIZON//bt.lib.M5][0])
    data=dict(t=t,r=np.array(regimes,np.int8),s=np.array(features,np.int8),entry_px=np.array(entries),exit_px=np.array(exits))
    data["x"]=train_mix.features(data)
    data["y"]=np.sign(data["exit_px"]-data["entry_px"]).astype(np.int8)
    return data


def decision_sets(data):
    records=[]
    for name,model in (("library",bt.lib.load_model()),("factor_mix",mix.load_model())):
        if bt.millis(model["cutoff"])!=START:
            raise ValueError("Expected November 1 freeze for transfer")
        side=study.signals(data,name,model["regimes"])
        all_rows=[]
        for scheme in study.SCHEMES:
            _,accepted,_=study.admit(data["t"],side,scheme)
            for i in np.flatnonzero(accepted):
                t=int(data["t"][i])
                all_rows.append((name,scheme,int(side[i]),t,t+bt.HORIZON))
        records.append((name,model,side,all_rows))
    return records


def target_checks(records):
    # Up to three spread-out orders for each model/clock/direction, both legs included.
    # This selection is independent of outcome, prices and the observed M1/M5 deltas.
    required=set()
    strata={}
    all_ends=set()
    for name,_,_,admitted in records:
        for row in admitted:
            strata.setdefault(row[:3],[]).append(row)
            all_ends.update(row[3:])
    for group in strata.values():
        for i in sorted({0,(len(group)-1)//2,len(group)-1}):
            required.update(group[i][3:])
    return (all_ends if len(all_ends)<=180 else required),all_ends


def fetch_m1(targets,cache):
    with requests.Session() as session:
        pending=sorted(set(targets)-set(cache))
        for i,t in enumerate(pending):
            started=time.monotonic()
            found=decode_rows(request(session,"M1",t,1))
            if t in found:
                cache[t]=found[t]
            if (i+1)%25==0:
                write_candles(M1,cache)
            time.sleep(max(0,.4-(time.monotonic()-started)))
    write_candles(M1,cache)


def run(refresh):
    bars=fetch_m5() if refresh or not M5.exists() else read_candles(M5)
    data=prepare(bars)
    records=decision_sets(data)
    targets,all_ends=target_checks(records)
    print(f"native M5 bars {len(bars)}, planned M1 checks {len(targets)}/{len(all_ends)} unique actual order endpoints",flush=True)
    m1=read_candles(M1) if M1.exists() else {}
    if refresh or not M1.exists():
        fetch_m1(targets,m1)
    unavailable=sorted(targets-m1.keys())
    bad=[dict(time=t,m5_open=str(bars[t][0]),m1_open=str(m1[t][0])) for t in sorted(targets & m1.keys()) if bars[t][0]!=m1[t][0]]
    coverage=dict(m5_count=len(bars),expected_m5=(END-BEGIN)//bt.lib.M5,closed_input_bars=288,
                  warmup_start=bt.io.old.iso(BEGIN),unique_execution_endpoints=len(all_ends),requested_m1=len(targets),
                  returned_m1=len(targets)-len(unavailable),matching_m1=len(targets)-len(unavailable)-len(bad),
                  mismatched_m1=len(bad),missing_m1=len(unavailable),all_minutes_verified=False,
                  m1_check_method="若实际端点不超过180个则全部核对；否则按模型、时钟和方向取首、中、末笔的开仓和到期分钟，去重后核对。",
                  selected_strata=sum(len({(r[0],r[1],r[2]) for r in admitted}) for *_,admitted in records))
    manifest=dict(source=URL,symbol="btc_usdt",research_start=bt.io.old.iso(START),end_exclusive=bt.io.old.iso(END),
                  covered_start=bt.io.old.iso(BEGIN),m5_sha256=bt.io.sha(M5),m1_sha256=bt.io.sha(M1),coverage=coverage,
                  checked_m1_ms=sorted(targets),unavailable_m1_ms=unavailable,mismatches=bad)
    bt.io.write(MANIFEST,manifest)
    models=[]
    for name,model,side,_ in records:
        summary=study.summaries(None,"hibt",name,data,side,[(START,END)])
        models.append({"id":name,"label":study.LABELS[name],"cutoff":model["cutoff"],"schemes":summary["schemes"]})
    result=dict(version=clocks.VERSION,symbol="BTCUSDT",start=bt.io.old.iso(START),end_exclusive=bt.io.old.iso(END),
                duration_seconds=1800,stake_u=250,winning_payout=.853,coverage=coverage,models=models,
                method="11月1日冻结的两个策略原样评估，沿用七种预先固定的时钟和单仓规则。观察与后来十天窗口没有重叠。",
                price_basis="所有入场及到期都在5分钟边界，统一采用官方M5开盘价代理。以同币同分钟的官方M1开盘独立核对实际端点。未核验全部中间M1连续性，逐秒成交价未知。",
                m5_sha256=manifest["m5_sha256"],m1_sha256=manifest["m1_sha256"],manifest_sha256=bt.io.sha(MANIFEST))
    bt.io.write(REPORT,result)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--refresh",action="store_true")
    run(cli.parse_args().refresh)
