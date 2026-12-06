import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from desktop import app


SLOT = 1_800_000_000_000


def result(reason, *, direction=None, **extra):
    return dict(symbol="BTCUSDT", decision_ms=SLOT, direction=direction, reason=reason, **extra)


class DisplayStateTests(unittest.TestCase):
    def test_read_failure_survives_quiet_ticks_then_recovers(self):
        state = app.SymbolState(app.SEVEN, "BTCUSDT")
        state.update(result("http_error", diagnostic_message="HiBT 行情读取失败", http_status=503))
        state.update(result("outside_window"))
        self.assertIn("503", state.display(SLOT + 46000)[1])
        self.assertFalse(state.confirmed_ms)
        state.update(result("no_validated_edge", regime="bear", last_success_ms=SLOT + 3150))
        self.assertFalse(state.error)
        self.assertEqual(state.market_info, "熊市")
        self.assertEqual(state.confirmed_ms, SLOT + 3150)

    def test_candidate_expires_at_source_deadline_and_remains_in_recent_history(self):
        state = app.SymbolState(app.MFPI, "BTCUSDT")
        state.update(result("up_cross", direction="up", valid_until_ms=SLOT + 14800, up_score=.7, down_score=.3))
        self.assertEqual(state.display(SLOT + 14799)[0], "看涨")
        self.assertNotEqual(state.display(SLOT + 14800)[0], "看涨")
        state.update(result("late"))
        self.assertEqual((state.candidate_ms, state.candidate_direction), (SLOT, "up"))
        self.assertEqual(state.confirmed_ms, SLOT)

    def test_seven_same_slot_duplicate_and_later_baseline(self):
        state = app.SymbolState(app.SEVEN, "BTCUSDT")
        state.update(result("rule_signal", direction="down", regime="bull"))
        state.update(result("duplicate_signal"))
        self.assertEqual(state.display(SLOT + 3000)[0], "看跌")
        state.update(result("startup_baseline"))
        self.assertNotEqual(state.display(SLOT + 4000)[0], "看跌")
        self.assertEqual(state.candidate_ms, SLOT)

    def test_clock_rollback_and_cached_result_cannot_revive_expired_candidate(self):
        state = app.SymbolState(app.MFPI, "BTCUSDT")
        crossing = result("up_cross", direction="up", valid_until_ms=SLOT + 15000, _display_deadline=115.)
        with patch.object(app.time, "monotonic", return_value=112.):
            state.update(crossing)
            self.assertEqual(state.display(SLOT + 13000)[0], "看涨")
            self.assertNotEqual(state.display(SLOT + 15000)[0], "看涨")
            state.update(dict(crossing, _display_deadline=118.))
            self.assertNotEqual(state.display(SLOT + 12000)[0], "看涨")
        delayed = app.SymbolState(app.MFPI, "BTCUSDT")
        with patch.object(app.time, "monotonic", return_value=116.):
            delayed.update(crossing)
            self.assertNotEqual(delayed.display(SLOT + 12000)[0], "看涨")

    def test_mismatched_symbol_and_unknown_reason_cannot_set_direction(self):
        state = app.SymbolState(app.MFPI, "ETHUSDT")
        state.update(result("up_cross", direction="up"))
        self.assertEqual(state.error, app.ERRORS["invalid_result"])
        self.assertFalse(state.candidate_ms)


class MonitorTests(unittest.TestCase):
    def test_history_and_seven_recovery_survive_strategy_switch(self):
        try:
            root = app.tk.Tk()
        except app.tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        ui = app.Monitor(root)
        try:
            ui.toggle()  # Switches in this test do not start any worker or request.
            mfpi = ui.states["BTCUSDT"]
            mfpi.update(result("up_cross", direction="up"))
            ui.strategy.set(app.SEVEN)
            ui.switch()
            seven = ui.states["BTCUSDT"]
            self.assertFalse(seven.candidate_ms)
            seven.update(result("http_error", diagnostic_message="HiBT HTTP 403"))
            ui.strategy.set(app.MFPI)
            ui.switch()
            restored = ui.states["BTCUSDT"]
            self.assertEqual((restored.candidate_ms, restored.candidate_direction), (SLOT, "up"))
            self.assertIsNone(restored.direction)
            self.assertFalse(restored.error)
            self.assertFalse(ui.states["ETHUSDT"].candidate_ms)
            ui.strategy.set(app.SEVEN)
            ui.switch()
            restored = ui.states["BTCUSDT"]
            restored.update(result("outside_window"))
            self.assertIn("403", restored.display(SLOT + 50000)[1])
            restored.update(result("rule_signal", direction="up", last_success_ms=SLOT + 4500))
            self.assertEqual(restored.reason, "recovery_baseline")
            self.assertFalse(restored.error)
            self.assertFalse(restored.candidate_ms)
        finally:
            ui.close()

    def test_switch_during_an_outstanding_request_discards_its_result(self):
        try:
            root = app.tk.Tk()
        except app.tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        started, release = threading.Event(), threading.Event()
        calls = []

        def source(strategy, symbol):
            calls.append((strategy, symbol))
            if strategy == app.SEVEN:
                return Mock(fetch=lambda: result("no_validated_edge", regime="bear"))

            def fetch():
                started.set()
                release.wait(4)
                return result("up_cross", direction="up")

            return Mock(fetch=fetch)

        def until(condition):
            limit = time.monotonic() + 3
            while not condition() and time.monotonic() < limit:
                root.update()
                time.sleep(.005)
            self.assertTrue(condition())

        with patch.object(app, "make_source", side_effect=source):
            ui = app.Monitor(root)
            try:
                until(started.is_set)
                ui.strategy.set(app.SEVEN)
                ui.switch()
                ui.refresh()
                self.assertTrue(ui.busy)
                self.assertEqual(calls, [(app.MFPI, "BTCUSDT")])
                release.set()
                until(lambda: not ui.busy and ui.states["BTCUSDT"].evaluated_ms == SLOT)
                self.assertEqual(calls, [(app.MFPI, "BTCUSDT"), (app.SEVEN, "BTCUSDT")])
                self.assertFalse(ui.states["BTCUSDT"].candidate_ms)
                self.assertEqual(set(ui.cards), {"BTCUSDT"})
                ui.toggle()
                self.assertFalse(ui.active)
                self.assertIsNone(ui.timer)
                ui.refresh()
                until(lambda: not ui.busy)
                self.assertIsNone(ui.timer)
            finally:
                release.set()
                ui.close()


class OfflineSelfTest(unittest.TestCase):
    def test_offline_cli_checks_both_packaged_models(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(socket.socket, "connect", side_effect=AssertionError("network used")):
            output = Path(tmp) / "check.json"
            code = app.main(["--self-test", str(output)])
            report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(code, 0, report)
        self.assertTrue(report["ok"])
        self.assertEqual(set(report["checks"]), {"mfpi_l2", "seven_factor"})
        self.assertTrue(all(item["ok"] for item in report["checks"].values()))


if __name__ == "__main__":
    unittest.main()
