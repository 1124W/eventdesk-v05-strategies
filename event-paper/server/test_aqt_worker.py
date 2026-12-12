import tempfile
import unittest
from pathlib import Path

from aqt_infer import Bar, load_bars_csv
from aqt_worker import AqtWorker, BUNDLE_DIR, KIND
from ledger import Ledger, MINUTE


class FakeAqtFeed:
    def __init__(self, bars_by_symbol, price_text="50500"):
        self.bars_by_symbol = bars_by_symbol
        self.price_text = price_text

    def sync(self, symbol, slot):
        bars = [b for b in self.bars_by_symbol[symbol] if b.ts < slot]
        return bars, self.price_text

    def price_at(self, symbol, target_slot):
        return self.price_text


class AqtWorkerAndRiskBreakerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.btc_bars = load_bars_csv(str(BUNDLE_DIR / "verify_raw" / "BTCUSDT_1m.csv"))
        cls.eth_bars = load_bars_csv(str(BUNDLE_DIR / "verify_raw" / "ETHUSDT_1m.csv"))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "paper.sqlite")
        self.ledger = Ledger(self.db_path, "testpass")

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_daily_200_unlimited_zero_and_no_upper_cap(self):
        st = self.ledger.state()
        self.assertEqual(st["target_daily"], 200)
        self.assertEqual(st["strategy"]["daily_cap"], 200)

        # Unlimited (0) and high cap (50000) both work without artificial 144/1440 restriction
        st_unlim = self.ledger.settings({"target_daily": 0})
        self.assertEqual(st_unlim["target_daily"], 0)
        self.assertEqual(st_unlim["strategy"]["daily_cap"], 0)

        st_high = self.ledger.settings({"target_daily": 50000})
        self.assertEqual(st_high["target_daily"], 50000)
        self.assertEqual(st_high["strategy"]["daily_cap"], 50000)

    def test_aqt_worker_side_by_side_signal_open_and_settle(self):
        # 2026-12-09 19:05 UTC (bar ts = 1796843100000) has BTCUSDT_10m score ~0.61368 > upper ~0.60814 (LONG signal!)
        signal_bar_ts = 1796843100000
        slot = signal_bar_ts + MINUTE
        now_val = [slot + 500]

        self.ledger.settings({
            "auto_enabled": True,
            "eth10_selective_enabled": True,
            "aqt_selective_enabled": True,
            "strategy_amounts": {"aqt_selective": 25},
        })
        # Ensure since timestamp allows this historical test slot
        with self.ledger.connection(write=True) as db:
            db.execute("UPDATE account SET aqt_selective_since=?, next_auto_at=? WHERE id=1", (slot - MINUTE, slot))

        feed = FakeAqtFeed({"BTCUSDT": self.btc_bars, "ETHUSDT": self.eth_bars}, price_text="50000")
        worker = AqtWorker(self.ledger, feed=feed, folder=BUNDLE_DIR, clock=lambda: now_val[0])
        self.assertTrue(worker.once(slot))

        st = self.ledger.state()
        self.assertTrue(st["eth10_selective_enabled"])
        self.assertTrue(st["aqt_selective_enabled"])
        aqt_positions = [p for p in st["positions"] if p["kind"] == KIND]
        self.assertGreaterEqual(len(aqt_positions), 1)
        btc_10 = next(p for p in aqt_positions if p["symbol"] == "BTCUSDT" and p["duration_sec"] == 600)
        self.assertEqual(btc_10["direction"], "up")
        self.assertEqual(btc_10["amount"], 25.0)

        # Advance 10 minutes and settle at higher price -> win (+20 U at 0.80 payout)
        settle_slot = slot + 10 * MINUTE
        now_val[0] = settle_slot + 300
        feed.price_text = "50100"
        worker.recover()

        hist = self.ledger.order_page("history", 1, 20, kind=KIND)
        settled_10 = next(i for i in hist["items"] if i["id"] == btc_10["id"])
        self.assertEqual(settled_10["status"], "win")
        self.assertAlmostEqual(settled_10["pnl"], 20.0, places=2)

    def test_drawdown_percentage_circuit_breaker_auto_stops_and_resets(self):
        # Set 1,000 U simulated capital and 10% max drawdown stop (-100 U triggers halt)
        st = self.ledger.settings({
            "balance": 1000,
            "auto_enabled": True,
            "aqt_selective_enabled": True,
            "max_drawdown_pct": 10.0,
            "strategy_amounts": {"aqt_selective": 60},
        })
        self.assertEqual(st["peak_equity"], 1000.0)
        self.assertFalse(st["drawdown_halted"])

        now = 1796843160000
        with self.ledger.connection(write=True) as db:
            # Loss 1: -60 U -> equity 940 U (6.0% drawdown < 10%) -> still running
            o1 = self.ledger.insert_order(
                db, "BTCUSDT", "up", 6000, 600, f"aqt_selective:BTCUSDT:600:{now}",
                "auto", now + 100, entry_ms=now, aqt_close=True, auto_kind=KIND,
            )
            db.execute("UPDATE orders SET status='open', entry_price='50000' WHERE id=?", (o1["id"],))
            row1 = db.execute("SELECT * FROM orders WHERE id=?", (o1["id"],)).fetchone()
            self.ledger.settle(db, row1, "loss", -6000, {"price": "49900", "tick_at": now + 600000})

        mid = self.ledger.state()
        self.assertTrue(mid["auto_enabled"])
        self.assertFalse(mid["drawdown_halted"])
        self.assertAlmostEqual(mid["current_drawdown_pct"], 6.0, places=2)

        with self.ledger.connection(write=True) as db:
            # Loss 2: -60 U -> equity 880 U (12.0% drawdown >= 10%) -> TRIPS CIRCUIT BREAKER!
            t2 = now + 60000
            o2 = self.ledger.insert_order(
                db, "ETHUSDT", "down", 6000, 600, f"aqt_selective:ETHUSDT:600:{t2}",
                "auto", t2 + 100, entry_ms=t2, aqt_close=True, auto_kind=KIND,
            )
            db.execute("UPDATE orders SET status='open', entry_price='3000' WHERE id=?", (o2["id"],))
            row2 = db.execute("SELECT * FROM orders WHERE id=?", (o2["id"],)).fetchone()
            self.ledger.settle(db, row2, "loss", -6000, {"price": "3050", "tick_at": t2 + 600000})

        halted = self.ledger.state()
        self.assertTrue(halted["drawdown_halted"])
        self.assertFalse(halted["auto_enabled"])
        self.assertAlmostEqual(halted["current_drawdown_pct"], 12.0, places=2)
        self.assertIn("12.00%", halted["drawdown_halt_reason"])

        # Reset circuit breaker -> peak resets to current equity 880 U and auto_enabled resumes
        resumed = self.ledger.settings({"reset_drawdown_halt": True, "auto_enabled": True})
        self.assertFalse(resumed["drawdown_halted"])
        self.assertTrue(resumed["auto_enabled"])
        self.assertAlmostEqual(resumed["peak_equity"], 880.0, places=2)
        self.assertAlmostEqual(resumed["current_drawdown_pct"], 0.0, places=2)


if __name__ == "__main__":
    unittest.main()
