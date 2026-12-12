import unittest

import train_mix as study
from train_mix import bt, mix, np


class RegimeMixCases(unittest.TestCase):
    def test_shrunk_direction_and_no_signal(self):
        x=np.array([[1.,0],[-1.,0]]*50)
        y=np.array([-1,1]*50)
        weights=study.coefficients(x,y)
        self.assertLess(weights[0],0)
        self.assertEqual(weights[1],0)
        self.assertEqual(study.directions(np.array([[1,0],[0,0],[-1,0]]),weights).tolist(),[-1,0,1])
        coefficients=study.coefficients(np.zeros((10,7)),np.ones(10))
        self.assertTrue(np.all(coefficients==0))

    def test_fit_cannot_read_test_labels_or_fit_on_validation(self):
        cut=bt.io.old.midnight("2026-11-01")
        start=bt.io.shift_month(cut,-24)
        t=np.arange(start,cut+10*bt.DAY,bt.HORIZON)
        rng=np.random.default_rng(7)
        x=rng.choice([-1.,0,1],(len(t),7))
        data={"t":t,"r":np.arange(len(t))%3,"x":x,"y":np.where(x[:,0]+.2*x[:,1]>=0,1,-1),
              "s":np.zeros((len(t),14),np.int8)}
        frozen=study.fit(data,cut)
        y=data["y"].copy()
        y[t>=cut]*=-1
        self.assertEqual(frozen,study.fit({**data,"y":y},cut))
        validation=bt.io.shift_month(cut,-6)
        y[t>=validation]*=-1
        filtered=study.fit({**data,"y":y},cut)
        for group in bt.lib.REGIMES:
            self.assertEqual(frozen["regimes"][group]["weights"],filtered["regimes"][group]["weights"])
            self.assertTrue(frozen["regimes"][group]["enabled"])
            self.assertFalse(filtered["regimes"][group]["enabled"])

    def test_runtime_scoring_matches_batched_replay(self):
        path=study.compare.ROOT.parent/"outputs/hibt_history/BTCUSDT-index-M1-recent.csv.gz"
        if not path.exists():
            self.skipTest("Pinned M1 history unavailable")
        t,raw=bt.io.candles(path)
        data=study.prepare(path)
        bars=[]
        for i in np.flatnonzero(t%bt.lib.M5==0):
            part=raw[i:i+5]
            if len(part)==5 and part[-1,0]==t[i]+4*bt.M:
                bars.append(dict(time=int(t[i]),open=part[0,1],high=max(part[:,2]),low=min(part[:,3]),close=part[-1,4]))
        model={"regimes":{g:{"enabled":g!="range","weights":dict(zip(mix.FAMILIES,[.3,-.5,.4,-.8,.1,-.2,.1]))}
                         for g in bt.lib.REGIMES}}
        expected=study.policy(data,model)
        future={**model,"cutoff":"2026-12-01T00:00+08:00"}
        self.assertEqual(mix.evaluate(bars,int(data["t"][0]),future)["reason"],"before_model_cutoff")
        for i in range(0,len(data["t"]),7):
            result=mix.evaluate(bars,int(data["t"][i]),model)
            self.assertEqual(result["direction"],{-1:"down",0:None,1:"up"}[expected[i]])
            group=bt.lib.REGIMES[data["r"][i]]
            self.assertEqual(result["regime"],group)
            if group!="range":
                score=sum(w*v for w,v in zip(model["regimes"][group]["weights"].values(),data["x"][i]))
                self.assertAlmostEqual(result["probability_up"],float(bt.io.sigmoid(score)))
        self.assertEqual(mix.evaluate([],0)["reason"],"incomplete_m5")


if __name__=="__main__":
    unittest.main()
