"""Meaningful contract/security checks using disposable research archives only."""
import hashlib
import gzip
import http.client
import json
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from datetime import datetime
from pathlib import Path

from admin_server import AdminHTTP, Upstream, accepts_gzip
from admin_store import AdminError
from research_dashboard import ResearchDashboard, parse_filters, feature_metadata, PREFERRED_FACTOR_RUN
from test_admin import Browser, Ledger, PaperHTTP, serve

START = int(datetime.fromisoformat("2026-01-01T00:00:00+08:00").timestamp()*1000)
MINUTE = 60_000
RUN = "tree30:boost:5m:delay0"
LEGACY = "timing:spot:factor_mix:first_m5"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def create_archives(folder):
    timing, tree = folder/"timing.sqlite", folder/"trees.sqlite"
    with closing(sqlite3.connect(timing)) as db, db:
        db.execute("""CREATE TABLE timing_trades(
            market TEXT,model TEXT,scheme TEXT,entry_ms INTEGER,settlement_ms INTEGER,
            direction INTEGER,regime TEXT,model_cutoff_ms INTEGER,entry_price REAL,
            settlement_price REAL,pnl_cents INTEGER,
            PRIMARY KEY(market,model,scheme,entry_ms)) WITHOUT ROWID""")
        db.executemany("INSERT INTO timing_trades VALUES(?,?,?,?,?,?,?,?,?,?,?)", [
            ("spot", "factor_mix", "first_m5", START, START+30*MINUTE, 1, "bull", 0, 100, 101, 21325),
            ("spot", "factor_mix", "first_m5", START+31*MINUTE, START+61*MINUTE, -1, "bear", 0, 100, 101, -25000),
            ("hibt", "library", "grid_00", START, START+30*MINUTE, 1, "range", 0, 100, None, None),
        ])
    with closing(sqlite3.connect(tree)) as db, db:
        db.execute("""CREATE TABLE research_runs(
            run_id TEXT PRIMARY KEY, market TEXT NOT NULL,model TEXT NOT NULL,
            scheme TEXT NOT NULL,label TEXT,symbol TEXT,cadence_minutes INTEGER,
            delay_minutes INTEGER,horizon_minutes INTEGER,stake_u REAL,payout_net REAL,
            metadata_json TEXT NOT NULL)""")
        db.execute("""CREATE TABLE research_trades(
            run_id TEXT,trade_id TEXT,signal_ms INTEGER,entry_ms INTEGER,
            settlement_ms INTEGER,direction INTEGER,regime TEXT,
            entry_price REAL,settlement_price REAL,pnl_cents INTEGER,outcome TEXT,
            p_up REAL,fold INTEGER,PRIMARY KEY(run_id,trade_id))""")
        db.execute("INSERT INTO research_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (RUN, "spot", "boost", "m5_delay0", "HGB fixture", "BTCUSDT",
                    5, 0, 30, 250, .85,
                    json.dumps({"price_basis": "Synthetic test prices only",
                                "source_model": "boost", "limitations": []})))
    return timing, tree


def add_trade(path, trade_id, entry, settlement, outcome, direction=1, regime="unknown"):
    pnl = {"win": 21250, "loss": -25000, "tie": 0, "unknown": None}[outcome]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO research_trades VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (RUN, str(trade_id), entry, entry, settlement, direction, regime,
                    100, None if outcome == "unknown" else 101, pnl, outcome, .6, 0))


class DashboardArchiveTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.timing, self.tree = create_archives(self.folder)
        self.dashboard = ResearchDashboard(self.timing, self.tree)

    def query(self, extra=""):
        return self.dashboard.query("run_id="+RUN+("&"+extra if extra else ""))

    def test_settlement_order_full_selection_not_page_and_outcome_accounting(self):
        # Entry ordering W,L,L,W differs from chronological settlement W,L,W,L.
        for i, (settle, outcome) in enumerate(((30, "win"), (31, "loss"),
                                              (33, "loss"), (32, "win"))):
            add_trade(self.tree, i, START+i*MINUTE, START+settle*MINUTE, outcome)
        add_trade(self.tree, "tie", START+4*MINUTE, START+34*MINUTE, "tie", -1)
        add_trade(self.tree, "unknown", START+5*MINUTE, START+35*MINUTE, "unknown", -1)
        first = self.query("size=1")
        other = self.query("size=1&page=4")
        self.assertEqual(first["summary"], other["summary"])
        self.assertEqual(first["curve"], other["curve"])
        summary = first["summary"]
        self.assertEqual((summary["orders"], summary["wins"], summary["losses"],
                          summary["ties"], summary["unknown"]), (6, 2, 2, 1, 1))
        self.assertEqual(summary["win_rate"], .5)
        self.assertEqual(summary["net_u"], -75)
        self.assertEqual(summary["max_drawdown_u"], 287.5)
        self.assertFalse(summary["known_pnl_complete"])
        self.assertEqual(summary["active_days"], 1)
        self.assertEqual((summary["up_orders"], summary["down_orders"]), (4, 2))
        points = first["curve"]["points"]
        self.assertEqual(points[0]["net_u"], 0)
        self.assertEqual([p["net_u"] for p in points[1:5]], [212.5, -37.5, 175, -75])
        self.assertEqual(points[-1]["unknown_orders"], 1)
        self.assertEqual(len(first["items"]), 1)

    def test_simultaneous_settlements_are_aggregated_before_drawdown(self):
        add_trade(self.tree, "loss", START, START+30*MINUTE, "loss")
        add_trade(self.tree, "win", START+MINUTE, START+30*MINUTE, "win")
        result = self.query()
        self.assertEqual(len(result["curve"]["points"]), 2)
        self.assertEqual(result["summary"]["max_drawdown_u"], 37.5)

    def test_beijing_inclusive_dates_and_settlement_past_end(self):
        next_day = START+1440*MINUTE
        for key, entry in (("before", START-1), ("first", START),
                           ("last", next_day-1), ("next", next_day)):
            add_trade(self.tree, key, entry, entry+30*MINUTE, "win")
        result = self.query("from=2026-01-01&to=2026-01-01")
        self.assertEqual((result["filters"]["from_ms"], result["filters"]["to_exclusive_ms"]),
                         (START, next_day))
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["summary"]["net_u"], 425)
        self.assertGreater(result["curve"]["points"][-1]["time_ms"], next_day)
        self.assertEqual(self.query("from=2026-01-02")["total"], 1)

    def test_source_specific_payout_capabilities_and_no_fallback(self):
        catalog = self.dashboard.catalog()
        self.assertEqual(len(catalog["runs"]), 3)
        self.assertEqual(next(r for r in catalog["runs"] if r["id"] == RUN)["payout_net"], .85)
        legacy = self.dashboard.query("run_id="+LEGACY)
        self.assertEqual(legacy["run"]["payout_net"], .85)
        self.assertEqual(legacy["summary"]["net_u"], -37.5)
        self.assertEqual(legacy["items"][1]["pnl_u"], 212.5)
        self.assertEqual(legacy["curve"]["points"][-1]["net_u"], -37.5)
        unsupported = self.query("market=hibt")
        self.assertFalse(unsupported["available"])
        self.assertEqual(unsupported["reason"], "unsupported_combination")
        self.assertEqual(unsupported["items"], [])
        self.assertEqual(self.query("regime=bull")["reason"], "unsupported_regime")
        with self.assertRaises(AdminError) as missing:
            self.dashboard.query("run_id=timing:hibt:boost:first_m5")
        self.assertEqual(missing.exception.status, 404)

    def test_monthly_uses_settlement_beijing_month_and_keeps_zero_months(self):
        january_late = int(datetime.fromisoformat("2026-01-31T23:45:00+08:00").timestamp()*1000)
        april = int(datetime.fromisoformat("2026-04-01T00:00:00+08:00").timestamp()*1000)
        add_trade(self.tree, "january", START, START+30*MINUTE, "win")
        add_trade(self.tree, "february_settlement", january_late, january_late+30*MINUTE, "loss")
        add_trade(self.tree, "april", april, april+30*MINUTE, "win")
        result = self.query("size=1")
        monthly = result["summary"]["monthly"]
        self.assertEqual([m["month"] for m in monthly], ["2026-01", "2026-02", "2026-03", "2026-04"])
        self.assertEqual([m["orders"] for m in monthly], [1, 1, 0, 1])
        self.assertEqual([m["net_u"] for m in monthly], [212.5, -250, 0, 212.5])
        self.assertEqual(sum(m["net_u"] for m in monthly), result["summary"]["net_u"])
        self.assertIsNone(monthly[2]["win_rate"])
        selected = self.query("from=2026-01-31&to=2026-01-31")["summary"]["monthly"]
        self.assertEqual([(m["month"], m["orders"]) for m in selected], [("2026-02", 1)])

    def test_explicit_feature_counts_new_factor_default_and_distinct_horizon(self):
        self.assertEqual(feature_metadata({}), (None, []))
        self.assertEqual(feature_metadata({"feature_names": ["a", "b"]}), (2, ["a", "b"]))
        self.assertEqual(feature_metadata({"feature_count": 30, "feature_names": ["a"]}), (None, []))
        self.assertEqual(feature_metadata({"feature_count": True}), (None, []))
        with closing(sqlite3.connect(self.tree)) as db, db:
            db.execute("INSERT INTO research_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (PREFERRED_FACTOR_RUN,"spot","factor_mix","h30_c1_delay0",
                        "七因子每分钟研究","BTCUSDT",1,0,30,30,.85,
                        json.dumps({"feature_names": [f"factor{i}" for i in range(7)],
                                    "feature_count": 7,"limitations": []})))
            db.execute("INSERT INTO research_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("rf30_features:BTCUSDT:forest:h10:c1:delay0","spot","forest","h10_c1_delay0",
                        "Original lengthy label","BTCUSDT",1,0,10,250,.8,
                        json.dumps({"feature_names": [f"real_input{i}" for i in range(30)],
                                    "feature_count": 30,"limitations": []})))
        catalog = self.dashboard.catalog()
        self.assertEqual(catalog["default_run_id"], PREFERRED_FACTOR_RUN)
        factor = next(r for r in catalog["runs"] if r["id"] == PREFERRED_FACTOR_RUN)
        self.assertEqual((factor["source"], factor["feature_count"], factor["horizon_minutes"]), ("tree", 7, 30))
        forest = next(r for r in catalog["runs"] if r["model"] == "forest")
        self.assertEqual(forest["feature_count"], 30)
        self.assertIn("随机森林 · 30因子 · 每1分钟 · 10分钟到期", forest["label"])
        self.assertEqual(self.dashboard.query("run_id="+factor["id"])["run"]["horizon_minutes"], 30)

    def test_peak_trough_sampling_preserves_full_drawdown_and_endpoint(self):
        with closing(sqlite3.connect(self.tree)) as db, db:
            rows = []
            for i in range(1200):
                # A deep middle trough and later recovery, many small zigzags.
                outcome = "loss" if 450 <= i < 500 or i % 2 else "win"
                pnl = 21250 if outcome == "win" else -25000
                entry = START+i*30*MINUTE
                rows.append((RUN, str(i), entry, entry, entry+30*MINUTE,
                             1, "unknown", 100, 101, pnl, outcome, .6, 0))
            db.executemany("INSERT INTO research_trades VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        full = self.query("max_points=2000")
        reduced = self.query("max_points=32")
        self.assertEqual(full["summary"], reduced["summary"])
        self.assertEqual(full["curve"]["points"][-1], reduced["curve"]["points"][-1])
        self.assertEqual(full["curve"]["points"][0], reduced["curve"]["points"][0])
        self.assertLessEqual(len(reduced["curve"]["points"]), 32)
        self.assertTrue(reduced["curve"]["downsampled"])
        full_points = full["curve"]["points"]
        kept = reduced["curve"]["points"]
        for key in ("max_drawdown_peak_ms", "max_drawdown_trough_ms"):
            self.assertIn(full["summary"][key], {p["time_ms"] for p in kept})
        self.assertEqual(min(p["net_u"] for p in full_points), min(p["net_u"] for p in kept))
        self.assertEqual(max(p["net_u"] for p in full_points), max(p["net_u"] for p in kept))

    def test_validation_readonly_and_missing_archive_does_not_create(self):
        before = [digest(p) for p in (self.timing, self.tree)]
        invalid = ("", "run_id=x&size=101", "run_id=x&page=0", "run_id=x&max_points=31",
                   "run_id=x&page=1&page=2", "run_id=x&from=2026-02-30",
                   "run_id=x&from=2026-01-02&to=2026-01-01", "run_id=x&to=2026-1-2",
                   "run_id=x&file=other", "run_id=x&market=other", "run_id=x&direction=buy",
                   "run_id=x&from=9999-12-31&to=9999-12-31", "run_id=x&model=boost%27")
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises(AdminError) as error:
                self.dashboard.query(raw)
            self.assertEqual(error.exception.status, 400)
        self.dashboard.catalog()
        self.dashboard.query("run_id="+LEGACY)
        self.assertEqual(before, [digest(p) for p in (self.timing, self.tree)])
        missing = self.folder/"absent.sqlite"
        unavailable = ResearchDashboard(missing, missing)
        self.assertFalse(unavailable.catalog()["available"])
        self.assertFalse(missing.exists())
        with self.assertRaises(AdminError) as error:
            unavailable.query("run_id="+RUN)
        self.assertEqual(error.exception.status, 503)

    def test_forest_capital_labels_and_halt_reason_keep_unknown(self):
        with closing(sqlite3.connect(self.tree)) as db, db:
            for identifier,stake,normalized in (("forest:original",30,False),("forest:normalized",250,True)):
                db.execute("INSERT INTO research_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                           (identifier,"spot","forest","m1","Forest","BTCUSDT",1,0,30,stake,.85,
                            json.dumps({"feature_names":["a","b"],"feature_count":2,
                                        "capital_normalization":{"applied":normalized},"limitations":[]})))
            db.execute("UPDATE research_runs SET metadata_json=? WHERE run_id=?",
                       (json.dumps({"missing_price_reason":"exchange_halt_exact_settlement_missing",
                                    "limitations":[]}),RUN))
        add_trade(self.tree,"halt",START,START+30*MINUTE,"unknown")
        runs=self.dashboard.catalog()["runs"]
        labels={r["id"]:r["label"] for r in runs}
        self.assertIn("每仓30U",labels["forest:original"])
        self.assertNotIn("复算",labels["forest:original"])
        self.assertIn("每仓250U · 250U复算",labels["forest:normalized"])
        result=self.query()
        self.assertTrue(any("币安现货停盘" in text for text in result["run"]["limitations"]))
        self.assertEqual(result["summary"]["unknown"],1)
        self.assertIsNone(result["items"][0]["pnl_cents"])
        self.assertIsNone(result["items"][0]["settlement_price"])

    def test_sparse_orders_use_audited_study_dates_and_flat_range_padding(self):
        begin=int(datetime.fromisoformat("2026-06-01T00:00:00+08:00").timestamp()*1000)
        end=int(datetime.fromisoformat("2026-11-01T00:00:00+08:00").timestamp()*1000)
        day=int(datetime.fromisoformat("2026-08-15T00:00:00+08:00").timestamp()*1000)
        with closing(sqlite3.connect(self.tree)) as db, db:
            db.execute("UPDATE research_runs SET metadata_json=? WHERE run_id=?",
                       (json.dumps({"coverage":{"start_ms":begin,"end_exclusive_ms":end},
                                    "limitations":[]}),RUN))
        for i,outcome in enumerate(("win","loss","win")):
            add_trade(self.tree,i,day+i*MINUTE,day+(i+30)*MINUTE,outcome)
        one=self.query("from=2026-06-01&to=2026-10-31&size=1")
        two=self.query("from=2026-06-01&to=2026-10-31&size=2&page=2")
        self.assertEqual(one["summary"],two["summary"])
        self.assertEqual(one["curve"],two["curve"])
        self.assertEqual(one["run"]["coverage"]["research_start_ms"],begin)
        self.assertEqual(one["run"]["coverage"]["research_end_exclusive_ms"],end)
        self.assertEqual(one["curve"]["points"][0]["time_ms"],begin)
        self.assertEqual(one["curve"]["points"][0]["net_u"],0)
        self.assertEqual(one["curve"]["points"][-1]["time_ms"],end-1)
        self.assertEqual(one["curve"]["points"][-1]["net_u"],175)
        covered_zero=self.query("from=2026-07-01&to=2026-07-31")
        self.assertFalse(covered_zero["curve"]["has_orders"])
        self.assertTrue(covered_zero["curve"]["audited_zero_order_interval"])
        self.assertEqual([point["net_u"] for point in covered_zero["curve"]["points"]],[0,0])
        outside=self.query("from=2027-01-01&to=2027-01-31")
        self.assertEqual(outside["curve"]["points"],[])
        self.assertIsNone(next(r for r in self.dashboard.catalog()["runs"]
                             if r["id"]==LEGACY)["coverage"]["research_start_ms"])


class DashboardHTTPTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.timing, self.tree = create_archives(folder)
        add_trade(self.tree, "http", START, START+30*MINUTE, "win")
        self.ledger = Ledger(str(folder/"paper.sqlite"), "local-test-password")
        self.ledger.settings({"auto_enabled": False})
        upstream = serve(stack, PaperHTTP(("127.0.0.1", 0), self.ledger))
        self.app = AdminHTTP(0, Upstream(upstream))
        self.app.timing_trades, self.app.tree_research = self.timing, self.tree
        self.client = Browser(serve(stack, self.app))

    def test_authenticated_readonly_routes_origin_revocation_and_old_api(self):
        catalog, dashboard = "/api/research-models", "/api/research-dashboard?run_id="+RUN
        for endpoint in (catalog, dashboard):
            self.assertEqual(self.client.call("GET", endpoint)[0], 401)
        self.client.login()
        for endpoint in (catalog, dashboard):
            self.assertEqual(self.client.call("GET", endpoint)[0], 200)
            self.assertEqual(self.client.call("GET", endpoint, headers={"Origin": "https://other.test"})[0], 403)
            self.assertEqual(self.client.call("POST", endpoint, {})[0], 404)
        self.assertEqual(self.client.call("GET", catalog+"?from=2026-01-01")[0], 400)
        self.assertEqual(self.client.call("GET", "/api/timing-trades?market=spot&model=factor_mix&scheme=first_m5")[1]["total"], 2)
        self.assertEqual(self.client.call("GET", "/api/orders?status=history")[0], 200)
        mobile = self.ledger.login("admin", "local-test-password")
        self.ledger.change_password(mobile["token"], "local-test-password", "test-replaced-password")
        status, _, headers = self.client.call("GET", dashboard)
        self.assertEqual(status, 401)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])

    def test_research_compression_preserves_authentication_and_exact_json(self):
        for header, expected in (("gzip, deflate, br", True), ("gzip;q=0", False),
                                 ("GZIP; q=0.5", True), ("gzip;q=bad", False),
                                 ("br", False), ("gzip;q=2", False)):
            self.assertEqual(accepts_gzip(header), expected)
        with closing(sqlite3.connect(self.tree)) as db, db:
            db.execute("UPDATE research_runs SET metadata_json=? WHERE run_id=?",
                       (json.dumps({"limitations": ["Transport fixture "*1000]}), RUN))
        def request(encoding):
            conn = http.client.HTTPConnection("127.0.0.1", self.client.port, timeout=4)
            try:
                conn.request("GET", "/api/research-models", headers={
                    "Host": "paper.test:8443", "Origin": "https://paper.test:8443",
                    "Cookie": self.client.cookie, "Accept-Encoding": encoding})
                response = conn.getresponse()
                return response.status, response.read(), dict(response.headers)
            finally:
                conn.close()
        status, _, headers = request("gzip")
        self.assertEqual(status, 401)
        self.assertNotIn("Content-Encoding", headers)
        self.client.login()
        status, compressed, headers = request("gzip, deflate")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Encoding"], "gzip")
        self.assertEqual(headers["Vary"], "Accept-Encoding")
        self.assertEqual(int(headers["Content-Length"]), len(compressed))
        status, original, identity_headers = request("gzip;q=0")
        self.assertEqual(status, 200)
        self.assertNotIn("Content-Encoding", identity_headers)
        self.assertEqual(gzip.decompress(compressed), original)
        self.assertLess(len(compressed), len(original)//2)


if __name__ == "__main__":
    unittest.main()

