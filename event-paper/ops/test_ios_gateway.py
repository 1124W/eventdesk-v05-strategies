import http.client
import base64
import hashlib
import json
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from ios_gateway import COOKIE, Gateway, Upstream

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from ledger import Ledger, now_ms
from server import PaperHTTP


def start(stack, server):
    worker = threading.Thread(target=lambda:server.serve_forever(poll_interval=.02),daemon=True)
    worker.start()
    stack.callback(server.server_close)
    stack.callback(worker.join, 2)
    stack.callback(server.shutdown)
    return server.server_port


class IPhoneGatewayTest(unittest.TestCase):
    def setUp(self):
        self.stack = stack = ExitStack()
        self.addCleanup(stack.close)
        temp = stack.enter_context(tempfile.TemporaryDirectory())
        self.ledger = Ledger(str(Path(temp)/"paper.sqlite"), "local-test-password")
        self.ledger.settings({"auto_enabled":False})
        trading_port = start(stack,PaperHTTP(("127.0.0.1",0),self.ledger))
        self.upstream = Upstream(trading_port)
        self.origin = "https://iphone.example:18444"
        self.public = Path(__file__).resolve().parents[1] / "ios_web"
        self.port = start(stack,Gateway(0,self.upstream,self.origin,static_dir=self.public))
        self.cookie = ""

    def call(self, method, path, data=None, origin=True, prefix="/api/", host=None):
        headers = {"Cookie":self.cookie, "Host":host or urlsplit(self.origin).netloc}
        if origin:
            headers["Origin"] = self.origin if origin is True else origin
        raw = None
        if data is not None:
            raw = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection("127.0.0.1",self.port,timeout=3)
        try:
            connection.request(method,prefix+path,raw,headers)
            res = connection.getresponse()
            return res.status, json.loads(res.read()), res.getheader("Set-Cookie")
        finally:
            connection.close()

    def login(self):
        status, data, header = self.call("POST","login",{"username":"admin","password":"local-test-password"})
        self.assertEqual((status,data), (200,{"ok":True}))
        entry = SimpleCookie(header)[COOKIE]
        self.assertTrue(entry["httponly"] and entry["secure"])
        self.assertEqual((entry["path"],entry["samesite"]), ("/","Strict"))
        self.cookie = COOKIE+"="+entry.value

    def test_same_ledger_retry_rotation_and_logout(self):
        self.login()
        status,data,_ = self.call("GET","session")
        self.assertEqual((status,data),(200,{"authenticated":True}))
        self.port = start(self.stack,Gateway(0,self.upstream,self.origin,static_dir=self.public))
        self.assertEqual(self.call("GET","state")[0],200)
        self.ledger.record_quote("BTCUSDT",65000,now_ms())
        order = dict(client_id="iphone-test-unique",symbol="BTCUSDT",direction="down",amount=250,duration_sec=1800)
        first = self.call("POST","orders",order)
        second = self.call("POST","orders",order)
        self.assertEqual(first[:2],second[:2])
        self.assertEqual(first[0],200)
        self.assertEqual(self.ledger.state()["locked"],250)
        self.assertEqual(len(self.ledger.state()["positions"]),1)
        self.assertEqual(self.call("PATCH","settings",{"default_amount":310})[0],200)
        self.assertEqual(self.ledger.state()["default_amount"],310)
        status,updated,header = self.call("POST","password",{"old_password":"local-test-password","new_password":"new-local-password"})
        self.assertEqual((status,updated),(200,{"ok":True}))
        self.assertEqual(self.call("GET","session")[0],401)
        self.cookie = COOKIE+"="+SimpleCookie(header)[COOKIE].value
        self.assertEqual(self.call("GET","session")[0],200)
        result = self.call("POST","logout",{})
        self.assertEqual(result[0],200)
        self.assertIn("Max-Age=0",result[2])
        self.assertEqual(self.call("GET","session")[0],401)

    def test_only_same_origin_can_change_account(self):
        self.assertEqual(self.call("GET","state")[0],401)
        self.login()
        for origin in (False,"https://iphone.example:18443","https://other.example"):
            self.assertEqual(self.call("POST","settings",{"balance":1},origin=origin)[0],403)
        self.assertEqual(self.call("GET","logout")[0],404)
        self.assertEqual(self.call("POST","password?token=x",{})[0],404)
        self.assertEqual(self.ledger.state()["balance"],1_000_000)

    def test_root_serves_mobile_shell_and_manifest(self):
        connection = http.client.HTTPConnection("127.0.0.1",self.port,timeout=3)
        try:
            for prefix in ("/","/ios/"):
                connection.request("GET",prefix)
                response = connection.getresponse()
                html = response.read().decode("utf-8")
                self.assertEqual(response.status,200)
                self.assertIn("弧线事件",html)
                self.assertIn('href="./manifest.webmanifest"',html)
                self.assertIn('href="./mobile-aux.css"', html)
                manifest_path = prefix + "manifest.webmanifest"
                connection.request("GET",manifest_path)
                manifest = json.loads(connection.getresponse().read())
                for key in ("start_url","scope","id"):
                    self.assertEqual(urljoin(manifest_path,manifest[key]),prefix)
                connection.request("GET",prefix + "sw.js")
                response = connection.getresponse()
                self.assertEqual(response.status,200)
                self.assertEqual(response.getheader("Cache-Control"),"no-cache")
                response.read()
        finally:
            connection.close()

    def test_auxiliary_resources_keep_their_old_urls(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            for prefix in ("/", "/ios/"):
                conn.request("GET", prefix + "app.js")
                self.assertIn(b"'./mobile-aux.js'", conn.getresponse().read())
                for extension, mime in (("js", "application/javascript"), ("css", "text/css")):
                    name = "mobile-aux." + extension
                    expected = (self.public / name).read_bytes()
                    for alias in (name, "aux." + extension):
                        conn.request("GET", prefix + alias)
                        response = conn.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.getheader("Content-Type").split(";")[0], mime)
                        self.assertEqual(response.read(), expected)
        finally:
            conn.close()

    def test_legacy_prefix_login_and_origin_isolation(self):
        modern = "https://mobile.example"
        self.port = start(self.stack, Gateway(0, self.upstream, modern, self.public, legacy_origin=self.origin))
        credentials = {"username":"admin", "password":"local-test-password"}
        self.assertEqual(self.call("POST","login",credentials,origin=modern,prefix="/ios/api/")[0],403)
        status, data, header = self.call("POST","login",credentials,prefix="/ios/api/")
        self.assertEqual((status,data),(200,{"ok":True}))
        self.cookie = COOKIE + "=" + SimpleCookie(header)[COOKIE].value
        self.assertEqual(self.call("GET","session",prefix="/ios/api/")[:2],(200,{"authenticated":True}))
        self.assertEqual(self.call("GET","orders?size=10",prefix="/ios/api/")[0],200)
        self.assertEqual(self.call("POST","logout",{},prefix="/ios/api/")[0],200)
        self.assertEqual(self.call("GET","state",prefix="/ios/api/")[0],401)

    def test_offline_worker_integrity_matches_shipping_files(self):
        worker = (self.public / "sw.js").read_text("utf-8")
        marker = "const files = "
        assets, _ = json.JSONDecoder().raw_decode(worker.split(marker, 1)[1])
        expected = {p.name for p in self.public.iterdir() if p.is_file() and p.name != "sw.js"}
        self.assertEqual({name for name, _ in assets}, expected)
        for name, integrity in assets:
            digest = hashlib.sha256((self.public / name).read_bytes()).digest()
            self.assertEqual(integrity, "sha256-" + base64.b64encode(digest).decode("ascii"), name)


    def test_dynamic_origin_http_and_new_strategies_settings(self):
        dyn_port = start(self.stack, Gateway(0, self.upstream, None, self.public, allow_http=True))
        conn = http.client.HTTPConnection("127.0.0.1", dyn_port, timeout=3)
        try:
            host = f"127.0.0.1:{dyn_port}"
            origin = f"http://{host}"
            body = json.dumps({"username": "admin", "password": "local-test-password"}).encode()
            conn.request("POST", "/ios/api/login", body, {"Host": host, "Origin": origin, "Content-Type": "application/json"})
            res = conn.getresponse()
            self.assertEqual(res.status, 200)
            res.read()
            cookie_hdr = res.getheader("Set-Cookie")
            self.assertIn("ArcEventIOS=", cookie_hdr)
            token_val = SimpleCookie(cookie_hdr)["ArcEventIOS"].value

            # Patch AQT + kit30m_s1_us + unlimited daily cap (0) + max_drawdown_pct=12.5 via iOS gateway
            patch_body = json.dumps({
                "aqt_selective_enabled": True,
                "kit30m_s1_us_enabled": True,
                "target_daily": 0,
                "max_drawdown_pct": 12.5,
                "risk_capital": 2000,
                "strategy_amounts": {"aqt_selective": 30},
            }).encode()
            conn.request(
                "PATCH",
                "/ios/api/settings",
                patch_body,
                {"Host": host, "Origin": origin, "Cookie": f"ArcEventIOS={token_val}", "Content-Type": "application/json"},
            )
            r2 = conn.getresponse()
            st = json.loads(r2.read())
            self.assertEqual(r2.status, 200, st)
            self.assertTrue(st["aqt_selective_enabled"])
            self.assertTrue(st["kit30m_s1_us_enabled"])
            self.assertEqual(st["target_daily"], 0)
            self.assertEqual(st["max_drawdown_pct"], 12.5)
            self.assertEqual(st["risk_capital"], 2000.0)
            self.assertEqual(st["strategy_amounts"]["aqt_selective"], 30.0)

            # GET /ios/api/equity-curve works on iOS gateway
            conn.request("GET", "/ios/api/equity-curve", None, {"Host": host, "Cookie": f"ArcEventIOS={token_val}"})
            r3 = conn.getresponse()
            eq = json.loads(r3.read())
            self.assertEqual(r3.status, 200, eq)
            self.assertEqual(eq["series"][0]["id"], "all")
        finally:
            conn.close()

if __name__ == "__main__":
    unittest.main()
