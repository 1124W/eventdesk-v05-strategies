import math
import unittest
from unittest import mock

from desktop import factor7_source as legacy
from desktop import seven_source as seven


SLOT = 1_796_112_000_000
BAR = legacy.BAR_MS


class Clock:
    def __init__(self):
        self.ms = SLOT + 2_000

    def __call__(self):
        return self.ms / 1000


class Feed:
    """Implements only the read-only public GET used by the provider."""
    def __init__(self):
        self.status = 200
        self.calls = 0
        self.omit_last = False

    def get(self, url, *, params, **kwargs):
        self.calls += 1
        if url != legacy.CANDLE_URL or params["symbol"] != "btc_usdt" or params["type"] != "M5":
            raise AssertionError("Unexpected feed")
        response = mock.Mock(status_code=self.status)
        response.text = "untrusted body marker"
        if self.status == 200:
            bars = seven._fixture(params["start"] + BAR)
            if self.omit_last:
                bars.pop()
            response.json.return_value = {
                "code": 0, "data": [[b[k] for k in ("open", "high", "low", "close", "time")]
                                    for b in reversed(bars)]}
        return response


class SevenSourceTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.feed = Feed()
        self.source = seven.SevenFactorSource(session=self.feed, clock=self.clock)

    def test_startup_suppression_and_signal_deduplication(self):
        startup = self.source.fetch()
        self.assertIsNone(startup["direction"])
        self.assertEqual((startup["reason"], startup["last_success_ms"]), ("startup_baseline", self.clock.ms))
        self.clock.ms += BAR
        answer = self.source.fetch()
        self.assertEqual((answer["reason"], answer["direction"], answer["symbol"]),
                         ("rule_signal", "up", "BTCUSDT"))
        self.assertEqual(answer["period_minutes"], 30)
        self.assertAlmostEqual(answer["up_score"], .5758933646297771)
        self.assertEqual(answer["up_score"] + answer["down_score"], 1.0)
        self.clock.ms += 4_000
        duplicate = self.source.fetch()
        self.assertEqual(duplicate["reason"], "duplicate_signal")
        self.assertIsNone(duplicate["direction"])
        self.assertEqual(duplicate["last_success_ms"], answer["last_success_ms"])
        self.assertEqual(self.feed.calls, 2)

    def test_403_stays_visible_through_closed_window_until_real_recovery(self):
        self.clock.ms = SLOT + 60_000
        waiting = self.source.fetch()
        self.assertEqual((waiting["reason"], waiting["feed_status"]), ("outside_window", "waiting"))
        self.assertIsNone(waiting["last_success_ms"])
        self.feed.status = 403
        self.clock.ms = SLOT + BAR + 2_000
        error = self.source.fetch()
        self.assertEqual((error["reason"], error["http_status"], error["diagnostic_severity"]),
                         ("http_error", 403, "error"))
        self.assertIn("HTTP 403", error["diagnostic_message"])
        self.assertNotIn("untrusted body", error["diagnostic_message"])
        self.feed.status = 200
        for stamp in (SLOT + BAR + 45_000, SLOT + 2 * BAR + 500):
            self.clock.ms = stamp
            waiting = self.source.fetch()
            self.assertEqual(waiting["reason"], "http_error")
            self.assertEqual(waiting["http_status"], 403)
            self.assertEqual(waiting["diagnostic_message"], error["diagnostic_message"])
            self.assertIsNone(waiting["direction"])
            self.assertIsNone(waiting["last_success_ms"])
        self.assertEqual(self.feed.calls, 1)
        self.clock.ms = SLOT + 2 * BAR + 2_000
        recovered = self.source.fetch()
        self.assertEqual(recovered["feed_status"], "ok")
        self.assertIsNone(recovered["http_status"])
        self.assertEqual(recovered["last_success_ms"], self.clock.ms)
        self.assertEqual(recovered["reason"], "recovery_baseline")
        self.assertIsNone(recovered["direction"])
        self.clock.ms += BAR
        self.assertEqual(self.source.fetch()["direction"], "up")

    def test_failed_read_does_not_advance_previous_confirmed_time(self):
        when = self.source.fetch()["last_success_ms"]
        self.clock.ms += BAR
        self.feed.omit_last = True
        failed = self.source.fetch()
        self.assertEqual((failed["last_success_ms"], failed["reason"]), (when, "feed_unavailable"))
        self.assertIsNone(failed["direction"])
        self.assertIsNone(failed["http_status"])

    def test_invalid_http_status_is_not_echoed(self):
        self.feed.status = "403 untrusted body"
        error = self.source.fetch()
        self.assertEqual(error["reason"], "feed_unavailable")
        self.assertNotIn("untrusted", error["reason_text"])
        self.assertIsNone(error["http_status"])

    def test_invalid_clock_performs_no_get(self):
        self.clock.ms = math.nan
        failed = self.source.fetch()
        self.assertEqual((failed["reason"], failed["decision_ms"]), ("invalid_clock", None))
        self.assertEqual(self.feed.calls, 0)

    def test_self_test_uses_no_network(self):
        with mock.patch("requests.sessions.Session.request", side_effect=AssertionError("network")):
            self.assertEqual(seven.self_test()["model_sha256"], legacy.MODEL_SHA256)


if __name__ == "__main__":
    unittest.main()
