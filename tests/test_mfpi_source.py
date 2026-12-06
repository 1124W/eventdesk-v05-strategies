import math
import unittest
from io import BytesIO
from urllib.error import HTTPError
from unittest.mock import patch

from desktop import mfpi_source as mfpi


SLOT = 2000 * mfpi.MINUTE


class MarketTape:
    """Deterministic public-market response fixture. All tests run offline."""

    def __init__(self, final_move=0):
        self.now = SLOT + 1000
        self.exchange_offset = 0
        self.clock_round_trip = 0
        self.requests = []
        self.rows = []
        for i in range(2001):
            close = 100 + .002*i + .3*math.sin(i/9) + .7*math.sin(i/77)
            if i == 1999:
                close += final_move
            opening = self.rows[-1][4] if self.rows else close
            timestamp = i * mfpi.MINUTE
            self.rows.append([timestamp, opening, max(opening, close)+.03, min(opening, close)-.03,
                              close, 100+i%11, timestamp+mfpi.MINUTE-1, "0", 100])

    def read(self, path, query, deadline):
        self.requests.append((path, query))
        if path == "/api/v3/time":
            stamp = self.now + self.exchange_offset
            self.now += self.clock_round_trip
            return {"serverTime": stamp}
        assert path == "/api/v3/klines"
        assert query["interval"] == "1m" and query["limit"] == 1000
        return [row.copy() for row in self.rows if query["startTime"] <= row[0] <= query["endTime"]]

    def source(self, symbol="BTCUSDT", read=None):
        return mfpi.MfpiSource(symbol, read=read or self.read, clock=lambda: self.now,
                               monotonic=lambda: self.now/1000)


