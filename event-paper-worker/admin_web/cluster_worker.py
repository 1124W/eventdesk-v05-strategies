"""Report paper worker health to the V7 admin and serve a local status page."""
import argparse
import http.client
import json
import logging
import os
import re
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from worker_ui import render_status


WORKER_VERSION = "arc-paper-worker-7"
HEARTBEAT_INTERVAL = 3.0


class ClusterWorkerNode:
    def __init__(self, master_url, token, node_id, node_name):
        self.master = urlsplit(master_url.rstrip("/"))
        if not self.master.hostname or self.master.username is not None or self.master.query or self.master.fragment:
            raise ValueError("ARC_MASTER_URL must be the master origin or its /admin path")
        if self.master.path not in ("", "/admin"):
            raise ValueError("ARC_MASTER_URL should end at the host or /admin")
        if self.master.scheme == "https":
            self.connection = http.client.HTTPSConnection
        elif self.master.scheme == "http" and self.master.hostname in ("localhost", "127.0.0.1", "::1", "arc-backend"):
            self.connection = http.client.HTTPConnection
        else:
            raise ValueError("Use an HTTPS master URL for remote workers")
        if self.master.port == 0:
            raise ValueError("Invalid master port")
        if not re.fullmatch(r"[!-~]{32,256}", token):
            raise ValueError("ARC_CLUSTER_TOKEN must contain 32–256 printable ASCII characters without spaces")
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", node_id):
            raise ValueError("Set ARC_WORKER_ID to a unique ID using letters, digits, dot, dash or underscore")
        self._token = token
        self.node_id = node_id
        self.node_name = node_name.strip() or node_id
        if len(self.node_name) > 60 or not self.node_name.isprintable():
            raise ValueError("Invalid ARC_WORKER_NAME")
        self.started_at = time.monotonic()
        self.last_success = None

    def snapshot_state(self):
        return {
            "node_id": self.node_id,
            "name": self.node_name,
            "version": WORKER_VERSION,
            "uptime_sec": int(time.monotonic() - self.started_at),
        }

    def push_heartbeat_once(self):
        body = json.dumps({"state": self.snapshot_state()}).encode()
        conn = self.connection(self.master.hostname, self.master.port, timeout=8)
        try:
            conn.request("POST", self.master.path + "/cluster-agent/heartbeat", body, {
                "Content-Type": "application/json",
                "X-Cluster-Token": self._token,
            })
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError(f"Master returned HTTP {response.status}")
            result = json.loads(response.read(4096))
            if not isinstance(result, dict) or result.get("ok") is not True or result.get("node_id") != self.node_id:
                raise ValueError("Unexpected heartbeat response")
            self.last_success = time.monotonic()
        finally:
            conn.close()

    def run(self, stopping):
        while not stopping.is_set():
            try:
                self.push_heartbeat_once()
            except (OSError, http.client.HTTPException, ValueError) as exc:
                logging.warning("Heartbeat failed: %s", exc)
            stopping.wait(HEARTBEAT_INTERVAL)

    def health(self):
        last = self.last_success
        age = None if last is None else round(time.monotonic() - last, 1)
        return {**self.snapshot_state(), "status": "ok", "last_success_age_sec": age}


class WorkerHTTPHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        state = self.server.worker.health()
        if self.path == "/health":
            body = json.dumps(state, ensure_ascii=False).encode()
            mime = "application/json"
        elif self.path == "/":
            body = render_status(state).encode()
            mime = "text/html"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_HEAD = do_GET


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=os.environ.get("ARC_WORKER_PORT", "18750"))
    args = parser.parse_args()
    try:
        worker = ClusterWorkerNode(
            os.environ.get("ARC_MASTER_URL", ""), os.environ.get("ARC_CLUSTER_TOKEN", ""),
            os.environ.get("ARC_WORKER_ID", ""), os.environ.get("ARC_WORKER_NAME", ""),
        )
    except ValueError as exc:
        parser.error(str(exc))
    stopping = threading.Event()
    with ThreadingHTTPServer((args.bind, args.port), WorkerHTTPHandler) as server:
        server.worker = worker
        server.timeout = 0.5
        signal.signal(signal.SIGTERM, lambda *_: stopping.set())
        signal.signal(signal.SIGINT, lambda *_: stopping.set())
        thread = threading.Thread(target=worker.run, args=(stopping,), daemon=True)
        thread.start()
        while not stopping.is_set():
            server.handle_request()
        thread.join(timeout=9)


if __name__ == "__main__":
    main()
