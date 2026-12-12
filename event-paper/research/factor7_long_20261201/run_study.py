"""Causal, frozen seven-factor 10m/30m research replay; no production mutations."""
import csv
import gzip
import hashlib
import json
import math
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = ROOT/'outputs/factor7_long_20261201'
sys.path.insert(0,str(ROOT/'event-paper'))
from strategies30 import adaptive30, library30, regime_mix

M, M5, DAY = 60000, 300000, 86400000
BJ = timezone(timedelta(hours=8))
FAMILIES = regime_mix.FAMILIES
PROTO = json.loads((HERE/'protocol.json').read_text(encoding='utf8'))
CURRENT = json.loads((ROOT/'event-paper/strategies30/regime_mix_model.json').read_text(encoding='utf8'))
FOLDS = json.loads((ROOT/'event-paper/research/adaptive30/regime_mix.json').read_text(encoding='utf8'))['annual_folds']


def ms(s):
    return int(pd.Timestamp(s).timestamp()*1000)


def iso(t):
    return datetime.fromtimestamp(int(t)/1000,BJ).isoformat(timespec='seconds')


def sha(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for block in iter(lambda:f.read(8*1024*1024),b''):h.update(block)
    return h.hexdigest()


def write(name,obj):
    (OUT/name).write_text(json.dumps(obj,ensure_ascii=False,allow_nan=False,indent=2),encoding='utf8')


def load_source():
    long=ROOT/'outputs/binance_history_followup_20261128/BTCUSDT-spot-1m-verified.csv.gz'
    month=ROOT/'outputs/factor7_month_20261201/BTCUSDT-spot-monthly-verified.csv.gz'
    assert sha(long)=='d06fe12c8c1798642ecbdbd20d1d4ecf023e69b43b492763ac731fa3aca3e2f1'
    assert sha(ROOT/'event-paper/strategies30/regime_mix_model.json')==PROTO['current_model_sha256']
    cache=OUT/'source_ohlc.npz'
    evidence_file=OUT/'source_evidence.json'
    if cache.exists() and evidence_file.exists():
        evidence=json.loads(evidence_file.read_text(encoding='utf8'))
        if evidence['long_sha256']==sha(long) and evidence['monthly_sha256']==sha(month):
            z=np.load(cache)
            print('Reusing frozen source',evidence['end_exclusive_beijing'],flush=True)
            return z['t'],z['ohlc'],evidence
    print('Loading verified long source...',flush=True)
    a=pd.read_csv(long,usecols=['open_time_ms','open','high','low','close']).rename(columns={'open_time_ms':'time'})
    b=pd.read_csv(month,usecols=['time','open','high','low','close'])
    common=a[a.time>=int(b.time.iloc[0])]
    overlap=common.merge(b,on='time',suffixes=('_a','_b'))
    for col in ('open','high','low','close'):
        assert np.array_equal(overlap[col+'_a'].to_numpy(),overlap[col+'_b'].to_numpy()),col
    merged=pd.concat([a,b[b.time>int(a.time.iloc[-1])]],ignore_index=True)
    session=requests.Session()
    r=session.get('https://data-api.binance.vision/api/v3/time',timeout=20);r.raise_for_status()
    clock=r.json();end=int(clock['serverTime'])//M*M
    cursor=int(merged.time.iloc[-1])+M
    pages=[];extra=[]
    while cursor<end:
        q={'symbol':'BTCUSDT','interval':'1m','startTime':cursor,'endTime':end-1,'limit':1000}
        r=session.get('https://data-api.binance.vision/api/v3/klines',params=q,timeout=25)
        r.raise_for_status();rows=r.json();assert isinstance(rows,list) and rows
        pages.append({'url':r.url,'response':rows})
        for row in rows:
            t=int(row[0])
            if t>=end:continue
            assert t%M==0 and int(row[6])==t+M-1
            extra.append((t,*map(float,row[1:5])))
        last=int(rows[-1][0]);assert last>=cursor;cursor=last+M
    if extra:
        assert [r[0] for r in extra]==list(range(int(merged.time.iloc[-1])+M,end,M))
        merged=pd.concat([merged,pd.DataFrame(extra,columns=['time','open','high','low','close'])],ignore_index=True)
    with gzip.open(OUT/'latest_rest_pages.json.gz','wt',encoding='utf8') as f:json.dump(pages,f)
    t=merged.time.to_numpy(dtype=np.int64)
    ohlc=merged[['open','high','low','close']].to_numpy(dtype=float)
    assert np.all(np.diff(t)>0) and np.all(t%M==0)
    assert np.all(np.isfinite(ohlc)) and np.all(ohlc>0)
    assert np.all(ohlc[:,1]>=np.maximum(ohlc[:,0],ohlc[:,3]))
    assert np.all(ohlc[:,2]<=np.minimum(ohlc[:,0],ohlc[:,3]))
    gaps=np.diff(t)//M-1
    evidence={'long_path':str(long),'long_sha256':sha(long),'monthly_path':str(month),
        'monthly_sha256':sha(month),'overlap_rows_equal':len(overlap),'new_rest_rows':len(extra),
        'server_time_response':clock,'rows':len(t),'first_beijing':iso(t[0]),'last_beijing':iso(t[-1]),
        'end_exclusive_ms':end,'end_exclusive_beijing':iso(end),
        'missing_minutes':int(gaps.sum()),'gap_ranges':int((gaps>0).sum()),'duplicates':0,
        'latest_rest_sha256':sha(OUT/'latest_rest_pages.json.gz')}
    np.savez_compressed(cache,t=t,ohlc=ohlc)
    write('source_evidence.json',evidence)
    return t,ohlc,evidence


def aggregate(t,raw):
    first=np.flatnonzero(t%M5==0);first=first[first+4<len(t)]
    first=first[t[first+4]==t[first]+4*M]
    index=first[:,None]+np.arange(5)
    bars=np.column_stack([raw[first,0],raw[index,1].max(axis=1),raw[index,2].min(axis=1),raw[first+4,3]])
    opened=t[first]
    i=np.arange(287,len(opened))
    i=i[opened[i]-opened[i-287]==287*M5]
    return opened,bars,i


def roll(v,n,kind='mean',shift=0):
    r=pd.Series(v).shift(shift).rolling(n,min_periods=n)
    return getattr(r,kind)().to_numpy()


def vector_facts(opened,bars,last):
    """Batch-equivalent formulas; audited below against original pure-Python facts."""
    o,h,l,c=bars.T
    n=len(bars)
    choices=np.zeros((n,len(adaptive30.CANDIDATES)),dtype=np.int8)
    ids=list(adaptive30.CANDIDATES)
    states=np.zeros(n,dtype=np.int8)
    move24=np.full(n,np.nan)
    for begin in range(0,len(last),8192):
        ix=last[begin:begin+8192]
        close=c[ix[:,None]+np.arange(-282,1,6)]
        prices=np.column_stack([o[ix-287],close])
        returns=np.log(prices[:,1:]/prices[:,:-1])
        scale=np.sqrt((returns*returns).sum(axis=1))
        strength=np.divide(returns.sum(axis=1),scale,out=np.zeros(len(ix)),where=scale!=0)
        last6=returns[:,-12:].sum(axis=1)
        states[ix]=np.where((strength>.75)&(last6>0),0,np.where((strength<-.75)&(last6<0),1,2))
        move24[ix]=strength
        for name,(family,p) in library30.CANDIDATES.items():
            col=ids.index(name)
            if family=='trend':
                choices[ix,col]=np.sign(close[:,-p['fast_m30']:].mean(axis=1)-close[:,-p['slow_m30']:].mean(axis=1)).astype(np.int8)
            elif family=='momentum':
                r=returns[:,-p['lookback_m30']:]
                scale=np.sqrt((r*r).sum(axis=1))
                val=np.divide(r.sum(axis=1),scale,out=np.zeros(len(ix)),where=scale!=0)
                choices[ix,col]=np.where(np.abs(val)>=p['threshold'],np.sign(val),0).astype(np.int8)
            elif family=='reversion':
                history=c[ix[:,None]+np.arange(-p['lookback_m5'],0)]
                center=history.mean(axis=1)
                sd=np.sqrt(((history-center[:,None])**2).mean(axis=1))
                sd[np.ptp(history,axis=1)==0]=0
                offset=c[ix]-center
                choices[ix,col]=np.where((sd>0)&(np.abs(offset)>=p['deviations']*sd),-np.sign(offset),0).astype(np.int8)
    for name,(family,p) in adaptive30.CANDIDATES.items():
        col=ids.index(name)
        if family=='breakout':
            upper=roll(h,p['lookback_m5'],'max',1);lower=roll(l,p['lookback_m5'],'min',1)
            choices[:,col]=np.where(c>upper,1,np.where(c<lower,-1,0))
        elif family=='williams_reentry':
            period=p['period_m5'];edge=p['extreme_pct']
            hi=roll(h,period,'max');lo=roll(l,period,'min')
            pos=np.divide(100*(c-lo),hi-lo,out=np.full(n,np.nan),where=hi>lo)
            prior=np.roll(pos,1)
            choices[:,col]=np.where((prior<=edge)&(pos>edge),1,np.where((prior>=100-edge)&(pos<100-edge),-1,0))
        elif family=='keltner_break':
            period=p['period_m5'];multiple=p['range_multiple'];alpha=2/(period+1)
            ema=np.roll(c,3*period).copy()
            for lag in range(3*period-1,0,-1):ema+=alpha*(np.roll(c,lag)-ema)
            prev=np.roll(c,1)
            tr=np.maximum(h,prev)-np.minimum(l,prev)
            atr=roll(tr,period,'mean',1)
            upper,lower=ema+multiple*atr,ema-multiple*atr
            choices[:,col]=np.where((atr>0)&(prev<=upper)&(c>upper),1,np.where((atr>0)&(prev>=lower)&(c<lower),-1,0))
        elif family=='wick_reversal':
            span=h-l;trend=np.roll(c,1)-np.roll(o,p['prior_m5'])
            lower=np.minimum(o,c)-l;upper=h-np.maximum(o,c);fraction=p['min_wick_fraction']
            choices[:,col]=np.where((span>0)&(trend<0)&(lower>=fraction*span)&(upper<=.15*span),1,
                np.where((span>0)&(trend>0)&(upper>=fraction*span)&(lower<=.15*span),-1,0))
    x=np.column_stack([choices[:,[ids.index(name) for name in regime_mix.MEMBERS[f]]].mean(axis=1) for f in FAMILIES])
    return {'t':opened[last]+M5,'bar_ix':last,'r':states[last],'s':choices[last],
            'x':x[last],'move24':move24[last]}


def audit_facts(opened,bars,data):
    rng=np.random.default_rng(20261201)
    n=len(data['t'])
    selected=np.unique(np.r_[np.linspace(0,n-1,2000).astype(int),rng.integers(0,n,12000),
        np.argsort(np.abs(np.abs(data['move24'])-.75))[:1000]])
    ids=list(adaptive30.CANDIDATES)
    errors=[]
    for k in selected:
        i=int(data['bar_ix'][k]);window=[tuple(map(float,x)) for x in bars[i-287:i+1]]
        state,signals=adaptive30.facts(window)
        expected=np.array([signals[name] for name in ids],dtype=np.int8)
        if state!=library30.REGIMES[int(data['r'][k])] or not np.array_equal(expected,data['s'][k]):
            errors.append({'decision_beijing':iso(data['t'][k]),'state_expected':state,
                'state_actual':library30.REGIMES[int(data['r'][k])],
                'candidate_differences':[ids[j] for j in np.flatnonzero(expected!=data['s'][k])]})
            if len(errors)>20:break
    write('factor_equivalence.json',{'sample_count':len(selected),'errors':errors,
        'seed':20261201,'original_function':'strategies30.adaptive30.facts'})
    assert not errors,errors
    print('Original facts equivalent on',len(selected),'windows',flush=True)


def probabilities(data,policies):
    p=np.full(len(data['t']),.5)
    side=np.zeros(len(data['t']),dtype=np.int8)
    cutoff=np.zeros(len(data['t']),dtype=np.int64)
    for start,end,model in policies:
        for regime,row in model['regimes'].items():
            mask=(data['t']>=start)&(data['t']<end)&(data['r']==library30.REGIMES.index(regime))
            ix=np.flatnonzero(mask)
            w=np.array([row['weights'][f] for f in FAMILIES])
            z=data['x'][ix]@w
            prob=1/(1+np.exp(-np.clip(z,-36,36)))
            p[ix]=prob;cutoff[ix]=ms(model['cutoff']) if 'cutoff' in model else start
            if row['enabled']:
                side[ix]=np.where(prob>=regime_mix.THRESHOLD,1,
                    np.where(prob<=1-regime_mix.THRESHOLD,-1,0))
    return side,p,cutoff


def replay(data,side,prob,cutoff,t,raw,start,end,horizon):
    d=data['t'];eligible=(d>=start)&(d+(horizon*M)<end)
    raw_ix=np.flatnonzero(eligible&(side!=0))
    selected=[];available=-1
    for ix in raw_ix:
        if d[ix]<available:continue
        selected.append(ix);available=int(d[ix])+horizon*M
    ix=np.array(selected,dtype=np.int64)
    enter=d[ix];expire=enter+horizon*M
    a,b=np.searchsorted(t,enter),np.searchsorted(t,expire)
    inside=(a<len(t))&(b<len(t))
    assert inside.all()
    known=(t[a]==enter)&(t[b]==expire)&(b-a==horizon)
    ep=np.where(t[a]==enter,raw[a,0],np.nan);xp=np.where(t[b]==expire,raw[b,0],np.nan)
    delta=np.sign(xp-ep)
    outcome=np.full(len(ix),2,dtype=np.int8)
    outcome[known&(delta==0)]=0
    outcome[known&(delta==side[ix])]=1
    outcome[known&(delta!=0)&(delta!=side[ix])]=-1
    pnl=np.select([outcome==1,outcome==-1],[21325,-25000],default=0).astype(np.int64)
    frame=pd.DataFrame({'entry_ms':enter,'expiry_ms':expire,'direction':side[ix],
        'regime':data['r'][ix],'entry_price':ep,'expiry_price':xp,
        'outcome':outcome,'pnl_cents':pd.Series(pnl).mask(outcome==2),
        'probability_up':prob[ix],'model_cutoff_ms':cutoff[ix]})
    frame['entry_beijing']=[iso(x) for x in enter];frame['expiry_beijing']=[iso(x) for x in expire]
    frame['date']=[x[:10] for x in frame.entry_beijing]
    assert not frame.entry_ms.duplicated().any()
    if len(frame)>1:assert np.all(frame.entry_ms.to_numpy()[1:]>=frame.expiry_ms.to_numpy()[:-1])
    info={'opportunities':int(eligible.sum()),'raw_signals':len(raw_ix),
        'blocked_by_position':len(raw_ix)-len(ix),
        'excluded_unexpired_signals':int(((d>=start)&(d<end)&(d+horizon*M>=end)&(side!=0)).sum()),
        'regime_opportunity_counts':{name:int((eligible&(data['r']==j)).sum()) for j,name in enumerate(library30.REGIMES)}}
    return frame,info


def wilson(w,n):
    if not n:return None
    z=1.959963984540054;p=w/n;den=1+z*z/n
    center=(p+z*z/(2*n))/den
    radius=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/den
    return [center-radius,center+radius]


def metrics(frame,start,end):
    counts=Counter(map(int,frame.outcome))
    w,l,tie,unknown=counts[1],counts[-1],counts[0],counts[2]
    cash=frame.pnl_cents.fillna(0).to_numpy(dtype=np.int64)
    curve=np.r_[0,cash.cumsum()]
    run=longest=0
    for x in frame.outcome:
        run=run+1 if x==-1 else 0;longest=max(longest,run)
    return {'orders':len(frame),'wins':w,'losses':l,'ties':tie,'unknown':unknown,
        'up':int((frame.direction==1).sum()),'down':int((frame.direction==-1).sum()),
        'win_rate':w/(w+l) if w+l else None,'net_u':int(cash.sum())/100,
        'max_drawdown_u':int((np.maximum.accumulate(curve)-curve).max())/100,
        'max_loss_streak':longest,'daily_orders':len(frame)/((end-start)/DAY),
        'wilson95':wilson(w,w+l),'break_even_bonus':l/w if w else None,
        'return_on_stakes':int(cash.sum())/(25000*(w+l+tie)) if w+l+tie else None,
        'payout_sensitivity_u':{str(b):round(250*(w*b-l),2) for b in PROTO['capital']['payout_sensitivity']}}


def weekly_bootstrap(frame,start,end):
    monday=ms('1970-01-05T00:00:00+08:00')
    begin=(start-monday)//(7*DAY);last=(end-1-monday)//(7*DAY)
    n=last-begin+1
    group=(frame.entry_ms.to_numpy()-monday)//(7*DAY)-begin
    counts=np.zeros((n,2),dtype=np.int64)
    for j,outcome in enumerate((1,-1)):np.add.at(counts[:,j],group,(frame.outcome==outcome).astype(int))
    draw=np.random.default_rng(20261201).integers(0,n,size=(2000,n))
    samples=counts[draw].sum(axis=1);den=samples.sum(axis=1);good=den>0
    rates=samples[good,0]/den[good]
    pnl=(samples[:,0]*21325-samples[:,1]*25000)/100
    return {'calendar_weeks':int(n),'draws':2000,'seed':20261201,
        'win_rate_percentile95':[float(x) for x in np.quantile(rates,[.025,.975])] if len(rates) else None,
        'net_u_percentile95':[float(x) for x in np.quantile(pnl,[.025,.975])],
        'positive_net_fraction':float((pnl>0).mean())}


def panels(frame,start,end):
    out={'all':metrics(frame,start,end),'annual':[],'monthly':[],'regimes':[],'directions':[]}
    dates=pd.date_range(pd.Timestamp(start,unit='ms',tz='UTC').tz_convert('Asia/Shanghai').normalize(),
        pd.Timestamp(end-1,unit='ms',tz='UTC').tz_convert('Asia/Shanghai').normalize(),freq='D')
    groups={k:g for k,g in frame.groupby('date',sort=True)}
    empty=frame.iloc[:0]
    out['daily']=[]
    for d in dates:
        key=d.strftime('%Y-%m-%d');g=groups.get(key,empty)
        counts=Counter(map(int,g.outcome))
        out['daily'].append({'date':key,'entry_ms':int(d.timestamp()*1000),'orders':len(g),
            'wins':counts[1],'losses':counts[-1],'ties':counts[0],'unknown':counts[2],
            'net_u':int(g.pnl_cents.sum())/100})
    for grain,key in [('Y','annual'),('M','monthly')]:
        labels=sorted(set(d.strftime('%Y' if grain=='Y' else '%Y-%m') for d in dates))
        for label in labels:
            left=ms(label+('-01-01' if grain=='Y' else '-01')+'T00:00:00+08:00')
            stamp=pd.Timestamp(left,unit='ms',tz='UTC').tz_convert('Asia/Shanghai')
            right=int((stamp+(pd.DateOffset(years=1) if grain=='Y' else pd.DateOffset(months=1))).timestamp()*1000)
            a,b=max(start,left),min(end,right)
            g=frame[(frame.entry_ms>=a)&(frame.entry_ms<b)]
            out[key].append({'period':label,'start_ms':a,'end_ms':b,**metrics(g,a,b)})
    for j,name in enumerate(library30.REGIMES):
        q=metrics(frame[frame.regime==j],start,end);q['daily_orders']=None
        out['regimes'].append({'period':name,**q})
    for j,name in ((1,'up'),(-1,'down')):
        out['directions'].append({'period':name,**metrics(frame[frame.direction==j],start,end)})
    out['weekly_cluster_bootstrap']=weekly_bootstrap(frame,start,end)
    return out


def compare_prior(frame,end):
    old_end=ms('2026-11-01T00:00:00+08:00')
    subset=frame[(frame.entry_ms>=ms('2020-01-01T00:00:00+08:00'))&(frame.expiry_ms<old_end)]
    db=sqlite3.connect('file:'+str(ROOT/'outputs/binance_btc_research/timing_trades.sqlite')+'?mode=ro',uri=True)
    rows=db.execute("SELECT entry_ms,settlement_ms,direction,regime,entry_price,settlement_price,pnl_cents FROM timing_trades WHERE market='spot' AND model='factor_mix' AND scheme='first_m5' ORDER BY entry_ms").fetchall();db.close()
    old={r[0]:r for r in rows};now={int(r.entry_ms):r for r in subset.itertuples(index=False)}
    missing=sorted(set(old)-set(now));added=sorted(set(now)-set(old));different=[]
    for t in sorted(set(old)&set(now)):
        a,b=old[t],now[t]
        values=(int(b.expiry_ms),int(b.direction),library30.REGIMES[int(b.regime)],
            float(b.entry_price) if math.isfinite(b.entry_price) else None,
            float(b.expiry_price) if math.isfinite(b.expiry_price) else None,
            int(b.pnl_cents) if b.outcome!=2 else None)
        if a[1:]!=values:different.append({'entry_ms':t,'old':a[1:],'new':values})
    expected=json.loads((ROOT/'event-paper/research/adaptive30/timing_comparison.json').read_text(encoding='utf8'))
    m=next(m for m in expected['models'] if m['id']=='factor_mix')
    target=next(s for s in m['spot_walk_forward']['schemes'] if s['id']=='first_m5')['all']
    actual=metrics(subset,ms('2020-01-01T00:00:00+08:00'),old_end)
    return {'old_orders':len(old),'new_orders':len(now),'missing_old_entry_ms':missing,
        'added_entry_ms':added,'different_rows':different,'old_summary':target,'new_summary':actual,
        'identical':not missing and not added and not different,
        'note':'Prior source SHA differs from fully verified/refilled source; any mismatch is disclosed rather than retuning model.'}


def serialize_trades(frame):
    cols=['entry_ms','expiry_ms','direction','regime','entry_price','expiry_price','outcome','pnl_cents','probability_up','model_cutoff_ms']
    rows=[]
    for row in frame[cols].itertuples(index=False,name=None):
        rows.append([None if not math.isfinite(v) else int(v) if j in (0,1,2,3,6,7,9)
            else float(v) for j,v in enumerate(row)])
    return cols,rows


def paired_entry_comparison(frame30,t,raw,start,end):
    """Hold the 30m-admitted entry times fixed, isolate only expiry-price horizon."""
    frame10=frame30.copy()
    expiry=frame10.entry_ms.to_numpy()+10*M
    entry=frame10.entry_ms.to_numpy()
    a,b=np.searchsorted(t,entry),np.searchsorted(t,expiry)
    known=(t[a]==entry)&(t[b]==expiry)&(b-a==10)
    ep=np.where(t[a]==entry,raw[a,0],np.nan)
    xp=np.where(t[b]==expiry,raw[b,0],np.nan)
    change=np.sign(xp-ep);side=frame10.direction.to_numpy()
    outcome=np.full(len(frame10),2,dtype=np.int8)
    outcome[known&(change==0)]=0
    outcome[known&(change==side)]=1
    outcome[known&(change!=0)&(change!=side)]=-1
    frame10['expiry_ms']=expiry;frame10['expiry_price']=xp
    frame10['outcome']=outcome
    cash=np.select([outcome==1,outcome==-1],[21325,-25000],default=0)
    frame10['pnl_cents']=pd.Series(cash,index=frame10.index).mask(outcome==2)
    return {'basis':'Both horizons use exactly the original 30m single-position admitted entry times; no extra 10m opportunities.',
        'orders':len(frame30),'10':metrics(frame10,start,end),'30':metrics(frame30,start,end)}


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/'protocol.json').write_bytes((HERE/'protocol.json').read_bytes())
    write('frozen_models.json',{'current':CURRENT,'annual_folds':FOLDS})
    t,raw,evidence=load_source();end=evidence['end_exclusive_ms']
    cache=OUT/'features.npz'
    opened,bars,last=aggregate(t,raw)
    if cache.exists():
        z=np.load(cache)
        if int(z['end_ms'])==end:
            data={k:z[k] for k in ('t','bar_ix','r','s','x','move24')}
        else:cache.unlink();data=vector_facts(opened,bars,last)
    else:data=vector_facts(opened,bars,last)
    print('Prepared',len(data['t']),'eligible M5 decisions',flush=True)
    audit_facts(opened,bars,data)
    np.savez_compressed(cache,**data,end_ms=end)
    long_start=ms('2018-01-01T00:00:00+08:00')
    walk_start=ms('2020-01-01T00:00:00+08:00')
    frozen=ms(CURRENT['cutoff'])
    policies=[(int(f['start_ms']),int(f['end_exclusive_ms']),{'regimes':f['regime_policy']}) for f in FOLDS]
    policies.append((frozen,end,CURRENT))
    configs=[('walk_forward','历年冻结模型向前回测',walk_start,policies),
             ('current_frozen','当前线上模型历史回放',long_start,[(long_start,end,CURRENT)])]
    result={'meta':{'study_id':PROTO['study_id'],'timezone':'Asia/Shanghai','symbol':'BTCUSDT',
        'stake_u':250,'winning_net_bonus':.853,'cadence_minutes':5,'model_sha256':PROTO['current_model_sha256'],
        'data_first_beijing':evidence['first_beijing'],'data_end_exclusive_beijing':evidence['end_exclusive_beijing'],
        'data_end_exclusive_ms':end,'current_model_cutoff':CURRENT['cutoff'],'protocol':PROTO,
        'source_evidence':evidence,'regime_mapping':{str(i):n for i,n in enumerate(library30.REGIMES)},
        'outcome_mapping':{'1':'win','-1':'loss','0':'tie','2':'unknown'},
        'family_labels':json.loads((ROOT/'event-paper/research/adaptive30/regime_mix.json').read_text(encoding='utf8'))['family_labels'],
        'code_hashes':{name:sha(HERE/name) for name in ('run_study.py','protocol.json')}},'modes':[]}
    current_frames={};verification={}
    for mode,label,start,policy in configs:
        side,prob,cutoff=probabilities(data,policy)
        record={'id':mode,'label':label,'start_ms':start,'end_ms':end,'scenarios':{},
            'description':PROTO['model_modes'][mode]['model_schedule']}
        for horizon in (10,30):
            frame,info=replay(data,side,prob,cutoff,t,raw,start,end,horizon)
            stats=panels(frame,start,end);stats['all'].update(info)
            filename=f'orders_{mode}_{horizon}m.csv'
            frame.to_csv(OUT/filename,index=False,encoding='utf-8-sig',float_format='%.15g')
            stats.update(minutes=horizon,orders_file=filename)
            stats['trades_columns'],stats['trades']=serialize_trades(frame)
            record['scenarios'][str(horizon)]=stats
            print(mode,horizon,stats['all'],flush=True)
            if mode=='walk_forward' and horizon==30:
                verification['old30m']=compare_prior(frame,end)
            if mode=='current_frozen':current_frames[horizon]=frame
            if horizon==30:record['paired_entry_comparison']=paired_entry_comparison(frame,t,raw,start,end)
        result['modes'].append(record)
    post={'id':'post_freeze','label':'当前模型冻结后回测','start_ms':frozen,'end_ms':end,
          'description':PROTO['model_modes']['post_freeze']['model_schedule'],'scenarios':{}}
    for horizon in (10,30):
        frame=current_frames[horizon]
        carry=frame[(frame.entry_ms<frozen)&(frame.expiry_ms>frozen)]
        frame=frame[frame.entry_ms>=frozen].copy()
        stats=panels(frame,frozen,end);stats['all']['carried_positions_at_cutoff']=len(carry)
        eligible=(data['t']>=frozen)&(data['t']+horizon*M<end)
        raw_count=int((eligible&(side!=0)).sum())
        stats['all'].update(opportunities=int(eligible.sum()),raw_signals=raw_count,
            blocked_by_position=raw_count-len(frame),
            excluded_unexpired_signals=int(((data['t']>=frozen)&(data['t']<end)
                &(data['t']+horizon*M>=end)&(side!=0)).sum()),
            regime_opportunity_counts={name:int((eligible&(data['r']==j)).sum()) for j,name in enumerate(library30.REGIMES)})
        filename=f'orders_post_freeze_{horizon}m.csv';frame.to_csv(OUT/filename,index=False,encoding='utf-8-sig',float_format='%.15g')
        stats.update(minutes=horizon,orders_file=filename)
        stats['trades_columns'],stats['trades']=serialize_trades(frame)
        post['scenarios'][str(horizon)]=stats
        if horizon==30:
            post['paired_entry_comparison']=paired_entry_comparison(frame,t,raw,frozen,end)
            november=frame[(frame.entry_ms>=frozen)&(frame.expiry_ms<ms('2026-12-01T00:00:00+08:00'))]
            verification['november30m']=metrics(november,frozen,ms('2026-12-01T00:00:00+08:00'))
            assert (len(november),verification['november30m']['wins'],verification['november30m']['losses'],verification['november30m']['ties'],verification['november30m']['net_u'])==(57,34,22,1,1750.5)
    result['modes'].append(post)
    verification['factor_equivalence']=json.loads((OUT/'factor_equivalence.json').read_text(encoding='utf8'))
    verification['model_unchanged']=sha(ROOT/'event-paper/strategies30/regime_mix_model.json')==PROTO['current_model_sha256']
    write('verification.json',verification)
    result['meta']['verification']=verification
    # Compact JSON for the website, plus a readable summary without per-order arrays.
    (OUT/'dashboard.json').write_text(json.dumps(result,ensure_ascii=False,allow_nan=False,separators=(',',':')),encoding='utf8')
    slim=json.loads(json.dumps(result))
    for mode in slim['modes']:
        for scene in mode['scenarios'].values():scene.pop('trades',None)
    write('results.json',slim)
    print('Complete',OUT,flush=True)


if __name__=='__main__':
    main()
