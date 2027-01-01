"""Behavioral checks for partial and unmatched pairs, with synthetic input only."""
from types import SimpleNamespace
from unittest import TestCase
from muse_watch.account import compare_pair
from muse_watch.account_views import View
from muse_watch.account_risk import summarize,two_legs

T=1798260000000


def v(spot=1.,units=1.,debt=0):
    a=View("Example","USDT")
    if spot is not None:
        a.balance("ABC","LOCAL",spot,debt=debt)
    if units:
        a.position("ABCUSDT","ABC","linear","short",units,1,1,5,1,5,"cross")
    return a


class LegBreak(TestCase):
    def report(self,after,before=None):
        return summarize(after,T,before or v(),origin="SIMULATED")

    def check(self,after,flag):
        r=self.report(after)
        self.assertEqual(r["state"],"URGENT")
        self.assertIn(flag,{x["code"] for x in r["warnings"]})
        self.assertIsNone(r["coins"]["ABC"]["margin_credit"])
        return r["coins"]["ABC"]["directional_shock"]

    def test_coin_sold_short_stuck(self):
        z=self.check(v(0),"SPOT_GONE_SHORT_REMAINS")
        self.assertEqual(z["direction"],"NET_SHORT")
        self.assertEqual(z["if_doubles"],-1.)
        self.assertEqual(z["if_down_50pct"],.5)

    def test_partial_at_threshold(self):
        z=self.check(v(.97),"SPOT_REDUCED_CHECK_REMAINING_SHORT")
        self.assertAlmostEqual(z["residual_fraction"],-.03)

    def test_coin_cannot_be_read(self):
        z=self.check(v(None),"PREVIOUS_SPOT_NOW_UNKNOWN")
        self.assertIsNone(z["if_doubles"])
        self.assertEqual(z["direction"],"UNKNOWN")

    def test_short_covered_first(self):
        z=self.check(v(1.,0),"SPOT_WITHOUT_OBSERVED_SHORT")
        self.assertEqual(z["ruler"],"PREVIOUS_SHORT_PRINCIPAL")
        self.assertEqual(z["if_down_50pct"],-.5)
        self.assertEqual(z["direction"],"NET_LONG")

    def test_partial_both(self):
        r=self.report(v(.5,.5))
        self.assertNotIn("SPOT_REDUCED_CHECK_REMAINING_SHORT",{x["code"] for x in r["warnings"]})
        self.assertEqual(r["coins"]["ABC"]["directional_shock"]["direction"],"MATCHED_UNITS")

    def test_impairment_or_no_scale(self):
        self.assertEqual(self.report(v(debt=3))["coins"]["ABC"]["directional_shock"]["direction"],"UNKNOWN")
        self.assertIsNone(two_legs(1.,0.,0.)["if_down_50pct"])

    def test_cross_venue_one_leg(self):
        a=SimpleNamespace(venue="A",last=v(1,0),gap=False)
        b=SimpleNamespace(venue="B",last=v(None,0),gap=False)
        self.assertEqual(compare_pair("ABC",a,b,100)["issue"],"EXTERNAL_SPOT_NO_VISIBLE_SHORT")
        b.last=v(None,2.)
        r=compare_pair("ABC",a,b,100)
        self.assertEqual(r["external_margin_credit"],0)
        self.assertEqual(r["directional_shock"]["if_doubles"],-.5)
