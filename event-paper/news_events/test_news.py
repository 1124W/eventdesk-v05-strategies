import tempfile
import unittest
from pathlib import Path

from .feeds import Result, SOURCES, Story, date_ms, parse_feed
from .monitor import NewsMonitor, TTL_MS
from .rules import assess
from .__main__ import replay


T = 1_700_000_000_000
UP = "SEC approves spot Bitcoin ETFs"
DOWN = "SEC suspends trading in spot Bitcoin ETFs"


def story(source, key, title, stamp, excerpt=""):
    return Story(source.id + key, title, excerpt, "https://" + source.hosts[0] + "/" + key,
                 stamp, str(stamp))


class RulesTest(unittest.TestCase):
    def test_material(self):
        for title, side in [(UP, "up"), (DOWN, "down"), ("Spot Bitcoin ETFs are approved by the SEC", "up")]:
            result = assess("sec", title)
            self.assertEqual((result.direction,result.material), (side,True))
        for title, side in [("U.S. Treasury purchased 12,500 BTC", "up"),
                            ("United States government sold 10000 Bitcoin", "down")]:
            self.assertEqual(assess("whitehouse", title).direction, side)

    def test_context(self):
        cases = [("SEC may approve spot Bitcoin ETFs", ""), ("SEC has not approved spot Bitcoin ETFs", ""),
                 ("SEC approves spot Bitcoin ETFs?", ""), ("SEC approves spot Bitcoin ETFs options", ""),
                 ("SEC approves spot Bitcoin ETFs in exercise scenario", ""),
                 ("SEC approves spot Bitcoin ETFs", "The earlier announcement was an unauthorized post."),
                 ("SEC approves spot Bitcoin ETFs", "The commission did not approve the products."),
                 ("SEC permits Bitcoin futures ETFs", ""), ("U.S. Treasury purchased 500 Bitcoin", ""),
                 ("U.S. Treasury seized 10,000 BTC", ""), ("U.S. Treasury denies it sold 10000 BTC", ""),
                 ("SEC approves spot Bitcoin ETFs but suspends trading", ""),
                 ("Fed cuts benchmark rate by 50 basis points", "")]
        for title, excerpt in cases:
            with self.subTest(title=title, excerpt=excerpt):
                self.assertFalse(assess("sec" if "SEC" in title else "whitehouse", title, excerpt).material)
        self.assertTrue(assess("sec", "Mock exercise: SEC approves spot Bitcoin ETFs").exercise)
        r = assess("coinbase", "Delayed sends for Bitcoin (BTC)")
        self.assertEqual((r.direction,r.material), ("down",False))

    def test_source_identity_and_dates(self):
        self.assertFalse(assess("coinbase", UP).material)
        self.assertIsNone(date_ms("2025-03-11"))
        raw = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>a</id><title>T</title>
          <updated>2023-11-14T00:00:00Z</updated><link href="https://attacker.example/looking-like-sec" /></entry></feed>"""
        result = parse_feed(SOURCES[0], raw)[0]
        self.assertIsNone(result.published)
        self.assertFalse(result.url)
        with self.assertRaises(ValueError):
            parse_feed(SOURCES[0],b"<!ENTITY bad 'x'><rss/>")

    def test_final_regulatory_order_and_proposal(self):
        title = ("Self-Regulatory Organizations; NYSE Arca, Inc.; The Nasdaq Stock Market LLC; "
                 "Cboe BZX Exchange, Inc.; Order Granting Accelerated Approval of Proposed Rule Changes, "
                 "as Modified by Amendments Thereto, To List and Trade Bitcoin-Based Commodity-Based Trust Shares and Trust Units")
        self.assertTrue(assess("sec", title).material)
        self.assertFalse(assess("sec",title.replace("Order Granting Accelerated Approval","Notice of Filing")).material)
        self.assertFalse(assess("sec",title,"This was an unauthorized post.").material)

    def test_fed_unscheduled_confirmed_material_change_only(self):
        lead = "At an unscheduled meeting, the FOMC decided to cut the target range for the federal funds rate by 50 basis points."
        self.assertEqual(assess("fed","Federal Reserve issues FOMC statement",lead).direction,"up")
        self.assertEqual(assess("fed","Emergency meeting: Federal Reserve raises the federal funds rate by 0.75 percentage points").direction,"down")
        for text in [lead.replace("unscheduled","regular"),lead.replace("50 basis","25 basis"),
                     lead.replace("decided to","was expected to"),lead.replace("federal funds","discount"),
                     lead.replace("decided to","did not"), "Minutes of a prior meeting: " + lead]:
            self.assertFalse(assess("fed","Federal Reserve issues FOMC statement",text).material)
        self.assertFalse(assess("sec","Federal Reserve issues FOMC statement",lead).material)


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sources = [SOURCES[0], SOURCES[2]]
        self.now = T
        self.items = {s.id: [] for s in self.sources}
        self.calls = []
        self.offline = set()
        self.monitor = self.new()
        self.assertEqual(self.monitor.poll(), [])

    def new(self):
        monitor = NewsMonitor(Path(self.tmp.name), sources=self.sources, fetcher=self.feed,
                              clock=lambda:self.now,poll_ms=500)
        self.addCleanup(monitor.close)
        return monitor

    def tearDown(self):
        self.tmp.cleanup()

    def feed(self, source, etag, modified):
        self.calls.append(source.id)
        if source.id in self.offline:
            raise TimeoutError("offline")
        return Result(tuple(self.items[source.id]), 'v')

    def step(self, ms=1000):
        self.now += ms
        return self.monitor.poll()

    def add(self, source, key, title, stamp=None):
        self.items[source.id].append(story(source,key,title,self.now if stamp is None else stamp))

    def test_dedupe_restart_and_expiry(self):
        sec, wh = self.sources
        self.now += 10_000
        self.add(sec, "first", UP)
        opened = self.step()
        self.assertEqual(len(opened),1)
        self.add(wh,"same","SEC authorizes spot BTC ETFs")
        again = self.step()
        self.assertEqual([x['event_id'] for x in again],[opened[0]['event_id']])
        self.assertEqual(self.monitor.snapshot()['events'][0]['action'],"duplicate")
        self.assertEqual(self.step(TTL_MS),[])
        self.add(sec,"down",DOWN)
        self.assertEqual(self.step()[0]['direction'],"down")
        self.monitor=self.new()
        self.assertEqual(self.step(),[])
        self.assertEqual(len(self.monitor.snapshot()['events']),3)

    def test_baseline_new_instance(self):
        self.monitor=self.new()
        self.add(self.sources[0],"inbaseline",UP,self.now+200)
        self.assertFalse(self.step())
        self.assertEqual(self.monitor.snapshot()['events'][0]['action'],"baseline")

    def test_freshness_and_exercise(self):
        self.now += 2*TTL_MS
        sec=self.sources[0]
        self.add(sec,"late",UP,self.now-TTL_MS)
        self.add(sec,"future",UP,self.now+20_000)
        self.add(sec,"test","Tabletop exercise: " + DOWN)
        self.add(sec,"old","Market bulletin",T-1)
        self.assertFalse(self.step())
        actions={e['action'] for e in self.monitor.snapshot()['events']}
        self.assertEqual(actions,{'stale','future','exercise','before_start'})
        self.assertFalse(self.step(21_000))

    def test_error_and_readonly_snapshot(self):
        self.offline.add('sec')
        self.assertFalse(self.step())
        before=len(self.calls)
        h={row['id']:row for row in self.monitor.snapshot()['feeds']}
        self.assertFalse(h['sec']['ok'])
        self.assertTrue(h['whitehouse']['ok'])
        self.assertIsNotNone(h['sec']['last_success'])
        self.assertEqual(len(self.calls),before)
        self.offline.clear()
        self.step(2000)
        h={row['id']:row for row in self.monitor.snapshot()['feeds']}
        self.assertTrue(h['sec']['ok'])

    def test_replay_and_identical_guid_edit(self):
        self.now += 10_000
        sec=self.sources[0]
        self.add(sec,"press",UP)
        opened=self.step()
        self.items[sec.id]=[story(sec,"press",DOWN,self.now)]
        after=self.step()
        self.assertEqual(opened,after)
        report=replay(self.tmp.name)
        self.assertEqual(report["as_observed_replay"],{"eligible":1})
        self.assertEqual(report["eligible_signals"][0]["observed_at"],opened[0]["observed_at"])
        self.assertIsNone(report["returns"])


if __name__ == "__main__":
    unittest.main()
