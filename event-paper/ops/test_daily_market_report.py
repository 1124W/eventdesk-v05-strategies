import io
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing, redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import daily_market_report as report


DAY = report.cutoff_for(date(2026, 11, 25))
END = int(DAY.timestamp() * 1000)
HOUR = report.HOUR


def candles(symbol, end):
    start = end - 23 * HOUR
    # The final bar is still open and has an extreme price: it must never affect the digest.
    return [{"open": 100 + i, "high": 102 + i, "low": 99 + i, "close": 101 + i,
             "time": start + i * HOUR} for i in range(23)] + [
             {"time": end, "open": 1000, "high": 9999, "low": 1, "close": 9000}]


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "ledger.sqlite"
        self.state = Path(self.temp.name) / "deliveries.sqlite"
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE orders(symbol, status, expire_time, pnl)")
            db.executemany("INSERT INTO orders VALUES(?,?,?,?)", [
                ("BTCUSDT", "win", END - 23 * HOUR, 21325),
                ("ETHUSDT", "loss", END - 1, -25000),
                ("ETHUSDT", "tie", END - 2, 0),
                ("BTCUSDT", "void", END - 3, 0),
                ("BTCUSDT", "win", END - 24 * HOUR, 30),
                ("BTCUSDT", "win", END, 99999),
                ("BTCUSDT", "loss", END - 24 * HOUR - 1, -10000),
                ("BTCUSDT", "open", END - 5, None),
            ])
            db.commit()

    def test_market_window_and_ledger_attribution(self):
        text, missing = report.build_report(DAY, self.db, candles)
        self.assertEqual(missing, [])
        self.assertIn("**ETH** 123.00 USDT，日内 +23.00%", text)
        self.assertIn("区间 99.00–124.00", text)
        self.assertIn("4 笔，净盈亏 -36.75 U", text)
        self.assertIn("BTC +213.25 U，ETH -250.00 U", text)
        self.assertIn("胜率 50.0%", text)
        self.assertIn("（24 小时）5 笔，净盈亏 -36.45 U", text)
        self.assertLess(len(text.encode("utf8")), 4096)

    def test_incomplete_data_is_explicit_and_not_substituted_with_zero(self):
        def incomplete(symbol, end):
            values = candles(symbol, end)
            return values[1:] if symbol == "ETHUSDT" else values
        absent = self.db.with_name("absent")
        text, missing = report.build_report(DAY, absent, incomplete)
        self.assertEqual(missing, ["ETHUSDT", "ledger"])
        self.assertIn("**BTC** 123.00", text)
        self.assertNotIn("**ETH** 123.00", text)
        self.assertIn("账本暂不可读", text)
        self.assertFalse(absent.exists())

    def test_duplicate_concurrent_runs_make_one_post(self):
        sent = []
        running, release = threading.Event(), threading.Event()
        def sender(message):
            sent.append(message)
            running.set()
            release.wait(4)
        first = threading.Thread(target=lambda: report.deliver(DAY, "report", self.state, sender))
        first.start()
        try:
            self.assertTrue(running.wait(4))
            self.assertEqual(report.deliver(DAY, "report", self.state, sender), "sending")
        finally:
            release.set()
            first.join(4)
        self.assertEqual(report.deliver(DAY, "report", self.state, sender), "accepted")
        self.assertEqual(sent, ["report"])

    def test_timeout_never_reposts_but_definite_rejection_can_retry(self):
        sender = Mock(side_effect=[report.NotAccepted(), TimeoutError()])
        with self.assertRaises(report.NotAccepted):
            report.deliver(DAY, "report", self.state, sender)
        self.assertEqual(report.deliver(DAY, "report", self.state, sender), "uncertain")
        self.assertEqual(report.deliver(DAY, "report", self.state, sender), "uncertain")
        self.assertEqual(sender.call_count, 2)

    def test_provider_acknowledgement(self):
        with patch.object(report.http.client, "HTTPSConnection") as factory:
            conn = factory.return_value
            conn.getresponse.return_value.status = 200
            conn.getresponse.return_value.read.return_value = b'{"errcode":0}'
            report.post_report("/test", "message")
            self.assertEqual(conn.request.call_args.args[:2], ("POST", "/test"))
            conn.getresponse.return_value.read.return_value = b'{"errcode":45009}'
            with self.assertRaises(report.NotAccepted):
                report.post_report("/test", "message")
            conn.connect.side_effect = OSError()
            with self.assertRaises(report.NotAccepted):
                report.post_report("/test", "message")
            self.assertEqual(conn.request.call_count, 2)

    def test_dry_run_never_touches_webhook_or_state(self):
        with patch.object(report, "build_report", return_value=("已核对", [])), \
             patch.object(report, "post_report") as post, redirect_stdout(io.StringIO()):
            rc = report.main(["--dry-run", "--date", "2025-01-01", "--state", str(self.state)])
        self.assertFalse(self.state.exists())
        self.assertEqual(rc, 0)
        post.assert_not_called()

    def test_webhook_host_is_pinned(self):
        path = "/cgi-bin/webhook/send?key=unit-test"
        self.assertEqual(report.webhook_target("https://qyapi.weixin.qq.com"+path), path)
        for prefix in ("http://qyapi.weixin.qq.com", "https://external.invalid", "https://qyapi.weixin.qq.com@external.invalid"):
            with self.assertRaises(ValueError):
                report.webhook_target(prefix+path)


if __name__ == "__main__":
    unittest.main()
