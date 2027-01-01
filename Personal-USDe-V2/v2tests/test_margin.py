import math
import random
import unittest

from survival.margin import (Tier, Shock, Credit, tiers, tier_at, cash_fraction, linear,
    linear_boundary, inverse_boundary, inverse, consistent_reference,
    bybit_isolated_short, inverse_path, funding_cash, evidence)


class MarginTests(unittest.TestCase):
    def setUp(self):
        self.book=(Tier(3,.005),Tier(10,.01,.015))

    def test_short_equations_and_partial_tiers(self):
        a=bybit_isolated_short("linear",50000,.1,1,self.book[0])
        self.assertAlmostEqual(a,100000/1.005)
        self.assertAlmostEqual(bybit_isolated_short("inverse",50000,5000,2,self.book[0]),99500)
        self.assertIsNone(bybit_isolated_short("inverse",50000,5000,1,self.book[0]))
        self.assertIsNone(bybit_isolated_short("inverse",50000,5000,2,self.book[0],extra=.1))
        self.assertEqual(consistent_reference("linear",50000,.1,2,self.book)["state"],"UNRESOLVED_TIER")
        self.assertEqual(consistent_reference("inverse",50000,5000,1,self.book)["state"],
                         "NO_FINITE_ROOT_IN_IDEAL_MODEL")
        self.assertEqual(consistent_reference("linear",50,2,1,[])["state"],"MISSING_TABLE")

    def test_tier_boundary_and_no_forecast(self):
        self.assertEqual(tier_at(self.book,3),self.book[0])
        self.assertEqual(tier_at(self.book,3.01),self.book[1])
        self.assertIsNone(tier_at(self.book,11))
        r=dict(riskLimitValue="1",maintenanceMargin=".01")
        with self.assertRaises(ValueError):
            tiers([r,r])
        with self.assertRaises(ValueError):
            tiers([r,dict(riskLimitValue="2",maintenanceMargin=".001")])

    def test_linear_balance_identity_random_shocks(self):
        rng=random.Random(31)
        for i in range(250):
            r=rng.uniform(1.5,30.)
            sh=Shock(r,.9*r,rng.uniform(.005,.10),rng.uniform(1,3),rng.uniform(.001,.02))
            req=linear(sh,0)["required_posted"]
            self.assertAlmostEqual(linear(sh,req)["buffer_surplus"],0.,places=10)
            self.assertAlmostEqual(linear_boundary(req,sh.mm,sh.coverage,sh.close),r)
            self.assertLess(cash_fraction(req)*(1+req),.9)

    def test_funded_inverse_identity_and_basis_loss(self):
        for x in (.0005,.01,.3,1.,3.,11.,50.,1e7):
            out=inverse(Shock(x,x))
            self.assertAlmostEqual(out["mark_value"],1.)
            self.assertAlmostEqual(out["spot_value"],1.)
            self.assertTrue(out["above_buffer"])
        self.assertAlmostEqual(inverse(Shock(5.,1.05))["spot_value"],.21)
        self.assertIsNone(inverse_boundary())

    def test_inverse_extreme_low_payments(self):
        self.assertAlmostEqual(funding_cash("inverse",100,5,-.01),-.2)
        self.assertAlmostEqual(funding_cash("linear",1,5,-.01),-.05)
        self.assertAlmostEqual(inverse_boundary(coin_debit=.2),4.625)
        self.assertFalse(inverse(Shock(5,5),coin_debit=.2)["above_floor"])
        self.assertAlmostEqual(inverse_boundary(coin_debit=.01),92.5)
        self.assertTrue(inverse(Shock(100.,100.),posted=1.02,coin_debit=.01)["above_buffer"])
        self.assertFalse(inverse(Shock(100.,100.),recognized=.9)["above_floor"])

    def test_path_breach_at_peak_not_close(self):
        a=inverse_path(100,100,1,[(1,5,5,-.01),(2,5e2,500,0),(3,100,100,0)],(Tier(100,.03),))
        self.assertEqual(a["state"],"STRESS_FLOOR_BREACH")
        self.assertEqual(a["time"],2)
        self.assertAlmostEqual(a["path"][0]["available_coin"],.8)
        b=inverse_path(100,100,1,[(1,5,5,-.01)],(Tier(100,.03),),reserve_floor=0)
        self.assertEqual(b["state"],"COIN_RESERVE_LOW")

    def test_unknown_tier_on_crash(self):
        a=inverse_path(100,100,1,[(1,5,5,0)],self.book)
        self.assertEqual(a["state"],"TIER_UNKNOWN")
        self.assertEqual(inverse_path(100,100,1,[],self.book)["state"],"NO_DATA")

    def test_no_positive_fee_reuse(self):
        cases=[(1,10,10,.1),(2,100,100,-.1),(3,1000,1000,0)]
        t=(Tier(11.,.03),)
        self.assertEqual(inverse_path(100,100,1,cases,t)["state"],"STRESS_FLOOR_BREACH")
        self.assertEqual(inverse_path(100,100,1,cases,t,recognize_receipts=True)["state"],"GRID_ONLY")

    def test_cross_venue_call_has_no_credit(self):
        sh=Shock(4.,4.)
        for proof in [Credit(),Credit(False,True,True),Credit(True,True,False),Credit(True,1,True)]:
            a=linear(sh,.5,collateral=.9,credit=proof,strike=1.1,
                     option_index=4.,option_credit=.8,option_proof=proof)
            self.assertEqual(a["call_credit"]+a["spot_credit"],0)
            self.assertFalse(a["above_floor"])
        b=linear(sh,.5,collateral=.9,credit=Credit(True,True,True))
        self.assertTrue(b["above_floor"])
        c=linear(Shock(4,1.),1.,strike=1.1,option_index=1.,option_credit=1.,
                 option_proof=Credit(True,True,True))
        self.assertEqual(c["call_credit"],0)
        self.assertFalse(c["above_floor"])

    def test_invalid_unusable_data(self):
        for arg in [None,False,0,-1,math.inf,math.nan]:
            with self.assertRaises(ValueError):
                inverse(Shock(arg,1.))
        with self.assertRaises(ValueError):
            inverse_path(100,100,1,[(2,100,100,0),(1,100,100,.01)],self.book)
        with self.assertRaises(ValueError):
            linear(Shock(1,1),-1.)
        self.assertEqual(len(evidence()["grid"]),10)
