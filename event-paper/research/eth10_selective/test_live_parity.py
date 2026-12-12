"""生产无依赖打分与研究 pandas / 原生 LightGBM 的逐项同口径回归。"""
from pathlib import Path
import sys
import unittest

import lightgbm as lgb
import numpy as np

from features import make_panel, FEATURES
from test_strategy import synthetic_market
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"server"))
from eth10_model import features, load_trees, model_score, BUCKETS, RATIOS


class Parity(unittest.TestCase):
    def test_feature_and_native_model_parity(self):
        bars,metrics=synthetic_market(2)
        panel=make_panel(bars,metrics)
        rng=np.random.default_rng(4)
        training=rng.normal(size=(3000,75)).astype("float32")
        labels=(training[:,0]+training[:,2]>0).astype("int32")
        model=lgb.train(dict(objective="binary",seed=7,num_threads=2,verbosity=-1),
                        lgb.Dataset(training,label=labels,feature_name=FEATURES),num_boost_round=15)
        trees=load_trees(model.model_to_string().encode("ascii"))
        ref=model.predict(training[:100],num_threads=2)
        np.testing.assert_allclose([model_score(trees,r) for r in training[:100]],ref,rtol=1e-13)
        for symbol,peer in (("ETHUSDT","BTCUSDT"),("BTCUSDT","ETHUSDT")):
            target=panel.loc[panel.symbol.eq(symbol)].set_index("ts")
            for k in (241,299,600,1439,1440,1499,2000,2879):
                t=target.index[k];slot=t.value//1_000_000
                def rows(sym):
                    window=bars[sym].loc[:t].tail(241)
                    return [dict(r,slot=i.value//1_000_000) for i,r in window.iterrows()]
                m={i.value//1_000_000:dict(r) for i,r in metrics[symbol].iterrows()}
                flows={i.value//1_000_000:{b:(r["net_"+b],r["gross_"+b]) for b in BUCKETS}
                       for i,r in bars[symbol].loc[:t].tail(15).iterrows()}
                actual=features(slot,rows(symbol),rows(peer),m,flows)
                expected=target.loc[t,FEATURES].to_numpy(dtype="float32")
                np.testing.assert_allclose(actual,expected,atol=2e-14,rtol=1e-7)
                self.assertAlmostEqual(model_score(trees,actual),model.predict(expected.reshape(1,-1),num_threads=1)[0],places=13)
