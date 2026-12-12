"""Exercise the browser API over HTTP against a local, disposable paper trading service."""
import http.client
import json
import runpy
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack
from datetime import datetime
from http.cookies import SimpleCookie
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch

from admin_server import AdminHTTP, COOKIE, Upstream, canonical_origin
from admin_store import AdminError, Sessions, WindowLimit, now_ms

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from ledger import Ledger
from automation import Automation, BAR, PERIOD
from automation_worker import scan
from server import PaperHTTP


def serve(stack, httpd):
    worker = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    worker.start()
    stack.callback(httpd.server_close)
    stack.callback(worker.join, 2)
    stack.callback(httpd.shutdown)
    return httpd.server_port


class Browser:
    def __init__(self, port):
        self.port = port
        self.cookie = ""
        self.csrf = ""

    def call(self, method, endpoint, data=None, headers=None):
        request_headers = {"Host": "paper.test:8443", "Origin": "https://paper.test:8443"}
        if self.cookie:
            request_headers["Cookie"] = self.cookie
        if self.csrf:
            request_headers["X-CSRF-Token"] = self.csrf
        raw = None
        if data is not None:
            raw = json.dumps(data).encode()
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=4)
        try:
            conn.request(method, endpoint, body=raw, headers=request_headers)
            res = conn.getresponse()
            payload = res.read()
            result = json.loads(payload) if payload and "application/json" in res.headers["Content-Type"] else payload
            return res.status, result, res.headers
        finally:
            conn.close()

    def login(self):
        status, result, headers = self.call("POST", "/api/login", {"username": "admin", "password": "local-test-password"})
        if status != 200:
            raise AssertionError((status, result))
        jar = SimpleCookie(headers["Set-Cookie"])
        self.cookie = COOKIE + "=" + jar[COOKIE].value
        self.csrf = result["csrf"]
        return result, headers


