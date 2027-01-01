import unittest
from pathlib import Path
from survival.alternatives import (discount,protective_floor,payoff,protect,pt_outcome)
from survival.holders import nav


class AlternativeTests(unittest.TestCase):
    def test_cash_and_benchmark(self):
        x=nav(1.1,1,1,1.05,1000,0.,0.)
        self.assertAlmostEqual(x["net"],.1)
        self.assertAlmostEqual(x["delta"],.05)
        self.assertAlmostEqual(x["max_fixed_after_fees"],50/1.05)
        self.assertAlmostEqual(x["exit_break_even"],1.05/1.1)
        with self.assertRaises(ValueError):
            nav(1.,0.,1.,1.,50.,.01,0.)

    def test_symmetric_cost(self):
        x=nav(1.05,1.,.99,1.01,5000,.0013,5)
        self.assertAlmostEqual(x["net"],(4997.5*.9987**2*1.05*.99-2.5)/5000-1)
        need=nav(1.05,1.,x["exit_break_even"],1.01,5000,.0013,5)
        self.assertAlmostEqual(need["delta"],0)

    def test_pendle_compounds(self):
        self.assertAlmostEqual(discount(.21,182.5),1/1.1)
        x=pt_outcome(.21,182.5,.04,1000,30,5)
        self.assertAlmostEqual(x["net"],1.1*.997-.005-1)
        self.assertAlmostEqual((1-x["loss_budget"])*1.1*.997-.005,1+x["bill"])
        with self.assertRaises(ValueError):
            discount(-1,1)
        with self.assertRaises(ValueError):
            discount(.1,0)

    def test_kink_analytic_bound(self):
        for gap in (0,.02,.20):
            k=750
            fee=.0002
            bound=protective_floor(k,gap,fee)
            # Independent brute force on both sides of exercise.
            values=[payoff(p,p*(1-gap),p*1.02,k,fee) for p in (i/20 for i in range(30001))]
            self.assertLessEqual(bound,min(values)+1e-9)
            self.assertAlmostEqual(bound,min(values),delta=.01)
        self.assertAlmostEqual(protective_floor(2,0,0,exit_cost=0),2)
        self.assertAlmostEqual(payoff(100,75,101,100,.00015),75*.9985)
        self.assertLess(payoff(100,55,100,100,.00015),protective_floor(100,.02,.00015))

    def test_lots_budget_and_size(self):
        q=dict(spot=40000,ask=1000,fee=10,step=.01,minimum=.01,maximum=500,
               ask_size=.02,spot_size=.016,dte=30,delivery_rate=.00015,
               index=40010,strike=40000)
        lot=dict(basePrecision="0.000001",minOrderQty=".000001",minOrderAmt="5",
                 maxOrderQty="210",maxOrderAmt="1000000")
        self.assertFalse(protect(q,lot,200,.04)["visible"])
        r=protect(q,lot,1000,.04)
        self.assertTrue(r["visible"])
        self.assertEqual(r["qty"],.01)
        self.assertGreaterEqual(r["spot_qty"]*.999,r["qty"]-1e-12)
        self.assertLess(r["conditional_min"],0)
        self.assertLess(r["gap20_min"],r["conditional_min"])
        self.assertLessEqual(r["used"],1000)
