import json
import tempfile
import unittest
from pathlib import Path

from consensus_observation import MODEL_ID, mix_snapshot, snapshot, timing_snapshot


class ObservationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "latest.json"
        self.now = 1795671000000
        row = {"logistic_probability":0.65, "gbm_probability":0.68, "direction":"up"}
        self.data = {"id":MODEL_ID, "status":"ok", "interval_seconds":60, "threshold":0.60,
                     "source":"Binance", "evaluated_at":self.now,
                     "symbols":{"BTCUSDT":dict(row), "ETHUSDT":dict(row)}}

    def read(self, offset=0):
        self.path.write_text(json.dumps(self.data),encoding="utf-8")
        return snapshot(self.path,self.now+offset)

    def test_suppresses_stale_or_unavailable_probabilities(self):
        self.assertEqual(snapshot(self.path,self.now)["status"],"missing")
        result = self.read()
        self.assertEqual((result["mode"],result["status"],len(result["symbols"])),("observation","ok",2))
        stale = self.read(120001)
        self.assertEqual((stale["status"],stale["symbols"]),("stale",{}))
        self.assertEqual(self.read(-10000)["status"],"invalid")
        self.data["symbols"]["BTCUSDT"]["evaluated_at"] = self.now-200000
        partial = self.read()
        self.assertEqual((partial["status"],set(partial["symbols"])),("partial",{"ETHUSDT"}))
        self.data["symbols"]["ETHUSDT"]["gbm_probability"] = None
        self.assertEqual(self.read()["status"],"error")

    def test_failed_status_wrong_id_corrupt_or_oversized_file(self):
        self.data["status"] = "error"
        self.assertEqual(self.read()["symbols"],{})
        self.data["id"] = "other-model"
        self.assertEqual(self.read()["status"],"invalid")
        for content in (b"{", b" "*65537):
            self.path.write_bytes(content)
            self.assertEqual(snapshot(self.path,self.now)["status"],"invalid")

    def test_forward_counts_and_validity_survive_missing_quotes(self):
        self.data.update(training_cutoff_ms=self.now-1000,valid_until_ms=self.now+60000)
        summary=dict(total=6,pending=1,wins=2,losses=1,ties=1,missing=1,pnl_cents=17650,win_rate=2/3)
        self.data["forward"]=summary
        result=self.read()
        self.assertEqual(result["forward"],summary)
        self.assertEqual(result["valid_until_ms"],self.now+60000)
        old=self.read(60001)
        self.assertEqual((old["status"],old["symbols"],old["forward"]),("expired",{},summary))
        self.data["status"]="error"
        self.assertEqual(self.read()["forward"],summary)
        self.data["training_cutoff_ms"]=self.now+86400000
        self.assertEqual((self.read()["status"],self.read()["forward"]),("invalid",None))

    def test_zero_and_inconsistent_forward_counts(self):
        empty=dict(total=0,pending=0,wins=0,losses=0,ties=0,missing=0,win_rate=None,pnl_cents=None)
        self.data["forward"]=empty
        self.assertEqual(self.read()["forward"],empty)
        for changes in ({"total":1},{"total":-1},{"wins":False},{"pnl_cents":0},{"win_rate":0},
                        {"total":1,"wins":1,"win_rate":0.8,"pnl_cents":21325}):
            self.data["forward"]=dict(empty,**changes)
            result=self.read()
            self.assertEqual((result["status"],result["forward"]),("ok",None))

    def test_half_hour_observation_is_independent_bounded_and_never_an_order(self):
        slot=self.now//1800000*1800000
        data=dict(observation_only=True,slot=slot,evaluated_at=slot+400000,late=True,status="ok",regime="bear",
                  baseline_version="btc-library-30m-v1",model_version="btc-regime-factor-mix-30m-v1",
                  baseline_direction="down",mix_direction=None,mix_probability_up=None,mix_reason="no_validated_edge")
        self.path.write_text(json.dumps(data),encoding="utf-8")
        current=mix_snapshot(self.path,slot+410000)
        self.assertEqual((current["status"],current["regime"],current["late"],current["mix_direction"]),("ok","bear",True,None))
        stale=mix_snapshot(self.path,slot+31*60000+1)
        self.assertEqual(stale["status"],"stale")
        self.assertNotIn("baseline_direction",stale)
        data.update(status="error",error="missing_bars")
        self.path.write_text(json.dumps(data),encoding="utf-8")
        self.assertEqual(mix_snapshot(self.path,slot+410000)["error"],"missing_bars")
        data["observation_only"]=False
        self.path.write_text(json.dumps(data),encoding="utf-8")
        self.assertEqual(mix_snapshot(self.path,slot+410000)["status"],"invalid")

    def test_timing_snapshot_uses_six_independent_forward_series(self):
        now=self.now//300000*300000+1500
        rows=[dict(model=m,scheme=s,trades=2,pending=0,missing=1,wins=1,losses=0,ties=0,pnl_cents=21325,win_rate=1)
              for m in ("library","factor_mix") for s in ("grid_00","grid_15","first_m5")]
        data=dict(observation_only=True,updated_at=now,archive_status="ok",series=rows,
                  last_evaluation={"slot":now-1500,"evaluated_at":now,"status":"ok"})
        self.path.write_text(json.dumps(data),encoding="utf-8")
        value=timing_snapshot(self.path,now)
        self.assertEqual((value["status"],len(value["series"]),value["series"][0]["total"]),("ok",6,2))
        self.assertEqual(timing_snapshot(self.path,now+360000)["status"],"stale")
        data["series"][1]=data["series"][0]
        self.path.write_text(json.dumps(data),encoding="utf-8")
        self.assertEqual(timing_snapshot(self.path,now)["status"],"invalid")


if __name__ == "__main__":
    unittest.main()
