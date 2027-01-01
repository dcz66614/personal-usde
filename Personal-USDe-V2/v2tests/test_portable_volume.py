import unittest
from survival.panel import aggregate
from survival.common import START,DAY


class VolumeTests(unittest.TestCase):
    def test_largest_first_preserves_small_prints(self):
        prices=[2**53,1,1,2]
        step=DAY//4
        for amounts in (prices,prices[::-1]):
            bars=[[START+i*step,1.,2.,1.,1.,str(v)] for i,v in enumerate(amounts)]
            result=aggregate(0,bars,bars,bars,[],step,"Bybit","linear")
            self.assertEqual(result.volume,2**53+4)
            self.assertFalse(result.funding_ok)
