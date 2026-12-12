import unittest

import compare as study
from strategies30 import adaptive30 as rules


class AdaptiveRules(unittest.TestCase):
    def test_williams_crosses_out_of_extreme(self):
        baseline = [(5, 10, 0, 5)] * 26
        self.assertEqual(rules.williams_reentry(baseline+[(1,10,0,1),(4,10,0,4)], 14, 20), 1)
        self.assertEqual(rules.williams_reentry(baseline+[(9,10,0,9),(6,10,0,6)], 14, 20), -1)
        self.assertEqual(rules.williams_reentry(baseline+[(1,10,0,1),(1,10,0,1)], 14, 20), 0)

    def test_keltner_prior_envelope_and_wick_context(self):
        quiet = [(100, 101, 99, 100)] * 100
        self.assertEqual(rules.keltner_break(quiet+[(100,151,25,104)], 20, 1.5), 1)
        self.assertEqual(rules.keltner_break(quiet+[(100,151,25,96)], 20, 1.5), -1)
        self.assertEqual(rules.keltner_break(quiet+[(100,151,25,102)], 20, 1.5), 0)
        rising = [(i, i+1, i-1, i) for i in range(100,120)]
        falling = list(reversed(rising))
        self.assertEqual(rules.wick_reversal(rising+[(120,128,119,120)], 6, .60), -1)
        self.assertEqual(rules.wick_reversal(falling+[(100,101,92,100)], 6, .60), 1)
        self.assertEqual(rules.wick_reversal(falling+[(100,108,99,100)], 6, .60), 0)

    def test_transfer_and_live_use_identical_causal_inputs(self):
        path = study.ROOT.parent / "outputs/hibt_history/BTCUSDT-index-M1-recent.csv.gz"
        if not path.exists():
            self.skipTest("Pinned external M1 snapshot unavailable")
        times, raw = study.bt.io.candles(path)
        replay = study.bt.prepare(path, candles=(times, raw), get_facts=rules.facts, ids=study.IDS)
        bars = []
        i = int(study.np.flatnonzero(times%rules.base.M5 == 0)[0])
        for j in range(i, len(times)-4, 5):
            chunk = raw[j:j+5]
            bars.append(dict(time=int(times[j]), open=chunk[0,1], high=max(chunk[:,2]), low=min(chunk[:,3]), close=chunk[-1,4]))
        for i in range(0, len(replay["t"]), 37):
            stamp = int(replay["t"][i])
            for col, candidate in enumerate(study.IDS):
                model = {"regimes": {name:dict(candidate=candidate, confidence=.56) for name in rules.base.REGIMES}}
                live = rules.evaluate(bars, stamp, model)
                self.assertEqual(live["version"], rules.VERSION)
                self.assertEqual(live["regime"], rules.base.REGIMES[replay["r"][i]])
                self.assertEqual(live["direction"], {-1:"down",0:None,1:"up"}[replay["s"][i,col]])
        self.assertEqual(rules.evaluate([],0)["reason"], "incomplete_m5")
        self.assertTrue(all(signal == 0 for signal in rules.facts([(1,1,1,1)]*288)[1].values()))

    def test_old_candidates_are_unchanged(self):
        bars = [(i,i+2,i-1,i+1) for i in range(100,388)]
        _, previous = rules.base.facts(bars)
        _, extended = rules.facts(bars)
        self.assertEqual(previous, {k:extended[k] for k in previous})


if __name__ == "__main__":
    unittest.main()
