import unittest
from survival.failure import observe,attempt
from survival.common import START

F=dict(pos_open=1.,spot_open=1.,carried_debit=0.,credited_per_qty=0.,mm=.05,close_fee=.001,
       collateral_per_qty=1.55)
FEES=(.0005,.001,.00055)


def candle(i,x,hi,z,rate=0):
    o=(x,hi,min(x,z),z)
    return (START+60000*i,o,o,(*o,5000),rate)


class FailureTests(unittest.TestCase):
    def test_direct_gap_no_rescue(self):
        x=[candle(0,1,4,1.8)]
        a=observe(x,F)
        self.assertEqual(a["breach"],0)
        self.assertEqual(attempt(a,x,F,"rise10",0,FEES)["state"],"TOO_LATE_OR_AMBIGUOUS")

    def test_action_before_breach(self):
        x=[candle(0,1,1.2,1.2),candle(1,1.2,1.22,1.2),candle(2,1.2,3,1.)]
        a=observe(x,F)
        self.assertEqual(a["breach"],2)
        r=attempt(a,x,F,"rise10",0,FEES)
        self.assertEqual(r["state"],"TIME_AVAILABLE_NOT_A_FILL")
        self.assertEqual(r["minutes_before_high_bar"],1)
        self.assertLess(r["net_per_face"],0)
        self.assertEqual(attempt(a,x,F,"rise10",1,FEES)["state"],"TOO_LATE_OR_AMBIGUOUS")
        self.assertEqual(attempt(a,x,F,"rise30",0,FEES)["state"],"NO_ALERT")

    def test_only_charges_already_assessed(self):
        x=[candle(0,1,2.42,1),candle(1,1,2.42,1,-.01)]
        a=observe(x,F)
        self.assertEqual(a["breach"],1)
        self.assertIsNone(observe(x,dict(F,credited_per_qty=.02),True)["breach"])
        self.assertEqual(observe(x,dict(F,credited_per_qty=.02),False)["breach"],1)
