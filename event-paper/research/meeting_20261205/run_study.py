"""Offline MFPI replication, separate rolling forests and causal regime/risk gates."""
import os
os.environ['OMP_NUM_THREADS']='2';os.environ['OPENBLAS_NUM_THREADS']='2';os.environ['MKL_NUM_THREADS']='2'
import argparse,csv,gc,hashlib,json,math,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'outputs/threshold_research_20261201/_ml_deps'))
import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from threadpoolctl import threadpool_limits
from mfpi import HEADS,M,compute,crossing,parse_indicator

HERE=Path(__file__).resolve().parent
OUT=ROOT/'outputs/meeting_strategy_20261205'
P=json.loads((HERE/'protocol.json').read_text(encoding='utf8'))
DAY=86_400_000
END=int(pd.Timestamp(P['primary']['end_exclusive']).value//1_000_000)
COMMON=int(pd.Timestamp(P['primary']['comparison_start']).value//1_000_000)

def ms(value):return int(pd.Timestamp(value).value//1_000_000)
def iso(value):return pd.Timestamp(int(value),unit='ms',tz='UTC').tz_convert('Asia/Shanghai').isoformat()
def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda:f.read(4*1024*1024),b''):h.update(b)
    return h.hexdigest()
def dump(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
def source_path(s):
    p=Path(s);return p if p.is_absolute() else ROOT/p

def load_raw(symbol):
    spec=P['inputs'][symbol];file=source_path(spec['prices'])
    keep_from=ms(P['historical_context_starts'][symbol])-60*DAY
    if symbol=='BTCUSDT':
        with np.load(file,allow_pickle=False) as z:
            full_t=z['t'];mask=(full_t>=keep_from)&(full_t<=END)
            t=full_t[mask];ohlc=z['ohlc'][mask]
        with np.load(source_path(spec['flow']),allow_pickle=False) as z:
            assert np.array_equal(full_t,z['t'])
            volume=z['microstructure'][mask,0]
        data={'t':t,'open':ohlc[:,0],'high':ohlc[:,1],'low':ohlc[:,2],'close':ohlc[:,3],'volume':volume}
    else:
        with np.load(file,allow_pickle=False) as z:
            raw=z['ts'];mask=(raw<=END)
            data={'t':raw[mask],**{k:z[k][mask] for k in ['open','high','low','close','volume']}}
    t=data['t'];assert np.all(np.diff(t)>0)
    assert all(np.isfinite(data[k]).all() for k in data)
    assert np.all(data['open']>0) and np.all(data['close']>0)
    assert np.all(data['high']>=np.maximum(data['open'],data['close']))
    assert np.all(data['low']<=np.minimum(data['open'],data['close']))
    return data

def prepare():
    cache=OUT/'cache';cache.mkdir(exist_ok=True)
    frozen=OUT/'frozen_protocol.json'
    if frozen.exists():assert frozen.read_bytes()==(HERE/'protocol.json').read_bytes(),'Protocol changed after preparation'
    else:frozen.write_bytes((HERE/'protocol.json').read_bytes())
    indicator=source_path(P['inputs']['indicator']);model=parse_indicator(indicator)
    target=OUT/'inputs/Tradingview-MFPI.pine';target.parent.mkdir(exist_ok=True)
    if target.exists():assert target.read_bytes()==indicator.read_bytes()
    else:target.write_bytes(indicator.read_bytes())
    dump(OUT/'indicator_model.json',{'source_sha256':sha(indicator),'feature_names':model['names'],
        'heads':HEADS,'means':model['means'].tolist(),'scales':model['scales'].tolist(),
        'weights':model['weights'].tolist(),'bias':model['bias'].tolist(),
        'coefficient_training_provenance':'unknown','confirmed_bar_guard_in_source':model['confirmed_bar_guard_in_source'],
        'forward_arcs':'Illustrations using score and ATR, not learned future price paths',
        'sampling_note':'Minute interpretation is explicitly chosen; the source does not enforce chart timeframe'})
    manifest={'protocol_sha256':sha(frozen),'script_sha256':sha(Path(__file__)),'indicator_sha256':sha(indicator),'symbols':{}}
    for symbol in P['symbols']:
        started=time.monotonic();data=load_raw(symbol)
        print('prepare',symbol,'raw rows',len(data['t']),flush=True)
        f=compute(data,model,ms('2026-04-01T00:00:00+08:00'))
        np.savez_compressed(cache/(symbol+'_raw.npz'),t=data['t'],open=data['open'])
        np.savez_compressed(cache/(symbol+'_signals.npz'),**{k:f[k] for k in ['t','probs','er60','vol_ratio','ready']})
        np.save(cache/(symbol+'_features.npy'),f['features'])
        np.save(cache/(symbol+'_feature_t.npy'),f['feature_t'])
        np.save(cache/(symbol+'_feature_ready.npy'),f['feature_ready'])
        manifest['symbols'][symbol]={'raw_rows':len(data['t']),'raw_first':iso(data['t'][0]),'raw_last':iso(data['t'][-1]),
            'raw_missing_minutes':int(np.sum(np.diff(data['t'])//M-1)),
            'ready_decisions':int(f['ready'].sum()),'forest_feature_rows':len(f['feature_t']),
            'feature_count':53,'source_sha256':{k:sha(source_path(v)) for k,v in P['inputs'][symbol].items()},
            'signals_sha256':sha(cache/(symbol+'_signals.npz')),'features_sha256':sha(cache/(symbol+'_features.npy')),
            'preparation_seconds':round(time.monotonic()-started,3)}
        dump(OUT/'input_manifest.json',manifest)
        del data,f;gc.collect()
    return manifest

def labels(t,raw_t,opens,horizon):
    a=np.searchsorted(raw_t,t);b=np.searchsorted(raw_t,t+horizon*M)
    aa=np.minimum(a,len(raw_t)-1);bb=np.minimum(b,len(raw_t)-1)
    ok=(a<len(raw_t))&(b<len(raw_t))&(raw_t[aa]==t)&(raw_t[bb]==t+horizon*M)&(bb-aa==horizon)
    y=np.full(len(t),2,dtype=np.int8);y[ok]=np.sign(opens[bb[ok]]-opens[aa[ok]]).astype(np.int8)
    return y

def odds(p):
    p=np.clip(p,1e-7,1-1e-7);return np.log(p/(1-p)).reshape(-1,1)

def fit_forests():
    cache=OUT/'cache';artifacts=OUT/'models';artifacts.mkdir(exist_ok=True)
    assert (OUT/'frozen_protocol.json').read_bytes()==(HERE/'protocol.json').read_bytes()
    names=json.loads((OUT/'indicator_model.json').read_text(encoding='utf8'))['feature_names']
    records=[]
    for symbol in P['symbols']:
        x=np.load(cache/(symbol+'_features.npy'),mmap_mode='r')
        t=np.load(cache/(symbol+'_feature_t.npy'));ready=np.load(cache/(symbol+'_feature_ready.npy'))
        with np.load(cache/(symbol+'_raw.npz')) as z:raw_t=z['t'];opens=z['open']
        for horizon in (30,10):
            y=labels(t,raw_t,opens,horizon)
            output=np.full(len(t),np.nan);fold_index=np.full(len(t),-1,dtype=np.int16)
            for fold,value in enumerate(P['rolling_model']['test_month_starts']):
                began=time.monotonic();stamp=pd.Timestamp(value);test_start=ms(stamp)
                test_end=min(ms(stamp+pd.DateOffset(months=1)),END)
                cal_start=test_start-P['rolling_model']['calibration_days']*DAY
                train_start=cal_start-P['rolling_model']['train_days']*DAY
                fit=ready&(t>=train_start)&(t+31*M<cal_start)&(np.abs(y)==1)&(t%(5*M)==0)
                cal=ready&(t>=cal_start)&(t+31*M<test_start)&(np.abs(y)==1)&(t%(5*M)==0)
                test=ready&(t>=test_start)&(t<test_end)
                assert fit.sum()>10000 and cal.sum()>5000 and test.sum()>10000
                assert t[fit][-1]+31*M<cal_start and t[cal][-1]+31*M<test_start
                with threadpool_limits(limits=2):
                    forest=RandomForestClassifier(**P['rolling_model']['forest']).fit(x[fit],y[fit]>0)
                    raw_cal=forest.predict_proba(x[cal])[:,1]
                    calibrator=LogisticRegression(C=1,max_iter=250).fit(odds(raw_cal),y[cal]>0)
                    raw_test=forest.predict_proba(x[test])[:,1]
                    p=calibrator.predict_proba(odds(raw_test))[:,1] if calibrator.coef_[0,0]>0 else np.full(test.sum(),.5)
                output[test]=p;fold_index[test]=fold
                record={'symbol':symbol,'horizon':horizon,'fold':fold,'train_start':train_start,'cal_start':cal_start,
                    'test_start':test_start,'test_end':test_end,'train_n':int(fit.sum()),'cal_n':int(cal.sum()),'test_n':int(test.sum()),
                    'last_train_label_time':int(t[fit][-1]+horizon*M),'last_cal_label_time':int(t[cal][-1]+horizon*M),
                    'calibration_slope':float(calibrator.coef_[0,0]),'calibration_intercept':float(calibrator.intercept_[0]),
                    'cal_brier_raw':float(np.mean((raw_cal-(y[cal]>0))**2)),
                    'test_brier_calibrated':float(np.mean((p[np.abs(y[test])==1]-(y[test][np.abs(y[test])==1]>0))**2)),
                    'feature_importance':{names[i]:float(forest.feature_importances_[i]) for i in range(53)},
                    'seconds':round(time.monotonic()-began,3)}
                artifact=artifacts/(symbol+f'_h{horizon}_fold{fold}.joblib')
                joblib.dump({'forest':forest,'calibrator':calibrator,'feature_names':names,'record':record,
                             'protocol_sha256':sha(HERE/'protocol.json')},artifact,compress=3)
                record['artifact_sha256']=sha(artifact);records.append(record)
                dump(OUT/'folds.json',records)
                print('fitted',symbol,horizon,'fold',fold,'train',fit.sum(),'seconds',record['seconds'],flush=True)
                del forest,calibrator
            np.savez_compressed(cache/(symbol+f'_rf_h{horizon}.npz'),t=t,p=output,fold=fold_index)
        del x,t,ready,raw_t,opens;gc.collect()
    return records

def replay(signal_t,sides,scores,er,ratio,variant,horizon,delay,raw_t,opens,start,end):
    guarded=variant in ('mfpi_l2_guard','forest53_guard','regime_router')
    counts={k:0 for k in ['candidates','overlap','end_cutoff','shock_veto','countertrend_veto','daily_stop','daily_cap']}
    orders=[];busy=0;pending=None;realized={};entries={}
    params=P['new_rule_hypotheses']
    def day(t):return (int(t)+8*3600000)//DAY
    for i in np.flatnonzero((sides!=0)&(signal_t>=start)&(signal_t<end)):
        signal=int(signal_t[i]);side=int(sides[i]);entry=signal+delay*M;expiry=entry+horizon*M
        counts['candidates']+=1
        if pending and pending['expiry_ms']<=signal:
            if pending['outcome']!=2:
                d=day(pending['expiry_ms']);realized[d]=realized.get(d,0)+pending['pnl_R']
            pending=None
        if expiry>=end:counts['end_cutoff']+=1;continue
        if signal<busy:counts['overlap']+=1;continue
        if guarded:
            if ratio[i]>params['shock_volatility_ratio_5_60']:counts['shock_veto']+=1;continue
            if abs(er[i])>=params['strong_trend_abs_efficiency_60'] and er[i]*side<0:
                counts['countertrend_veto']+=1;continue
            if realized.get(day(entry),0)<=-params['daily_realized_loss_stop_R']:counts['daily_stop']+=1;continue
            if entries.get(day(entry),0)>=params['daily_entry_cap']:counts['daily_cap']+=1;continue
        a=int(np.searchsorted(raw_t,entry));b=int(np.searchsorted(raw_t,expiry))
        entry_good=a<len(raw_t) and int(raw_t[a])==entry
        expiry_good=b<len(raw_t) and int(raw_t[b])==expiry
        known=entry_good and expiry_good and b-a==horizon
        outcome=int(np.sign((opens[b]-opens[a])*side)) if known else 2
        reward=P['execution']['net_win_bonus'][str(horizon)]
        pnl=reward if outcome==1 else -1.0 if outcome==-1 else 0.0 if outcome==0 else None
        regime='shock' if ratio[i]>params['shock_volatility_ratio_5_60'] else 'trend' if abs(er[i])>=params['strong_trend_abs_efficiency_60'] else 'range'
        order={'signal_ms':signal,'entry_ms':entry,'expiry_ms':expiry,'direction':side,
            'entry_price':float(opens[a]) if entry_good else None,'expiry_price':float(opens[b]) if expiry_good else None,
            'outcome':outcome,'pnl_R':pnl,'pnl_u':None if pnl is None else pnl*P['execution']['stake_u'],
            'confidence':float(scores[i]),'er60':float(er[i]),'vol_ratio':float(ratio[i]),'regime':regime}
        orders.append(order);pending=order;busy=expiry;entries[day(entry)]=entries.get(day(entry),0)+1
    return orders,counts

def metrics(orders,start,end,bootstrap=False):
    outcomes=np.asarray([o['outcome'] for o in orders],dtype=np.int8)
    wins,losses,ties,unknown=[int(np.sum(outcomes==x)) for x in [1,-1,0,2]]
    pnl=np.asarray([o['pnl_R'] for o in orders if o['pnl_R'] is not None]);stake=P['execution']['stake_u']
    equity=np.r_[0.,np.cumsum(pnl)];dd=np.maximum.accumulate(equity)-equity
    winrate=wins/(wins+losses) if wins+losses else None
    result={'orders':len(orders),'wins':wins,'losses':losses,'ties':ties,'unknown':unknown,'win_rate':winrate,
        'known_pnl_R':round(float(pnl.sum()),8),'known_pnl_u':round(float(pnl.sum()*stake),4),
        'max_drawdown_u':round(float(dd.max()*stake),4),'pnl_minus_1u_per_known_trade':round(float(pnl.sum()*stake-len(pnl)),4),
        'orders_per_day':len(orders)/((end-start)/DAY),'unknown_all_loss_bound_u':round(float(pnl.sum()*stake-unknown*stake),4),
        'expectancy_R':float(pnl.mean()) if len(pnl) else None}
    if bootstrap:
        week=7*DAY;origin=4*DAY-8*3600000 # Monday, 1970-01-05 Beijing midnight
        first=(start-origin)//week;last=(end-1-origin)//week;size=int(last-first+1)
        weekly_pnl=np.zeros(size);weekly_count=np.zeros(size,dtype=int)
        for o in orders:
            if o['pnl_R'] is None:continue
            i=(o['expiry_ms']-origin)//week-first
            weekly_pnl[i]+=o['pnl_R'];weekly_count[i]+=1
        draws=np.random.default_rng(1205).integers(0,size,size=(1000,size))
        totals=weekly_pnl[draws].sum(axis=1);counts=weekly_count[draws].sum(axis=1);valid=counts>0
        ci=np.quantile(totals[valid]/counts[valid],[.025,.975]).tolist() if valid.any() else None
        result.update(weekly_expectancy_95_ci_R=ci,calendar_weeks=size,
                      cluster_interval_note='Calendar-week resampling includes zero-order weeks; conditional on these inspected historical data')
    return result

def evaluate():
    cache=OUT/'cache';results=[];export=OUT/'orders.csv';curves={};calibrations=[]
    modelinfo=json.loads((OUT/'indicator_model.json').read_text(encoding='utf8'))
    with export.open('w',encoding='utf-8-sig',newline='') as stream:
        fields=['run_id','window','symbol','variant','horizon','delay','signal_ms','entry_ms','expiry_ms','direction','entry_price','expiry_price','outcome','pnl_R','pnl_u','confidence','er60','vol_ratio','regime']
        writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader()
        for symbol in P['symbols']:
            with np.load(cache/(symbol+'_raw.npz')) as z:raw_t=z['t'];opens=z['open']
            with np.load(cache/(symbol+'_signals.npz')) as z:t=z['t'];probs=z['probs'];er=z['er60'];ratio=z['vol_ratio'];ready=z['ready']
            for horizon in (30,10):
                up=probs[:,HEADS.index(f'p_{horizon}m_up')];down=probs[:,HEADS.index(f'p_{horizon}m_down')]
                variants={};collisions={}
                for name,threshold in P['source_replication']['thresholds'].items():
                    s,c=crossing(up,down,threshold,t);variants[name]=(s,np.where(s>0,up,down));collisions[name]=c
                variants['mfpi_l2_guard']=variants['mfpi_l2'];collisions['mfpi_l2_guard']=collisions['mfpi_l2']
                with np.load(cache/(symbol+f'_rf_h{horizon}.npz')) as z:ft=z['t'];fp=z['p'];fold=z['fold']
                position=np.searchsorted(t,ft);assert np.array_equal(t[position],ft)
                full_p=np.full(len(t),np.nan);full_p[position]=fp
                fs,fc=crossing(full_p,1-full_p,P['rolling_model']['threshold'],t)
                fold_start=np.flatnonzero(np.r_[True,np.diff(fold)!=0]);fs[position[fold_start]]=0
                fscore=np.where(fs>0,full_p,1-full_p)
                variants['forest53']=(fs,fscore);variants['forest53_guard']=(fs,fscore)
                collisions['forest53']=fc;collisions['forest53_guard']=fc
                is_range=np.abs(er)<P['new_rule_hypotheses']['strong_trend_abs_efficiency_60']
                router=np.where(is_range,variants['mfpi_l2'][0],np.where(er*fs>0,fs,0))
                router[(t<COMMON)|~ready]=0
                variants['regime_router']=(router,np.where(is_range,variants['mfpi_l2'][1],fscore))
                collisions['regime_router']=np.zeros(len(t),dtype=bool)
                truth=labels(ft,raw_t,opens,horizon)
                bins=[]
                confidence=np.maximum(fp,1-fp);correct=(np.where(fp>=.5,1,-1)==truth)
                for lo,hi in [(0.5,.55),(.55,.58),(.58,.6),(.6,.7),(.7,1.00001)]:
                    mask=(confidence>=lo)&(confidence<hi)&(np.abs(truth)==1)
                    bins.append({'lower':lo,'upper':min(1,hi),'n':int(mask.sum()),
                        'mean_score':float(confidence[mask].mean()) if mask.any() else None,
                        'actual_direction_accuracy':float(correct[mask].mean()) if mask.any() else None})
                calibrations.append({'symbol':symbol,'horizon':horizon,'model':'forest53','bins':bins})
                # Original score calibration is descriptive because training provenance is unknown.
                source_truth=labels(t,raw_t,opens,horizon)
                bins=[];confidence=np.maximum(up,down);right=np.where(up>=down,1,-1)==source_truth
                for lo,hi in [(.5,.55),(.55,.6),(.6,.7),(.7,.8),(.8,1.00001)]:
                    mask=(t>=COMMON)&(t<END)&(confidence>=lo)&(confidence<hi)&(np.abs(source_truth)==1)
                    bins.append({'lower':lo,'upper':min(1,hi),'n':int(mask.sum()),
                        'mean_score':float(confidence[mask].mean()) if mask.any() else None,
                        'actual_direction_accuracy':float(right[mask].mean()) if mask.any() else None})
                calibrations.append({'symbol':symbol,'horizon':horizon,'model':'source53_unknown_training','bins':bins})
                for name,(s,score) in variants.items():
                    windows=[('common',COMMON)]
                    if name.startswith('mfpi_'):windows.append(('history_context',ms(P['historical_context_starts'][symbol])))
                    for delay in (0,1):
                        for window,start in windows:
                            orders,counts=replay(t,s,score,er,ratio,name,horizon,delay,raw_t,opens,start,END)
                            key=f'{symbol}:{name}:h{horizon}:d{delay}:{window}'
                            for o in orders:writer.writerow({'run_id':key,'window':window,'symbol':symbol,'variant':name,'horizon':horizon,'delay':delay,**o})
                            result={'id':key,'symbol':symbol,'variant':name,'horizon':horizon,'delay':delay,'window':window,
                                'start':iso(start),'end_exclusive':iso(END),'collision_signals':int(collisions[name][(t>=start)&(t<END)].sum()),
                                **metrics(orders,start,END,bootstrap=window=='common'),'filters':counts,'monthly':{},'regimes':{}}
                            for month in pd.date_range(pd.Timestamp(start,unit='ms',tz='UTC').tz_convert('Asia/Shanghai').replace(day=1,hour=0,minute=0,second=0),pd.Timestamp(P['primary']['end_exclusive']).tz_convert('Asia/Shanghai'),freq='MS'):
                                a=max(start,ms(month));b=min(END,ms(month+pd.DateOffset(months=1)))
                                if a>=b:continue
                                selected=[o for o in orders if a<=o['entry_ms']<b]
                                result['monthly'][month.strftime('%Y-%m')]=metrics(selected,a,b)
                            for regime in ['range','trend','shock']:
                                result['regimes'][regime]=metrics([o for o in orders if o['regime']==regime],start,END)
                            # Confidence claims use full fixed comparisons, never retrospective best selection.
                            results.append(result)
                            cumulative=0.;points=[[start,0.]]
                            for o in orders:
                                if o['pnl_u'] is None:continue
                                cumulative+=o['pnl_u'];points.append([o['expiry_ms'],round(cumulative,4)])
                            if points[-1][0]<END-1:points.append([END-1,round(cumulative,4)])
                            stride=max(1,len(points)//450);indices=set(range(0,len(points),stride))|{0,len(points)-1}
                            # Monthly summaries/full CSV remain exact; plot thinning is presentation only.
                            curves[key]=[points[i] for i in sorted(indices)]
                print('evaluated',symbol,horizon,flush=True)
    dump(OUT/'results.json',{'protocol_sha256':sha(HERE/'protocol.json'),'results':results,'curves':curves,
        'calibration':calibrations,'warning':'Do not aggregate experiment variants or context/common windows as one account. Source-weight evaluations have unknown training provenance.'})
    dump(OUT/'run_manifest.json',{'protocol_sha256':sha(HERE/'protocol.json'),'script_sha256':sha(Path(__file__)),
        'indicator_port_sha256':sha(HERE/'mfpi.py'),'orders_sha256':sha(export),'results_sha256':sha(OUT/'results.json'),
        'created_at':pd.Timestamp.now(tz='Asia/Shanghai').isoformat(),'production_changed':False,'variants':P['variants']})
    primary=[{k:r[k] for k in ['symbol','horizon','delay','orders','wins','losses','ties','unknown','win_rate','known_pnl_u','max_drawdown_u','weekly_expectancy_95_ci_R']} for r in results if r['window']=='common' and r['variant']==P['primary']['variant'] and r['horizon']==30]
    print(json.dumps({'primary':primary},ensure_ascii=False,indent=2),flush=True)

if __name__=='__main__':
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf8')
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['prepare','train','evaluate','all'])
    action=parser.parse_args().action;OUT.mkdir(exist_ok=True)
    if action in ['prepare','all']:prepare()
    if action in ['train','all']:fit_forests()
    if action in ['evaluate','all']:evaluate()
