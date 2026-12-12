import concurrent.futures
from contextlib import closing
import pathlib
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import strategy
from closed_feed import ClosedIndexFeed
from ledger import AUTO_COOLDOWN, DAY, ENTRY_WINDOW, MINUTE, STRATEGY_ID, Ledger
from signal_worker import evaluate_once


class StrategyDispatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.file = str(pathlib.Path(self.temp.name) / "db.sqlite")
        self.clock = 1_800_000_000_000
        patcher = patch("ledger.now_ms", side_effect=lambda: self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.book = Ledger(self.file, "secret")
        self.book.login("admin", "secret")
        self.stop = threading.Event()
        self.clock += MINUTE + 1500
        self.digest = "a" * 64
        self.cache = Mock()
        self.cache.get.side_effect = self.candles
        self.model = {"threshold": 0.55,
                      "coefficients": [[4.0, 0, 0, 0, 0] for _ in range(4)]}

    def tick(self):
        self.book.record_quote("BTCUSDT", "64000.123", self.clock)

    def candles(self, symbol, period, limit, start):
        self.assertEqual((symbol, period, limit), ("BTCUSDT", "M1", strategy.LOOKBACK_BARS))
        bars = []
        for i in range(limit):
            price = 64_000.0 + i
            bars.append(dict(time=start + (i + 1 - limit)*MINUTE,
                             open=price, close=price, high=price, low=price))
        return {"stale": False, "fetched_at": self.clock, "bars": bars}

    def run_scan(self, book=None):
        return evaluate_once(book or self.book, self.cache, self.stop, lambda: self.clock,
                             lambda: (self.model, self.digest))

    def test_same_minute_parallel_processes_and_restart(self):
        self.tick()
        other = Ledger(self.file, "ignored")
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            executions = list(ex.map(self.run_scan, [self.book,other]))
        self.assertCountEqual(executions, ["order", None])
        order = self.book.state()["positions"][0]
        self.assertEqual((order["symbol"],order["direction"],order["duration_sec"]),("BTCUSDT","up",300))
        self.assertEqual(order["signal"]["model_sha256"],self.digest)
        self.assertEqual(order["signal"]["bar_time"], order["signal"]["decision_time"] - MINUTE)
        self.assertEqual(order["entry_time"], self.clock + 1000)
        self.assertEqual(order["amount"], 250)
        self.assertIsNone(self.run_scan(Ledger(self.file, "unused")))
        self.assertEqual(self.cache.get.call_count, 1)
        self.assertEqual(self.book.state()["balance"],999750)
        self.assertEqual(self.book.strategy_history(2)["items"][0]["order_id"],order["id"])
        self.clock += MINUTE
        self.tick()
        self.assertIsNone(self.run_scan())
        self.assertEqual(self.book.state()["strategy"]["last_status"],"cooldown")
        self.assertEqual(self.cache.get.call_count, 1)

    def test_open_candle_not_used_and_missing_history_never_replayed(self):
        def incomplete(*args, **kwargs):
            data=self.candles(*args, **kwargs)
            data["bars"].pop(10)
            data["bars"].append(dict(data["bars"][-1],time=kwargs["start"]+MINUTE))
            return data
        self.tick()
        self.cache.get.side_effect=incomplete
        self.assertEqual(self.run_scan(),"missing_bars")
        self.cache.get.side_effect=self.candles
        self.assertIsNone(self.run_scan())
        self.clock+=MINUTE
        self.tick()
        self.assertEqual(self.run_scan(),"order")

    def test_stale_cache_offline_balance_and_settings_change_during_fetch(self):
        def stale(*args,**kwargs):
            return dict(self.candles(*args,**kwargs),stale=True)
        self.tick()
        self.cache.get.side_effect=stale
        self.assertEqual(self.run_scan(),"missing_bars")
        self.clock+=MINUTE
        self.cache.get.side_effect=self.candles
        self.assertEqual(self.run_scan(),"offline")
        self.clock+=MINUTE
        self.tick()
        def balance_reduced(*args,**kwargs):
            # Proves network/data acquisition did not hold the SQLite writer lock.
            self.book.settings({"balance":10})
            return self.candles(*args,**kwargs)
        self.cache.get.side_effect=balance_reduced
        self.assertEqual(self.run_scan(),"balance")
        self.book.settings({"balance":99999})
        self.clock+=MINUTE
        self.tick()
        def paused_then_resumed(*args,**kwargs):
            self.book.settings({"auto_enabled":False})
            self.book.settings({"auto_enabled":True})
            return self.candles(*args,**kwargs)
        self.cache.get.side_effect=paused_then_resumed
        self.assertIsNone(self.run_scan())
        self.assertEqual(self.book.state()["strategy"]["last_status"],"paused")
        self.assertEqual(self.book.state()["positions"],[])

    def test_late_response_and_restart_after_claim(self):
        self.tick()
        def late(*args,**kwargs):
            response=self.candles(*args,**kwargs)
            self.clock=self.clock//MINUTE*MINUTE+ENTRY_WINDOW
            return response
        self.cache.get.side_effect=late
        self.assertEqual(self.run_scan(),"late")
        self.clock+=MINUTE
        self.assertIsNone(self.run_scan())
        self.assertEqual(self.book.state()["strategy"]["last_status"],"late")
        self.clock=self.clock//MINUTE*MINUTE+MINUTE+1000
        self.tick()
        claimed=self.book.claim_strategy_minute()
        self.assertIsNotNone(claimed)
        restarted=Ledger(self.file,"unused")
        self.assertIsNone(restarted.claim_strategy_minute())
        self.clock+=14*MINUTE
        self.tick()
        self.cache.get.side_effect=self.candles
        self.assertEqual(self.run_scan(restarted),"order")
        items=self.book.strategy_history(100)["items"]
        self.assertEqual(len(items),4)
        self.assertEqual(items[1]["status"],"interrupted")

    def test_beijing_day_limit_and_custom_limits(self):
        self.book.settings({"target_daily":1})
        # 15:54 UTC = 23:54 Beijing. Next eligible slot is 23:59, same local day.
        self.clock=(self.clock//DAY)*DAY+(15*60+54)*MINUTE+1500
        self.tick()
        self.assertEqual(self.run_scan(),"order")
        self.clock+=AUTO_COOLDOWN
        self.tick()
        self.assertIsNone(self.run_scan())
        self.assertEqual(self.book.state()["strategy"]["last_status"],"daily_cap")
        self.clock+=MINUTE
        self.tick()
        self.assertEqual(self.run_scan(),"order")
        self.assertEqual(self.book.state()["strategy"]["today_orders"],1)
        self.book.settings({"target_daily":600})
        state=self.book.state()
        self.assertEqual(state["target_daily"],600)
        self.assertEqual(state["strategy"]["daily_cap"],600)

    def test_legacy_balance_limit_pause_and_old_orders_survive_migration(self):
        for target, enabled in ((22,0),(68,1),(500,1)):
            with self.subTest(target=target):
                name=str(pathlib.Path(self.temp.name)/("legacy"+str(target)+".sqlite"))
                old=Ledger(name,"keep-password")
                old.settings({"target_daily":target,"auto_enabled":bool(enabled),"default_amount":333,"balance":700})
                old.record_quote("BTCUSDT","60000",self.clock)
                first=old.create_order({"client_id":"legacy-sample","symbol":"BTCUSDT","direction":"up",
                                        "amount":100,"duration_sec":1800})["order"]
                with closing(sqlite3.connect(name)) as db, db:
                    db.execute("DROP TABLE strategy_install")
                    db.execute("UPDATE account SET next_auto_at=?", (self.clock+500 if enabled else 0,))
                updated=Ledger(name,"unused")
                state=updated.state()
                self.assertEqual((state["balance"],state["locked"],state["target_daily"],state["default_amount"]),
                                 (600,100,target,333))
                self.assertEqual(state["auto_enabled"],bool(enabled))
                self.assertEqual(state["strategy"]["cap_origin"],"legacy")
                self.assertEqual(state["positions"][0]["id"],first["id"])
                self.assertIsNone(state["positions"][0]["signal"])
                updated.login("admin","keep-password")
                self.assertEqual(updated.state()["auto_enabled"],bool(enabled))
                updated.settings({"target_daily":22})
                self.assertEqual(Ledger(name,"unused").state()["strategy"]["cap_origin"],"configured")

    def test_no_signal_and_invalid_model_block_auto_only(self):
        self.tick()
        self.model["coefficients"]=[[0,0,0,0,0] for _ in range(4)]
        self.assertEqual(self.run_scan(),"no_signal")
        self.clock+=MINUTE
        self.tick()
        def invalid():
            raise ValueError("invalid test model")
        with self.assertLogs(level="ERROR"):
            result=evaluate_once(self.book,self.cache,self.stop,lambda:self.clock,invalid)
        self.assertEqual(result,"model_unavailable")
        manual=self.book.create_order({"client_id":"manual-passed","symbol":"BTCUSDT","direction":"up",
                                       "amount":250,"duration_sec":1800})["order"]
        self.assertIsNone(manual["signal"])
        self.assertEqual(manual["duration_sec"],1800)

    def test_do_not_place_order_if_next_second_price_is_already_known(self):
        self.tick()
        budget=self.book.claim_strategy_minute()
        self.book.record_quote("BTCUSDT","64007.555",self.clock+950)
        self.assertGreater(self.book.earliest_signal_submission(None),self.clock)
        self.assertEqual(self.book.finish_strategy_minute(budget["decision"],("BTCUSDT","down"),self.digest),
                         "clock_skew")
        self.assertFalse(self.book.state()["positions"])

    def test_closed_feed_rollover_requires_last_second_and_unbroken_connection(self):
        feed=ClosedIndexFeed()
        d=self.clock//MINUTE*MINUTE
        def row(t,close):
            return ["64000","64020","63980",str(close),str(t)]
        feed.observe(row(d,64001),d+58_500)
        feed.observe(row(d+MINUTE,64003),d+MINUTE+1)
        self.assertNotIn(d,feed.closed)
        feed.observe(row(d+MINUTE,64013),d+2*MINUTE-990)
        feed.disconnect()
        feed.observe(row(d+2*MINUTE,64004),d+2*MINUTE+2)
        self.assertNotIn(d+MINUTE,feed.closed)
        feed.observe(row(d+2*MINUTE,64018),d+3*MINUTE-985)
        feed.observe(row(d+2*MINUTE,64009),d+3*MINUTE-3000)
        feed.observe(row(d+3*MINUTE,64007),d+3*MINUTE+4)
        self.assertEqual(feed.closed[d+2*MINUTE]["close"],64018)
        self.assertNotIn(d+3*MINUTE,feed.closed)
        with patch("closed_feed.now_ms",return_value=d+3*MINUTE+1200):
            state=feed.get("BTCUSDT","M1",1,d+2*MINUTE)
            self.assertFalse(state["stale"])
            self.assertEqual(state["bars"][0]["time"],d+2*MINUTE)
            cache=Mock()
            cache.get.return_value={"bars":[dict(state["bars"][0],time=d+3*MINUTE)],"stale":False,
                                    "fetched_at":d+3*MINUTE+750}
            feed.seed(cache)
            self.assertNotIn(d+3*MINUTE,feed.closed)


if __name__=="__main__":
    unittest.main()

