import csv
import gzip
import math
import tempfile
import unittest
from pathlib import Path

import backtest as bt
import library30 as lib
import numpy as np


class ThirtyMinuteChecks(unittest.TestCase):
    def setUp(self):
        self.start=bt.io.old.midnight("2025-06-01")

    def test_online_matches_replay_for_every_candidate_with_future_rows(self):
        closes=[100+2*math.sin(i/200)+.5*math.sin(i/9)+i*.0004 for i in range(4321)]
        rows=[]
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"c.csv.gz"
            with gzip.open(path,"wt",newline="") as stream:
                writer=csv.writer(stream)
                writer.writerow(["time","open","high","low","close"])
                for i,(o,c) in enumerate(zip(closes,closes[1:])):
                    row=[self.start+i*bt.M,o,max(o,c)+.001,min(o,c)-.001,c]
                    rows.append(row); writer.writerow(row)
            data=bt.prepare(path)
        m5=[]
        for i in range(0,len(rows),5):
            part=rows[i:i+5]
            m5.append(dict(time=part[0][0],open=part[0][1],high=max(r[2] for r in part),
                           low=min(r[3] for r in part),close=part[-1][4]))
        for i,stamp in enumerate(data["t"][::11]):
            n=i*11
            for col,name in enumerate(bt.IDS):
                model={"regimes":{g:dict(candidate=name,confidence=.55) for g in lib.REGIMES}}
                res=lib.evaluate(m5,int(stamp),model)
                self.assertEqual(res["direction"],{-1:"down",0:None,1:"up"}[int(data["s"][n,col])])
                self.assertEqual(res["regime"],lib.REGIMES[int(data["r"][n])])
        d=self.start+lib.LOOKBACK*lib.M5
        self.assertEqual(lib.evaluate(m5[:4],d)["reason"],"incomplete_m5")
        self.assertEqual(lib.evaluate(m5[:10]+m5[11:],d)["reason"],"incomplete_m5")
        self.assertEqual(lib.evaluate(m5,d+bt.M)["reason"],"not_half_hour")
        corrupt=m5.copy()
        corrupt[50]=dict(corrupt[50],close=float("nan"))
        self.assertEqual(lib.evaluate(corrupt,d)["reason"],"invalid_ohlc")

    def test_regime_direction_and_closed_channel(self):
        for slope,expected in [(1,"bull"),(-1,"bear"),(0,"range")]:
            bars=[(1000+i*slope,1001+i*slope,999+i*slope,1000+i*slope) for i in range(288)]
            regime,signals=lib.facts(bars)
            self.assertEqual(regime,expected)
            self.assertEqual(signals["trend_3_12"],slope)
            self.assertEqual(signals["breakout_12"],0)
        bars=[(100,101,99,100)]*287+[(100,110,99,109)]
        self.assertEqual(lib.facts(bars)[1]["breakout_12"],1)

    def test_purge_cross_boundary_and_missing_execution(self):
        cut=self.start+bt.DAY
        d=np.array([cut-2*lib.HORIZON,cut-lib.HORIZON,cut])
        result=bt.period(dict(t=d,y=np.array([1,0,-1])),self.start,cut)
        self.assertEqual(result["t"].tolist(),[d[0]])
        test=bt.io.summarize(d,np.array([1,bt.io.UNKNOWN,-1]),np.ones(3,dtype=int))
        self.assertEqual([test[k] for k in ("orders","wins","losses","unknown","net_u")],[3,1,1,1,-36.75])


if __name__=="__main__":
    unittest.main()
