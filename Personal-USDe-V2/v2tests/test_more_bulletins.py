import unittest
from survival.more_bulletins import chained, blocks
from survival.common import START,DAY,timestamp,read,ROOT


class Notices(unittest.TestCase):
    def test_no_lookahead(self):
        base=read(ROOT/"v2evidence/binance_bulletins.json")
        trial=read(ROOT/"v2evidence/binance_expansion.json")
        stages=list(chained(base,trial))
        self.assertEqual([len(z) for z in stages],[16,18,21,24])
        i=(timestamp("2024-08-28")-START)//DAY
        frozen=blocks(stages[1],2)
        self.assertNotIn("MATIC",frozen[i+2])
        review=blocks(stages[2],2)
        self.assertNotIn("MATIC",review[i+1])
        self.assertIn("MATIC",review[i+2])
        self.assertIn("KLAY",review[-1])

    def test_fail(self):
        for x in ([],[[]],[[],[],[],[],[]]):
            with self.assertRaises(ValueError):
                list(chained([],x))
