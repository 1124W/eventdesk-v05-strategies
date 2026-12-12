"""Regression checks for horizon-specific expiry and the shared portfolio cap."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import pandas as pd
from backtest import Window, future_prices
from suite_backtest import CUT, joint_backtest


class SuiteTests(unittest.TestCase):
    def test_30_minute_endpoint_and_reuse_of_settled_slots(self):
        times = pd.date_range(CUT, periods=65, freq='min')
        frame = pd.DataFrame({'close':np.arange(65, dtype=float)+100}, index=times)
        w = Window(frame, np.ones(len(frame)), CUT, CUT+pd.Timedelta(days=1), 30)
        opened,_,won,_ = w.execute(np.array([-.1]),np.array([.9]))
        np.testing.assert_array_equal(opened,[0,1,2,3,4,30,31,32,33,34])
        self.assertTrue(won.all())
        self.assertEqual(future_prices(frame.close,pd.Timedelta(minutes=30))[0],130)

    def test_joint_accounts_dispatch_in_fixed_order_and_reuse_capacity(self):
        lanes = ['BTCUSDT-10','BTCUSDT-30','ETHUSDT-10','ETHUSDT-30']
        frames=[]
        for lane in lanes:
            horizon = int(lane.split('-')[1])
            entries=pd.DatetimeIndex([CUT,CUT+pd.Timedelta(minutes=1),CUT+pd.Timedelta(minutes=10)])
            frames.append(pd.DataFrame(dict(lane=lane,entry_time=entries,expiry_time=entries+pd.Timedelta(minutes=horizon),
                win=[True,False,True],tie=False,direction='UP',net_pnl=[.8 if horizon==10 else .85,-1.,.8 if horizon==10 else .85])))
        with TemporaryDirectory() as directory:
            result=joint_backtest(frames,lanes,Path(directory))
            trades=pd.read_csv(Path(directory)/'joint_trades.csv')
        self.assertEqual(result['holdout']['trades'],7)
        self.assertEqual(result['holdout']['skipped_cap'],5)
        self.assertEqual(result['by_lane'],dict(zip(lanes,[3,2,1,1])))
        self.assertAlmostEqual(result['holdout']['net_pnl_stakes'],3.95)
        self.assertEqual(result['curve'][0]['trades'],7)
        self.assertEqual(result['curve'][-1]['equity'],3.95)
        self.assertEqual(len(trades),7)


if __name__ == '__main__':
    unittest.main()
