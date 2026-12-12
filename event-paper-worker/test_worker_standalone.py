import json
import secrets
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent / "admin_web"))
from cluster_worker import ClusterWorkerNode, WorkerHTTPHandler


class WorkerStandaloneTests(unittest.TestCase):
    def test_local_status_and_health(self):
        token = secrets.token_hex(32)
        worker = ClusterWorkerNode("https://paper.example.com", token, "worker-02", "A & B")
        with ThreadingHTTPServer(("127.0.0.1", 0), WorkerHTTPHandler) as server:
            server.worker = worker
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            url = f"http://127.0.0.1:{server.server_port}"
            try:
                with urlopen(url + "/health", timeout=3) as response:
                    state = json.load(response)
                    self.assertEqual(state["node_id"], "worker-02")
                    self.assertIsNone(state["last_success_age_sec"])
                    self.assertNotIn(token, str(state))
                with urlopen(url + "/", timeout=3) as response:
                    page = response.read().decode()
                    self.assertIn("A &amp; B", page)
                    self.assertNotIn(token, page)
            finally:
                server.shutdown()
                thread.join(timeout=2)

    def test_invalid_settings_fail_before_connecting(self):
        token = secrets.token_hex(32)
        for url, key in [("http://paper.example.com", token), ("https://paper.example.com", "")]:
            with self.assertRaises(ValueError):
                ClusterWorkerNode(url, key, "worker-01", "")


if __name__ == "__main__":
    unittest.main()
