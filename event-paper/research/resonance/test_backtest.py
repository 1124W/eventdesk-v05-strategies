import unittest
from unittest.mock import patch

from backtest import ContractBook, DAY, M, Params, analyze, stake_cents


class FixedSignals:
    """固定发单分钟，用独立的小行情逐笔核对结算与一字柱审计。"""

    def __init__(self, params):
        self.last = None

    def event_direction(self, stamp):
        return "up" if self.last == stamp - M and (stamp % DAY // M in (1, 2, 11, 31)) else None

    def on_close(self, stamp, o, h, l, c):
        self.last = stamp


class BacktestTests(unittest.TestCase):
    def test_overlap_expiry_boundary_flat_sensitivity(self):
        candles = []
        for n in range(32):
            p = 100 + n
            candles.append((DAY + n * M, p, p if n == 1 else p + 1, p if n == 1 else p - 1, p))
        with patch("backtest.Events", FixedSignals):
            rows, _ = analyze(candles, Params(), DAY + 32 * M, [1], "hibt", "BTCUSDT")
        fast, slow = rows
        self.assertEqual(
            (fast["trades"], fast["wins"], fast["pending"], fast["net_units"]), (2, 2, 1, 400)
        )
        self.assertEqual((fast["flat_candidate_count"], fast["flat_signal_count"]), (1, 1))
        self.assertEqual(
            (fast["retrospective_flat"]["trades"], fast["retrospective_flat"]["net_units"]), (1, 200)
        )
        self.assertEqual((slow["wins"], slow["pending"], slow["net_units"]), (1, 1, 212.5))
        self.assertEqual(slow["retrospective_flat"]["pending"], 1)

    def test_gap_voids_contract_instead_of_using_later_open(self):
        b = ContractBook(10, 100, {1: 0})
        b.open(M, 100, "down", False)
        self.assertIsNone(b.expire(10 * M, 80))
        r = b.expire(12 * M, 80)
        self.assertEqual(r[-3:], (None, "void", 0.0))
        self.assertIsNone(b.windows[1].summary(100)["win_rate_pct"])

    def test_ties_precision_and_drawdown(self):
        b = ContractBook(30, 10, {1: -DAY})
        for i, (side, expiry) in enumerate((("up", 101), ("down", 100), ("down", 101))):
            stamp = i * 30 * M
            b.open(stamp, 100, side, False)
            b.expire(stamp + 30 * M, expiry)
        s = b.windows[1].summary(10)
        self.assertEqual((s["wins"], s["ties"], s["losses"], s["win_rate_pct"]), (1, 1, 1, 33.3333))
        self.assertEqual((s["net_units"], s["max_drawdown_units"]), (-0.01, 0.1))
        with self.assertRaises(ValueError):
            stake_cents(0.011)
        with self.assertRaisesRegex(ValueError, "固定 250"):
            analyze([], Params(Lots=1), DAY, [1], "hibt", "BTCUSDT")


if __name__ == "__main__":
    unittest.main()
