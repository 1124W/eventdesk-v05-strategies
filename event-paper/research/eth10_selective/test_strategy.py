"""Boundary regressions plus an opt-in synthetic run of the full five-seed pipeline."""
import sys
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np
import pandas as pd

import backtest as bt
from features import BUCKETS, FEATURES, RATIOS, SYMBOLS, make_panel
from prepare import aggregate_flow


def synthetic_market(days):
    rng = np.random.default_rng(704)
    t = pd.date_range("2024-01-01", periods=days*1440, freq="min", tz="UTC")
    n = len(t)
    bars, metrics = {}, {}
    for base, sym in zip((35_000, 2_000), SYMBOLS):
        close = base * np.exp(np.cumsum(rng.normal(0, 0.0007, n)))
        opening = np.r_[base, close[:-1]]
        high = np.maximum(opening, close) * (1+rng.uniform(0,0.0005,n))
        low = np.minimum(opening, close) * (1-rng.uniform(0,0.0005,n))
        q = rng.lognormal(14, 0.6, n)
        b = pd.DataFrame({"open": opening, "high": high, "low": low, "close": close,
                          "quote": q, "count": rng.integers(100, 4000, n),
                          "taker_quote": q*rng.beta(3,3,n)}, index=t)
        for bucket in BUCKETS:
            gross = q * rng.uniform(0.1,1,n)
            b[f"gross_{bucket}"] = gross
            b[f"net_{bucket}"] = gross * rng.uniform(-1,1,n)
        bars[sym] = b
        metrics[sym] = pd.DataFrame(rng.lognormal(0,0.25,(len(t[::5]),len(RATIOS))),
                                    index=t[::5], columns=RATIOS)
    return bars, metrics


class Invariants(unittest.TestCase):
    def test_exact_clock_expiry_and_tie_losses(self):
        t = pd.date_range("2024-01-01", periods=26, freq="min", tz="UTC").delete(12)
        close = pd.Series(np.full(len(t), 10.), index=t)
        self.assertTrue(np.isnan(bt.future_prices(close)[2]))
        scores = np.resize([0.1, 0.9, 0.5], len(t))
        scores[2] = 0.9
        w = bt.Window(close.to_frame("close"), scores, t[0], t[0]+pd.Timedelta(days=1))
        idx, up, win, counts = w.execute(np.array([0.1]), np.array([0.9]))
        self.assertTrue(up.any() and (~up).any())
        self.assertFalse(win.any())
        self.assertTrue(set(idx).isdisjoint(set(np.flatnonzero(scores == 0.5))))
        self.assertEqual(counts["raw_signals"], len(idx)+sum(v for k,v in counts.items() if k != "raw_signals"))
        self.assertGreater(counts["skipped_missing_expiry"], 0)
        with patch.object(w, "thresholds", return_value=(np.array([[0.1]]), np.array([[0.9]]))):
            trades, daily, stats = bt.evaluate(w, 14, 0.003, payout=0.8, cost=0.01)
        self.assertTrue(trades.tie.all())
        self.assertEqual(stats["ties"], len(trades))
        self.assertAlmostEqual(stats["max_drawdown_stakes"], len(trades)*1.01)
        self.assertAlmostEqual(daily.pnl_by_entry_day.sum(), -len(trades)*1.01)

    def test_capacity_released_at_expiry(self):
        t = pd.date_range("2024-01-01", periods=25, freq="min", tz="UTC")
        prices = pd.DataFrame({"close": 100+np.arange(25)}, index=t)
        w = bt.Window(prices,np.full(25,0.9),t[0],t[0]+pd.Timedelta(days=1))
        idx, _, wins, audit = w.execute(np.array([0.1]), np.array([0.9]))
        self.assertEqual(idx.tolist(), [0,1,2,3,4,10,11,12,13,14])
        self.assertTrue(wins.all())
        self.assertEqual(audit["skipped_cap"],5)

    def test_previous_calendar_days_only(self):
        t = pd.date_range("2024-01-01", periods=12*1440, freq="min", tz="UTC")
        p = np.linspace(0.01,0.95,len(t))
        prices = pd.DataFrame({"close": 100}, index=t)
        w = bt.Window(prices,p,t[0],t[0]+pd.Timedelta(days=12))
        low, high = w.thresholds(14, [0.01])
        self.assertTrue(np.isnan(high[:10]).all())
        np.testing.assert_allclose([low[10,0],high[10,0]], np.quantile(p[:14400],[0.01,0.99]))
        w.score[14400:] = 0.95
        self.assertEqual(w.thresholds(14,[0.01])[1][10,0], high[10,0])
        flat = bt.Window(prices,np.ones(len(t)),t[0],t[0]+pd.Timedelta(days=12))
        self.assertTrue(np.isnan(flat.thresholds(14,[0.01])[0]).all())
        sparse = prices.iloc[::20]
        s = bt.Window(sparse,p[::20],t[0],t[0]+pd.Timedelta(days=12))
        self.assertTrue(np.isnan(s.thresholds(14,[0.01])[1]).all())

    def test_selection_and_infeasible(self):
        grid = pd.DataFrame({"lookback":[28,14,14,14], "alpha":[0.002,0.003,0.004,0.005],
                             "wr":[0.6,0.6,0.63,0.6], "trades_per_day":[11.1,11.1,9.8,11.7],
                             "in_band":[True,True,False,True]})
        self.assertEqual(bt.select_rule(grid).alpha,0.003)
        self.assertIsNone(bt.select_rule(grid.assign(in_band=False)))

    def test_asof_boundary_and_causal_features(self):
        bars, metrics = synthetic_market(2)
        panel = make_panel(bars,metrics)
        cut = bars["ETHUSDT"].index[1500]
        for symbol in SYMBOLS:
            metrics[symbol].loc[cut:, RATIOS[0]] *= 3
            bars[symbol].loc[bars[symbol].index>cut, "close"] *= 1.1
        revised = make_panel(bars,metrics)
        pd.testing.assert_frame_equal(panel.loc[panel.ts<=cut],revised.loc[revised.ts<=cut])
        self.assertFalse(panel.loc[panel.ts==cut+pd.Timedelta(minutes=1), "d2_z_"+RATIOS[0]].equals(
            revised.loc[revised.ts==cut+pd.Timedelta(minutes=1), "d2_z_"+RATIOS[0]]))
        self.assertEqual(len(set(FEATURES)),75)

    def test_purge_precedes_training(self):
        t = pd.date_range("2024-01-01",periods=60,freq="min",tz="UTC")
        cut = t[35]
        base = pd.DataFrame(1.0,index=t,columns=FEATURES)
        base["close"] = 10 + (np.arange(60)%13)
        assets = {s:base.copy() for s in SYMBOLS}
        captured = []

        def fit(params, data, num_boost_round):
            self.assertEqual(num_boost_round,600)
            captured.append(data.label.copy())
            class Predictor:
                def predict(self,x,**kwargs):
                    return np.full(len(x),0.5)
            return Predictor()

        with patch.object(bt.lgb,"train",side_effect=fit):
            _, counts = bt.fit_scores(assets,cut,1)
            for a in assets.values():
                a.loc[cut:,"close"] = 500
            bt.fit_scores(assets,cut,1)
        self.assertEqual(counts,{s:25 for s in SYMBOLS})
        self.assertEqual(len(captured),10)
        np.testing.assert_array_equal(captured[0],captured[-1])

    def test_raw_flow_buckets_and_direction(self):
        day=bt.utc_day("2023-09-01")
        m=day.value//1_000_000
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"trades.zip"
            with ZipFile(path,"w") as z:
                z.writestr("rows.csv","price,quantity,transact_time,is_buyer_maker\n"
                           f"100,1,{m+1000},false\n100,100,{m+50000},true\n100,1000,{m+59999},false\n")
            f=aggregate_flow(path,day)
        self.assertEqual(f.index[0],day+pd.Timedelta(minutes=1))
        self.assertEqual(f.iloc[0].net_all,90_100)
        self.assertEqual(f.iloc[0].net_late,90_000)
        self.assertEqual(f.iloc[0].net_medium,-10_000)
        self.assertEqual(f.iloc[0].net_large,100_000)


