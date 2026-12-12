import unittest

import timing_study as study
from timing_study import bt, clocks, mix, np


class TimingCases(unittest.TestCase):
    def test_clock_first_signal_and_cross_boundary_position(self):
        cut=bt.io.old.midnight("2022-01-01")
        times=cut+np.arange(-3,7)*bt.lib.M5
        sides=np.array([0,1,0,-1,1,1,0,0,1,1],np.int8)
        _,ok,blocked=study.admit(times,sides,"first_m5")
        self.assertEqual(((times[ok]-cut)//bt.M).tolist(),[-10,25])
        self.assertEqual(((times[blocked]-cut)//bt.M).tolist(),[0,5,10,30])
        self.assertTrue(clocks.eligible_time(cut+15*bt.M,"grid_15"))
        self.assertFalse(clocks.eligible_time(cut+10*bt.M,"grid_15"))
        self.assertFalse(clocks.eligible_time(cut+1,"first_m5"))
        _,ok,_=study.admit(times,np.ones(len(times),np.int8),"grid_15")
        self.assertEqual(((times[ok]-cut)//bt.M).tolist(),[-15,15])

    def test_missing_settlement_still_ties_up_capital(self):
        times=np.arange(10,dtype=np.int64)*bt.lib.M5
        direction=np.ones(len(times),np.int8)
        labels=np.array([bt.io.UNKNOWN]+[1]*9,np.int8)
        valid,ok,blocked=study.admit(times,direction,"first_m5")
        summary=study.metric(times,labels,direction,valid,ok,blocked,np.ones(len(times),bool),0,bt.DAY)
        self.assertEqual((summary["orders"],summary["unknown"],summary["net_u"],summary["blocked_by_position"]),(2,1,213.25,8))
        before=clocks.evaluate([],int(times[1]),{"cutoff":"2021-01-01T00:00+00:00"},"first_m5",occupied_until_ms=bt.HORIZON)
        self.assertEqual(before["reason"],"open_position")

    def test_live_at_each_offset_matches_recoded_archive_and_excludes_future_rows(self):
        path=study.SOURCE/"hibt_history/BTCUSDT-index-M1-recent.csv.gz"
        if not path.exists():
            self.skipTest("Pinned HiBT M1 snapshot unavailable")
        t,raw=bt.io.candles(path)
        sample=study.prepared(path)
        e0=bt.io.old.midnight("2020-01-01")
        old={"version":bt.lib.VERSION,"cutoff":bt.io.old.iso(e0),"regimes":{g:{"candidate":"trend_3_12","confidence":.55} for g in bt.lib.REGIMES}}
        testmix={**mix.load_model(),"regimes":{g:{**v,"enabled":True} for g,v in mix.load_model()["regimes"].items()}}
        candles=[]
        for i in np.flatnonzero(t%bt.lib.M5==0):
            chunk=raw[i:i+5]
            if len(chunk)==5 and t[i+4]==t[i]+4*bt.M:
                candles.append(dict(time=int(t[i]),open=chunk[0,1],high=max(chunk[:,2]),low=min(chunk[:,3]),close=chunk[-1,4]))
        for name,model in (("library",old),("factor_mix",testmix)):
            expected=study.signals(sample,name,model["regimes"])
            for i in range(48):
                stamp=int(sample["t"][i])
                scheme=f"grid_{(stamp//bt.M)%30:02d}"
                e=clocks.evaluate(candles,stamp,model,scheme)
                self.assertEqual(e["direction"],{-1:"down",0:None,1:"up"}[expected[i]])
                self.assertEqual(e["regime"],bt.lib.REGIMES[sample["r"][i]])
                self.assertEqual(e,clocks.evaluate([r for r in candles if r["time"]<stamp],stamp,model,"first_m5")|{"scheme":scheme})
                if e["direction"]:
                    self.assertEqual(e["settlement_ms"]-e["entry_ms"],bt.HORIZON)
        self.assertEqual(clocks.evaluate([],int(sample["t"][0]),old,"first_m5")["reason"],"incomplete_m5")


if __name__=="__main__":
    unittest.main()
