"""Same-origin iPhone API. Only the authoritative paper ledger issues and revokes sessions."""
import argparse
from http.cookies import CookieError, SimpleCookie
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import re
import signal
import sys
import threading
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "admin_web"))
from admin_server import AdminError, Handler as WebHandler, Upstream, canonical_origin


COOKIE = "__Secure-ArcEventIOS"
HTTP_COOKIE = "ArcEventIOS"
PREFIX = "/api/"
OLD_PREFIX = "/ios/api/"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/mobile-aux.js": ("mobile-aux.js", "application/javascript; charset=utf-8"),
    "/mobile-chart.js": ("mobile-chart.js", "application/javascript; charset=utf-8"),
    "/sw.js": ("sw.js", "application/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/mobile-aux.css": ("mobile-aux.css", "text/css; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    **{f"/icon-{size}.png": (f"icon-{size}.png", "image/png") for size in (180, 192, 512)},
}
for extension in ("css", "js"):
    STATIC[f"/aux.{extension}"] = STATIC[f"/mobile-aux.{extension}"]
METHODS = {
    "GET": {"session", "state", "orders", "candles", "automation", "equity-curve"},
    "POST": {"login", "logout", "orders", "settings", "password"},
    "PATCH": {"settings"},
}
TOKEN = re.compile(r"[A-Za-z0-9_-]{24,160}")


class Gateway(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        port,
        upstream,
        origin=None,
        static_dir=None,
        legacy_origin=None,
        alternate_origins=(),
        *,
        bind_host="127.0.0.1",
        allow_http=None,
    ):
        self.upstream = upstream
        self.origin = canonical_origin(origin) if origin else None
        self.allow_http = (
            os.environ.get("ARC_ALLOW_HTTP", "").strip() in ("1", "true", "yes")
            if allow_http is None
            else bool(allow_http)
        )
        self.allowed_origins = {self.origin} if self.origin else set()
        if legacy_origin:
            self.allowed_origins.add(canonical_origin(legacy_origin))
        self.allowed_origins.update(canonical_origin(item) for item in alternate_origins)
        self.static_dir = Path(static_dir) if static_dir else Path(__file__).with_name("public")
        super().__init__((bind_host, port), IPhoneHandler)

    def get_request(self):
        sock, peer = super().get_request()
        sock.settimeout(15)
        return sock, peer


class IPhoneHandler(WebHandler):
    server_version = "ArcEvents"

    def _is_plain_http(self):
        return bool(
            self.server.origin is None
            and getattr(self.server, "allow_http", False)
            and self.headers.get("X-Forwarded-Proto", "").lower() != "https"
            and not self.headers.get("Origin", "").lower().startswith("https://")
        )

    def session_token(self):
        raw = self.headers.get("Cookie", "")
        if len(raw) > 4096:
            return ""
        try:
            jar = SimpleCookie(raw)
        except CookieError:
            return ""
        entry = jar.get(COOKIE)
        if entry and TOKEN.fullmatch(entry.value):
            return entry.value
        if self.server.origin is None and getattr(self.server, "allow_http", False):
            http_entry = jar.get(HTTP_COOKIE)
            if http_entry and TOKEN.fullmatch(http_entry.value):
                return http_entry.value
        return ""

    def set_token(self, token="", lifetime=0):
        if self._is_plain_http():
            self.new_cookie = f"{HTTP_COOKIE}={token}; Path=/; Max-Age={lifetime}; HttpOnly; SameSite=Lax"
        else:
            self.new_cookie = f"{COOKIE}={token}; Path=/; Max-Age={lifetime}; Secure; HttpOnly; SameSite=Strict"

    def check_origin(self):
        if self.headers.get("Sec-Fetch-Site", "").lower() == "cross-site":
            raise AdminError(403, "跨站请求已拒绝")
        origin = self.headers.get("Origin")
        if origin is not None:
            try:
                raw_host = self.headers.get("Host", "")
                if self.server.allowed_origins:
                    source = canonical_origin(origin)
                    host = canonical_origin("https://" + raw_host)
                    if source != host or source not in self.server.allowed_origins:
                        raise ValueError
                else:
                    allow_http = getattr(self.server, "allow_http", False)
                    scheme = "http" if (allow_http and origin.lower().startswith("http://")) else "https"
                    source = canonical_origin(origin, allow_http=allow_http)
                    expected = canonical_origin(f"{scheme}://{raw_host}", allow_http=allow_http)
                    if source != expected:
                        raise ValueError
            except ValueError:
                raise AdminError(403, "请求来源不匹配")

    def static(self, path):
        name, mime = STATIC[path]
        try:
            payload = (self.server.static_dir / name).read_bytes()
        except FileNotFoundError:
            raise AdminError(404, "网页文件暂不可用")
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-cache" if name in ("index.html", "sw.js", "manifest.webmanifest") else "public, max-age=300")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; worker-src 'self'; manifest-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def forward(self, path, query):
        method = self.command
        prefix = PREFIX if path.startswith(PREFIX) else OLD_PREFIX if path.startswith(OLD_PREFIX) else None
        if prefix is None:
            raise AdminError(404, "接口不存在")
        route = path[len(prefix):]
        if route not in METHODS.get(method, ()) or (query and (method != "GET" or route not in ("candles", "orders"))):
            raise AdminError(404, "接口不存在")
        if method != "GET" and not self.headers.get("Origin"):
            raise AdminError(403, "请从弧线事件页面提交")
        self.check_origin()
        data = self.body() if method != "GET" else None
        token = self.session_token()
        if route != "login" and not token:
            raise AdminError(401, "请先登录")
        endpoint = "/api/" + ("state" if route == "session" else route) + ("?" + query if query else "")
        result = self.server.upstream.call(method, endpoint, data, token if route != "login" else None)
        if route in ("login", "password"):
            new_token, expires = result.get("token"), result.get("expires_at")
            if not isinstance(new_token, str) or not TOKEN.fullmatch(new_token) or type(expires) is not int:
                raise AdminError(502, "登录会话无效")
            self.set_token(new_token, max(0, (expires - int(time.time() * 1000)) // 1000))
            if token and route == "login" and token != new_token:
                try:
                    self.server.upstream.call("POST", "/api/logout", {}, token)
                except AdminError:
                    pass
            return {"ok": True}
        if route == "logout":
            self.set_token()
        if route == "session":
            return {"authenticated": True}
        return result

    def dispatch(self):
        self.new_cookie = None
        try:
            if len(self.path) > 1500:
                raise AdminError(414, "请求地址过长")
            parsed = urlsplit(self.path)
            if parsed.netloc or parsed.scheme or parsed.fragment:
                raise AdminError(400, "地址无效")
            if self.command in ("GET", "HEAD") and not parsed.query:
                if parsed.path == "/ios":
                    self.send_response(308)
                    self.send_header("Location", "/ios/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                asset = parsed.path[4:] if parsed.path.startswith("/ios/") else parsed.path
                if asset in STATIC:
                    return self.static(asset)
            self.reply(200, self.forward(parsed.path, parsed.query))
        except AdminError as exc:
            if exc.status == 401 and not self.path.endswith("/api/login"):
                self.set_token()
            self.reply(exc.status, {"error": str(exc)})
        except (OSError, ConnectionError):
            return

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = dispatch


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", default=os.environ.get("ARC_IOS_BIND", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=18749)
    parser.add_argument("--upstream-port", type=int, default=18746)
    parser.add_argument("--origin", default=os.environ.get("ARC_IOS_ORIGIN") or None)
    parser.add_argument("--legacy-origin")
    parser.add_argument("--alternate-origin", action="append", default=[])
    parser.add_argument("--static-dir")
    args = parser.parse_args(argv)
    with Gateway(
        args.port,
        Upstream(args.upstream_port),
        args.origin,
        static_dir=args.static_dir,
        legacy_origin=args.legacy_origin,
        alternate_origins=args.alternate_origin,
        bind_host=args.bind,
    ) as service:
        def stop(signum, frame):
            threading.Thread(target=service.shutdown, daemon=True).start()
        signal.signal(signal.SIGTERM, stop)
        service.serve_forever(poll_interval=.5)


if __name__ == "__main__":
    main()
