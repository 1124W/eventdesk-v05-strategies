import math
import statistics
import unittest
from dataclasses import replace

from resonance import Events, Fill, MINUTE, Params, event_direction


FAST = Params(BollLen=3, CciLen=3, MacdFast=2, MacdSlow=4, MacdSignal=2, MaShort=3, MaLong=5)


def close_bar(engine, index, close):
    return engine.on_close(index * MINUTE, close, close + 1, close - 1, close)


class ResonanceTests(unittest.TestCase):
    def test_indicators_match_independent_reference(self):
        engine = Events(FAST)
        typical = []
        closes = [100, 97, 102, 104, 93, 95, 109, 105]
        fast = slow = closes[0]
        dea = 0
        for i, c in enumerate(closes):
            high, low = c + (i % 4) + 1, c - 1
            v = engine.on_close(i * MINUTE, c, high, low, c)
            typical.append((high + low + c) / 3)
            fast = (2 * c + (FAST.MacdFast - 1) * fast) / (FAST.MacdFast + 1)
            slow = (2 * c + (FAST.MacdSlow - 1) * slow) / (FAST.MacdSlow + 1)
            dif = fast - slow
            dea = (2 * dif + (FAST.MacdSignal - 1) * dea) / (FAST.MacdSignal + 1)
            self.assertAlmostEqual(v.DIF, dif)
            self.assertAlmostEqual(v.DEA, dea)
            self.assertEqual(v.ready, i + 1 >= FAST.warmup)
            if i < 2:
                self.assertEqual(v.CCI, 0)
                self.assertTrue(math.isnan(v.Mid))
                continue
            prices = closes[i-2:i+1]
            mid, std = statistics.mean(prices), statistics.pstdev(prices)
            tps = typical[-3:]
            tp_mean = statistics.mean(tps)
            md = statistics.mean(abs(tp - tp_mean) for tp in tps)
            self.assertAlmostEqual(v.CCI, (tps[-1] - tp_mean) / (0.015 * md))
            for actual, expected in ((v.MaS, mid), (v.Mid, mid), (v.Std, std),
                                     (v.Upper, mid + FAST.BollK * std), (v.Lower, mid - FAST.BollK * std)):
                self.assertAlmostEqual(actual, expected)
            if i >= FAST.MaLong - 1:
                self.assertAlmostEqual(v.MaL, statistics.mean(closes[i+1-FAST.MaLong:i+1]))

    def test_constant_decimal_prices_and_default_warmup(self):
        engine = Events()
        c = 99999.123456
        for i in range(61):
            v = engine.on_close(i * MINUTE, c, c, c, c)
            self.assertEqual(v.ready, i >= 60)
            self.assertEqual(v.CCI, 0)
            self.assertFalse(v.golden_cross or v.death_cross)
        self.assertEqual((v.Mid, v.Std, v.Upper, v.Lower, v.MaS, v.MaL), (c, 0, c, c, c, c))

    def test_confirmed_cross_at_previous_close_and_directions(self):
        for sign, side, flag in ((1, "up", "EnableLong"), (-1, "down", "EnableShort")):
            prices = [100] * 8 + [100 + sign * 4]
            bars = [[i * MINUTE, c, c + 1, c - 1, c, 0] for i, c in enumerate(prices)]
            decision = len(bars) * MINUTE
            self.assertEqual(event_direction(bars, decision, FAST), side)
            mapped = [dict(zip(("open_time", "open", "high", "low", "close"), b)) for b in bars]
            self.assertEqual(event_direction(mapped, decision, FAST), side)
            self.assertIsNone(event_direction(bars[:-1], decision - MINUTE, FAST))
            self.assertIsNone(event_direction(bars, decision, replace(FAST, **{flag: False})))
            self.assertIsNone(event_direction(bars, decision + MINUTE, FAST))
            self.assertIsNone(event_direction(bars, decision, FAST, blocked_at_open=True))
            with self.assertRaises(ValueError):
                event_direction(bars, decision - MINUTE, FAST)

    def test_exits_require_confirmed_opposite_cross_and_never_reverse_same_open(self):
        for sign, first_action, last_action in ((1, "open_long", "close_long"), (-1, "open_short", "close_short")):
            engine = Events(replace(FAST, Lots=2))
            closes = [100] * 8 + [100 + sign * x for x in (4, 4, 5, 6, 7, 11, 4, 3)]
            fills = []
            for i, c in enumerate(closes):
                v = close_bar(engine, i, c)
                if i == 14:
                    self.assertTrue(v.close_long if sign == 1 else v.close_short)
                    self.assertFalse(v.death_cross if sign == 1 else v.golden_cross)
                open_ms = (i + 1) * MINUTE
                fill = engine.on_open(open_ms, c + 0.5)
                if fill:
                    fills.append(fill)
                self.assertIsNone(engine.on_open(open_ms, c + .8))
            self.assertEqual(fills, [Fill(9 * MINUTE, first_action, closes[8] + .5, 2),
                                     Fill(16 * MINUTE, last_action, closes[15] + .5, 2)])
            self.assertEqual(engine.position, "flat")

    def test_skip_untradable_at_open_and_do_not_chase(self):
        engine = Events(FAST)
        for i, c in enumerate([100] * 8 + [104]):
            close_bar(engine, i, c)
        self.assertEqual(engine.event_direction(9 * MINUTE), "up")
        self.assertIsNone(engine.on_open(9 * MINUTE, 104, blocked_at_open=True))
        self.assertIsNone(engine.on_open(9 * MINUTE, 104.1))
        self.assertEqual(engine.position, "flat")
        v = close_bar(engine, 9, 106)
        self.assertFalse(v.golden_cross)
        self.assertIsNone(engine.event_direction(10 * MINUTE))

    def test_dedup_corruption_and_gap_rewarm(self):
        engine = Events(FAST)
        for i, c in enumerate([100] * 8 + [104]):
            last = close_bar(engine, i, c)
        self.assertIs(close_bar(engine, 8, 104), last)
        for stamp, o, h, l, c in ((8*MINUTE,104,109,103,104), (7*MINUTE,104,105,103,104),
                                  (9*MINUTE,100,100,100,102), (9*MINUTE,100,102,float("nan"),101)):
            with self.assertRaises(ValueError):
                engine.on_close(stamp,o,h,l,c)
        self.assertEqual(engine.event_direction(9 * MINUTE), "up")
        v = close_bar(engine, 10, 101)
        self.assertFalse(v.ready)
        self.assertEqual((v.CCI, v.DIF, v.DEA), (0,0,0))
        self.assertIsNone(engine.event_direction(11 * MINUTE))

    def test_parameter_validation(self):
        for changes in ({"BollLen":0}, {"CciLen":1.5}, {"BollK":float("nan")}, {"MacdFast":26},
                        {"MaShort":60}, {"EnableShort":"false"}, {"Lots":0}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                Params(**changes)

    def test_decimal_price_cross_at_known_binance_eth_boundary(self):
        # 冻结的 ETHUSDT 现货分钟收盘价，末根时间 1781098440000。倒数第二根
        # 的 20 均线与 60 均线在十进制报价下严格相等，末根才首次上穿。
        closes = [
            1636.67, 1635.81, 1640.7, 1640.0, 1641.37, 1640.39, 1638.15, 1639.13, 1637.76, 1638.35,
            1639.42, 1638.45, 1640.26, 1639.37, 1641.02, 1641.34, 1640.09, 1638.14, 1637.3, 1638.19,
            1636.26, 1636.64, 1638.32, 1638.1, 1636.93, 1635.4, 1636.41, 1633.67, 1633.68, 1633.86,
            1635.03, 1635.1, 1635.59, 1635.47, 1635.54, 1635.75, 1634.06, 1634.36, 1635.23, 1635.17,
            1634.16, 1633.9, 1633.88, 1632.82, 1634.02, 1635.09, 1635.13, 1637.38, 1636.42, 1637.09,
            1637.48, 1635.91, 1634.71, 1637.68, 1637.2, 1637.14, 1643.12, 1644.66, 1644.47, 1643.98,
            1646.74,
        ]
        engine = Events()
        for i, c in enumerate(closes):
            v = engine.on_close(1781094840000 + i * MINUTE, c, c, c, c)
        self.assertTrue(v.golden_cross)
        self.assertFalse(v.death_cross)

        # 两个显示均值均舍入为 1.0，十进制短均线仍有真实上穿，不可一概视为相等。
        engine = Events(replace(FAST, MaShort=2, MaLong=4, MacdSlow=3, MacdSignal=1))
        for i,c in enumerate([1.0]*4 + [1.0000000000000002]):
            v = engine.on_close(i*MINUTE, c, c, c, c)
        self.assertEqual(v.MaS, v.MaL)
        self.assertTrue(v.golden_cross)


if __name__ == "__main__":
    unittest.main()
