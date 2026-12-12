"""Exercise V7 heartbeats through the real HTTP admin and a disposable paper ledger."""
import secrets
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from admin_server import AdminHTTP, Upstream
from cluster_master import ClusterMasterService
from test_admin import Browser, Ledger, PaperHTTP, serve

WORKER = Path(__file__).resolve().parents[2] / "event-paper-worker" / "admin_web"


class ClusterMasterWorkerTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        ledger = Ledger(str(folder / "paper.sqlite"), "local-test-password")
        upstream = Upstream(serve(stack, PaperHTTP(("127.0.0.1", 0), ledger)))
        self.now = 1000
        self.token = secrets.token_hex(32)
        self.database = folder / "cluster.sqlite"
        self.admin = AdminHTTP(0, upstream)
        self.port = serve(stack, self.admin)
        self.client = Browser(self.port)
        self.url = f"http://127.0.0.1:{self.port}/admin"
        self.state = "/admin/api/trading/cluster-state"
        self.remove = "/admin/api/trading/cluster-node-delete"

    def enable(self):
        self.admin.cluster = ClusterMasterService(self.database, self.token, clock=lambda: self.now)

    @unittest.skipUnless(WORKER.is_dir(), "The integration test requires the standalone worker checkout")
    def test_registration_restart_offline_and_reconnection(self):
        sys.path.insert(0, str(WORKER))
        self.addCleanup(sys.path.remove, str(WORKER))
        from cluster_worker import ClusterWorkerNode

        self.enable()
        worker = ClusterWorkerNode(self.url, self.token, "worker-01", "上海")
        worker.push_heartbeat_once()
        worker.push_heartbeat_once()
        self.assertEqual(self.client.call("GET", self.state)[0], 401)
        self.client.login()
        self.enable()
        status, state, _ = self.client.call("GET", self.state)
        self.assertEqual(status, 200)
        self.assertEqual(state["summary"], {"total_nodes": 1, "online_nodes": 1})
        self.assertEqual(state["nodes"][0]["name"], "上海")
        self.assertNotIn(self.token, str(state))
        identity = {"node_id": worker.node_id}
        self.assertEqual(self.client.call("POST", self.remove, identity)[0], 409)
        self.now += 21
        self.assertFalse(self.client.call("GET", self.state)[1]["nodes"][0]["online"])
        self.assertEqual(self.client.call("POST", self.remove, identity, {"X-CSRF-Token": ""})[0], 403)
        self.assertEqual(self.client.call("POST", self.remove, identity)[0], 200)
        self.assertEqual(self.client.call("GET", self.state)[1]["nodes"], [])
        worker.push_heartbeat_once()
        self.assertTrue(self.client.call("GET", self.state)[1]["nodes"][0]["online"])

    def test_disabled_and_invalid_reports(self):
        self.client.login()
        self.assertFalse(self.client.call("GET", self.state)[1]["enabled"])
        self.assertFalse(self.database.exists())
        self.enable()
        path = "/cluster-agent/heartbeat"
        self.assertEqual(self.client.call("POST", path, {})[0], 403)
        for state in (None, {"node_id": "bad id"}, {"node_id": "valid", "uptime_sec": -1}):
            with self.subTest(state=state):
                response = self.client.call("POST", path, {"state": state}, {"X-Cluster-Token": self.token})
                self.assertEqual(response[0], 400)
        self.assertEqual(self.client.call("GET", self.state)[1]["nodes"], [])
