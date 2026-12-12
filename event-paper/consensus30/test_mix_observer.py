import io
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from . import mix_observer as obs


S = int(datetime.fromisoformat("2026-11-26T13:30:00+08:00").timestamp()*1000)


def bars(slot):
    rows = []
    for i in range(288):
        p = 60_000+i*3
        rows.append(dict(time=slot+(i-288)*obs.M5, open=p, high=p+2, low=p-2, close=p+1))
    return rows


class MixTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)

    def count(self):
        with closing(sqlite3.connect(self.state/"mix_observations.sqlite")) as db:
            return db.execute("SELECT count(*) FROM observations").fetchone()[0]

    def test_raw_window_uses_288_closed_minutes_only(self):
        raw = [[b[k] for k in ("open", "high", "low", "close", "time")] for b in bars(S)]
        raw.reverse()
        raw.insert(0, ["bad", "future", "not", "used", S])
        body = json.dumps({"code": 0, "data": raw}).encode()
        with patch.object(obs, "urlopen", return_value=io.BytesIO(body)) as opened:
            got = obs.refresh(self.state, S+500)
        self.assertIn("start="+str(S-obs.M5), opened.call_args.args[0].full_url)
        self.assertEqual(got["status"], "ok")
        self.assertEqual(got["regime"], "bull")
        self.assertFalse(got["late"])
        self.assertTrue(got["observation_only"])
        self.assertEqual(got["weights"], obs.regime_mix.load_model()["regimes"]["bull"]["weights"])
        expected = obs.library30.evaluate(bars(S), S)
        self.assertEqual(got["baseline_direction"], expected["direction"])
        self.assertEqual(got["model_version"], obs.regime_mix.VERSION)

    def test_first_late_only_skip_gaps_restore_projection_and_expire_old_rows(self):
        with patch.object(obs, "fetch_bars", side_effect=bars) as fetch:
            late = obs.refresh(self.state, S+obs.MINUTE)
            self.assertTrue(late["late"])
            self.assertEqual(late["slot"], S)
            (self.state/"mix_latest.json").unlink()
            self.assertEqual(obs.refresh(self.state, S+3*obs.SLOT+2*obs.MINUTE), late)
            self.assertEqual(json.loads((self.state/"mix_latest.json").read_text()), late)
            live = obs.refresh(self.state, S+4*obs.SLOT+300)
            self.assertEqual(live["slot"], S+4*obs.SLOT)
            self.assertFalse(live["late"])
            self.assertEqual(self.count(), 2)
            self.assertEqual(obs.refresh(self.state, S), live)
            obs.refresh(self.state, S+obs.RETENTION+10*obs.SLOT)
            self.assertEqual(self.count(), 1)
            self.assertEqual(fetch.call_count, 3)

    def test_errors_are_dated_and_no_stale_signal_is_carried_forward(self):
        with patch.object(obs, "fetch_bars", side_effect=[bars(S), OSError(), bars(S)[:-2]]):
            self.assertEqual(obs.refresh(self.state, S)["status"], "ok")
            missing = obs.refresh(self.state, S+obs.SLOT)
            self.assertEqual(missing["status"], "error")
            self.assertEqual(missing["error"], "upstream_unavailable")
            self.assertEqual(missing["weights"], {})
            self.assertIsNone(missing["mix_direction"])
            self.assertEqual(obs.refresh(self.state, S+2*obs.SLOT)["error"], "missing_bars")
        with patch.object(obs, "fetch_bars", side_effect=bars), patch.object(obs.regime_mix, "evaluate", side_effect=ValueError):
            self.assertEqual(obs.refresh(self.state, S+3*obs.SLOT)["error"], "model_unavailable")

    def test_concurrent_runs_read_one_durable_observation(self):
        entered, release = threading.Event(), threading.Event()
        def fetch(slot):
            entered.set()
            release.wait(timeout=3)
            return bars(slot)
        with patch.object(obs, "fetch_bars", side_effect=fetch) as counter, ThreadPoolExecutor(2) as pool:
            first = pool.submit(obs.refresh, self.state, S)
            self.assertTrue(entered.wait(timeout=3))
            second = pool.submit(obs.refresh, self.state, S+500)
            release.set()
            self.assertEqual(first.result(), second.result())
        self.assertEqual(counter.call_count, 1)
        self.assertEqual(self.count(), 1)


if __name__ == "__main__":
    unittest.main()
