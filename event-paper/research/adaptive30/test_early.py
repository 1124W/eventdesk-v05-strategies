import unittest

import timing_early as early


class EarlyNovemberChecks(unittest.TestCase):
    def test_held_out_boundary_prices_and_all_frozen_orders(self):
        if not all(path.exists() for path in (early.M5,early.M1,early.MANIFEST,early.REPORT)):
            self.skipTest("Local early-November market archive unavailable")
        manifest=early.compare.read(early.MANIFEST)
        report=early.compare.read(early.REPORT)
        self.assertEqual(report["manifest_sha256"],early.bt.io.sha(early.MANIFEST))
        self.assertEqual(manifest["m5_sha256"],early.bt.io.sha(early.M5))
        self.assertEqual(manifest["m1_sha256"],early.bt.io.sha(early.M1))
        bars,minutes=early.read_candles(early.M5),early.read_candles(early.M1)
        data=early.prepare(bars)
        self.assertEqual(int(data["t"][0]),early.START)
        self.assertLess(int(data["t"][-1]+early.bt.HORIZON),early.END)
        sets=early.decision_sets(data)
        targets,all_ends=early.target_checks(sets)
        self.assertEqual(targets,set(manifest["checked_m1_ms"]))
        self.assertEqual(len(all_ends),report["coverage"]["unique_execution_endpoints"])
        self.assertEqual(sum(bars[t][0]==minutes[t][0] for t in targets),report["coverage"]["matching_m1"])
        for (name,_,side,_),r in zip(sets,report["models"]):
            self.assertEqual(name,r["id"])
            rerun=early.study.summaries(None,"hibt",name,data,side,[(early.START,early.END)])
            self.assertEqual(rerun["schemes"],r["schemes"])


if __name__=="__main__":
    unittest.main()
