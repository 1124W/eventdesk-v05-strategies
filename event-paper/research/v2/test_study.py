import csv
import gzip
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np
import study


class V2Checks(unittest.TestCase):
    def samples(self, path, future=False, missing=None):
        start=study.old.midnight("2025-10-01")
        with gzip.open(path,"wt",newline="") as f:
            out=csv.writer(f)
            out.writerow(["time","open","high","low","close"])
            for i in range(151):
                if i==missing:
                    continue
                o=100+math.sin(i*.19)
                c=100+math.sin((i+1)*.19)
                if future and i>=60:
                    o+=200-i
                    c+=200-i
                out.writerow([start+i*study.M,o,max(o,c)+.1,min(o,c)-.1,c])
        return start

    def test_current_and_future_candles_cannot_change_features(self):
        with tempfile.TemporaryDirectory() as tmp:
            a,b=Path(tmp)/"a.gz",Path(tmp)/"b.gz"
            start=self.samples(a)
            self.samples(b,future=True)
            aa,bb=study.prepare(a),study.prepare(b)
            before=aa["t"]<=start+60*study.M
            np.testing.assert_array_equal(aa["x"][before],bb["x"][before])
            np.testing.assert_array_equal(aa["g"][before],bb["g"][before])
            target=np.flatnonzero(aa["t"]==start+60*study.M)[0]
            self.assertNotEqual(aa["y"][target],bb["y"][target])
            self.assertTrue(np.all(np.diff(aa["t"])==10*study.M))

    def test_gap_does_not_remove_earlier_signal_and_split_purges_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"x.gz"
            start=self.samples(p,missing=64)
            data=study.prepare(p)
            self.assertEqual(data["y"][data["t"]==start+60*study.M].item(),study.UNKNOWN)
            self.assertFalse((data["t"]==start+70*study.M).any())
            cut=start+65*study.M
            self.assertFalse(np.any(study.segment(data,start,cut)["t"]+5*study.M>=cut))

    def test_direction_symmetry_and_payouts(self):
        model=dict(weights=[[.1,.2,-.3,.4]]*4,slope=.7)
        features=np.array([[1.,-.2,.5,1.],[-1.,.2,-.5,-1.],[0.,0.,0.,0.]])
        p=study.predict(dict(x=features,g=np.array([0,0,0])),model)
        self.assertAlmostEqual(p[0],1-p[1],12)
        self.assertEqual(p[2],.5)
        self.assertEqual(study.sides(p,study.THRESHOLD)[2],0)
        t=np.arange(5)*600000
        stats=study.summarize(t,np.array([1,-1,0,study.UNKNOWN,-1]),np.array([1,1,1,-1,0]))
        self.assertEqual([stats[k] for k in ("orders","wins","losses","ties","unknown")],[4,1,1,1,1])
        self.assertEqual(stats["net_u"],-36.75)


if __name__=="__main__":
    unittest.main()
