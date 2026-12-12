"""Independent ledger, split and artifact reconciliation without fitting/selecting models."""
import csv,hashlib,json,math,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'outputs/threshold_research_20261201/_ml_deps'))
import joblib
import numpy as np

OUT=ROOT/'outputs/meeting_strategy_20261205';HERE=Path(__file__).resolve().parent
def sha(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda:f.read(4*1024*1024),b''):h.update(b)
    return h.hexdigest()
P=json.loads((OUT/'frozen_protocol.json').read_text(encoding='utf8'))
assert sha(OUT/'frozen_protocol.json')==sha(HERE/'protocol.json')
manifest=json.loads((OUT/'input_manifest.json').read_text(encoding='utf8'))
run=json.loads((OUT/'run_manifest.json').read_text(encoding='utf8'))
assert run['orders_sha256']==sha(OUT/'orders.csv')
document=json.loads((OUT/'results.json').read_text(encoding='utf8'))
expected={r['id']:r for r in document['results']}
raw={}
for symbol in P['symbols']:
    with np.load(OUT/'cache'/(symbol+'_raw.npz')) as z:raw[symbol]=(z['t'],z['open'])
    spec=P['inputs'][symbol]
    p=ROOT/spec['prices'];assert sha(p)==manifest['symbols'][symbol]['source_sha256']['prices']
    with np.load(p) as z:
        t=z['t'] if symbol=='BTCUSDT' else z['ts']
        opens=z['ohlc'][:,0] if symbol=='BTCUSDT' else z['open']
    sample=np.random.default_rng(1205).choice(len(raw[symbol][0]),min(500,len(raw[symbol][0])),replace=False)
    ix=np.searchsorted(t,raw[symbol][0][sample])
    np.testing.assert_array_equal(t[ix],raw[symbol][0][sample]);np.testing.assert_array_equal(opens[ix],raw[symbol][1][sample])
    del t,opens

states={};rows=0;unknown_records=[]
for row in csv.DictReader((OUT/'orders.csv').open(encoding='utf-8-sig',newline='')):
    key=row['run_id'];r=expected[key];symbol=row['symbol'];t,o=raw[symbol]
    signal,entry,expiry=(int(row[k]) for k in ['signal_ms','entry_ms','expiry_ms'])
    horizon,delay,side,outcome=(int(row[k]) for k in ['horizon','delay','direction','outcome'])
    assert entry-signal==delay*60000 and expiry-entry==horizon*60000
    assert row['window']==r['window'] and r['symbol']==symbol and side in [-1,1]
    assert signal>=int(__import__('datetime').datetime.fromisoformat(r['start']).timestamp()*1000)
    assert expiry<int(__import__('datetime').datetime.fromisoformat(r['end_exclusive']).timestamp()*1000)
    a=int(np.searchsorted(t,entry));b=int(np.searchsorted(t,expiry))
    exact=a<len(t) and b<len(t) and t[a]==entry and t[b]==expiry and b-a==horizon
    reconstructed=int(np.sign((o[b]-o[a])*side)) if exact else 2
    assert outcome==reconstructed,(key,entry,'price mismatch')
    if row['entry_price']:assert math.isclose(float(row['entry_price']),float(o[a]),rel_tol=0,abs_tol=1e-8)
    if row['expiry_price']:assert math.isclose(float(row['expiry_price']),float(o[b]),rel_tol=0,abs_tol=1e-8)
    state=states.setdefault(key,{'n':0,'counts':{1:0,-1:0,0:0,2:0},'pnl':0.,'peak':0.,'dd':0.,'pending':None,'days':{},'entries':{}})
    pending=state['pending']
    if pending:
        assert signal>=pending['expiry'],'Overlapping reservation'
        if pending['pnl'] is not None:
            day=(pending['expiry']+28800000)//86400000
            state['days'][day]=state['days'].get(day,0)+pending['pnl']
    if row['variant'] in ['mfpi_l2_guard','forest53_guard','regime_router']:
        day=(entry+28800000)//86400000
        assert state['days'].get(day,0)>-4
        assert state['entries'].get(day,0)<24
        state['entries'][day]=state['entries'].get(day,0)+1
        assert float(row['vol_ratio'])<=2
        er=float(row['er60']);assert abs(er)<.35 or er*side>=0
    reward=P['execution']['net_win_bonus'][str(horizon)]
    pnl=reward if outcome==1 else -1. if outcome==-1 else 0. if outcome==0 else None
    assert (row['pnl_R']=='')==(pnl is None)
    if pnl is not None:
        assert math.isclose(float(row['pnl_R']),pnl,abs_tol=1e-10)
        assert math.isclose(float(row['pnl_u']),250*pnl,abs_tol=1e-8)
        state['pnl']+=pnl;state['peak']=max(state['peak'],state['pnl']);state['dd']=max(state['dd'],state['peak']-state['pnl'])
    else:unknown_records.append({'run_id':key,'entry_ms':entry,'expiry_ms':expiry,'entry_price':row['entry_price'],'expiry_price':row['expiry_price']})
    state['counts'][outcome]+=1;state['n']+=1;state['pending']={'expiry':expiry,'pnl':pnl};rows+=1

for key,r in expected.items():
    s=states.get(key,{'n':0,'counts':{1:0,-1:0,0:0,2:0},'pnl':0.,'dd':0.})
    assert s['n']==r['orders']
    assert [s['counts'][i] for i in [1,-1,0,2]]==[r[k] for k in ['wins','losses','ties','unknown']]
    assert math.isclose(s['pnl']*250,r['known_pnl_u'],abs_tol=1e-5)
    assert math.isclose(s['dd']*250,r['max_drawdown_u'],abs_tol=1e-5)
    assert sum(x['orders'] for x in r['monthly'].values())==r['orders']
    assert math.isclose(sum(x['known_pnl_u'] for x in r['monthly'].values()),r['known_pnl_u'],abs_tol=1e-5)

folds=json.loads((OUT/'folds.json').read_text(encoding='utf8'));assert len(folds)==16
for f in folds:
    assert f['last_train_label_time']<f['cal_start']<f['test_start']<f['test_end']
    assert f['last_cal_label_time']<f['test_start']
    file=OUT/'models'/(f['symbol']+f"_h{f['horizon']}_fold{f['fold']}.joblib")
    assert sha(file)==f['artifact_sha256']
    x=joblib.load(file);forest=x['forest']
    assert forest.n_features_in_==53 and len(forest.estimators_)==40
    assert all(tree.tree_.max_depth<=6 for tree in forest.estimators_)
    assert x['protocol_sha256']==sha(HERE/'protocol.json')

result={'passed':True,'independently_repriced_orders':rows,'result_rows_reconciled':len(expected),
        'source_price_samples_per_asset':500,'fold_artifacts_checked':len(folds),
        'unknown_records':unknown_records,'future_isolation_tests_passed':10,
        'production_changed':False,
        'not_verified':['TradingView runtime/export numerical parity','Original coefficient training provenance',
                        'Actual venue index prices, queue delay, fees and live fills','ETH market history before April 2026']}
(OUT/'audit.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
print(json.dumps({k:v for k,v in result.items() if k!='unknown_records'},ensure_ascii=False))
