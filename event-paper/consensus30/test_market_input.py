import io
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from . import market_input as market


M = market.MINUTE
SIGNAL = 1_780_000_000_000 // M * M


def klines(first, end):
    return [[t, "100", "102", "98", "101", "2.5", t+M-1, "251.9", 9, "1.3", "129.2", "0"]
            for t in range(first, end, M)]


class Exchange:
    def __init__(self):
        self.spot = []
        self.calls = []
        self.drop_increment = False
        self.full_gap = False
        self.premium_gap = False
        self.stale_funding = False

    def __call__(self, req, timeout):
        url = urlsplit(req.full_url)
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.calls.append((url.hostname, url.path, params))
        symbol = params["symbol"]
        if url.path.endswith("fundingRate"):
            last = int(params["endTime"])
            if self.stale_funding:
                last -= 25*60*M
            rows = [{"symbol": symbol, "fundingTime": last-i*8*60*M, "fundingRate": "0.0001"}
                    for i in range(4)]
            # Valid data published one minute later must never reach the model.
            rows.append({"symbol": symbol, "fundingTime": last+1, "fundingRate": "0.8"})
        else:
            end = int(params["endTime"]) + 1
            if url.path.endswith("premiumIndexKlines"):
                self.check_premium_params(params)
                rows = klines(end-120*M, end)
                if self.premium_gap:
                    rows.pop(-2)
                rows.extend(klines(end, end+M))
            else:
                start = int(params.get("startTime", end-1000*M))
                self.spot.append((symbol, start, end, "startTime" in params))
                rows = klines(start, end)
                if self.drop_increment and "startTime" in params:
                    rows.pop()
                if self.full_gap and "startTime" not in params:
                    rows.pop(-2)
        return io.BytesIO(json.dumps(rows).encode())

    @staticmethod
    def check_premium_params(params):
        assert params["limit"] == "120" and params["interval"] == "1m"


class MarketTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.exchange = Exchange()
        patcher = patch.object(market, "urlopen", self.exchange)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_increment_and_causal_filters_and_limit(self):
        spot, premium, funding = market.fetch_inputs(SIGNAL, self.cache)
        self.assertEqual(set(spot), set(market.SYMBOLS))
        for symbol in market.SYMBOLS:
            self.assertEqual(len(spot[symbol]), 1000)
            self.assertEqual(spot[symbol][-1][0], SIGNAL-M)
            self.assertEqual(len(premium[symbol]), 120)
            self.assertEqual(premium[symbol][-1][0], SIGNAL-M)
            self.assertEqual(funding[symbol][-1]["fundingTime"], SIGNAL-M)
        self.assertTrue(all(not inc for _, _, _, inc in self.exchange.spot))
        self.exchange.spot.clear()
        market.fetch_inputs(SIGNAL+M, self.cache)
        self.assertEqual({(s, first, end, inc) for s, first, end, inc in self.exchange.spot},
                         {(s, SIGNAL-2*M, SIGNAL+M, True) for s in market.SYMBOLS})
        self.exchange.spot.clear()
        market.fetch_inputs(SIGNAL+M, self.cache)
        self.assertFalse(self.exchange.spot)
        market.fetch_inputs(SIGNAL+2*M, self.cache)
        self.assertEqual(len(list(self.cache.glob("*.json"))), 4)
        self.assertFalse(list(self.cache.glob("*.part")))

    def test_incomplete_increment_rebuilds_and_corrupt_cache_refetches(self):
        symbol = "ETHUSDT"
        market.spot_rows(symbol, SIGNAL, self.cache)
        self.exchange.drop_increment = True
        data = market.spot_rows(symbol, SIGNAL+M, self.cache)
        self.assertEqual(data[-1][0], SIGNAL)
        self.assertEqual([i[3] for i in self.exchange.spot], [False, True, True, False])
        for path in self.cache.glob("*.json"):
            path.write_text("corrupt")
        self.exchange.spot.clear()
        data = market.spot_rows(symbol, SIGNAL+2*M, self.cache)
        self.assertEqual(self.exchange.spot, [(symbol, SIGNAL+2*M-1000*M, SIGNAL+2*M, False)])
        self.assertEqual(len(data), 1000)
        self.assertEqual(market.spot_rows(symbol, SIGNAL+2*M, self.cache), data)

    def test_stale_or_incomplete_never_uses_old_tail(self):
        market.spot_rows("BTCUSDT", SIGNAL, self.cache)
        self.exchange.drop_increment = self.exchange.full_gap = True
        with self.assertRaises(market.MarketDataError):
            market.spot_rows("BTCUSDT", SIGNAL+M, self.cache)
        self.assertEqual(len(list(self.cache.glob("*.json"))), 1)
        self.exchange.premium_gap = True
        with self.assertRaises(market.MarketDataError):
            market.premium_rows("ETHUSDT", SIGNAL)
        self.exchange.stale_funding = True
        with self.assertRaises(market.MarketDataError):
            market.funding_rows("ETHUSDT", SIGNAL)

    def test_long_gap_rebuilds_and_future_schedule_is_rejected(self):
        market.spot_rows("ETHUSDT", SIGNAL, self.cache)
        later = SIGNAL+301*M
        self.exchange.spot.clear()
        market.spot_rows("ETHUSDT", later, self.cache)
        self.assertFalse(self.exchange.spot[0][3])
        for stamp in (SIGNAL+1, True, int(market.time.time()//60 + 2) * M):
            with self.assertRaises(market.MarketDataError):
                market.fetch_inputs(stamp, self.cache)


if __name__ == "__main__":
    unittest.main()
