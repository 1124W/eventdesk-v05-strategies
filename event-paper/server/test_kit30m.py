"""Parity test against backtest_30m_event_contract.py (pandas/numpy) and ledger execution/cooldown verification."""
from datetime import datetime, timezone
import math
from pathlib import Path
import random
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research" / "event_contract_30m"))

from kit30m_worker import COOLDOWN_MS, MINUTE, evaluate_bar_features, record_minute
from ledger import Ledger


class Kit30mParityAndLedgerTests(unittest.TestCase):
    def test_pure_python_features_and_signals_match_pandas_kit_exactly(self):
        import pandas as pd
        import backtest_30m_event_contract as kit

        rng = random.Random(20261210)
        start_ms = int(datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        n_bars = 3300

        rows_csv = []
        bars_dict = {}
        price = 2500.0
        for i in range(n_bars):
            open_ms = start_ms + i * MINUTE
            # Add occasional sharp shocks so S1 and S3 signals actually trigger
            shock = 0.0
            if i in (3100, 3160, 3220):
                shock = 0.018 if i % 200 == 100 else -0.018
            step = rng.gauss(0.0, 0.0012) + shock
            o = price
            c = max(100.0, o * (1.0 + step))
            hi = max(o, c) * (1.0 + abs(rng.gauss(0.0, 0.0006)))
            lo = min(o, c) * (1.0 - abs(rng.gauss(0.0, 0.0006)))
            price = c
            dt_iso = datetime.fromtimestamp(open_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            rows_csv.append({
                "open_time": open_ms,
                "datetime_utc": dt_iso,
                "open": o,
                "high": hi,
                "low": lo,
                "close": c,
            })
            bars_dict[open_ms] = {
                "open_ms": open_ms,
                "open": o,
                "high": hi,
                "low": lo,
                "close": c,
                "close_text": f"{c:.4f}",
            }

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "eth_1m.csv"
            pd.DataFrame(rows_csv).to_csv(csv_path, index=False)
            df = kit.load_and_prepare(str(csv_path))
            sigs = kit.build_signals(df)

        # Sample multiple timestamps across both 30m boundaries and mid-bucket minutes, Asia & US/Late UTC hours
        for check_idx in (3050, 3060, 3100, 3115, 3160, 3220, 3259, 3270, 3299):
            open_ms = start_ms + check_idx * MINUTE
            dt_idx = pd.to_datetime(rows_csv[check_idx]["datetime_utc"], utc=True)
            # Only pass bars available up to `open_ms` (strictly causal slice!)
            causal_bars = {t: b for t, b in bars_dict.items() if t <= open_ms}
            feat = evaluate_bar_features(causal_bars, open_ms)

            self.assertTrue(feat["ready"], f"idx={check_idx} not ready")
            row_pd = df.loc[dt_idx]
            self.assertAlmostEqual(feat["ret_10m"], float(row_pd["ret_10m"]), places=11)
            self.assertAlmostEqual(feat["z_30m"], float(row_pd["z_30m"]), places=9)
            self.assertAlmostEqual(feat["adx_30m"], float(row_pd["adx_30m"]), places=9)
            self.assertAlmostEqual(feat["bbw_pct"], float(row_pd["bbw_pct"]), places=9)
            self.assertEqual(feat["s1"], int(sigs["S1_震荡极值回归"].loc[dt_idx]))
            self.assertEqual(feat["s1_us"], int(sigs["S1_美盘尾盘过滤"].loc[dt_idx]))
            self.assertEqual(feat["s3_rev"], int(sigs["S3_反向假突破"].loc[dt_idx]))

    def test_cooldown_eth_only_fakeout_dual_resonance_and_settlement(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(str(Path(tmp) / "paper.sqlite"), "pass123")
            slot_0 = int(datetime(2026, 3, 1, 21, 5, tzinfo=timezone.utc).timestamp() * 1000)

            with ledger.connection(write=True) as db:
                db.execute(
                    """UPDATE account
                       SET auto_enabled=1, next_auto_at=?,
                           kit30m_s1_us_enabled=1, kit30m_s1_us_since=?,
                           kit30m_s3_rev_enabled=1, kit30m_s3_rev_since=?,
                           kit30m_s4_enabled=1, kit30m_s4_since=?
                       WHERE id=1""",
                    (slot_0, slot_0, slot_0, slot_0),
                )

            feats_t0 = {
                "BTCUSDT": {
                    "ready": True, "open_ms": slot_0 - MINUTE, "close_ms": slot_0,
                    "close": 90000.0, "close_text": "90000.00", "utc_hour": 21,
                    "ret_10m": 0.004, "ret_30m": 0.02, "z_30m": 2.3, "adx_30m": 18.0, "bbw_pct": 0.12,
                    "s1": -1, "s1_us": -1, "s3_rev": -1,  # Note: s3_rev on BTC must NOT open!
                },
                "ETHUSDT": {
                    "ready": True, "open_ms": slot_0 - MINUTE, "close_ms": slot_0,
                    "close": 2500.0, "close_text": "2500.00", "utc_hour": 21,
                    "ret_10m": 0.004, "ret_30m": 0.022, "z_30m": 2.4, "adx_30m": 17.5, "bbw_pct": 0.11,
                    "s1": -1, "s1_us": -1, "s3_rev": -1,
                },
            }
            out0 = record_minute(ledger, slot_0, feats_t0, clock=lambda: slot_0 + 2000)
            self.assertEqual(out0["kit30m_s1_us:ETHUSDT"], "order")
            self.assertEqual(out0["kit30m_s1_us:BTCUSDT"], "order")
            self.assertEqual(out0["kit30m_s3_rev:ETHUSDT"], "order")
            self.assertNotIn("kit30m_s3_rev:BTCUSDT", out0)
            self.assertEqual(out0["kit30m_s4:ETHUSDT"], "order")
            self.assertEqual(out0["kit30m_s4:BTCUSDT"], "order")

            # 10 minutes later: same signals must be blocked by 30-minute non-overlapping cooldown!
            slot_10 = slot_0 + 10 * MINUTE
            feats_t10 = {
                k: {**v, "open_ms": slot_10 - MINUTE, "close_ms": slot_10}
                for k, v in feats_t0.items()
            }
            out10 = record_minute(ledger, slot_10, feats_t10, clock=lambda: slot_10 + 2000)
            self.assertEqual(out10["kit30m_s1_us:ETHUSDT"], "cooldown")
            self.assertEqual(out10["kit30m_s3_rev:ETHUSDT"], "cooldown")

            # 30 minutes later: orders settle at lower price -> SHORT ("down") wins (+85%)!
            slot_30 = slot_0 + COOLDOWN_MS
            feats_t30 = {
                "BTCUSDT": {
                    **feats_t0["BTCUSDT"], "open_ms": slot_30 - MINUTE, "close_ms": slot_30,
                    "close": 89500.0, "close_text": "89500.00", "s1": 0, "s1_us": 0, "s3_rev": 0,
                },
                "ETHUSDT": {
                    **feats_t0["ETHUSDT"], "open_ms": slot_30 - MINUTE, "close_ms": slot_30,
                    "close": 2480.0, "close_text": "2480.00", "s1": 0, "s1_us": 0, "s3_rev": 0,
                },
            }
            record_minute(ledger, slot_30, feats_t30, clock=lambda: slot_30 + 2000)
            hist = ledger.order_page("history", 1, 20)
            self.assertEqual(hist["total"], 5)
            self.assertTrue(all(item["status"] == "win" for item in hist["items"]))


if __name__ == "__main__":
    unittest.main()
