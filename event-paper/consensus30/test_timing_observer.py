import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from . import timing_observer as timing

SLOT = int(datetime.fromisoformat("2026-11-26T15:00:00+08:00").timestamp()*1000)


def side(slot):
    return {model: dict(version=model, regime="bull", direction="up" if model=="library" else "down",
                        reason="rule_signal", probability_up=.4) for model in timing.MODELS}, None


class TimingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root/"market.sqlite"
        with closing(sqlite3.connect(self.archive)) as db:
            db.execute("CREATE TABLE tick(symbol,sec,tick_at,price,PRIMARY KEY(symbol,sec)) WITHOUT ROWID")
        clock = patch.object(timing.time, "monotonic_ns", return_value=0)
        clock.start()
        self.addCleanup(clock.stop)

    def run_at(self, ms):
        return timing.refresh(self.root/"research", ms, self.archive)

    def ticks(self, pairs):
        with closing(sqlite3.connect(self.archive)) as db:
            for ms, price in pairs:
                sec = ms//1000
                db.execute("INSERT INTO tick VALUES(?,?,?,?)", ("BTCUSDT", sec, sec*1000+120, price))
            db.commit()

    @staticmethod
    def track(result, scheme="grid_00", model="library"):
        return next(s for s in result["series"] if (s["model"], s["scheme"]) == (model, scheme))

    @patch.object(timing, "score", side_effect=side)
    def test_independent_half_open_positions_and_idempotent_restart(self, score):
        at = SLOT+1250
        first = self.run_at(at)
        self.assertEqual(self.track(first)["last_trade"]["entry_ms"], at+1000)
        self.assertEqual(self.track(first, "first_m5")["trades"], 1)
        self.assertEqual(self.track(first, "grid_15")["trades"], 0)
        (self.root/"research"/"timing_latest.json").unlink()
        self.run_at(at+100)
        self.assertEqual(score.call_count, 1)
        staggered = self.run_at(at+15*timing.MINUTE)
        self.assertEqual(self.track(staggered, "grid_15")["trades"], 1)
        self.assertEqual(self.track(staggered, "first_m5")["trades"], 1)
        # 50 ms before the old expiry, in the SAME exchange second: still occupied.
        overlap = self.run_at(at+timing.HORIZON-50)
        self.assertEqual(self.track(overlap)["trades"], 1)
        eligible = self.run_at(at+35*timing.MINUTE)
        self.assertEqual(self.track(eligible, "first_m5")["trades"], 2)
        # Exactly equal to the previous staggered cohort's expiry: permitted.
        boundary = self.run_at(at+45*timing.MINUTE)
        self.assertEqual(self.track(boundary, "grid_15")["trades"], 2)

    @patch.object(timing, "score", side_effect=side)
    def test_exact_first_quotes_delayed_archive_and_no_ledger_writes(self, _score):
        at = SLOT+1050
        entry, expiry = at+1000, at+1000+timing.HORIZON
        self.run_at(at)
        self.ticks([(entry+1000, "999"), (expiry-1000, "1")])  # Adjacent seconds must never count.
        self.assertEqual(self.track(self.run_at(expiry+timing.MINUTE))["pending"], 1)
        self.ticks([(entry, "100.00000000000000001"), (expiry, "100.00000000000000002")])
        original = hashlib.sha256(self.archive.read_bytes()).digest()
        finished = self.run_at(expiry+2*timing.MINUTE)
        up, down = self.track(finished), self.track(finished, model="factor_mix")
        self.assertEqual((up["wins"], up["pnl_cents"], up["win_rate"]), (1, 21250, 1))
        self.assertEqual((down["losses"], down["pnl_cents"]), (1, -25000))
        with closing(sqlite3.connect(self.root/"research"/"timing_forward.sqlite")) as db, db:
            db.execute("PRAGMA user_version=0")
            db.execute("UPDATE trades SET payout_per_mille=853,pnl_cents=21325 WHERE outcome='win'")
        self.assertEqual(self.track(self.run_at(expiry+3*timing.MINUTE))["pnl_cents"], 21250)
        self.assertEqual(original, hashlib.sha256(self.archive.read_bytes()).digest())

    @patch.object(timing, "score", side_effect=side)
    def test_missing_and_tie_are_not_counted_in_win_rate(self, _score):
        at = SLOT+4250
        entry, expiry = at+1000, at+1000+timing.HORIZON
        self.run_at(at)
        self.ticks([(entry, "100"), (expiry+1000, "20")])
        unresolved = self.track(self.run_at(expiry+timing.MINUTE))
        self.assertIsNone(unresolved["pnl_cents"])
        miss = self.track(self.run_at(expiry+timing.RECONCILE_MS+timing.MINUTE))
        self.assertEqual((miss["missing"], miss["last_trade"]["missing_leg"]), (1, "exit"))
        self.assertIsNone(miss["win_rate"])
        at += 24*60*timing.MINUTE
        entry, expiry = at+1000, at+1000+timing.HORIZON
        self.run_at(at)
        self.ticks([(entry, "123"), (expiry, "123.00")])
        final = self.track(self.run_at(expiry+timing.MINUTE))
        self.assertEqual((final["ties"], final["pnl_cents"], final["missing"]), (1, 0, 1))
        self.assertIsNone(final["win_rate"])

    def test_no_late_or_failed_admission_and_missing_archive_is_readonly(self):
        self.archive.unlink()
        with patch.object(timing, "score", return_value=({}, "missing_bars")) as score:
            skipped = self.run_at(SLOT+timing.MINUTE)
            self.assertIsNone(skipped["last_evaluation"])
            score.assert_not_called()
            failed = self.run_at(SLOT+timing.M5+1000)
            self.assertEqual(failed["last_evaluation"]["status"], "error")
            self.assertEqual(failed["archive_status"], "unavailable")
            self.assertFalse(self.archive.exists())
        # Completion after the first minute counts as late even though the fetch started in time.
        with patch.object(timing, "score", side_effect=side), patch.object(
                timing.time, "monotonic_ns", side_effect=[0, 0, 2_000_000_000, 2_000_000_000, 2_000_000_000]):
            late = self.run_at(SLOT+2*timing.M5+59_000)
        self.assertEqual(late["last_evaluation"]["status"], "late")
        self.assertEqual(sum(s["trades"] for s in late["series"]), 0)
        self.assertEqual(json.loads((self.root/"research"/"timing_latest.json").read_text()), late)

    def test_both_frozen_models_can_score_a_non_half_hour_boundary(self):
        slot = SLOT+timing.M5
        rows = [dict(time=slot+(i-288)*timing.M5, open=50000+i, low=49999+i,
                     high=50002+i, close=50001+i) for i in range(288)]
        with patch.object(timing.mix_observer, "fetch_bars", return_value=rows) as fetch:
            result, error = timing.score(slot)
        self.assertIsNone(error)
        fetch.assert_called_once_with(slot)
        self.assertEqual(set(result), set(timing.MODELS))
        self.assertEqual(result["library"]["regime"], result["factor_mix"]["regime"])
        self.assertEqual(result["library"]["version"], timing.library30.VERSION)


if __name__ == "__main__":
    unittest.main()
