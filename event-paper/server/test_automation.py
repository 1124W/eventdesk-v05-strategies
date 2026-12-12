import concurrent.futures
import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from automation import Automation, BAR, FACTOR_MODEL_ID, MODEL_ID, PERIOD, WINDOW
from automation_worker import final_bars, load_model, scan, scan_factor
from ledger import Ledger, MINUTE, Problem
from news_events import NewsMonitor
from news_events.feeds import Result, SOURCES, Story
from server import PaperHTTP


DIGEST = "a" * 64
CHOICE = {"version": MODEL_ID, "strategy": "trend", "regime":"bull", "candidate":"trend_3_12",
          "direction":"up", "params":{"fast_m30":3}, "confidence":0.57,"reason":"rule_signal"}


class AutoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.name = str(Path(self.temp.name)/"paper.sqlite")
        self.slot = 1_800_000_000_000 // PERIOD*PERIOD
        self.at = self.slot-10_000
        now = patch("ledger.now_ms", side_effect=lambda:self.at)
        now.start()
        self.addCleanup(now.stop)
        self.book = Ledger(self.name,"paper-test")
        self.engine = Automation(self.book,lambda:self.at)
        self.book.login("admin","paper-test")
        self.at = self.slot + 2000
        self.stop = threading.Event()

    def tick(self, price=100):
        self.book.record_quote("BTCUSDT",price,self.at)

    def event(self, key="a", **fields):
        return dict(dict(event_id=key,event_key="official:"+key, source="Treasury",title="BTC action",
                         url="https://example.org/release",direction="down",published_at=self.at-1000,
                         observed_at=self.at-100,expires_at=self.at+30_000),**fields)

    def bars(self, slot=None):
        slot = self.slot if slot is None else slot
        return [dict(time=slot-(288-i)*BAR,open=100,high=102,low=98,close=101) for i in range(288)]

    def cache(self, slot=None):
        cache=Mock()
        cache.get.return_value={"stale":False,"fetched_at":self.at,"bars":self.bars(slot)}
        return cache

    @staticmethod
    def model():
        return lambda bars,slot,model:CHOICE, {"version":MODEL_ID,"regimes":{}}, DIGEST

    def test_concurrent_regular_claim_and_event_aliases(self):
        self.book.settings({"strategy_amounts":{"regular":57.25,"news":32.75},"balance":125})
        self.tick()
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            claims=list(pool.map(lambda _:self.engine.claim(),range(4)))
        self.assertEqual(claims.count(self.slot),1)
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            jobs=[pool.submit(self.engine.finish,self.slot,CHOICE,DIGEST),
                  pool.submit(self.engine.news,self.event()),
                  pool.submit(self.engine.news,self.event("other",event_key="official:a"))]
            self.assertCountEqual([job.result() for job in jobs],["order","order","duplicate"])
        self.assertIsNone(self.engine.finish(self.slot,CHOICE,DIGEST))
        self.assertEqual(self.engine.news(self.event()),"duplicate")
        state=self.book.state()
        self.assertEqual((state["locked"],state["balance"]),(90,35))
        self.assertEqual({o["kind"]:o["amount"] for o in state["positions"]},{"regular":57.25,"news":32.75})
        self.assertEqual({(o["kind"],o["source"],o["duration_sec"]) for o in state["positions"]},
                         {("regular","auto",1800),("news","auto",1800)})
        self.assertEqual(self.engine.news(self.event("b")),"position")
        own=self.book.order_page("open",1,30,kind="regular")["items"][0]
        self.assertEqual((own["signal"]["regime"],own["signal"]["params"],own["signal"]["model_sha256"]),
                         ("bull",{"fast_m30":3},DIGEST))
        other=self.book.order_page("open",1,30,kind="news")["items"][0]
        self.assertEqual((other["signal"]["source"],other["signal"]["event_key"]),("Treasury","official:a"))
        self.assertEqual(self.book.order_page("history",1,30,kind="manual")["total"],0)

    def test_retired_modes_are_unavailable_and_previous_orders_still_settle(self):
        for kind in ("app_follow","ceyi_follow"):
            self.assertNotIn(kind,self.book.state()["order_sources"])
            with self.assertRaises(Problem):
                self.book.settings({kind+"_enabled":True})
            with self.assertRaises(Problem):
                self.engine.history(kind,10)
        self.assertTrue(self.book.state()["legacy_regular_enabled"])
        self.assertEqual(self.engine.claim(),self.slot)
        self.book.settings({"factor7_enabled":True})
        self.assertFalse(self.book.state()["legacy_regular_enabled"])
        self.assertIsNone(self.engine.finish(self.slot,CHOICE,DIGEST))
        # 历史来源停用后，原已受理的单仍应按原到期时间计账。
        self.tick()
        result=self.book.create_order({"symbol":"BTCUSDT","direction":"up","amount":250,
                                       "duration_sec":600,"client_id":"previous-follow-order"},instant=self.at)["order"]
        with self.book.connection(write=True) as db:
            db.execute("UPDATE orders SET source='auto',auto_kind='app_follow' WHERE id=?",(result["id"],))
        self.at=result["entry_time"]
        self.tick(100)
        self.book.advance(self.at)
        self.at=result["expire_time"]
        self.tick(101)
        self.book.advance(self.at)
        legacy=self.book.order_page("history",1,10,kind="legacy_auto")
        self.assertEqual((legacy["total"],legacy["items"][0]["kind"],legacy["summary"]["pnl"]),(1,"legacy_auto",200))
        self.assertEqual(self.book.state()["locked"],0)

    def test_factor_deduplication_and_pause_without_backfill(self):
        self.book.settings({"factor7_enabled":True,"target_daily":2,"strategy_amounts":{"factor7":5.01}})
        self.assertIsNone(self.engine.claim_factor())
        self.at = self.slot+BAR+2000
        self.tick()
        slot = self.at//BAR*BAR
        frozen_result = dict(CHOICE,version=FACTOR_MODEL_ID,scheme="first_m5")
        self.assertEqual(scan_factor(self.engine,self.cache(slot),self.stop,
                                     lambda *_:(frozen_result,DIGEST)),"order")
        self.assertIsNone(scan_factor(self.engine,self.cache(slot),self.stop))
        self.assertEqual(self.book.order_page("open",1,10,kind="factor7")["total"],1)
        self.assertEqual(self.book.state()["locked"],5.01)
        # Already in-flight factor data must never survive a pause/re-enable cycle.
        self.at = slot+BAR+1000
        self.assertEqual(self.engine.claim_factor(),slot+BAR)
        self.book.settings({"factor7_enabled":False})
        self.book.settings({"factor7_enabled":True})
        self.assertIsNone(self.engine.finish_factor(slot+BAR,frozen_result,DIGEST))

    def test_real_frozen_factor_uses_288_closed_m5_candles(self):
        self.book.settings({"factor7_enabled":True})
        self.at = self.slot+BAR+1500
        self.assertEqual(scan_factor(self.engine,self.cache(self.slot+BAR),self.stop),"no_signal")
        self.at += BAR
        bad = self.cache(self.slot+2*BAR)
        bad.get.return_value["bars"].pop(0)
        self.assertEqual(scan_factor(self.engine,bad,self.stop),"missing_bars")
        self.assertEqual(self.book.state()["locked"],0)

    def test_stats_are_independent_and_preserve_history(self):
        self.tick()
        self.book.create_order({"symbol":"BTCUSDT","direction":"up","amount":250,"duration_sec":1800,
                                "client_id":"manual-order"})
        self.assertEqual(scan(self.engine,self.cache(),self.stop,self.model),"order")
        self.assertEqual(self.engine.news(self.event()),"order")
        report=self.engine.report()
        self.assertIsNone(report["news"]["stats"]["win_rate"])
        self.assertEqual(report["regular"]["stats"]["open_count"],1)
        self.at+=1000
        self.tick(100)
        self.book.advance()
        self.at+=PERIOD
        self.tick(101)
        self.book.advance()
        report=self.engine.report()
        self.assertEqual((report["regular"]["stats"]["wins"],report["regular"]["stats"]["pnl"],report["regular"]["stats"]["win_rate"]),
                         (1,212.5,1))
        self.assertEqual((report["news"]["stats"]["losses"],report["news"]["stats"]["pnl"],report["news"]["stats"]["win_rate"]),
                         (1,-250,0))
        self.assertEqual(self.book.order_page("history",1,50)["total"],3)
        self.assertEqual(self.book.order_page("history",1,50,kind="manual")["total"],1)
        self.assertEqual(self.engine.news(self.event("second")),"order")
        self.at+=1000
        self.tick(101)
        self.book.advance()
        self.at+=PERIOD
        self.tick(101)
        self.book.advance()
        self.assertEqual(self.engine.news(self.event("third")),"order")
        self.at+=30_000
        self.book.advance()
        stats=self.engine.report()["news"]["stats"]
        self.assertEqual((stats["ties"],stats["voids"],stats["losses"],stats["count"],stats["win_rate"],stats["total_stake"]),
                         (1,0,1,2,0.0,500.0))
        self.assertEqual(stats["open_count"],1)

    def test_restart_pause_cutoff_freshness_and_budget(self):
        self.tick()
        self.book.settings({"auto_enabled":False})
        self.assertIsNone(scan(self.engine,self.cache(),self.stop,self.model))
        self.assertIsNotNone(self.engine.report()["regular"]["observation"])
        self.assertIsNone(self.engine.report()["regular"]["latest"])
        before=self.event()
        self.assertEqual(self.engine.news(self.event("paused")),"paused")
        self.at+=3000
        self.book.settings({"auto_enabled":True,"target_daily":1})
        self.assertEqual(self.engine.news(before),"stale")
        self.at+=3000
        self.assertEqual(self.engine.news(self.event("offline")),"offline")
        self.tick()
        self.assertEqual(self.engine.news(self.event("future",published_at=self.at+2000,observed_at=self.at+3000)),"stale")
        self.assertEqual(self.engine.news(self.event("expired",expires_at=self.at)),"stale")
        self.assertEqual(self.engine.news(self.event("live")),"order")
        self.assertEqual(self.engine.news(self.event("capped")),"daily_cap")
        self.at+=4*PERIOD+3000
        rebooted=Automation(Ledger(self.name,"ignored"),lambda:self.at)
        self.assertIsNone(rebooted.claim())
        self.assertEqual(rebooted.news(self.event("restart")),"stale")
        self.assertEqual(rebooted.news(self.event("live")),"duplicate")
        self.assertEqual(len(self.book.state()["positions"]),1)

    def test_restart_restores_model_info_without_replaying_observed_slot(self):
        self.book.settings({"auto_enabled":False})
        scan(self.engine,self.cache(),self.stop,self.model)
        before = self.engine.report()["regular"]["observation"]
        restarted = Automation(Ledger(self.name,"unused"),lambda:self.at)
        cache = self.cache()
        self.assertIsNone(scan(restarted, cache, self.stop, self.model))
        cache.get.assert_not_called()
        report = restarted.report()["regular"]
        self.assertEqual(report["model"]["sha256"], DIGEST)
        self.assertEqual(report["observation"], before)
        self.assertIsNone(report["latest"])

    def test_pause_while_fetching_and_closed_history_only(self):
        self.tick()
        returned=self.cache().get.return_value
        returned["bars"].append(dict(returned["bars"][-1],time=self.slot,close=1_000_000))
        self.assertEqual(final_bars(returned,self.slot)[-1]["time"],self.slot-BAR)
        self.assertRaises(ValueError,final_bars,dict(returned,bars=returned["bars"][1:]),self.slot)
        cache=Mock()
        def pause(*args,**kwargs):
            self.book.settings({"auto_enabled":False})
            self.book.settings({"auto_enabled":True})
            return returned
        cache.get.side_effect=pause
        self.assertIsNone(scan(self.engine,cache,self.stop,self.model))
        self.assertEqual(self.engine.report()["regular"]["latest"]["status"],"paused")
        self.assertEqual(self.book.state()["positions"],[])
        self.at=self.slot+PERIOD+WINDOW+100
        self.assertIsNone(self.engine.claim())
        self.assertEqual(self.engine.report()["regular"]["latest"]["status"],"late")

    def test_real_model_flat_market_and_risk_does_not_block_manual(self):
        self.tick()
        self.assertEqual(scan(self.engine,self.cache(),self.stop,load_model),"no_signal")
        report=self.engine.report()
        self.assertEqual(report["regular"]["observation"]["regime"],"range")
        self.assertEqual(report["regular"]["model"]["id"],MODEL_ID)
        self.book.settings({"balance":50})
        self.assertEqual(self.engine.news(self.event("overbudget")),"balance")
        self.book.create_order({"symbol":"BTCUSDT","direction":"up","client_id":"local-manual",
                                "amount":5,"duration_sec":60})
        self.assertEqual(self.book.state()["locked"],5)

    def test_http_authentication_and_filtered_order_access(self):
        self.tick()
        self.engine.news(self.event())
        self.engine.news_monitor=Mock()
        self.engine.news_monitor.snapshot.return_value={"feeds":[{"source":"Treasury","ok":True}],
                  "events":[dict(self.event(),action="eligible"),dict(self.event("neutral"),direction=None,action="uncertain")]}
        httpd=PaperHTTP(("127.0.0.1",0),self.book)
        worker=threading.Thread(target=httpd.serve_forever,kwargs={"poll_interval":.02},daemon=True)
        worker.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(worker.join,2)
        self.addCleanup(httpd.shutdown)
        token=self.book.login("admin","paper-test")["token"]
        def request(path, authenticated, settings=None):
            conn=http.client.HTTPConnection("127.0.0.1",httpd.server_port,timeout=2)
            try:
                headers = {"Authorization":"Bearer "+token} if authenticated else {}
                if settings is None:
                    conn.request("GET",path,headers=headers)
                else:
                    conn.request("POST",path,json.dumps(settings),{**headers,"Content-Type":"application/json"})
                resp=conn.getresponse()
                return resp.status,json.loads(resp.read())
            finally:
                conn.close()
        self.assertEqual(request("/api/automation",False)[0],401)
        status, report=request("/api/automation",True)
        self.assertEqual((status,report["news"]["events"][0]["execution_status"]),(200,"order"))
        self.assertIsNone(report["news"]["events"][1]["order_id"])
        self.assertEqual(request("/api/automation/decisions?kind=news",True)[1]["items"][0]["source"],"Treasury")
        self.assertEqual(request("/api/orders?status=open&kind=news",True)[1]["total"],1)
        self.assertEqual(request("/api/orders?status=open&kind=regular",True)[1]["total"],0)
        self.assertEqual(request("/api/settings",False,{"factor7_enabled":True})[0],401)
        status, state = request("/api/settings",True,{"factor7_enabled":True})
        self.assertEqual(status,200)
        self.assertTrue(state["factor7_enabled"])
        self.assertFalse(state["legacy_regular_enabled"])
        for kind in ("factor7","meeting_mfpi"):
            self.assertEqual(request("/api/automation/decisions?kind="+kind,True)[1],{"items":[]})
            self.assertEqual(request("/api/orders?status=open&kind="+kind,True)[1]["total"],0)
        self.assertEqual(request("/api/settings",True,{"app_follow_enabled":"true"})[0],400)
        status, state = request("/api/settings",True,{"factor7_enabled":False})
        self.assertEqual((status,state["factor7_enabled"]),(200,False))
        self.assertEqual(request("/api/ceyi-monitor",True)[0],404)

    def test_both_previous_installations_keep_pause_balances_and_old_orders(self):
        for release in ("random","v1"):
            db_path=str(Path(self.temp.name)/f"{release}.sqlite")
            existing=Ledger(db_path,"keep-password")
            existing.settings({"balance":1500,"default_amount":333,"target_daily":24,"auto_enabled":False})
            existing.record_quote("BTCUSDT",100,self.at)
            order=existing.create_order({"symbol":"BTCUSDT","amount":100,"direction":"up","duration_sec":300,
                                         "client_id":"existing-order"})["order"]
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("UPDATE orders SET source='auto'")
                if release=="v1":
                    db.execute("UPDATE orders SET signal_time=?,strategy_id='hibt-index-m1-v1'",(self.at,))
                db.execute("DROP TRIGGER desktop_order_insert")
                db.execute("DROP TRIGGER desktop_order_update")
                db.execute("DROP TABLE desktop_order_revision")
                db.execute("DROP INDEX orders_kind_status")
                db.execute("ALTER TABLE orders DROP COLUMN auto_kind")
                db.execute("ALTER TABLE orders DROP COLUMN signal_json")
                if release=="random":
                    db.execute("DROP TABLE strategy_install")
                    for name in ("signal_time","strategy_id","model_sha256"):
                        db.execute("ALTER TABLE orders DROP COLUMN "+name)
            fresh=Ledger(db_path,"ignored")
            engine=Automation(fresh,lambda:self.at)
            fresh.login("admin","keep-password")
            s=fresh.state()
            self.assertEqual((s["auto_enabled"],s["next_auto_at"],s["balance"],s["default_amount"],s["target_daily"]),
                             (False,None,1400,333,24))
            self.assertEqual(fresh.order_page("open",1,10,kind="legacy_auto")["items"][0]["id"],order["id"])
            self.assertEqual(engine.report()["regular"]["stats"]["open_count"],0)
            self.assertIsNone(engine.claim())

    def test_monitor_to_ledger_and_a_later_distinct_event_in_same_family(self):
        source = next(s for s in SOURCES if s.id=="sec")
        stories = []
        def read(*args):
            return Result(tuple(stories))
        monitor=NewsMonitor(Path(self.temp.name)/"news", sources=(source,), fetcher=read,
                            clock=lambda:self.at, poll_ms=1000)
        self.engine.news_monitor=monitor
        self.assertEqual(monitor.poll(self.at),[])
        def release(ident):
            self.at+=2000
            stories.append(Story(ident,"SEC approves spot Bitcoin ETFs","",source.url+"?article="+ident,
                                 self.at-500,""))
            signals=monitor.poll(self.at)
            self.assertEqual(len(signals),1)
            self.tick()
            self.assertEqual(self.engine.news(signals[0]),"order")
            self.assertEqual(self.engine.news(signals[0]),"duplicate")
            return signals[0]
        first=release("one")
        order=self.book.order_page("open",1,1,kind="news")["items"][0]
        for when in (order["entry_time"],order["expire_time"]):
            self.at=when
            self.tick()
            self.book.advance()
        self.at+=37*3600_000
        self.book.advance()
        second=release("two")
        self.assertEqual(first["event_key"],second["event_key"])
        self.assertNotEqual(first["event_id"],second["event_id"])
        events=self.engine.report()["news"]["events"]
        self.assertEqual(len({event["order_id"] for event in events}),2)


if __name__=="__main__":
    unittest.main()
