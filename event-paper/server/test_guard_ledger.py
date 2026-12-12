"""Integration contract between the paper ledger and Guard. No network or fitted data."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ledger import DAY, MINUTE, Ledger, Problem


class GuardLedgerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = str(Path(temp.name) / "guard.sqlite")
        self.at = 20_000 * DAY - 480 * MINUTE  # Beijing midnight
        for p in (patch.dict(os.environ, {"EVENTDESK_GUARD_ONLY":"1"}),
                  patch("ledger.now_ms", side_effect=lambda: self.at)):
            p.start()
            self.addCleanup(p.stop)
        self.book = Ledger(self.path, "non-production")

    def enable(self):
        self.book.settings({"guard_selective_enabled":True, "auto_enabled":True})
        self.at += MINUTE

    def enter(self, symbol="BTCUSDT", amount=2000):
        with self.book.connection(write=True) as db:
            return self.book.insert_order(db, symbol, "up", amount, 600,
                                          f"guard_selective:{symbol}:600:{self.at}",
                                          "auto", self.at + 300, entry_ms=self.at,
                                          guard_close=True, auto_kind="guard_selective")

    def settle(self, win):
        self.at += 10*MINUTE
        with self.book.connection(write=True) as db:
            row = db.execute("SELECT * FROM orders WHERE status='pending'").fetchone()
            self.book.settle(db, row, "win" if win else "loss", 1600 if win else -2000,
                             {"price":"101" if win else "99", "tick_at":self.at})

    def test_switches_and_fixed_stake(self):
        state = self.book.state()
        self.assertTrue(state["guard_only"])
        self.assertEqual(state["guard_risk"]["daily_stop"], 100)
        self.assertFalse(state["guard_selective_enabled"] or state["auto_enabled"])
        for bad in ({"guard_selective_enabled":1}, {"aqt_selective_enabled":True},
                    {"strategy_amounts":{"guard_selective":20}}, {"factor7_enabled":True}):
            with self.assertRaises(Problem):
                self.book.settings(bad)
        state = self.book.settings({"guard_selective_enabled":True})
        self.assertFalse(state["guard_selective_active"])
        with self.assertRaises(Problem):
            self.enter()
        self.at += 1000
        active = self.book.settings({"auto_enabled":True})
        self.assertTrue(active["guard_selective_active"])
        self.assertFalse(active["legacy_regular_enabled"])
        self.at -= 1000
        with self.assertRaises(Problem):
            self.enter()  # signal predates activation
        self.at += MINUTE
        with self.assertRaises(Problem):
            self.enter(amount=500)
        with self.assertRaises(Problem), self.book.connection(write=True) as db:
            self.book.insert_order(db, "BTCUSDT", "down", 500, 600, "manual", "manual", self.at)
        self.assertEqual(self.enter()["amount"], 20)

    def test_shared_slot_and_price_isolation_across_restart(self):
        self.enable()
        order = self.enter()
        self.assertEqual(self.enter()["id"], order["id"])
        with self.assertRaises(Problem):
            self.enter("ETHUSDT")
        self.book = Ledger(self.path, None)
        self.book.record_quote("BTCUSDT", 101, self.at)
        self.book.advance(self.at)
        self.assertEqual(self.book.state()["positions"][0]["status"], "pending")
        self.assertTrue(self.book.state()["guard_risk"]["blocked"])
        self.book.settings({"auto_enabled":False})
        self.settle(True)
        self.assertEqual(self.book.state()["guard_risk"]["today_pnl"], 16)
        self.assertEqual(self.book.order_page("history",1,10,kind="guard_selective")["total"],1)
        with self.assertRaises(Problem):
            self.book.desktop_orders("guard_selective", None, 10)

    def test_midnight_does_not_cancel_cooldown(self):
        self.enable()
        self.at += DAY - 26*MINUTE
        for _ in range(3):
            self.enter()
            self.settle(False)
        self.assertEqual(self.book.state()["guard_risk"]["today_orders"], 0)
        self.at += 119*MINUTE
        with self.assertRaises(Problem):
            self.enter()
        self.at += MINUTE
        self.enter()

    def test_rolling_loss_pause_and_day_reset(self):
        self.enable()
        for i in range(5):
            self.enter()
            self.settle(False)
            if i >= 2:
                self.at += 120*MINUTE
        risk = self.book.state()["guard_risk"]
        self.assertEqual((risk["today_orders"],risk["today_pnl"]), (5,-100))
        self.assertEqual(risk["blocked"], "当日净亏损达到 100 U")
        with self.assertRaises(Problem):
            self.enter()
        self.at += DAY
        self.enter()

    def test_global_and_strategy_caps(self):
        self.enable()
        self.book.settings({"target_daily":1})
        self.enter()
        self.settle(True)
        with self.assertRaises(Problem):
            self.enter()
        self.book.settings({"target_daily":0})
        for _ in range(15):
            self.enter()
            self.settle(True)
        with self.assertRaises(Problem):
            self.enter()
        self.assertEqual(self.book.state()["guard_risk"]["today_orders"],16)

    def test_account_breaker_requires_explicit_reset(self):
        self.enable()
        self.book.settings({"risk_capital":100,"max_drawdown_pct":1})
        self.enter()
        self.settle(False)
        state = self.book.settings({"risk_capital":200})
        self.assertTrue(state["drawdown_halted"])
        with self.assertRaises(Problem):
            self.book.settings({"auto_enabled":True})
        reset = self.book.settings({"reset_drawdown_halt":True,"auto_enabled":True})
        self.assertTrue(reset["guard_selective_active"])

    def test_prediction_and_quote(self):
        with self.book.connection(write=True) as db:
            detail = json.dumps({"index_price":101.5, "score":.6, "detail":"等待", "status":"no_signal"})
            db.execute("INSERT INTO guard_prediction VALUES ('BTCUSDT',30,?,?)", (self.at,detail))
        state = self.book.state()
        self.assertEqual(state["guard_predictions"][0]["horizon_minutes"],30)
        self.assertEqual(state["strategy"]["last_message"],"等待")
        self.assertTrue(state["quotes"]["BTCUSDT"]["online"])
        self.at += 2*MINUTE
        self.assertFalse(self.book.state()["online"])

    def test_legacy_pending_order_prevents_takeover(self):
        with patch.dict(os.environ, {"EVENTDESK_GUARD_ONLY":"0"}):
            old = Ledger(self.path, None)
            old.record_quote("BTCUSDT",100,self.at)
            old.create_order({"client_id":"legacy-check", "symbol":"BTCUSDT", "direction":"up",
                              "amount":5, "duration_sec":600})
        with self.assertRaisesRegex(ValueError, "独立数据卷"):
            Ledger(self.path, None)
        self.assertEqual(old.state()["positions"][0]["status"],"pending")

    def test_profile_change_starts_paused_but_same_profile_preserves_switches(self):
        with patch.dict(os.environ, {"EVENTDESK_GUARD_ONLY":"0"}):
            old = Ledger(self.path, None)
            old.settings({"default_amount":250})
            old.settings({"auto_enabled":True, "guard_selective_enabled":True, "aqt_selective_enabled":True})
        self.book = Ledger(self.path, None)
        state = self.book.state()
        self.assertEqual(state["default_amount"],20)
        self.assertEqual(old.state()["default_amount"],250)
        self.assertFalse(state["auto_enabled"] or state["guard_selective_enabled"] or state["aqt_selective_enabled"])
        self.enable()
        self.assertTrue(Ledger(self.path, None).state()["guard_selective_active"])
