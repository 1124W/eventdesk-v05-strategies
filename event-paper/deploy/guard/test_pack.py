"""Smoke-test the unpacked master with transient local HTTP services and no data feed."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import build_opener, HTTPCookieProcessor, ProxyHandler, Request
import zipfile


class MasterReleaseTest(unittest.TestCase):
    def test_master_zip(self):
        script = Path(__file__).resolve()
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "eventdesk-guard-master-20u.zip"
            subprocess.run([sys.executable, str(script.with_name("pack.py")), str(archive)], check=True)
            with zipfile.ZipFile(archive) as zipped:
                assert set(json.loads(zipped.read("eventdesk-guard/server/guard_model.json"))["trees"]) == {"30"}
                for name in zipped.namelist():
                    self.assertNotIn(".env", name)
                    self.assertNotIn(".sqlite", name)
                    if "/research/" in name:
                        self.assertRegex(name, r"^eventdesk-guard/research/aqt_selective/(?:BTC|ETH)USDT_30m/(?:model-\d+\.txt|model_meta\.json|score_seed\.csv)$")
                zipped.extractall(tmp)
            root = Path(tmp) / "eventdesk-guard"
            for line in (root / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
                expected, filename = line.split("  ", 1)
                self.assertEqual(expected, hashlib.sha256((root / filename).read_bytes()).hexdigest())
            instructions = (root / "deploy/guard/Dockerfile").read_text(encoding="utf-8").splitlines()
            for line in instructions:
                if line.startswith("COPY "):
                    for name in line.split()[1:-1]:
                        self.assertTrue((root / name).exists(), name)
            # Run in a fresh interpreter so imports cannot silently use checkout-only files.
            subprocess.run([sys.executable, "-B", str(script), "--probe"], cwd=root, check=True,
                           env={**os.environ, "PYTHONPATH": "", "ARC_ALLOW_HTTP": "1",
                                "EVENTDESK_GUARD_ONLY": "1"}, timeout=30)


def probe():
    sys.path[:0] = [str(Path(name).resolve()) for name in ("server", "admin_web", "ops")]
    from server import Ledger, PaperHTTP
    from admin_server import AdminHTTP, Upstream, ClusterMasterService
    from ios_gateway import Gateway
    from guard_worker import Worker, MINUTE
    from aqt_infer import Runner

    for symbol in ("BTCUSDT", "ETHUSDT"):
        runner = Runner(f"research/aqt_selective/{symbol}_30m")
        assert runner.model.horizon == 30 and runner.model.symbol == symbol
        assert len(runner.model.boosters) == 5 and len(runner.book.scores) >= 14400
        lo, hi = runner.book.thresholds(runner.book.last_ts() // 86400000 + 1)
        assert 0 < lo < hi < 1

    password = secrets.token_urlsafe(20)
    token = secrets.token_urlsafe(32)
    ledger = Ledger("smoke.sqlite", password)
    slot = runner.book.last_ts() + 3 * MINUTE

    def fixture(symbol, first, count, index=False):
        return [[first + i * MINUTE, 100, 102, 99, 100 + i % 5 * 0.1, 50, 0, 0, 60, 25]
                for i in range(count)]

    worker = Worker(ledger, fetch=fixture, clock=lambda: slot + 2000)
    worker.tick(slot)
    worker.tick(slot)
    with ledger.connection() as db:
        rows = db.execute("SELECT detail FROM guard_observations WHERE slot=?", (slot,)).fetchall()
        assert len(rows) == 2 and db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
        for raw, in rows:
            record = json.loads(raw)
            assert 0 < record["score"] < 1 and 0 < record["shadow_score"] < 1
            assert record["signal_bar"] == slot - 2 * MINUTE
    cluster = ClusterMasterService("heartbeat.sqlite", token)
    with PaperHTTP(("127.0.0.1", 0), ledger) as paper:
        upstream = Upstream(paper.server_port)
        with AdminHTTP(0, upstream, cluster_service=cluster) as admin, Gateway(0, upstream, static_dir="ios_web") as mobile:
            services = (paper, admin, mobile)
            for service in services:
                threading.Thread(target=service.serve_forever, daemon=True).start()
            try:
                client = build_opener(ProxyHandler({}), HTTPCookieProcessor())
                origin = f"http://127.0.0.1:{admin.server_port}"

                def request(service, path, data=None, headers=None):
                    payload = json.dumps(data).encode() if data is not None else None
                    common = {"Origin": origin, "Content-Type": "application/json"} if payload else {}
                    req = Request(f"http://127.0.0.1:{service.server_port}{path}", data=payload,
                                  headers={**common, **(headers or {})})
                    with client.open(req, timeout=5) as response:
                        return response.read()

                assert json.loads(request(paper, "/api/health"))["mode"] == "paper"
                assert b'data-guard-only="1"' in request(admin, "/admin/")
                assert request(mobile, "/ios/")
                request(admin, "/admin/api/login", {"username": "admin", "password": password})
                state = json.loads(request(admin, "/admin/api/state"))
                assert state["guard_only"] and not state["guard_selective_enabled"]
                assert not state["guard_selective_active"] and not state["auto_enabled"]
                assert state["strategy_amounts"]["guard_selective"] == 20
                assert state["guard_risk"]["daily_stop"] == 100
                assert state["guard_risk"]["pause_minutes"] == 120
                request(admin, "/cluster-agent/heartbeat",
                        {"state": {"node_id": "local-test", "version": "V7", "uptime_sec": 0}},
                        {"X-Cluster-Token": token})
                summary = json.loads(request(admin, "/admin/api/trading/cluster-state"))["summary"]
                assert summary["online_nodes"] == 1
            finally:
                for service in services:
                    service.shutdown()

    # Verify the packaged worker's amount and the absolute daily stop in the temporary ledger.
    slot += MINUTE
    with patch("ledger.now_ms", return_value=slot - MINUTE):
        ledger.settings({"guard_selective_enabled": True, "auto_enabled": True})
    signal = dict(symbol="BTCUSDT", score=.9, signal="up", status="no_signal", entry_text="101")
    worker.save(slot, [dict(signal), dict(symbol="ETHUSDT", status="no_signal")])
    with ledger.connection() as db:
        order = db.execute("SELECT amount, status FROM orders").fetchone()
        assert tuple(order) == (2000, "open")
    # Restart does not change a held order. Its P&L counts only on settlement.
    with patch("ledger.now_ms", return_value=slot + 5000):
        ledger.settings({"auto_enabled": False})
        ledger = Ledger("smoke.sqlite", None)
        assert ledger.state()["guard_risk"]["today_pnl"] == 0
    slot += 30 * MINUTE
    worker = Worker(ledger, fetch=fixture, clock=lambda: slot + 2000)
    worker.recover(slot)
    with ledger.connection() as db:
        order = db.execute("SELECT amount, status, pnl FROM orders").fetchone()
        assert tuple(order) == (2000, "loss", -2000)
        risk = ledger.guard_risk(db, slot)
        assert risk["today_pnl"] == -20 and risk["daily_stop"] == 100 and not risk["blocked"]
    with patch("ledger.now_ms", return_value=slot + 3000):
        ledger.settings({"auto_enabled": True})
    for number in range(2, 6):
        # After 3 and 4 consecutive losses, the next order must wait 120 minutes.
        if number >= 4:
            slot += 119 * MINUTE
            worker.save(slot, [dict(signal), dict(symbol="ETHUSDT", status="no_signal")])
            with ledger.connection() as db:
                assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == number - 1
                assert "冷却" in ledger.guard_risk(db, slot)["blocked"]
        slot += MINUTE
        worker.save(slot, [dict(signal), dict(symbol="ETHUSDT", status="no_signal")])
        with ledger.connection() as db:
            assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == number
            assert db.execute("SELECT amount FROM orders WHERE status='open'").fetchone()[0] == 2000
            assert ledger.guard_risk(db, slot)["today_pnl"] == -20 * (number - 1)
        slot += 30 * MINUTE
        worker.recover(slot)
        with ledger.connection() as db:
            risk = ledger.guard_risk(db, slot)
            assert risk["today_pnl"] == -20 * number
            if number == 5:
                assert "100" in risk["blocked"]
    # The daily loss stop still blocks a sixth order after the cooldown ends.
    slot += 120 * MINUTE
    worker.save(slot, [dict(signal), dict(symbol="ETHUSDT", status="no_signal")])
    with ledger.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 5
        assert "100" in ledger.guard_risk(db, slot)["blocked"]
        assert not ledger.guard_risk(db, slot + 1440 * MINUTE)["blocked"]


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        probe()
    else:
        unittest.main()
