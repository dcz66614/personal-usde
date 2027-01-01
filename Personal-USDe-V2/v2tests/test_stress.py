import unittest
from survival.stress import (effective_fraction, withdrawal, erosion, forced_case,
                             jump_grid, VERIFIED_SCENARIO)
from survival.margin import linear, inverse, Shock


class Stress(unittest.TestCase):
    def test_blended_credit_and_finite_cap(self):
        levels=[dict(minQty="0",maxQty="1",collateralRatio=".9"),
                dict(minQty="1",maxQty="",collateralRatio=".5")]
        self.assertAlmostEqual(effective_fraction("Bybit",levels,2.),.7)
        self.assertIsNone(effective_fraction("Bybit",levels[:1],1.1))
        self.assertIsNone(effective_fraction("OKX",[],1))
        with self.assertRaises(ValueError):
            effective_fraction("Bybit",levels[::-1],2.)
        with self.assertRaises(ValueError):
            effective_fraction("OKX",[dict(minAmt=0,maxAmt="",discountRate="nan")],1)

    def test_divergence_never_rescued_by_uncredited_spot(self):
        a=linear(Shock(5.,5.,.05),1.55,collateral=.9)
        b=linear(Shock(5.,1.,.05),1.55,collateral=.9)
        self.assertEqual(a,b)
        x=linear(Shock(5.,5.,.05),1.55,collateral=.9,credit=VERIFIED_SCENARIO)
        y=linear(Shock(5.,1.,.05),1.55,collateral=.9,credit=VERIFIED_SCENARIO)
        self.assertTrue(x["above_buffer"])
        self.assertFalse(y["above_floor"])

    def test_sequential_debit(self):
        self.assertIsNone(erosion(.5,.001)["upper_buffer"])
        s=erosion(.05,.01)
        self.assertAlmostEqual(s["coin_debit"],.2)
        self.assertAlmostEqual(s["upper_buffer"],.885/.197)
        self.assertLess(s["at_20x"],0)
        for row in jump_grid():
            self.assertAlmostEqual(row["inverse_wallet"],row["spot"]/row["mark"])
            self.assertGreater(row["inverse_surplus"],0.)

    def test_deleverage_breaks_hedge(self):
        self.assertAlmostEqual(withdrawal(.25,.5,.05)["wallet"],.6)
        for x in (.05,.1,.2,1.,2.,10.):
            self.assertAlmostEqual(withdrawal(.25,0.,x)["wallet"],1.)
            self.assertAlmostEqual(withdrawal(.25,1.,x)["wallet"],x/.25)
        self.assertAlmostEqual(forced_case(2.3,1.)["delta_pnl"],-1.3)
        with self.assertRaises(ValueError):
            withdrawal(.25,1.01,2.)
