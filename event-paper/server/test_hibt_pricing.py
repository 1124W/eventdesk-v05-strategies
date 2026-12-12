import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from hibt_pricing import ARCHIVED_SECOND, PREVIOUS_CLOSE, reconcile, resolve_quote
from ledger import HIBT_TARGET_SECOND, Ledger, MINUTE


class HiBTRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.start=1_800_000_000_000
        self.now=self.start
        clock=patch("ledger.now_ms",side_effect=lambda:self.now)
        clock.start()
        self.addCleanup(clock.stop)
        folder=Path(tmp.name)
        self.archive=folder/"seconds.sqlite"
        self.ledger=Ledger(str(folder/"ledger.sqlite"),"test")
        self.ledger.record_quote("BTCUSDT","100.20",self.now)
        self.order=self.ledger.create_order(dict(client_id="price-recovery-001",symbol="BTCUSDT",
            direction="up",amount=250,duration_sec=60))["order"]
        self.cache=Mock()

    def test_archive_and_previous_candle_settle_once_after_restart(self):
        entry=self.order["entry_time"]
        expiry=self.order["expire_time"]
        with closing(sqlite3.connect(self.archive)) as db, db:
            db.execute("CREATE TABLE tick(symbol,sec,tick_at,price)")
            db.execute("INSERT INTO tick VALUES(?,?,?,?)",("BTCUSDT",entry//1000,entry+43,"101.05"))
        self.now=entry+20_000
        reconcile(self.ledger,self.archive,self.cache,self.now)
        row=self.ledger.state()["positions"][0]
        self.assertEqual((row["entry_price"],row["entry_quote_time"],row["entry_price_basis"]),
                         (101.05,entry+43,ARCHIVED_SECOND))
        self.cache.get.assert_not_called()
        self.now=expiry+130_000
        self.ledger=Ledger(self.ledger.filename,"unused")
        self.cache.get.return_value={"stale":True,"bars":[{"time":self.start,"close":"102.25"}]}
        reconcile(self.ledger,self.archive,self.cache,self.now)
        self.assertEqual(self.ledger.state()["locked"],250)
        self.cache.get.return_value={"stale":False,"bars":[{"time":self.start,"close":"102.25"},
                                                          {"time":self.start+MINUTE,"close":"30.25"}]}
        with ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(lambda _:reconcile(self.ledger,self.archive,self.cache,self.now),range(2)))
        row=self.ledger.order_page("history",1,1)["items"][0]
        self.assertEqual((row["status"],row["exit_price"],row["exit_quote_time"],row["exit_price_basis"]),
                         ("win",102.25,self.start+MINUTE-1,PREVIOUS_CLOSE))
        self.assertEqual(self.ledger.state()["balance"],1_000_213.25)

    def test_valid_late_tick_wins_race_and_missing_candles_remain_pending(self):
        entry=self.order["entry_time"]
        self.assertIsNone(resolve_quote(self.ledger,self.archive,self.cache,"BTCUSDT",entry,now=entry+45_000))
        self.cache.get.assert_not_called()
        self.now=entry+70_000
        self.cache.get.return_value={"stale":False,"bars":[{"time":self.start,"close":"30"},
            {"time":self.start-2*MINUTE,"close":"31"}]}
        reconcile(self.ledger,self.archive,self.cache,self.now)
        self.assertEqual(self.ledger.state()["positions"][0]["status"],"pending")
        def history_while_tick_arrives(*args,**kwargs):
            with self.ledger.connection(write=True) as db:
                db.execute("INSERT INTO tick VALUES(?,?,?,?)",("BTCUSDT",entry//1000,entry+12,"103"))
            return {"stale":False,"bars":[{"time":self.start-MINUTE,"close":"90"}]}
        self.cache.get.side_effect=history_while_tick_arrives
        reconcile(self.ledger,self.archive,self.cache,self.now)
        row=self.ledger.state()["positions"][0]
        self.assertEqual((row["entry_price"],row["entry_price_basis"]),(103,HIBT_TARGET_SECOND))
