import math
import unittest

from meeting_signal import MIN_BARS, MINUTE, classify, predict


class MeetingSignalTests(unittest.TestCase):
    def setUp(self):
        self.boundary = 2_000_000_040_000
        first = self.boundary - MIN_BARS * MINUTE
        self.bars = []
        previous_close = 5000
        for i in range(MIN_BARS):
            close = 5000 + 20 * math.sin(i/19) + .01*i
            self.bars.append([first+i*MINUTE, previous_close, max(previous_close,close)+1,
                              min(previous_close,close)-1, close, 100+i%11])
            previous_close = close

    def test_only_a_new_single_direction_crossing_is_actionable(self):
        self.assertEqual(classify(.60,.59,.61,.60), (1,"up_cross"))
        self.assertEqual(classify(.59,.60,.60,.61), (-1,"down_cross"))
        self.assertEqual(classify(.61,.58,.62,.59), (0,"no_cross"))
        self.assertEqual(classify(.59,.59,.60,.60), (0,"no_cross"))
        self.assertEqual(classify(.59,.59,.61,.61), (0,"collision"))

    def test_incomplete_or_noncausal_windows_are_rejected(self):
        for bars in (self.bars[1:], self.bars[:-1]+[self.bars[-2]],
                     self.bars[1:]+[[self.boundary,*self.bars[-1][1:]]]):
            with self.assertRaises(ValueError):
                predict(bars,self.boundary)
        with self.assertRaises(ValueError):
            predict(self.bars,self.boundary+MINUTE)
        with self.assertRaises(ValueError):
            predict(self.bars,self.boundary+1)
        damaged=[*self.bars[:-1],[*self.bars[-1][:5],float("nan")]]
        with self.assertRaises(ValueError):
            predict(damaged,self.boundary)
        middle = MIN_BARS // 2
        damaged=[*self.bars[:middle],self.bars[middle+1],*self.bars[middle+1:]]
        with self.assertRaises(ValueError):
            predict(damaged,self.boundary)

    def test_model_uses_same_scores_for_dictionary_and_exchange_arrays(self):
        raw=[[*r, r[0]+MINUTE-1, "0"] for r in self.bars]
        mapped=[dict(zip(("time","open","high","low","close","volume"),r)) for r in self.bars]
        a=predict(raw,self.boundary)
        self.assertEqual(a,predict(mapped,self.boundary))
        self.assertEqual(a["decision_ms"],self.boundary)
        self.assertTrue(0 < a["up_score"] < 1 and 0 < a["down_score"] < 1)


if __name__ == "__main__":
    unittest.main()
