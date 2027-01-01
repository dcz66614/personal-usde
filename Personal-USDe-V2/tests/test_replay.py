import unittest
from collections import Counter
from decimal import Decimal as D
from lab.public import BASKET, VENUES
from lab.replay import replay


class TapeReplay(unittest.TestCase):
    def test_counterfactual(self):
        r = replay()
        self.assertFalse(r["signal"])
        self.assertEqual(r["ledger"]["state"],"FLAT")
        self.assertEqual(r["ledger"]["delta"],0)
        self.assertGreater(r["ledger"]["fees"],0)
        self.assertFalse(r["funding_included"])
        self.assertEqual(r["no_fill_pnl"],0)

    def test_protected(self):
        for kw in (dict(retained=D(0)),dict(move_bp=15),dict(delay=250)):
            r = replay(**kw)["ledger"]
            self.assertNotEqual(r["state"],"FLAT")
            self.assertGreater(r["delta"],0)
            self.assertIsNone(r["net"])

    def test_full_matrix(self):
        cases = Counter()
        for v in VENUES:
            for c in BASKET:
                for n in (50,200,500,2000):
                    if (v,c,n)==("Binance","BTC",50):
                        with self.assertRaisesRegex(ValueError,"below lot or notional minimum"):
                            replay(v,c,n)
                        cases["MINIMUM"]+=1
                        continue
                    r = replay(v,c,n)["ledger"]
                    cases[r["state"]]+=1
                    if r["state"]=="FLAT":
                        self.assertEqual(r["delta"],0)
                        self.assertEqual(r["spot"],0)
                        self.assertEqual(r["short"],0)
                    else:
                        self.assertIsNone(r["net"])
        self.assertEqual(sum(cases.values()),96)
        self.assertEqual(cases["MINIMUM"],1)
