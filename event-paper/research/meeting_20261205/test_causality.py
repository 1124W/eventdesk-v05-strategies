"""Tests cover future isolation, label availability, actual entry timing and risk controls."""
import unittest
import numpy as np
from mfpi import compute,crossing,feature_columns,parse_indicator,rma
from run_study import M,P,ROOT,labels,replay

class ResearchSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.model=parse_indicator(P['inputs']['indicator'])
    def data(self,n=2500):
        rng=np.random.default_rng(1205);c=100*np.exp(np.cumsum(rng.normal(0,.001,n)))
        o=np.r_[c[0],c[:-1]];return {'t':np.arange(n,dtype=np.int64)*M,'open':o,'high':np.maximum(o,c)+.1,
            'low':np.minimum(o,c)-.1,'close':c,'volume':rng.lognormal(3,1,n)}
    def test_source_has_exact_four_53_column_models(self):
        self.assertEqual(self.model['weights'].shape,(4,53));self.assertFalse(self.model['confirmed_bar_guard_in_source'])
        self.assertEqual([x for x,_ in feature_columns(self.data())],self.model['names'])
    def test_future_append_does_not_change_features_or_scores(self):
        data=self.data();prefix={k:v[:2100] for k,v in data.items()}
        left=compute(prefix,self.model);whole=compute(data,self.model)
        for key in ['probs','features','er60','vol_ratio']:
            np.testing.assert_allclose(left[key],whole[key][:2100],rtol=1e-12,atol=1e-12,equal_nan=True)
    def test_future_price_perturbation_does_not_change_past(self):
        data=self.data();other={k:v.copy() for k,v in data.items()}
        for k in ['open','high','low','close']:other[k][2200:]*=3
        first=compute(data,self.model);second=compute(other,self.model)
        np.testing.assert_array_equal(first['probs'][:2200],second['probs'][:2200])
    def test_rma_has_sma_seed(self):
        got=rma(np.asarray([1.,2.,3.,4.,5.]),3)
        np.testing.assert_allclose(got[2:],[2.,8/3,31/9])
    def test_crossing_and_gap_are_not_repeated_entries(self):
        t=np.asarray([0,1,2,4,5])*M;up=np.asarray([.59,.61,.65,.7,.59]);dn=1-up
        side,collision=crossing(up,dn,.6,t)
        np.testing.assert_array_equal(side,[0,1,0,0,0]);self.assertFalse(collision.any())
    def test_gap_outcome_is_unknown_not_an_order_filter(self):
        raw_t=np.delete(np.arange(100)*M,5);prices=100+np.arange(len(raw_t))
        self.assertEqual(labels(np.asarray([0]),raw_t,prices,10)[0],2)
        st=np.asarray([0]);ones=np.ones(1);side=np.ones(1,dtype=np.int8)
        orders,_=replay(st,side,ones,ones*.1,ones,'mfpi_l2',10,0,raw_t,prices,0,100*M)
        self.assertEqual(len(orders),1);self.assertEqual(orders[0]['outcome'],2);self.assertIsNone(orders[0]['pnl_u'])
    def test_delay_moves_both_entry_and_expiry(self):
        t=np.arange(30)*M;prices=np.full(30,100.);prices[10]=110;prices[1]=105;prices[11]=104
        a,_=replay(np.asarray([0]),np.asarray([1]),np.asarray([.7]),np.asarray([.1]),np.asarray([1.]),'mfpi_l2',10,0,t,prices,0,30*M)
        b,_=replay(np.asarray([0]),np.asarray([1]),np.asarray([.7]),np.asarray([.1]),np.asarray([1.]),'mfpi_l2',10,1,t,prices,0,30*M)
        self.assertEqual(a[0]['outcome'],1);self.assertEqual(b[0]['outcome'],-1)
        self.assertEqual(b[0]['entry_ms'],M);self.assertEqual(b[0]['expiry_ms'],11*M)
    def test_daily_loss_stop_uses_only_settled_losses(self):
        t=np.arange(120)*M;prices=1000-np.arange(120,dtype=float)
        signals=np.arange(0,70,10)*M;ones=np.ones(len(signals))
        orders,counts=replay(signals,ones.astype(np.int8),ones*.7,ones*.1,ones,'mfpi_l2_guard',10,0,t,prices,0,120*M)
        self.assertEqual(len(orders),4);self.assertEqual(counts['daily_stop'],3)
        self.assertEqual([o['entry_ms'] for o in orders],[0,10*M,20*M,30*M])
    def test_future_outcome_change_cannot_change_prior_admission(self):
        t=np.arange(80)*M;price=1000-np.arange(80,dtype=float);changed=price.copy();changed[40:]+=100
        signal=np.arange(0,70,10)*M;ones=np.ones(len(signal))
        a,_=replay(signal,ones.astype(np.int8),ones*.7,ones*.1,ones,'mfpi_l2_guard',10,0,t,price,0,80*M)
        b,_=replay(signal,ones.astype(np.int8),ones*.7,ones*.1,ones,'mfpi_l2_guard',10,0,t,changed,0,80*M)
        self.assertEqual([o['entry_ms'] for o in a if o['entry_ms']<40*M],
                         [o['entry_ms'] for o in b if o['entry_ms']<40*M])
    def test_strong_trend_veto_is_directional(self):
        t=np.arange(80)*M;p=1000+np.arange(80,dtype=float)
        a,c=replay(np.asarray([0]),np.asarray([-1]),np.asarray([.7]),np.asarray([.6]),np.asarray([1.]),'mfpi_l2_guard',30,0,t,p,0,80*M)
        self.assertEqual(a,[]);self.assertEqual(c['countertrend_veto'],1)

if __name__=='__main__':unittest.main()
