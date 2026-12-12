"""Parity and timing regressions for the model and the M1 execution proxy."""
import csv
from pathlib import Path
import tempfile
import unittest
import numpy as np

import train_strategy as research
import strategy


class StrategyTest(unittest.TestCase):
    def setUp(self):
        self.d = research.midnight("2026-02-10")
        self.m = strategy.MINUTE_MS
        self.model = {"coefficients": [[.4, .3, -.2, .1, .0]] * 4, "threshold": .51}

    def test_closed_windows_cap_and_cooldown(self):
        rows = [dict(time=self.d-(32-i)*self.m, close=100+i) for i in range(32)]
        run = lambda bars, **kwargs: strategy.choose_signal({"BTCUSDT":bars}, self.d, config=self.model, **kwargs)
        self.assertEqual(run(rows), ("BTCUSDT", "up"))
        self.assertEqual(run(rows + [dict(time=self.d, close=1e50)]), run(rows))
        self.assertIsNone(run(rows[1:]))
        self.assertIsNone(run(rows[:17]+rows[18:]))
        self.assertIsNone(run(rows[:-1]+[rows[-2]]))
        self.assertIsNone(run(rows, last_signal_ms=self.d-4*self.m))
        self.assertEqual(run(rows, last_signal_ms=self.d-5*self.m), run(rows))
        self.assertIsNone(run(rows, orders_today=144))
        self.assertIsNone(run([dict(time=r["time"], close=float("nan")) for r in rows]))

    def test_replay_probs_and_entry_expiry_use_the_same_indices(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"sample.csv"
            rows = []
            for i in range(110):
                if i == 66:
                    continue
                price = 100 + (i*7)%19
                rows.append(dict(time=self.d+i*self.m, open=price, close=300-price))
            with path.open("w",newline="") as f:
                writer = csv.DictWriter(f, fieldnames=("time", "open", "close"))
                writer.writeheader()
                writer.writerows(rows)
            data = research.dataset(path)
            times, scores, labels = research.probabilities(data, self.model, self.d, self.d+2*research.DAY)
            by_time = {r["time"]:r for r in rows}
            for t,p,label in zip(times,scores,labels):
                online = strategy.choose_signal({"BTCUSDT":[r for r in rows if r["time"]<=t]}, t, config=self.model)
                side = strategy.direction(p,self.model["threshold"])
                self.assertEqual(online, ("BTCUSDT",side) if side else None)
                prices = [by_time.get(t+j*self.m) for j in range(6)]
                if all(prices):
                    first, last = prices[0]["open"],prices[-1]["open"]
                    self.assertEqual(label, (last>first)-(last<first))
                else:
                    self.assertEqual(label,research.UNKNOWN)
            self.assertIn(self.d+66*self.m,times)
            self.assertNotIn(self.d+67*self.m,times)

    def test_probabilities_payout_beijing_reset_and_unobserved_cooldown(self):
        d, m = self.d, self.m
        t = [d,d+m,d+5*m,d+10*m,d+15*m,d+20*m,d+research.DAY]
        labels = [research.UNKNOWN,1,-1,-1,0,1,1]
        metrics = research.simulate((t,[.9]*len(t),labels), d, d+2*research.DAY,.52)
        self.assertEqual([metrics[k] for k in ("opened","wins","losses","ties","unscorable")], [6,2,2,1,1])
        self.assertEqual(metrics["net_u"], -73.50)
        self.assertEqual(metrics["max_drawdown_u"], 500.0)
        self.assertEqual(metrics["max_loss_streak"], 2)

    def test_split_uses_availability_and_excludes_cross_boundary_labels(self):
        end, day = research.END, research.DAY
        t = np.arange(end-10*day, end, self.m, dtype=np.int64)
        data = dict(ts=t, start=int(t[0]), label=np.ones(len(t),dtype=int),
                    x=t[:,None], group=np.zeros(len(t),dtype=int))
        start, validation, holdout, split = research.choose_periods(data)
        self.assertEqual((start,validation,holdout,split), (end-10*day,end-4*day,end-2*day,"short"))
        x, _, _ = research.fit_sample(data, start, validation, 5)
        self.assertLess(int(x[-1,0]) + strategy.COOLDOWN_MS, validation)
        data["ts"] = t[-6*1440:]
        with self.assertRaises(ValueError):
            research.choose_periods(data)


if __name__ == "__main__":
    unittest.main()
