"""Fixed synthetic public traces for the abort-cost diagnostic."""
from decimal import Decimal as D
import unittest
from survival.queue_tape import Quote,Tape,Trade
from survival.queue_study import Asset,CASES,attempt
from survival.orphan import allocation,event,minimum_share,reverse,combine


def asset():
    return Asset("linear","XUSDT","X",D(".0001"),D(".0001"),D(5),D(500),
                 D(".01"),D(".01"),D(5),D(500))


def quote(t=9900-1,b="99",a="100",qb="2",qa="2"):
    return Quote(t,t,D(b),D(qb),D(a),D(qa))


def saved(s,f,side):
    d=attempt(asset(),s,f,10000,CASES[0],side)
    return dict(result=d["result"],gain_bp="",fill_fraction=d.get("fill_fraction",0))


class AbortTests(unittest.TestCase):
    def test_late_partial_reversal(self):
        s=Tape([quote(),quote(13300)],[
            Trade(10200,10200,D(99),D("2.6"),True),
            Trade(13150,13150,D(99),D(".1"),True)])
        f=Tape([quote()],[])
        d,b=event(asset(),10000,s,f,"SPOT",saved(s,f,"SPOT"))
        self.assertEqual(d["condition"],"PARTIAL")
        self.assertEqual(d["late_prints"],1)
        self.assertEqual(d["qty"],.7)
        self.assertEqual(b[0]["unhedged_to_attempt_ms"],3200)
        self.assertEqual(b[0]["result"],"ESTIMATED")
        self.assertEqual(b[2]["result"],"INSUFFICIENT_L1")

    def test_full_reject_on_second_leg(self):
        s=Tape([quote(),quote(10280,qa=".1")],[])
        f=Tape([quote(),quote(10500,a="101")],[Trade(10200,10200,D(100),D(3),False)])
        old=saved(s,f,"HEDGE")
        self.assertEqual(old["result"],"SPOT_THIN")
        d,b=event(asset(),10000,s,f,"HEDGE",old)
        self.assertEqual(d["condition"],"FULL_UNPAIRED")
        self.assertEqual(b[0]["unhedged_to_attempt_ms"],400)
        self.assertAlmostEqual(b[0]["cost"],1.07555)
        self.assertLessEqual(d["pre_share"],1.)

    def test_minimum_and_missing(self):
        x=(asset(),False,D(".02"),D(100))
        self.assertEqual(reverse(*x,None,D(1)),{"result":"QUOTE_GAP"})
        self.assertEqual(reverse(*x,quote(),D(1)),{"result":"LOT_CHECK"})
        self.assertNotIn("cost",reverse(*x,None,D(1)))

    def test_through_print_and_first_eligible_time(self):
        tape=Tape([quote()],[Trade(10100,10100,D(98),D(5),True),Trade(10200,10200,D(98),D(".1"),True)])
        sizes=allocation(tape,10100,D(99),D(1),True,CASES[0])
        self.assertEqual(sizes,(D(".1"),10200,10200,0))

    def test_not_receiving_means_not_priced(self):
        a=dict(method="SPOT",session="roll",condition="FULL_UNPAIRED",entry_change=None,pre_share=1.)
        b=dict(a,stress="now",late_prints=0,unhedged_to_attempt_ms=800,result="QUOTE_GAP")
        x=combine([a],[b],"roll","SPOT","all",None,"now")
        self.assertEqual(x["rejected"],1)
        self.assertIsNone(x["cost_usd"])
        self.assertIsNone(x["weighted_bp"])
        y=combine([a],[b],"roll","SPOT","fifth",D(".2"),"now")
        self.assertEqual(y["retained_decisions"],0)
        self.assertIsNone(y["conditional"])

    def test_rollback_is_also_checked(self):
        self.assertEqual(minimum_share(quote(),quote(qa=".1"),D(1),D(1),False),10)
        self.assertEqual(minimum_share(quote(qb=".1"),quote(),D(1),D(1),True),D("9.99"))
