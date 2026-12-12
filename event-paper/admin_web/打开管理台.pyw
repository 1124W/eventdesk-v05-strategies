"""Open the deployed paper admin in a local browser over HTTPS."""
import argparse
import http.client
import json
import os
import ssl
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


REMOTE = os.environ.get("ARC_ADMIN_REMOTE", "https://paper.example.com").rstrip("/")
UPSTREAM = urlsplit(REMOTE)
LOCAL = "arcdesk-admin.localhost"
PATHS = {"/", "/index.html", "/app.js", "/styles.css"}
PATHS.update({"/api/trading/cluster-state", "/api/trading/cluster-node-delete"})
PATHS.update("/api/" + name for name in
             ("login", "logout", "session", "state", "orders", "settings", "delete-manual-order",
              "automation", "research-30m", "research-orders", "strategy-comparison", "consensus-research", "timing-trades", "news-reaction", "news-research", "jin10"))
RESPONSE_HEADERS = {
    "content-type", "content-security-policy", "referrer-policy", "x-content-type-options",
    "x-frame-options", "cache-control", "set-cookie", "permissions-policy",
}


class AdminLink(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def forward(self):
        origin = f"http://{LOCAL}:{self.server.server_port}"
        path = urlsplit(self.path)
        if (self.headers.get("Host") != origin[7:] or path.scheme or path.netloc
                or path.path not in PATHS or len(self.path) > 2048):
            self.send_error(404)
            return
        changing = self.command != "GET"
        if changing and (self.headers.get("Origin") != origin or self.headers.get("Sec-Fetch-Site") == "cross-site"):
            self.send_error(403)
            return
        try:
            if self.headers.get("Transfer-Encoding"):
                raise ValueError
            length = int(self.headers.get("Content-Length", 0))
            if not 0 <= length <= 12288:
                raise ValueError
        except ValueError:
            self.send_error(413)
            return
        self.connection.settimeout(15)
        self.server.last_request = time.monotonic()
        data = self.rfile.read(length) if length else None
        headers = {k: self.headers[k] for k in ("Content-Type", "Cookie", "X-CSRF-Token", "Accept")
                   if k in self.headers}
        if changing:
            headers["Origin"] = REMOTE
        upstream = http.client.HTTPSConnection(UPSTREAM.hostname, UPSTREAM.port, context=self.server.tls, timeout=18)
        try:
            upstream.request(self.command, "/admin"+self.path, data, headers)
            response = upstream.getresponse()
            payload = response.read(4_000_001)
            if len(payload) > 4_000_000:
                raise ValueError("response too large")
            self.send_response(response.status)
            for key, val in response.getheaders():
                if key.lower() in RESPONSE_HEADERS:
                    self.send_header(key, val)
        except (OSError, http.client.HTTPException, ValueError):
            payload = json.dumps({"error": "未能通过加密连接读取管理台，请检查网络或服务证书。"}, ensure_ascii=False).encode()
            self.send_response(HTTPStatus.BAD_GATEWAY)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
        finally:
            upstream.close()
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_PATCH = do_PUT = forward


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if UPSTREAM.scheme != "https" or not UPSTREAM.hostname or UPSTREAM.path or UPSTREAM.query or UPSTREAM.fragment:
        parser.error("Set ARC_ADMIN_REMOTE to the HTTPS origin of the admin service.")
    try:
        server = ThreadingHTTPServer(("127.0.0.1", 18748), AdminLink)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), AdminLink)
    server.tls = ssl.create_default_context(cafile=os.environ.get("ARC_ADMIN_CA_FILE") or None)
    server.timeout = 15
    server.last_request = time.monotonic()
    if not args.no_browser:
        webbrowser.open(f"http://{LOCAL}:{server.server_port}/")
    with server:
        while time.monotonic() - server.last_request < 3600:
            server.handle_request()
