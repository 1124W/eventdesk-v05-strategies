"""Offline contract tests. No market, wallet or broker connection."""
import csv
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import guard_worker as w
from guard_forward import report
from ledger import Ledger, MINUTE, DAY


class GuardTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.slot=21000*DAY
        for context in (patch.dict(os.environ,{"EVENTDESK_GUARD_ONLY":"1"}),
                        patch("ledger.now_ms",side_effect=lambda:self.slot-MINUTE)):
            context.start()
            self.addCleanup(context.stop)
        self.book=Ledger(str(Path(tmp.name)/"paper.sqlite"),"paper-unittest")
        self.book.settings({"auto_enabled":True,"guard_selective_enabled":True})
        self.worker=w.Worker(self.book,fetch=self.fetch,clock=lambda:self.slot+2000)
        self.prices={}

    def fetch(self,symbol,slot,n,index=False):
        self.assertTrue(index)
        return [[slot,self.prices[slot]]]

    def signals(self):
        return [dict(symbol=s,score=p,shadow_score=1-p,signal="up" if p>.5 else "down",
                     index_price=100.,entry_text="100",status="no_signal")
                for p,s in zip((.65,.30),w.g.PAIRS)]

    def orders(self):
        with self.book.connection() as db:
            return db.execute("SELECT * FROM orders").fetchall()

    def test_one_and_done_then_recover_original_expiry_when_disabled(self):
        self.worker.save(self.slot,self.signals())
        self.worker.save(self.slot,self.signals())
        o,=self.orders()
        self.assertEqual((o["symbol"],o["status"],o["amount"],o["direction"]),("ETHUSDT","open",100,"down"))
        self.book.settings({"auto_enabled":False})
        expiry=o["expire_time"]
        with self.assertLogs(level="ERROR"):
            self.worker.recover(expiry)
        self.assertEqual(self.orders()[0]["status"],"open")
        self.prices[expiry]="99.99"
        self.prices[expiry+MINUTE]="101"
        self.worker.recover(expiry+MINUTE)
        self.worker.recover(expiry+MINUTE)
        o,=self.orders()
        self.assertEqual((o["pnl"],o["exit_quote_time"],o["status"]),(85,expiry,"win"))

    def test_tie_loses_and_shadow_cannot_open(self):
        sample=self.signals()
        for r in sample:r["signal"]=None
        self.worker.save(self.slot,sample)
        self.assertFalse(self.orders())
        self.slot+=MINUTE
        self.worker.save(self.slot,self.signals())
        self.slot+=30*MINUTE
        self.prices[self.slot]="100.00"
        self.worker.recover(self.slot)
        self.assertEqual(self.orders()[0]["pnl"],-100)

    def test_one_bad_feed_or_stale_or_invalid_price(self):
        sample=self.signals()
        sample[0]={"symbol":"BTCUSDT","status":"data_unavailable"}
        self.worker.save(self.slot,sample)
        self.assertFalse(self.orders())
        self.slot+=MINUTE
        self.worker.clock=lambda:self.slot+15000
        self.worker.save(self.slot,self.signals())
        self.assertFalse(self.orders())
        for row in ([self.slot+MINUTE,100],[self.slot,"NaN"],[self.slot,0]):
            with self.assertRaises(ValueError):
                w.price_at(lambda *a:[row],"BTCUSDT",self.slot)

    def test_shadow_report_keeps_actual_and_hypothetical_separate(self):
        self.book.settings({"auto_enabled":False})
        self.worker.save(self.slot,self.signals())
        self.slot+=30*MINUTE
        self.worker.save(self.slot,self.signals())
        with self.book.connection() as db:
            db.execute("PRAGMA query_only=ON")
            result=report(db)
        self.assertEqual(result["AQT实际已结模拟单"]["笔数"],0)
        self.assertEqual(result["影子模型独立回放_含自动开关关闭期"]["净盈亏U"],-1)
        self.assertEqual(result["双币准时且评分完整分钟"],2)

    def test_seed_prediction_alignment(self):
        # The last two real archived signals must be reproducible without later candles.
        base=w.ROOT/"research/aqt_selective"
        for s in w.g.PAIRS:
            with (base/"verify_raw"/(s+"_1m.csv")).open(newline="") as f:
                rows=[[int(r["ts"]),r["open"],r["high"],r["low"],r["close"],r["volume"],
                       0,0,r["trades"],r["taker_buy_volume"]] for r in csv.DictReader(f)]
            def history(sym,first,n):
                i=(first-rows[0][0])//MINUTE
                return rows[i:i+n]
            lane=w.Lane(self.book,s,history)
            for i in (-2,-1):
                ts=rows[i][0]
                want=float(next(r for r in self.seeds(base,s) if int(r[0])==ts)[1])
                got=lane.evaluate(ts+2*MINUTE,self.worker.shadow)
                self.assertAlmostEqual(got["score"],want,places=6)
                self.assertEqual(got["signal_bar"],ts)
                self.assertTrue(0<got["shadow_score"]<1)

    @staticmethod
    def seeds(base,s):
        with (base/(s+"_30m")/"score_seed.csv").open(newline="") as f:
            return list(csv.reader(f))[1:]


if __name__=="__main__":
    unittest.main()