def smoke():
    """Check the normal entry point with synthetic input; no market-performance estimate."""
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        panel = base/"synthetic.parquet"
        make_panel(*synthetic_market(103)).to_parquet(panel,index=False)
        start = bt.utc_day("2024-01-01")
        cut, end = start+pd.Timedelta(days=75), start+pd.Timedelta(days=103)
        saved, report = bt.run(panel,start,cut,end,base/"runs",jobs=4)
        assert report["status"]=="EVALUATED", report
        trades = pd.read_csv(saved/"trades.csv",parse_dates=["entry_time","expiry_time"])
        daily = pd.read_csv(saved/"daily.csv")
        grid = pd.read_csv(saved/"training_grid.csv")
        assert len(grid)==28 and 10.2 <= report["rule"]["training_trades_per_day"] <= 12
        assert len(daily)==28 and daily.trades.iloc[:10].sum()==0
        assert daily.trades.sum()==len(trades)==report["holdout"]["trades"] and len(trades)>0
        assert (trades.expiry_time-trades.entry_time).eq(bt.HORIZON).all()
        assert trades.entry_time.min()>=cut+pd.Timedelta(days=10) and trades.expiry_time.max()<end
        move=trades.expiry_price-trades.entry_price
        expected=np.where(trades.direction=="UP",move>0,move<0)
        np.testing.assert_array_equal(trades.win,expected)
        np.testing.assert_allclose(trades.net_pnl,np.where(expected,0.8,-1))
        assert np.isclose(trades.net_pnl.sum(),report["holdout"]["net_pnl_stakes"])
        pending=deque()
        for entry,expiry in zip(trades.entry_time,trades.expiry_time):
            while pending and pending[0]<=entry:
                pending.popleft()
            assert len(pending)<5
            pending.append(expiry)
        print(f"SYNTHETIC SMOKE PASS: pooled training {report['training_rows']}; "
              f"28 candidate rules; {len(daily)} holdout days; {len(trades)} ledger rows verified.")


if __name__=="__main__":
    if sys.argv[1:]==["--smoke"]:
        smoke()
    else:
        unittest.main()