class MfpiSourceTests(unittest.TestCase):
    def test_native_backend_golden_scores_and_adapter_directions(self):
        # Fixed outputs recorded directly from the original audited backend predictor.
        for symbol, move, reason, direction, up, down in (
                ("BTCUSDT", -2, "up_cross", "up", .6703322860118699, .3293409295681038),
                ("ETHUSDT", 1, "down_cross", "down", .3913890962840644, .6089388117515412),
                ("ETHUSDT", 0, "no_cross", None, .42859879364808323, .5717016550828831)):
            with self.subTest(symbol=symbol, move=move):
                tape = MarketTape(move)
                result = tape.source(symbol).fetch()
                self.assertEqual(result["symbol"], symbol)
                self.assertEqual(result["decision_ms"], SLOT)
                self.assertEqual(result["valid_until_ms"], SLOT + 15_000)
                self.assertEqual(result["period_minutes"], 30)
                self.assertEqual(result["strategy_id"], "mfpi_l2_30m")
                self.assertEqual(result["direction"], direction)
                self.assertEqual(result["reason"], reason)
                self.assertAlmostEqual(result["up_score"], up, places=10)
                self.assertAlmostEqual(result["down_score"], down, places=10)
                self.assertEqual([(q["symbol"], q["startTime"], q["endTime"]) for p,q in tape.requests
                                  if p.endswith("klines")], [(symbol, 0, SLOT//2-1), (symbol, SLOT//2, SLOT-1)])

    def test_cache_extends_one_minute_and_never_replays_expired_cross(self):
        tape = MarketTape(-2)
        source = tape.source()
        first = source.fetch()
        first["direction"] = None
        self.assertEqual(source.fetch()["direction"], "up")
        self.assertEqual(len(tape.requests), 3)
        tape.now = SLOT + 14_999
        self.assertEqual(source.fetch()["direction"], "up")
        tape.now += 1
        self.assertEqual(source.fetch()["reason"], "late")
        self.assertIsNone(source.fetch()["direction"])
        self.assertEqual(len(tape.requests), 3)
        tape.now = SLOT + mfpi.MINUTE + 1000
        next_signal = source.fetch()
        self.assertEqual(next_signal["decision_ms"], SLOT + mfpi.MINUTE)
        self.assertEqual(len(tape.requests), 5)
        self.assertEqual(tape.requests[-1][1]["startTime"], SLOT)

    def test_missing_malformed_duplicate_or_unclosed_bars_rejected(self):
        for change in ("gap", "duplicate", "forming", "bad_price", "negative_volume"):
            with self.subTest(change=change):
                tape = MarketTape(-2)
                def read(path, query, deadline):
                    rows = tape.read(path, query, deadline)
                    if path.endswith("klines") and query["startTime"] > 0:
                        if change == "gap":
                            rows.pop(200)
                        elif change == "duplicate":
                            rows[-2] = rows[-3].copy()
                        elif change == "forming":
                            rows[-1][6] = SLOT
                        elif change == "bad_price":
                            rows[-1][4] = float("nan")
                        else:
                            rows[-1][5] = -1
                    return rows
                source = tape.source(read=read)
                signal = source.fetch()
                self.assertEqual(signal["reason"], "missing_bars")
                self.assertIsNone(signal["direction"])
                self.assertIsNone(signal["up_score"])
                self.assertEqual(source._bars, [])

    def test_late_cold_starts_clock_skew_and_slow_reads(self):
        for delay in (15_000, 59_999):
            tape = MarketTape(-2)
            tape.now = SLOT + delay
            self.assertEqual(tape.source().fetch()["reason"], "late")
            self.assertEqual(tape.requests, [])
        for offset in (-61_000, 5001):
            tape = MarketTape(-2)
            tape.exchange_offset = offset
            self.assertEqual(tape.source().fetch()["reason"], "clock_mismatch")
            self.assertEqual(len(tape.requests), 1)
        for finished in (SLOT + 15_000, SLOT + mfpi.MINUTE + 500):
            tape = MarketTape(-2)
            def read(path, query, deadline):
                answer = tape.read(path, query, deadline)
                if path.endswith("klines") and query["startTime"] > 0:
                    tape.now = finished
                return answer
            result = tape.source(read=read).fetch()
            self.assertEqual((result["decision_ms"], result["direction"], result["reason"]), (SLOT, None, "late"))

    def test_market_clock_already_outside_window(self):
        tape = MarketTape(-2)
        tape.now = SLOT + 14_800
        tape.exchange_offset = 300
        self.assertEqual(tape.source().fetch()["reason"], "late")
        self.assertEqual(len(tape.requests), 1)

    def test_exchange_clock_960ms_ahead_of_receive_uses_request_start_for_expiry(self):
        tape = MarketTape(-2)
        tape.exchange_offset = 1890
        tape.clock_round_trip = 930
        source = tape.source()
        result = source.fetch()
        self.assertEqual((result["reason"], result["direction"]), ("up_cross", "up"))
        self.assertEqual(result["valid_until_ms"], SLOT + 15_000 - 1890)
        tape.now = result["valid_until_ms"] - 1
        self.assertEqual(source.fetch()["direction"], "up")
        tape.now += 1
        self.assertEqual(source.fetch()["reason"], "late")
        self.assertEqual(len(tape.requests), 3)

    def test_uncertainty_reaches_cutoff_and_suppresses_data_request(self):
        tape = MarketTape(-2)
        tape.now = SLOT + 12_300
        tape.exchange_offset = 1890
        tape.clock_round_trip = 930
        result = tape.source().fetch()
        self.assertEqual((result["direction"], result["reason"]), (None, "late"))
        self.assertEqual(len(tape.requests), 1)

    def test_raw_clock_must_witness_close_and_rtt_is_bounded(self):
        for lead, round_trip in ((-1001, 930), (0, mfpi.MAX_CLOCK_RTT_MS + 1)):
            with self.subTest(lead=lead, round_trip=round_trip):
                tape = MarketTape(-2)
                tape.exchange_offset = lead
                tape.clock_round_trip = round_trip
                result = tape.source().fetch()
                self.assertEqual((result["direction"], result["reason"]), (None, "clock_mismatch"))
                self.assertEqual(len(tape.requests), 1)
        with self.assertRaisesRegex(mfpi._FeedError, "clock_mismatch"):
            mfpi._ClockSample.validate({"serverTime": SLOT}, SLOT, SLOT+900, 0, .020)

    def test_public_rate_limit_applies_to_both_symbols_without_host_fallback(self):
        tape = MarketTape()
        market = mfpi._PublicMarket()
        limited = HTTPError("https://data-api.binance.vision/api/v3/time", 429, "limited",
                            {"Retry-After": "90"}, BytesIO(b""))
        with patch.object(mfpi.time, "monotonic", return_value=tape.now/1000), \
                patch.object(mfpi, "urlopen", side_effect=limited) as transport:
            for symbol in ("BTCUSDT", "ETHUSDT"):
                result = tape.source(symbol, market.read).fetch()
                self.assertEqual(result["reason"], "rate_limited")
                self.assertIsNone(result["direction"])
            self.assertEqual(transport.call_count, 1)
            self.assertGreaterEqual(market.retry_until, tape.now/1000 + 90)

    def test_stale_public_clock_falls_back_to_second_public_host(self):
        tape = MarketTape()
        market = mfpi._PublicMarket()
        replies = [BytesIO(b'{"serverTime":1}'), BytesIO(b'{"serverTime":120001000}')]
        with patch.object(mfpi.time, "time_ns", return_value=tape.now * 1_000_000), \
                patch.object(mfpi.time, "monotonic", return_value=0), \
                patch.object(mfpi, "urlopen", side_effect=replies) as transport:
            self.assertEqual(market.read("/api/v3/time", {}, 10).exchange_ms, tape.now)
        self.assertEqual([call.args[0].full_url for call in transport.call_args_list],
                         [base + "/api/v3/time" for base in mfpi.PUBLIC_BASES])

    def test_public_transport_calibrates_each_attempt_and_rejects_cached_time(self):
        tape = MarketTape()
        market = mfpi._PublicMarket()
        def reply(request, timeout):
            sent = tape.now
            tape.now += 930
            payload = BytesIO(('{"serverTime":%d}' % (sent + 1890)).encode())
            payload.headers = {"Age": "1" if request.full_url.startswith(mfpi.PUBLIC_BASES[0]) else "0"}
            return payload
        with patch.object(mfpi.time, "time_ns", side_effect=lambda: tape.now*1_000_000), \
                patch.object(mfpi.time, "monotonic", side_effect=lambda: tape.now/1000), \
                patch.object(mfpi, "urlopen", side_effect=reply) as transport:
            sample = market.read("/api/v3/time", {}, tape.now/1000+10)
        self.assertEqual(transport.call_count, 2)
        self.assertEqual(sample.sent_ms, SLOT+1930)
        self.assertEqual(sample.exchange_ms, sample.sent_ms+1890)

    def test_market_and_model_errors_never_emit_a_direction(self):
        tape = MarketTape()
        def failing_read(path, query, deadline):
            raise OSError("offline")
        self.assertEqual(tape.source(read=failing_read).fetch()["reason"], "market_unavailable")
        with patch.object(mfpi, "predict", side_effect=ValueError("model integrity")):
            result = tape.source().fetch()
        self.assertEqual(result["reason"], "model_unavailable")
        self.assertIsNone(result["direction"])
        with self.assertRaises(ValueError):
            tape.source("UNKNOWN")


if __name__ == "__main__":
    unittest.main()
