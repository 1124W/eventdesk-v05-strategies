import concurrent.futures
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from automation import Automation, MEETING, PERIOD
from ledger import Ledger, MINUTE
from meeting_signal import MODEL_ID
from meeting_worker import HISTORY, SPOT_EMPTY_BASIS, SPOT_TRADE_BASIS, SpotFeed, public_data, record, retry_delay, settle_due


class SpotFeedTests(unittest.TestCase):
    slot = 1_800_000_000_000

    def test_rate_limit_shared_across_symbols_and_clock_falls_back_to_fresh_alias(self):
        url = "https://data-api.binance.vision/api/v3/time"
        with patch("meeting_worker._retry_until", 0), patch("meeting_worker.time.monotonic",return_value=20), \
                patch("meeting_worker.urlopen", side_effect=HTTPError(url,429,"limited",{"Retry-After":"99"},None)) as call:
            with self.assertRaises(HTTPError):
                public_data("/api/v3/time")
            with self.assertRaisesRegex(OSError,"Retry-After"):
                public_data("/api/v3/klines",{"symbol":"ETHUSDT"})
            self.assertEqual(call.call_count,1)
        self.assertEqual(retry_delay("Thu, 01 Jan 1970 00:01:10 GMT",60,10),60)
        def clock_response(stamp):
            return io.BytesIO(json.dumps({"serverTime":stamp}).encode())
        with patch("meeting_worker.now_ms",return_value=self.slot), \
                patch("meeting_worker.urlopen",side_effect=[clock_response(self.slot-60_000),
                                                            clock_response(self.slot)]) as call:
            self.assertEqual(public_data("/api/v3/time")["serverTime"],self.slot)
            self.assertEqual(call.call_count,2)

    def test_closed_bars_increment_and_reject_bad_timestamps(self):
        calls = []
        now = [self.slot+1000]
        def fetch(path, query=None):
            if path.endswith("/time"):
                return {"serverTime": now[0]}
            calls.append(query)
            return [[ms,1,2,.5,1,2,ms+MINUTE-1,2,1] for ms in
                    range(query["startTime"], query["endTime"]+1, MINUTE)]
        feed = SpotFeed(fetch, lambda: now[0])
        bars = feed.closed("ETHUSDT", self.slot)
        self.assertEqual(len(bars), HISTORY)
        self.assertEqual(bars[-1][0], self.slot-MINUTE)
        self.assertEqual(len(calls), 2)
        now[0] += MINUTE
        self.assertEqual(len(feed.closed("ETHUSDT", self.slot+MINUTE)), HISTORY)
        self.assertEqual(calls[-1]["startTime"], self.slot)
        def broken(path, query=None):
            rows = fetch(path, query)
            if query:
                rows[0][6] += 1
            return rows
        now[0] += MINUTE
        feed.fetch = broken
        with self.assertRaises(ValueError):
            feed.closed("ETHUSDT", self.slot+2*MINUTE)

    def test_exact_target_and_official_empty_second_basis(self):
        row = [self.slot,"100","100","100","100","0",self.slot+999,0,0]
        feed = SpotFeed(lambda _,q: [row])
        self.assertEqual(feed.target_quote("BTCUSDT", self.slot, self.slot+2000),
                         {"price":"100","tick_at":self.slot,"basis":SPOT_EMPTY_BASIS})
        row[4] = "101"
        with self.assertRaises(ValueError):
            feed.target_quote("BTCUSDT", self.slot, self.slot+2000)
        row[8] = 2
        self.assertEqual(feed.target_price("BTCUSDT", self.slot, self.slot+2000), "100")
        self.assertEqual(feed.target_quote("BTCUSDT", self.slot, self.slot+2000)["basis"], SPOT_TRADE_BASIS)
        with self.assertRaises(ValueError):
            feed.target_price("BTCUSDT", self.slot+1000, self.slot+4000)
        with self.assertRaises(ValueError):
            feed.target_price("BTCUSDT", self.slot, self.slot+500)

    def test_archive_can_resolve_an_official_past_second_during_outage(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"spot.sqlite"
            with sqlite3.connect(path) as db:
                db.execute("""CREATE TABLE spot_second(symbol,sec,open,high,low,close,volume,close_ms,
                           quote_volume,trades,source,observed_ms)""")
                db.execute("INSERT INTO spot_second VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                           ("ETHUSDT",self.slot//1000,"100","100","100","100","0",self.slot+999,"0",0,
                            "https://data-api.binance.vision/api/v3/klines",self.slot+1600))
            db.close()
            def offline(*_):
                raise OSError("offline")
            feed = SpotFeed(offline, archive=path)
            self.assertEqual(feed.target_quote("ETHUSDT",self.slot,self.slot+600_000)["basis"],SPOT_EMPTY_BASIS)
            with self.assertRaises(OSError):
                feed.target_quote("ETHUSDT",self.slot+1000,self.slot+600_000)
            with self.assertRaises(OSError):
                feed.target_quote("BTCUSDT",self.slot,self.slot+600_000)


class PaperMeetingTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.slot = 1_800_000_000_000
        self.now = self.slot-20_000
        clock = lambda: self.now
        patched = patch("ledger.now_ms", clock)
        patched.start()
        self.addCleanup(patched.stop)
        self.book = Ledger(str(Path(root.name)/"paper.sqlite"), "test-paper")
        self.engine = Automation(self.book, clock)
        self.book.settings({"meeting_mfpi_enabled": True, "default_amount": 10})
        self.now = self.slot+1_100

    def record(self, symbol, direction, slot=None):
        slot = self.slot if slot is None else slot
        result = {"decision_ms": slot, "model": MODEL_ID, "direction": direction,
                  "up_score": .61, "down_score": .41, "previous_up": .58,
                  "previous_down": .42, "reason": "up_cross" if direction == 1 else "fixture"}
        return record(self.engine, symbol, slot, result, 2000)

    def test_concurrent_idempotency_two_assets_and_exact_spot_settlement(self):
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            out = [pool.submit(self.record, symbol, direction) for symbol,direction in
                   (("BTCUSDT",1),("BTCUSDT",1),("ETHUSDT",-1))]
            self.assertCountEqual([f.result() for f in out], ["order","order","duplicate"])
        positions = self.book.order_page("open",1,20,kind=MEETING)["items"]
        self.assertEqual(len(positions),2)
        entry = positions[0]["entry_time"]
        self.assertGreater(entry,self.now)
        for p in positions:
            self.assertEqual((p["amount"],p["rate"],p["expire_time"]), (250,.85,entry+PERIOD))
        self.now = entry
        for symbol in ("BTCUSDT","ETHUSDT"):
            self.book.record_quote(symbol, "88888.00", entry)
        self.now += 20_000
        self.book.advance()
        self.assertTrue(all(p["status"]=="pending" for p in self.book.state()["positions"]))
        class FillFeed:
            def target_quote(self, symbol, target, now):
                return {"price":"100.00" if target==entry else "110.00","tick_at":target,"basis":SPOT_TRADE_BASIS}
        for symbol in ("BTCUSDT","ETHUSDT"):
            settle_due(self.engine, FillFeed(), symbol)
        self.assertTrue(all(p["entry_price"]==100 for p in self.book.state()["positions"]))
        self.now = self.slot+MINUTE+1000
        self.assertEqual(self.record("BTCUSDT",1,self.slot+MINUTE),"position")
        self.assertEqual(self.engine.report()[MEETING]["observations"]["BTCUSDT"]["status"],"position")
        self.book.settings({"meeting_mfpi_enabled":False})
        self.now = entry+PERIOD+2000
        for symbol in ("BTCUSDT","ETHUSDT"):
            settle_due(self.engine, FillFeed(), symbol)
            settle_due(self.engine, FillFeed(), symbol)
        summary=self.book.order_page("history",1,20,kind=MEETING)["summary"]
        self.assertEqual((summary["wins"],summary["losses"],summary["pnl"]),(1,1,-37.5))
        self.assertEqual(self.book.state()["balance"],999_962.5)
        self.assertEqual(self.book.state()["locked"],0)

    def test_boot_and_pause_discard_old_opportunities_and_share_budget(self):
        self.engine = Automation(self.book, lambda: self.now)
        self.assertEqual(self.record("BTCUSDT",1), "baseline")
        self.book.settings({"auto_enabled":False})
        self.assertEqual(self.record("ETHUSDT",1), "paused")
        self.book.settings({"meeting_mfpi_enabled":True, "target_daily":1})
        self.assertEqual(self.record("ETHUSDT",1), "baseline")
        self.now = self.slot+MINUTE+1100
        self.assertEqual(self.record("ETHUSDT",1,self.slot+MINUTE), "order")
        self.assertEqual(self.record("BTCUSDT",1,self.slot+MINUTE), "daily_cap")
        self.assertEqual(self.book.state()["locked"],250)

    def test_reservation_uses_current_amount_and_available_balance_per_asset(self):
        self.book.settings({"strategy_amounts":{MEETING:17.25},"balance":25})
        self.assertEqual(self.record("BTCUSDT",1),"order")
        self.assertEqual(self.record("ETHUSDT",-1),"balance")
        self.book.settings({"strategy_amounts":{MEETING:7.75}})
        self.now+=MINUTE
        self.assertEqual(self.record("ETHUSDT",-1,self.slot+MINUTE),"order")
        state=self.book.state()
        self.assertEqual({o["symbol"]:o["amount"] for o in state["positions"]},
                         {"BTCUSDT":17.25,"ETHUSDT":7.75})
        self.assertEqual((state["locked"],state["balance"]),(25,0))
        self.now = self.slot+2*MINUTE+20_000
        self.assertEqual(self.record("BTCUSDT",-1,self.slot+2*MINUTE),"late")

    def test_missing_keeps_position_and_official_empty_seconds_settle_once(self):
        self.assertEqual(self.record("BTCUSDT",1),"order")
        targets = self.book.order_page("open",1,10,kind=MEETING)["items"][0]
        entry, expiry = targets["entry_time"], targets["expire_time"]
        self.now = entry+180_000
        def offline(*_): raise OSError("offline")
        with self.assertRaises(OSError):
            settle_due(self.engine, SpotFeed(offline), "BTCUSDT")
        with self.assertRaises(ValueError):
            settle_due(self.engine, SpotFeed(lambda *_: []), "BTCUSDT")
        self.assertEqual(self.book.state()["locked"],250)
        def empty_bar(path, args):
            target = args["startTime"]
            price = "100.01" if target==entry else "102.03"
            return [[target,price,price,price,price,"0",target+999,0,0]]
        feed=SpotFeed(empty_bar)
        settle_due(self.engine, feed, "BTCUSDT")
        self.now = expiry+10_000
        with self.assertRaises(ValueError):
            settle_due(self.engine, SpotFeed(lambda *_: []), "BTCUSDT")
        self.assertEqual(self.book.state()["locked"],250)
        settle_due(self.engine, feed, "BTCUSDT")
        settle_due(self.engine, feed, "BTCUSDT")
        o = self.book.order_page("history",1,10,kind=MEETING)["items"][0]
        self.assertEqual((o["status"],o["pnl"],self.book.state()["locked"]),("win",212.5,0))
        self.assertEqual((o["entry_price"],o["exit_price"],o["entry_quote_time"],o["exit_quote_time"]),
                         (100.01,102.03,entry,expiry))
        self.assertEqual((o["entry_price_basis"],o["exit_price_basis"]),(SPOT_EMPTY_BASIS,SPOT_EMPTY_BASIS))


if __name__=="__main__":
    unittest.main()