class AdminIntegration(unittest.TestCase):
    def test_guard_paper_setting_history_and_status(self):
        self.a.login()
        with patch.dict("os.environ", {"EVENTDESK_GUARD_ONLY":"1"}):
            self.assertIn(b'data-guard-only="1"', self.a.call("GET","/")[1])
        self.assertNotIn(b'data-guard-only="1"', self.a.call("GET","/")[1])
        key = "guard_selective_enabled"
        self.assertEqual(self.a.call("PATCH","/api/settings",{key:1})[0],400)
        self.assertEqual(self.a.call("PATCH","/api/settings",{"strategy_amounts":{"guard_selective":5}})[0],400)
        custom = {"default_amount":32.5, "strategy_amounts":{"aqt_selective":15,"kit30m_s1":25}}
        self.assertEqual(self.a.call("PATCH","/api/settings",custom)[0],200)
        status, state, _ = self.a.call("PATCH", "/api/settings",{key:True})
        self.assertEqual(status,200)
        self.assertTrue(state[key])
        self.assertFalse(state["guard_selective_active"])
        self.assertEqual(state["strategy_amounts"]["guard_selective"], 20)
        self.assertEqual(state["guard_risk"]["daily_stop"], 100)
        self.assertEqual(state["guard_risk"]["pause_minutes"], 120)
        self.assertEqual(state["default_amount"], custom["default_amount"])
        for kind, stake in custom["strategy_amounts"].items():
            self.assertEqual(state["strategy_amounts"][kind], stake)
        self.assertEqual(state["guard_predictions"],[])
        self.assertEqual(self.a.call("GET","/api/orders?kind=guard_selective")[0],200)

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.ledger = Ledger(str(temp / "paper.sqlite"), "local-test-password")
        self.ledger.settings({"auto_enabled": False})
        upstream_port = serve(self.stack, PaperHTTP(("127.0.0.1", 0), self.ledger))
        self.temp = temp
        self.upstream = Upstream(upstream_port)
        self.admin = AdminHTTP(0, self.upstream)
        port = serve(self.stack, self.admin)
        self.a = Browser(port)
        self.b = Browser(port)

    def test_sessions_and_paused_account_across_two_clients(self):
        result, headers = self.a.login()
        self.assertEqual(set(result), {"username", "csrf"})
        cookie = SimpleCookie(headers["Set-Cookie"])[COOKIE]
        self.assertEqual(cookie["path"], "/")
        self.assertTrue(cookie["httponly"] and cookie["secure"])
        self.assertEqual(cookie["samesite"], "Strict")
        self.b.login()
        self.assertNotEqual(self.a.cookie, self.b.cookie)
        self.assertNotEqual(self.a.csrf, self.b.csrf)
        for browser in (self.a, self.b):
            self.assertEqual(browser.call("GET", "/api/session")[:2], (200, {"username": "admin", "csrf": browser.csrf}))
            status, state, _ = browser.call("GET", "/api/state")
            self.assertEqual(status, 200)
            self.assertEqual((state["auto_enabled"], state["next_auto_at"], state["positions"], state["history_count"]),
                             (False, None, [], 0))
        self.assertEqual(self.a.call("POST", "/api/logout", {})[0], 200)
        self.assertEqual(self.a.call("GET", "/api/session")[0], 401)
        self.assertEqual(self.b.call("GET", "/api/session")[0], 200)

    def test_writes_require_session_and_csrf_and_matching_origin(self):
        self.assertEqual(self.a.call("GET", "/api/state")[0], 401)
        self.a.login()
        for headers in ({"X-CSRF-Token": ""}, {"Origin": "https://paper.test"},
                        {"Origin": "https://other.test:8443"}, {"Sec-Fetch-Site": "cross-site"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.a.call("PATCH", "/api/settings", {"auto_enabled": True}, headers)[0], 403)
        self.assertFalse(self.ledger.state()["auto_enabled"])
        self.assertEqual(self.a.call("POST", "/api/orders", {})[0], 404)
        self.assertEqual(self.a.call("PATCH", "/api/settings", {"balance": 250})[0], 400)
        self.assertEqual(self.a.call("PATCH", "/api/settings", {"auto_enabled": True}, {"Content-Type":"text/plain"})[0], 415)
        status, _, headers = self.a.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.a.call("GET", "/admin_store.py")[0], 404)
        for path in ("/app.js", "/styles.css"):
            self.assertEqual(self.a.call("GET", path)[0], 200)

    def test_retired_draft_routes(self):
        self.a.login()
        self.assertEqual(self.a.call("GET", "/api/strategy-draft")[0], 404)
        self.assertEqual(self.a.call("PUT", "/api/strategy-draft", {})[0], 404)

    def test_retired_sources_are_not_registered(self):
        self.a.login()
        for method in ("GET", "POST"):
            self.assertEqual(self.a.call(method, "/admin/api/ceyi-monitor", {} if method == "POST" else None)[0], 404)
        for kind in ("ceyi_follow", "app_follow"):
            self.assertEqual(self.a.call("PATCH", "/admin/api/settings", {kind + "_enabled": True})[0], 400)
            self.assertEqual(self.a.call("GET", "/admin/api/orders?kind=" + kind)[0], 400)

    def test_resonance_settings_persist_and_do_not_change_existing_strategy_modes(self):
        key, params = "resonance_enabled", "resonance_params"
        self.a.login()
        previous = self.a.call("GET", "/api/state")[1]
        self.assertFalse(previous[key])
        others = ("auto_enabled", "factor7_enabled", "meeting_mfpi_enabled",
                  "modes_configured")
        config = dict(BollLen=21, BollK=2.5, CciLen=13, MacdFast=11, MacdSlow=25,
                      MacdSignal=8, MaShort=19, MaLong=58, Lots=250, EnableLong=False, EnableShort=True)
        patch = {params: config, key: True}
        self.assertEqual(self.a.call("PATCH", "/admin/api/settings", patch, {"X-CSRF-Token":""})[0], 403)
        status, enabled, _ = self.a.call("PATCH", "/admin/api/settings", patch)
        self.assertEqual((status, enabled[key], enabled[params]), (200, True, config))
        self.assertEqual([enabled[k] for k in others], [previous[k] for k in others])
        self.assertFalse(enabled["resonance_active"])
        self.b.login()
        self.assertEqual(self.b.call("GET", "/admin/api/state")[1][params], config)
        for invalid in ({key:"true"}, {params:[]}, {params:{"MaShort":90}}, {params:{"Lots":-1}}, {params:{"Lots":4.99}}):
            self.assertEqual(self.a.call("PATCH", "/admin/api/settings", invalid)[0], 400)
        disabled = self.b.call("PATCH", "/admin/api/settings", {key: False})[1]
        self.assertFalse(disabled[key])
        self.assertEqual(disabled[params], config)
        self.assertEqual(self.ledger.state()[params], config)

        # 两种来源同币种、同期限，只有来源筛选能把它们区分开。
        instant = now_ms()
        self.ledger.record_quote("BTCUSDT", 100, instant)
        with self.ledger.connection(write=True) as db:
            for kind in ("resonance", "factor7", "eth10_selective"):
                amount = int(disabled["strategy_amounts"][kind]*100)
                self.ledger.insert_order(db, "BTCUSDT", "up", amount, 600, "fixture-"+kind,
                                         "auto", instant, auto_kind=kind)
        for kind in ("resonance", "factor7", "eth10_selective"):
            status, result, _ = self.a.call("GET", "/admin/api/orders?status=open&kind="+kind)
            self.assertEqual((status, result["total"], [o["kind"] for o in result["items"]]), (200, 1, [kind]))

    def test_resonance_report_requires_session_and_handles_unavailable_archives(self):
        path = "/admin/api/resonance-backtest"
        self.assertEqual(self.a.call("GET", path)[0], 401)
        self.a.login()
        report = {"as_of_utc":"2026-12-07T00:00:00Z", "rows":[
            {"window_days":days, "duration_minutes":minutes} for days in (30,180,365) for minutes in (10,30)
        ]}
        target = self.temp / "research" / "resonance" / "results.json"
        target.parent.mkdir(parents=True)
        with patch("admin_server.__file__", str(self.temp / "admin_web" / "admin_server.py")):
            self.assertEqual(self.a.call("GET", path)[0], 503)
            target.write_text('{"rows":{}}', encoding="utf-8")
            self.assertEqual(self.a.call("GET", path)[0], 503)
            target.write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(self.a.call("GET", path)[:2], (200, report))
            with self.ledger.connection(write=True) as db:
                db.execute("DELETE FROM session")
            self.assertEqual(self.a.call("GET", path)[0], 401)

    def test_eth10_switch_filter_and_research_report(self):
        report_path = "/admin/api/eth10-backtest"
        self.assertEqual(self.a.call("GET", report_path)[0], 401)
        self.a.login()
        state = self.a.call("GET", "/admin/api/state")[1]
        self.assertFalse(state["eth10_selective_enabled"])
        self.assertIn("eth10_selective", state["order_sources"])
        self.assertEqual(self.a.call("PATCH", "/admin/api/settings", {"eth10_selective_enabled":7})[0],400)
        code, changed, _ = self.a.call("PATCH", "/admin/api/settings", {"eth10_selective_enabled":True})
        self.assertEqual((code, changed["eth10_selective_enabled"],changed["resonance_enabled"]),
                         (200,True,state["resonance_enabled"]))
        self.assertEqual(self.a.call("GET", "/admin/api/orders?kind=eth10_selective")[1]["total"],0)
        dest = self.temp / "research" / "eth10_selective" / "frozen" / "summary.json"
        dest.parent.mkdir(parents=True)
        with patch("admin_server.__file__", str(self.temp / "admin_web" / "admin_server.py")):
            self.assertEqual(self.a.call("GET",report_path)[:2],(200, {"status":"PENDING"}))
            for observation in ({"status":"INFEASIBLE"}, {"status":"EVALUATED",
                      "rule":{"lookback_days":14},"holdout":{"trades":432},"stake":1,"payout":.8}):
                dest.write_text(json.dumps(observation),encoding="utf-8")
                code, reported, _ = self.a.call("GET",report_path)
                self.assertEqual(code,200)
                self.assertEqual({k:reported[k] for k in observation},observation)
            dest.write_text("[]",encoding="utf-8")
            self.assertEqual(self.a.call("GET",report_path)[0],503)

    def test_extreme_suite_authentication_and_lane_validation(self):
        path = "/admin/api/extreme-backtest"
        self.assertEqual(self.a.call("GET", path)[0], 401)
        self.a.login()
        dest = self.temp / "research" / "eth10_selective" / "suite" / "report.json"
        dest.parent.mkdir(parents=True)
        with patch("admin_server.__file__", str(self.temp / "admin_web" / "admin_server.py")):
            self.assertEqual(self.a.call("GET", path)[:2], (200, {"status":"PENDING","lanes":[]}))
            report = {"schema_version":1, "name":"10min/30min极值", "train_start":"2023-05-25",
                      "cut":"2026-01-01","end_exclusive":"2026-06-11","stake":1,
                      "lanes":[{"symbol":symbol,"horizon_minutes":h,"status":"INFEASIBLE","rule":None,"holdout":None,"curve":[]}
                               for symbol in ("BTCUSDT","ETHUSDT") for h in (10,30)]}
            dest.write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(self.a.call("GET", path)[:2], (200, report))
            report["lanes"].pop()
            dest.write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(self.a.call("GET", path)[0], 503)
            with self.ledger.connection(write=True) as db:
                db.execute("DELETE FROM session")
            self.assertEqual(self.a.call("GET", path)[0], 401)

    def test_ip_mount_shares_mode_selection_with_domain(self):
        self.admin.origin = ("paper.test", 8443)
        host = "198.51.100.10:18443"
        direct = {"Host":host,"Origin":"https://"+host}
        self.a.login()
        code,html,_ = self.a.call("GET","/admin/",headers=direct)
        self.assertEqual(code,200)
        self.assertIn(b'./app.js',html)
        self.assertEqual(self.a.call("GET","/admin/app.js",headers=direct)[0],200)
        for key in ("factor7_enabled","meeting_mfpi_enabled"):
            self.assertEqual(self.a.call("PATCH","/admin/api/settings",{key:True},direct)[0],200)
            self.assertEqual(self.a.call("PATCH","/admin/api/settings",{key:1},direct)[0],400)
        self.assertEqual(self.a.call("PATCH","/admin/api/settings",{"factor7_enabled":False},
                                    {**direct,"Origin":"https://other.test"})[0],403)
        shared=self.a.call("GET","/api/state")[1]
        self.assertTrue(all(shared[key] for key in ("factor7_enabled", "meeting_mfpi_enabled")))
        self.assertEqual(self.a.call("PATCH", "/admin/api/settings", {"meeting_mfpi_enabled": False}, direct)[0], 200)
        shared = self.a.call("GET", "/api/state")[1]
        self.assertFalse(shared["meeting_mfpi_enabled"])
        self.assertTrue(shared["factor7_enabled"])
        for kind in ("factor7","meeting_mfpi"):
            status,page,_=self.a.call("GET","/admin/api/orders?kind="+kind,headers=direct)
            self.assertEqual((status,page["total"]),(200,0))

    def test_delete_manual_order_through_local_web_entry(self):
        path = "/api/delete-manual-order"
        self.a.login()
        self.ledger.settings({"strategy_amounts":{"regular":250}})  # Existing user-selected stake.
        t = now_ms()-10_000
        self.ledger.record_quote("BTCUSDT", 100, t)
        body = {"symbol":"BTCUSDT", "direction":"up", "amount":250, "duration_sec":60, "client_id":"manual-http"}
        order_id = self.ledger.create_order(body, instant=t)["order"]["id"]
        open_id = self.ledger.create_order({**body, "client_id":"manual-open-http"}, instant=t)["order"]["id"]
        with self.ledger.connection(write=True) as db:
            auto = self.ledger.insert_order(db, "BTCUSDT", "up", 25000, 60, "auto-http", "auto", t)
        self.ledger.record_quote("BTCUSDT", 100, t+1000)
        self.ledger.advance(t+1000)
        self.assertEqual(self.a.call("POST", path, {"id":open_id,"expected_status":"pending"})[0], 409)
        for _ in range(2):
            self.assertEqual(self.a.call("POST", path, {"id":open_id,"expected_status":"open"})[:2],
                             (200, {"ok":True, "id":open_id, "original_status":"open", "balance_delta":250, "pnl_delta":0}))
        self.assertEqual(self.ledger.state()["locked"], 500)
        self.ledger.record_quote("BTCUSDT", 102, t+61_000)
        self.ledger.advance(t+61_000)
        confirmed = {"id":order_id,"expected_status":"win"}
        self.assertEqual(self.b.call("POST", path, confirmed)[0], 401)
        for headers in ({"X-CSRF-Token":""}, {"Origin":"https://other.test"}, {"Sec-Fetch-Site":"cross-site"}):
            self.assertEqual(self.a.call("POST", path, confirmed, headers)[0], 403)
        self.assertEqual(self.a.call("POST", path, {**confirmed, "id":auto["id"]})[0], 409)
        self.assertEqual(self.a.call("POST", path, {**confirmed, "expected_status":"open"})[0], 409)
        for invalid in ({"id":order_id}, {**confirmed,"source":"manual"}, {**confirmed,"id":"*"},
                        {**confirmed,"expected_status":"closed"}):
            self.assertEqual(self.a.call("POST", path, invalid)[0], 400)
        self.assertEqual(self.a.call("GET", path)[0], 404)
        internal = "/internal/admin/delete-manual-order"
        core = Browser(self.upstream.port)
        self.assertEqual(core.call("POST", internal, confirmed)[0], 401)
        bearer = self.ledger.login("admin", "local-test-password")["token"]
        auth = {"Authorization":"Bearer "+bearer}
        self.assertEqual(core.call("POST", "/api/delete-manual-order", confirmed, auth)[0], 404)
        self.assertEqual(core.call("POST", internal, confirmed, {**auth, "X-Forwarded-For":"192.0.2.8"})[0], 404)
        self.assertEqual([r["id"] for r in self.ledger.order_page("history",1,10,kind="manual")["items"]], [order_id])

        # The Windows launcher validates its local origin, then forwards to the management UI.
        # Point its outbound connection at our disposable server without using public infrastructure.
        launcher = runpy.run_path(str(Path(__file__).with_name("打开管理台.pyw")))
        httpd = ThreadingHTTPServer(("127.0.0.1",0), launcher["AdminLink"])
        httpd.tls = None
        local = Browser(serve(self.stack, httpd))
        local.cookie, local.csrf = self.a.cookie, self.a.csrf
        self.admin.origin = canonical_origin(launcher["REMOTE"])
        host = f"{launcher['LOCAL']}:{local.port}"
        with patch.object(http.client, "HTTPSConnection", side_effect=lambda *a,**kw:
                          http.client.HTTPConnection("127.0.0.1", self.admin.server_port, timeout=4)):
            self.assertEqual(local.call("POST",path,confirmed,{"Host":host})[0],403)
            for _ in range(2):
                status, data, _ = local.call("POST",path,confirmed,{"Host":host,"Origin":"http://"+host})
                self.assertEqual((status,data), (200,{"ok":True,"id":order_id,"original_status":"win",
                                                      "balance_delta":-213.25,"pnl_delta":-213.25}))
        state = self.upstream.call("GET","/api/state",bearer=bearer)
        self.assertEqual((state["locked"], state["pnl"], state["balance"]), (0, 213.25, 1_000_213.25))
        self.assertEqual(self.upstream.call("GET","/api/orders?status=history&kind=manual",bearer=bearer)["total"],0)
        self.assertEqual(self.upstream.call("GET","/api/orders?status=history&kind=legacy_auto",bearer=bearer)["total"],1)

    def test_enabled_account_selects_and_enters_after_logout_across_midnight(self):
        midnight = int(datetime.fromisoformat("2026-11-27T00:00:00+08:00").timestamp()*1000)
        clock = [midnight-10000]
        with patch("ledger.now_ms", side_effect=lambda:clock[0]):
            self.a.login()
            Automation(self.ledger, lambda:clock[0])
            status,state,_ = self.a.call("PATCH","/api/settings",{"auto_enabled":True,"target_daily":30})
            self.assertEqual((status,state["next_auto_at"]), (200,midnight))
            self.assertEqual(self.a.call("POST","/api/logout",{})[0],200)
            # The server has restarted while the browser is closed.
            book = Ledger(self.ledger.filename,"unused")
            engine = Automation(book,lambda:clock[0])
            clock[0] = midnight+1500
            book.record_quote("BTCUSDT",39000,clock[0])
            bars = []
            for i in range(288):
                opening = 38000+i
                closing = opening+(50 if i==287 else 1)
                bars.append(dict(time=midnight-(288-i)*BAR,open=opening,high=closing,low=opening,close=closing))
            cache = Mock()
            cache.get.return_value = {"stale":False, "fetched_at":clock[0], "bars":bars}
            self.assertEqual(scan(engine,cache,threading.Event()), "order")
            order = book.state()["positions"][0]
            self.assertEqual((order["kind"],order["direction"],order["duration_sec"]), ("regular","down",PERIOD//1000))
            self.assertEqual(order["signal"]["candidate"], "reversion_20")

    def test_two_clients_save_independent_strategy_amounts(self):
        self.a.login()
        self.b.login()
        endpoint = "/admin/api/settings"
        initial = self.a.call("GET","/admin/api/state")[1]
        amounts = initial["strategy_amounts"]
        self.assertEqual(initial["default_amount"], 20)
        self.assertEqual(amounts, dict.fromkeys(("guard_selective","factor7","meeting_mfpi","eth10_selective",
                                                "aqt_selective","news","regular","resonance","kit30m_s1_us",
                                                "kit30m_s1","kit30m_s3_rev","kit30m_s4"), 20))
        for strategy, amount in (("factor7",5), ("resonance",1999.99), ("eth10_selective",2000)):
            self.assertEqual(self.a.call("PATCH",endpoint,{"strategy_amounts":{strategy:amount}})[0],200)
            amounts[strategy] = amount
        for invalid in ({}, None, {"manual": 100}, {"factor7": True}, {"news": 4.99}, {"regular":2000.01}, {"resonance": 18.001}):
            self.assertEqual(self.b.call("PATCH",endpoint,{"strategy_amounts":invalid})[0],400)
        state = self.b.call("GET","/admin/api/state")[1]
        self.assertEqual(state["strategy_amounts"],amounts)
        self.assertEqual(state["resonance_params"]["Lots"],1999.99)
        self.assertEqual(state["default_amount"],initial["default_amount"])
        self.assertEqual(state["modes_configured"],initial["modes_configured"])

    def test_settings_and_order_filter_validation(self):
        self.a.login()
        self.b.login()
        for changes in ({"default_amount": True}, {"default_amount": 1.001}, {"auto_enabled": 1},
                        {"default_amount": 4.99}, {"default_amount": 2000.01}, {"default_amount": 1e100}, {"target_daily": -1}, {"target_daily": 1.5}):
            with self.subTest(changes=changes):
                self.assertEqual(self.a.call("PATCH", "/api/settings", changes)[0], 400)
        with patch.object(self.upstream, "call", wraps=self.upstream.call) as upstream:
            self.assertEqual(self.a.call("PATCH", "/api/settings", {"default_amount": 123.45, "target_daily": 75})[0], 200)
        self.assertEqual([call.args[:2] for call in upstream.call_args_list], [("PATCH", "/api/settings")])
        state = self.b.call("GET", "/api/state")[1]
        self.assertEqual((state["default_amount"], state["target_daily"], state["auto_enabled"]), (123.45, 75, False))
        query = "status=history&page=1&size=10&symbol=BTCUSDT&from=500&to=1000"
        status, result, _ = self.b.call("GET", "/api/orders?" + query)
        self.assertEqual((status, result["items"], result["size"]), (200, [], 10))
        for invalid in ("size=101", "status=unknown", "to=1&from=2", "page=1&page=2", "symbol=wrong", "token=x"):
            self.assertEqual(self.b.call("GET", "/api/orders?" + invalid)[0], 400)

    def test_automation_report_research_and_separate_history(self):
        Automation(self.ledger)
        report_path = "/api/research-30m"
        live_path = "/api/automation"
        for path in (report_path, live_path):
            self.assertEqual(self.a.call("GET", path)[0], 401)
        self.a.login()
        research = {"version": "test-frozen-version", "kind": "historical_research"}
        self.admin.research_report = self.temp / "fixture.json"
        self.admin.research_report.write_text(json.dumps(research), encoding="utf-8")
        self.assertEqual(self.a.call("GET", report_path)[:2], (200, research))
        status, live, _ = self.a.call("GET", live_path)
        self.assertEqual(status, 200)
        for kind in ("regular", "news"):
            self.assertEqual(live[kind]["stats"]["count"], 0)
            self.assertIsNone(live[kind]["stats"]["win_rate"])
            self.assertEqual(self.a.call("GET", "/api/orders?kind="+kind)[1]["items"], [])
        self.assertEqual(self.a.call("GET", "/api/orders?kind=invalid")[0], 400)
        self.assertFalse(self.ledger.state()["auto_enabled"])

    def test_strategy_comparison_requires_account_and_valid_report(self):
        endpoint = "/api/strategy-comparison"
        self.assertEqual(self.a.call("GET",endpoint)[0],401)
        self.a.login()
        self.admin.strategy_comparison = self.temp / "comparison.json"
        self.assertEqual(self.a.call("GET",endpoint)[0],503)
        self.admin.strategy_comparison.write_text("{}",encoding="utf-8")
        self.assertEqual(self.a.call("GET",endpoint)[0],503)
        report = {"version":"local-fixture","candidates":[]}
        self.admin.strategy_comparison.write_text(json.dumps(report),encoding="utf-8")
        self.assertEqual(self.a.call("GET",endpoint)[:2],(200,report))
        mix = self.temp / "regime_mix.json"
        mix.write_text('{"version":"weights","regime_policy":{"bull":{"enabled":false}}}',encoding="utf-8")
        self.assertEqual(self.a.call("GET",endpoint)[1]["regime_mix"]["version"],"weights")
        mix.write_text("{",encoding="utf-8")
        self.assertEqual(self.a.call("GET",endpoint)[:2],(200,report))
        timing = self.temp / "timing_comparison.json"
        timing.write_text('{"version":"hours","models":[]}',encoding="utf-8")
        self.assertEqual(self.a.call("GET",endpoint)[1]["timing"]["version"],"hours")
        self.assertEqual(self.a.call("GET",endpoint+"?file=other")[0],400)
        self.assertEqual(self.a.call("PATCH",endpoint,{})[0],404)
        history = "/api/consensus-research"
        self.assertEqual(self.b.call("GET",history)[0],401)
        self.admin.consensus_research = self.temp / "consensus_hibt.json"
        self.assertEqual(self.a.call("GET",history)[0],503)
        self.admin.consensus_research.write_text('{"rows":[]}',encoding="utf-8")
        self.assertEqual(self.a.call("GET",history)[:2],(200,{"rows":[]}))

    def test_legacy_target_range(self):
        self.a.login()
        real_state = self.ledger.state
        def legacy_state():
            state = real_state()
            del state["strategy"]
            return state
        with patch.object(self.ledger, "state", side_effect=legacy_state):
            self.assertEqual(self.a.call("PATCH", "/api/settings", {"target_daily": 5000})[0], 200)
            self.assertEqual(self.a.call("PATCH", "/api/settings", {"target_daily": 0})[0], 200)
            self.assertEqual(self.a.call("PATCH", "/api/settings", {"target_daily": -5})[0], 400)
            self.assertEqual(self.a.call("GET", "/api/state")[1]["target_daily"], 0)

    def test_password_rotation_revokes_existing_browser_session_for_research(self):
        self.a.login()
        mobile = self.ledger.login("admin", "local-test-password")
        self.ledger.change_password(mobile["token"], "local-test-password", "local-test-replaced")
        response = self.a.call("GET", "/api/research-30m")
        self.assertEqual(response[0], 401)
        self.assertIn("Max-Age=0", response[2]["Set-Cookie"])
        self.assertEqual(self.a.call("GET", "/api/session")[0], 401)

    def test_failed_logins_rate_limited(self):
        self.admin.login_limit = WindowLimit(2)
        bad = {"username": "admin", "password": "incorrect"}
        results = [self.a.call("POST", "/api/login", bad) for _ in range(3)]
        self.assertEqual([r[0] for r in results], [401, 401, 429])
        self.assertEqual(results[-1][2]["Retry-After"], "60")


class SessionExpiry(unittest.TestCase):
    def test_idle_and_absolute_deadlines_are_both_enforced(self):
        tick = [10]
        sessions = Sessions(idle_seconds=3, max_seconds=8, clock=lambda: tick[0])
        a = sessions.start("user", "abcd", now_ms()+120_000)[0]
        tick[0] = 13
        with self.assertRaises(AdminError):
            sessions.find(a)
        b = sessions.start("user", "dcba", now_ms()+120_000)[0]
        for value in (15, 17, 19):
            tick[0] = value
            self.assertEqual(sessions.find(b)["username"], "user")
        tick[0] = 21
        with self.assertRaises(AdminError):
            sessions.find(b)


if __name__ == "__main__":
    unittest.main()
