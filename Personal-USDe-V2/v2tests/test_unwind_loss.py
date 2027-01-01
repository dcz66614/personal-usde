import unittest
from math import inf
from survival.unwind_loss import dollars,ceiling,exit_sample,event,SPOT,SLIP,FUT,LAGS,budgets
from survival.needle import Bar

DAY=dict(symbol="TEST",at=1704067200000,event="2024-01-01")


def bar(p=100,qty=400000):
    return Bar(p,p,p,p,qty,int(qty>0))


def case():
    x={key:{j:bar() for j in range(-1,80)} for key in ("mark","spot","swap")}
    x["mark"][8]=bar(220)
    x["swap"][8]=bar(500)
    x["spot"][8]=bar(350)
    x["spot"][9]=bar(200)
    x["spot"][14]=bar(130)
    return x


class Broken(unittest.TestCase):
    def test_delay_identity(self):
        b=case()
        for lag in [0,1,5,15]:
            x=exit_sample(b,8,100,100,1.,lag)
            self.assertAlmostEqual(x["delay_impact"],x["cash_later"]-x["cash_same"])
            self.assertEqual(x["buyback_price"],100)
        r=exit_sample(b,8,100,100,1.,5)
        self.assertAlmostEqual(r["delay_impact"],-.9*70*(1-SPOT)*(1-SLIP)/(200+100*SPOT+100*FUT))

    def test_never_same_minute(self):
        a,e=event(DAY,case(),1.)
        self.assertEqual(a["when"],8)
        self.assertEqual(a["later_hour_low"],100)
        self.assertEqual(len(e),len(LAGS))
        self.assertEqual(e[0]["start_price"],200)
        self.assertEqual(e[-1]["status"],"END_OF_DAY" if 8+1+LAGS[-1]>=1440 else "NO_SPOT_PRINT")
        self.assertEqual(event(DAY,case(),1.55)[1],[])

    def test_cap_is_total_loss_only(self):
        for row in budgets():
            self.assertAlmostEqual(row["max_face"]*(1+SPOT+FUT+row["margin"]+row["reserve_per_face"]),
                                   row["loss_dollars"])
        with self.assertRaises(ValueError):
            ceiling(0.,.5,2)
        with self.assertRaises(ValueError):
            ceiling(500.,1.2,2)
        self.assertLess(ceiling(100.,.1,1.55),ceiling(100.,.1,1.))

    def test_one_leg_unknown(self):
        b=case()
        b["swap"][9]=bar(100,0)
        r=exit_sample(b,8,100,100,1.,5)
        self.assertEqual(r["status"],"PRICES_ONLY")
        self.assertIsNone(r["cash_later"])
        self.assertFalse(r["dual_volume_check"])
        self.assertTrue(r["volume_check"])
        b["spot"][14]=bar(125,0)
        self.assertEqual(exit_sample(b,8,100,100,1.,5)["status"],"NO_SPOT_PRINT")

    def test_meaningful_volume(self):
        b=case()
        b["spot"][9]=bar(300.,299999)
        r=exit_sample(b,8,100,100,1.,0)
        self.assertEqual(r["delay_impact"],0)
        self.assertFalse(r["volume_check"])
        self.assertEqual(exit_sample(b,1439,1,2,1,0)["status"],"END_OF_DAY")

    def test_cash_no_floor(self):
        self.assertLess(dollars(100,100,1.,100,600),-1.)
        self.assertGreater(dollars(100,100,1.,100),-.9)
        for x in (0,-1,inf):
            with self.assertRaises(ValueError):
                dollars(100.,100.,1.,100.,x)


if __name__=="__main__":
    unittest.main()
