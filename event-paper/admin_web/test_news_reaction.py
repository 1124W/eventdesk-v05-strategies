import hashlib
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

from admin_server import AdminHTTP, Upstream
from test_admin import Automation, Browser, Ledger, PaperHTTP, serve
from ledger import MINUTE, Problem
from news_events import NewsMonitor
from news_events.feeds import Result, SOURCES, Story
from news_reaction import ARCHIVE, frozen_closes, reaction


class NewsReaction(unittest.TestCase):
    def test_published_time_selects_only_closed_minutes(self):
        published = 100*MINUTE+43_000
        aid = "b"*64
        monitor = Mock()
        monitor.article.return_value = {"article_id":aid,"published_at":published,
                                        "observed_at":published+24*MINUTE}
        cache = Mock()
        now = published+35*MINUTE
        cache.get.return_value = {"fetched_at":now,"bars":[
            {"time":99*MINUTE,"close":100},{"time":100*MINUTE,"close":999},
            {"time":104*MINUTE,"close":105},{"time":128*MINUTE,"close":200}]}
        res = reaction(monitor,cache,aid,clock=lambda:now,archive=lambda:{})
        rows = res["points"]
        self.assertEqual([r["status"] for r in rows],["available","available","missing","pending"])
        self.assertEqual(rows[0]["price_at"],100*MINUTE)
        self.assertEqual(rows[0]["price"],100)
        self.assertAlmostEqual(rows[1]["change_pct"],5)
        self.assertIsNone(rows[2]["price_at"])
        cache.get.assert_called_once_with("BTCUSDT","M1",65,start=130*MINUTE)

    def test_pending_unknown_and_unavailable(self):
        aid = "c"*64
        monitor, cache = Mock(), Mock()
        cache.get.side_effect = Problem(503,"upstream failure")
        for pub, status in ((None,"unknown_time"),(90*MINUTE,"pending")):
            monitor.article.return_value = {"published_at":pub}
            rows = reaction(monitor,cache,aid,clock=lambda:80*MINUTE,archive=lambda:{})["points"]
            self.assertEqual([r["status"] for r in rows],[status]*4)
            cache.get.assert_not_called()
        monitor.article.return_value = {"published_at":100*MINUTE}
        data = reaction(monitor,cache,aid,clock=lambda:200*MINUTE,archive=lambda:{160*MINUTE:123.45})
        self.assertEqual([r["status"] for r in data["points"]],["unavailable"]*3+["available"])
        self.assertIsNone(data["points"][3]["change_pct"])

    def test_authorized_stored_article_uses_real_archive_and_rejects_time_overrides(self):
        project = Path(__file__).resolve().parents[1]
        if not ((project / "server" / ARCHIVE).is_file() or
                (project.parent / "outputs" / "hibt_history" / ARCHIVE).is_file()):
            self.skipTest("Pinned HiBT minute archive is required")
        with ExitStack() as stack:
            folder=Path(stack.enter_context(tempfile.TemporaryDirectory()))
            ledger=Ledger(str(folder/"ledger.sqlite"),"local-test-password")
            ledger.settings({"auto_enabled":False})
            engine=Automation(ledger)
            quotes=frozen_closes()
            self.assertEqual(len(quotes),14400)
            stamp="2026-11-23T23:00:00+08:00"
            published=int(datetime.fromisoformat(stamp).timestamp()*1000)
            source=next(s for s in SOURCES if s.id=="nvidia_cn")
            link="https://blogs.nvidia.cn/blog/nvidia-board-reinstates-jensen-huang-as-president-ceo-and-board-director/"
            aid=hashlib.sha256((source.id+"|"+link).encode()).hexdigest()
            article=Story(aid,"NVIDIA 董事会恢复黄仁勋总裁、首席执行官及董事会成员职务","",link,published,stamp)
            monitor=NewsMonitor(folder/"news",sources=(source,),fetcher=lambda *args:Result((article,)))
            stack.callback(monitor.close)
            monitor.poll()
            engine.news_monitor=monitor
            paper=PaperHTTP(("127.0.0.1",0),ledger)
            paper.candles=Mock()
            upstream=Upstream(serve(stack,paper))
            http=AdminHTTP(0,upstream)
            browser=Browser(serve(stack,http))
            url="/api/news-reaction?id="+aid
            self.assertEqual(browser.call("GET",url)[0],401)
            browser.login()
            status, data, _=browser.call("GET",url)
            self.assertEqual(status,200)
            self.assertEqual(data["article_id"],aid)
            self.assertEqual([r["price"] for r in data["points"]],[62912.411,63159.346,63389.573,62890.633])
            self.assertEqual([round(r["change_pct"],4) for r in data["points"]],[0,0.3925,0.7585,-0.0346])
            self.assertTrue(all(r["source"]=="frozen_m1" for r in data["points"]))
            self.assertEqual(browser.call("GET",url+"&published_at=1")[0],400)
            self.assertEqual(browser.call("GET",url+"&id="+aid)[0],400)
            self.assertEqual(browser.call("GET","/api/news-reaction?id="+"f"*64)[0],404)
            self.assertEqual(browser.call("GET","/api/news-reaction?id=123")[0],400)
            paper.candles.get.assert_not_called()
            self.assertFalse(ledger.state()["auto_enabled"])


if __name__ == "__main__":
    unittest.main()
