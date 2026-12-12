"""Numerical port of the user-provided MFPI Pine indicator; source is never executed."""
import re
from pathlib import Path
import numpy as np
import pandas as pd

M=60_000
HEADS=('p_10m_up','p_30m_up','p_10m_down','p_30m_down')

def parse_indicator(path):
    text=Path(path).read_text(encoding='utf-8-sig')
    names=re.findall(r'array\.push\(features,\s*(\w+)\)',text)
    if len(names)!=53 or len(set(names))!=53:raise ValueError('Expected the audited 53-feature source')
    means=np.asarray([float(re.search(rf'^m{i}\s*=\s*([-\d.]+)\s*$',text,re.M)[1]) for i in range(53)])
    scales=np.asarray([float(re.search(rf'^s{i}\s*=\s*([-\d.]+)\s*$',text,re.M)[1]) for i in range(53)])
    assert np.all(scales>0)
    weights=[];bias=[]
    for head in HEADS:
        matches=re.findall(rf'{head}\s*:=\s*{head}\s*\+\s*\(([-\d.]+)\)\s*\*\s*\(\(array\.get\(features,\s*(\d+)\)',text)
        assert len(matches)==53 and [int(i) for _,i in matches]==list(range(53))
        weights.append([float(w) for w,_ in matches])
        bias.append(float(re.search(rf'{head}\s*:=\s*1\.0\s*/\s*\(1\.0\s*\+\s*math\.exp\(-\({head}\s*\+\s*([-\d.]+)',text)[1]))
    assert 'request.security' not in text and 'ta.pivot' not in text
    return {'names':names,'means':means,'scales':scales,'weights':np.asarray(weights),'bias':np.asarray(bias),
            'confirmed_bar_guard_in_source':'barstate.isconfirmed' in text,
            'training_code_in_source':False}

def roll(x,n,how='mean',shift=0):
    r=pd.Series(x).shift(shift).rolling(n,min_periods=n)
    return getattr(r,how)(ddof=0).to_numpy() if how=='std' else getattr(r,how)().to_numpy()

def lag(x,n):
    out=np.empty(len(x));out[:n]=np.nan;out[n:]=x[:-n];return out

def rma(x,n):
    # Pine seeds RMA from the SMA of n non-NA observations.
    x=np.asarray(x,dtype=float);out=np.full(len(x),np.nan)
    valid=np.flatnonzero(np.isfinite(x))
    if len(valid)<n:return out
    start=valid[n-1];seed=float(np.mean(x[valid[:n]]))
    values=np.r_[seed,x[start+1:]]
    out[start:]=pd.Series(values).ewm(alpha=1/n,adjust=False).mean().to_numpy()
    return out

def rsi(c,n):
    delta=c-lag(c,1);up=rma(np.maximum(delta,0),n);down=rma(np.maximum(-delta,0),n)
    with np.errstate(divide='ignore',invalid='ignore'):out=100-100/(1+up/down)
    out[(down==0)&(up>0)]=100
    # Undefined 0/0 stays unavailable; never invent a neutral indicator value.
    out[(down==0)&(up==0)]=np.nan
    return out

def feature_columns(data):
    o,h,l,c,v=(data[k] for k in ['open','high','low','close','volume'])
    for n in (15,30,60,90,120,240,480,1440):
        hh=roll(h,n,'max');ll=roll(l,n,'min')
        yield f'rp{n}',(c-ll)/(hh-ll+1e-10)
        yield f'cvrh{n}',c/hh-1
        yield f'cvrl{n}',c/ll-1
    for n in (10,20,30,45,60,120):
        sma=roll(c,n);ema=pd.Series(c).ewm(span=n,adjust=False).mean().to_numpy()
        yield f'csg{n}',(c-sma)/sma
        yield f'ceg{n}',(c-ema)/ema
    for n in (10,14,20):
        x=rsi(c,n);yield f'r{n}',x;yield f'rn{n}',(x-50)/50
    for n in (5,10,20):yield f'mom{n}',c/lag(c,n)-1
    ret=c/lag(c,1)-1
    for n in (10,30):yield f'v{n}',roll(ret,n,'std')
    yield 'vr',v/(roll(v,10)+1e-10)
    previous=lag(c,1)
    tr=np.maximum(h-l,np.maximum(np.abs(h-previous),np.abs(l-previous)));tr[0]=h[0]-l[0]
    yield 'ar',rma(tr,14)/c
    yield 'us',(h-np.maximum(o,c))/(o+1e-10)
    yield 'ls',(np.minimum(o,c)-l)/(o+1e-10)
    yield 'bd',c/o-1
    yield 'hlr',h/l-1

def compute(data,model,feature_from_ms=None):
    t=data['t']+M;n=len(t)
    first=0 if feature_from_ms is None else int(np.searchsorted(t,feature_from_ms))
    recent=np.empty((n-first,53),dtype=np.float32)
    logit=np.zeros((n,4),dtype=float)
    all_finite=np.ones(n,dtype=bool)
    for j,(name,value) in enumerate(feature_columns(data)):
        assert name==model['names'][j],(j,name,model['names'][j])
        recent[:,j]=value[first:];all_finite&=np.isfinite(value)
        standardized=(value-model['means'][j])/model['scales'][j]
        for k in range(4):logit[:,k]+=standardized*model['weights'][k,j]
    probs=1/(1+np.exp(-np.clip(logit+model['bias'],-700,700)))
    i=np.arange(n);left=np.maximum(i-1440,0)
    ready=(i>=1440)&(data['t']-data['t'][left]==1440*M)&all_finite
    probs[~ready]=np.nan
    one=np.log(data['close']/lag(data['close'],1));total=np.log(data['close']/lag(data['close'],60))
    denom=roll(np.abs(one),60,'sum')
    er=np.divide(total,denom,out=np.zeros(n),where=denom>0)
    vol60=np.sqrt(roll(one*one,60));vol5=np.sqrt(roll(one*one,5))
    ratio=np.divide(vol5,vol60,out=np.ones(n),where=vol60>0)
    return {'t':t,'probs':probs,'er60':er,'vol_ratio':ratio,'ready':ready,
            'feature_t':t[first:],'features':recent,'feature_ready':ready[first:]}

def crossing(up,down,threshold,t):
    prior_up=np.r_[np.nan,up[:-1]];prior_down=np.r_[np.nan,down[:-1]]
    contiguous=np.r_[False,np.diff(t)==M]
    buy=(up>threshold)&(prior_up<=threshold)&contiguous
    sell=(down>threshold)&(prior_down<=threshold)&contiguous
    collision=buy&sell
    return np.where(collision,0,buy.astype(np.int8)-sell.astype(np.int8)),collision
