"""No-network tests for public 1s ingestion, conflict checks and restart coverage."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from unittest.mock import patch

from collect_binance_seconds import (parse_rows, open_store, store_response, gaps,
                                    sync_range, audit, watch_start, watch_cycle, watch_symbols, BASES)


def bar(sec, price="100", trades=1):
    return [sec*1000,price,price,price,price,"1" if trades else "0",
            sec*1000+999,"100" if trades else "0",trades,
            "1" if trades else "0","100" if trades else "0","0"]


class PublicSecondCollectorTests(unittest.TestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db=open_store(Path(self.folder.name)/"seconds.sqlite")
        self.addCleanup(self.db.close)

    def put(self, rows, start=10, end=20):
        raw=json.dumps(rows).encode()
        return store_response(self.db,"BTCUSDT",start,end,raw,rows,20000,BASES[0]+"/api/v3/klines")

    def test_true_second_timestamps_no_trade_disclosure_and_duplicate_idempotency(self):
        rows=[bar(10),bar(11,trades=0)]
        self.assertEqual(self.put(rows),2)
        self.assertEqual(self.put(rows),0)
        report=audit(self.db,"BTCUSDT",10,12)
        self.assertTrue(report["complete_grid"])
        self.assertEqual(report["zero_trade_seconds"],1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fetch_log").fetchone()[0],2)

    def test_conflicting_official_row_does_not_overwrite_original(self):
        self.put([bar(10)])
        with self.assertRaises(ValueError):
            self.put([bar(10,"101")])
        self.assertEqual(self.db.execute("SELECT open FROM spot_second").fetchone()[0],"100")

    def test_missing_seconds_are_audited_not_interpolated_and_restart_backfills(self):
        def fetch(base,path,query):
            rows=[bar(10),bar(12)]
            return rows,json.dumps(rows).encode()
        result=sync_range(self.db,"BTCUSDT",10,14,fetch=fetch)
        self.assertEqual(result["inserted"],2)
        self.assertEqual(gaps(self.db,"BTCUSDT",10,14),[(11,12),(13,14)])
        self.assertEqual(result["remaining_missing_seconds"],2)
        # The managed scope retains internal holes, rather than trusting MAX.
        self.assertEqual(watch_start(self.db,"BTCUSDT",200000,24),10)
        self.assertEqual(audit(self.db,"ETHUSDT",10,14)["missing_seconds"],4)

    def test_invalid_units_incomplete_bars_and_bad_ohlc_are_rejected(self):
        variants=[]
        row=bar(10);row[0]*=1000;row[6]=row[0]+999999;variants.append(row)
        row=bar(10);row[6]=row[0]+60000-1;variants.append(row)
        row=bar(10);row[2]="99";variants.append(row)
        row=bar(10);row[8]=-1;variants.append(row)
        for row in variants:
            with self.assertRaises(ValueError):
                parse_rows("BTCUSDT",[row],10,20,10000,"official")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM spot_second").fetchone()[0],0)

    def test_old_internal_gap_persists_across_restart_then_recovers(self):
        self.put([bar(100),bar(102)],100,103)
        def unavailable(base,path,query):return [],b"[]"
        first=watch_cycle(self.db,"BTCUSDT",200000,max_requests=4,fetch=unavailable)
        self.assertEqual(gaps(self.db,"BTCUSDT",100,103),[(101,102)])
        self.assertTrue(self.db.execute("SELECT 1 FROM gap_queue WHERE symbol='BTCUSDT' "
            "AND start_sec<=101 AND end_exclusive_sec>101").fetchone())
        cursor=first["scan"]["scan_cursor_sec"]
        self.db.close()
        def available(base,path,query):
            lo=query["startTime"]//1000;hi=(query["endTime"]+1)//1000
            rows=[bar(sec) for sec in range(lo,hi)]
            return rows,json.dumps(rows).encode()
        with closing(open_store(Path(self.folder.name)/"seconds.sqlite")) as restarted:
            self.assertEqual(restarted.execute("SELECT scan_cursor_sec FROM watch_state").fetchone()[0],cursor)
            second=watch_cycle(restarted,"BTCUSDT",200400,max_requests=4,fetch=available)
            self.assertEqual(gaps(restarted,"BTCUSDT",100,103),[])
            self.assertFalse(restarted.execute("SELECT 1 FROM gap_queue WHERE symbol='BTCUSDT' "
                "AND start_sec<=101 AND end_exclusive_sec>101").fetchone())
            self.assertGreater(second["scan"]["scan_cursor_sec"],cursor)

    def test_long_empty_history_never_starves_live_tail_and_cursor_advances(self):
        self.put([bar(100)],100,101)
        requests=[]
        def fetch(base,path,query):
            lo=query["startTime"]//1000;hi=(query["endTime"]+1)//1000
            requests.append((lo,hi))
            rows=[] if hi<=36101 else [bar(sec) for sec in range(lo,hi)]
            return rows,json.dumps(rows).encode()
        first=watch_cycle(self.db,"BTCUSDT",200000,max_requests=120,fetch=fetch)
        self.assertEqual(requests[0],(199700,200000))
        self.assertEqual(first["live_tail"]["coverage"]["missing_seconds"],0)
        self.assertEqual(self.db.execute("SELECT MAX(sec) FROM spot_second").fetchone()[0],199999)
        cursor=first["scan"]["scan_cursor_sec"]
        self.assertTrue(gaps(self.db,"BTCUSDT",101,36101))
        queued=self.db.execute("SELECT attempts,next_retry_sec FROM gap_queue WHERE start_sec=101").fetchone()
        self.assertEqual(queued[0],1)
        self.assertGreater(queued[1],200000)
        requests.clear()
        second=watch_cycle(self.db,"BTCUSDT",200060,max_requests=120,fetch=fetch)
        self.assertGreater(second["scan"]["scan_cursor_sec"],cursor)
        self.assertEqual(second["live_tail"]["coverage"]["missing_seconds"],0)
        self.assertNotIn((101,400),requests)  # Empty first range is still in backoff.
        self.assertTrue(any(36101<=lo<100000 for lo,hi in requests))
        self.assertFalse(second["full_history_complete"])

    def test_slow_btc_history_cannot_use_eth_independent_time_budget(self):
        self.put([bar(100)],100,101)
        raw=json.dumps([bar(100)]).encode()
        store_response(self.db,"ETHUSDT",100,101,raw,[bar(100)],0,"official")
        clock=[0.0];calls=[]
        def fetch(base,path,query):
            symbol=query["symbol"];lo=query["startTime"]//1000;hi=(query["endTime"]+1)//1000
            historical=hi<=199700
            calls.append((symbol,historical))
            if historical and symbol=="BTCUSDT":clock[0]+=8.0
            rows=[] if historical else [bar(sec) for sec in range(lo,hi)]
            return rows,json.dumps(rows).encode()
        with patch("collect_binance_seconds.time.monotonic",side_effect=lambda:clock[0]):
            reports=watch_symbols(self.db,200000,max_requests=4,fetch=fetch)
        self.assertEqual(calls[:2],[("BTCUSDT",False),("ETHUSDT",False)])
        self.assertIn(("BTCUSDT",True),calls)
        self.assertIn(("ETHUSDT",True),calls)
        self.assertGreater(reports[1]["historical_new"]["requests"],0)


if __name__=="__main__":
    unittest.main()

