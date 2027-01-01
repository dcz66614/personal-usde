from dataclasses import replace
from decimal import Decimal as D
import unittest

from lab.pricing import (grid, price, rotate, hurdle, time_flags, positive, FEES, vwap, sweep,
                         floor_step)
from lab.risk import (STRESS, credit, distance, inverse, joint_cash, maintenance, size_cap,
                      stress, tables)


def book(ts, bid="99.99", ask="100.01"):
    return dict(ts=ts, meta=dict(start=ts-25, end=ts+10),
                b=[[bid,"40"],["99.90","10"]], a=[[ask,"40"],["100.10","10"]])


def pair():
    return dict(venue="OKX", coin="X", read_ms=1100, spot=book(1000), perp=book(1050))


def spec():
    return {k: dict(step=".1", scale="1", tick=".01", minimum=".1", notional="5")
            for k in ("spot","perp")}


class OrderBook(unittest.TestCase):
    def test_sweep(self):
        self.assertEqual(vwap([(1,2),(3,5)], D(4)), 2)
        self.assertRaises(ValueError, vwap, [(1,1)], 2)
        self.assertEqual(sweep([(100,1),(90,5)], 3, limit=99, buy=False), (1,100))
        self.assertEqual(sweep([(100,1),(200,5)], 3, limit=110), (1,100))

    def test_grid(self):
        self.assertEqual(grid(".002",".003"), D(".006"))
        self.assertEqual(grid("1000",".001"), 1000)
        self.assertEqual(floor_step(7,3), 6)
        self.assertRaises(ValueError, grid, "0", "1")

    def test_real_cost(self):
        r = price(pair(), spec(), 201)
        self.assertEqual(r["q"], 2)
        self.assertEqual(r["fee_bp"], D(3000)/D("100.01"))
        self.assertEqual(r["cross_bp"], D(400)/D("100.01"))
        self.assertEqual(r["cost_bp"], r["fee_bp"] + r["exit_basis_bp"] - r["entry_basis_bp"])
        self.assertEqual(r["impact_bp"], 0)
        self.assertFalse(r["flags"])
        self.assertLess(hurdle(r, 30), 0)
        self.assertGreater(hurdle(r, 60), 0)
        self.assertLess(hurdle(r, 60, 20), 0)

    def test_dont_credit_positive_basis_twice(self):
        p = pair()
        p["perp"]["a"] = [["101.01","50"]]
        p["perp"]["b"] = [["100.99","50"]]
        r = price(p, spec(), 201)
        self.assertGreater(r["entry_basis_bp"], 90)
        self.assertLess(hurdle(r, 20), 0)

    def test_rounding_and_min(self):
        r = price(pair(), spec(), 200)
        self.assertLessEqual(r["used"], 200)
        self.assertEqual(r["q"], D("1.9"))
        self.assertRaises(ValueError, price, pair(), spec(), 5)
        self.assertRaises(ValueError, price, pair(), spec(), 9000)

    def test_l2_shape_and_freshness(self):
        for bad in ([], [["99.99",0]], [["101",1]], [["99.991",1]],
                    [["99.99",1],["99.99",1]], [["98",1],["99",1]]):
            r = pair()
            r["spot"]["b"] = bad
            self.assertRaises(ValueError, price, r, spec(), 50)
        r = pair()
        r["spot"]["ts"] = None
        self.assertIn("NO_EXCHANGE_TIME", time_flags(r,1100))
        self.assertIn("STALE_OR_CLOCK", time_flags(r,5000))
        r["perp"]["ts"] = 1900
        self.assertIn("SKEW", time_flags(r,2000))
        self.assertIn("STALE_OR_CLOCK", time_flags(r,1600))

    def test_eighty_percent_loss(self):
        r = price(pair(), spec(), 1201)
        self.assertIn("NO_STRESSED_EXIT", r["flags"])
        self.assertIsNone(hurdle(r, 9999))
        self.assertIn("SHALLOW", r["flags"])

    def test_zero_and_nonfinite(self):
        for x in ("0", "NaN", "Infinity", "-1"):
            self.assertRaises(ValueError, positive, x)
        self.assertEqual([x.taker_floor for x in FEES.values()], [30,31,30])

    def test_rotation(self):
        self.assertFalse(rotate(20,48,10,10,10,10))
        self.assertTrue(rotate(20,49,10,10,10,10))
        self.assertRaises(ValueError, rotate, 0,0,-1,0,0,0)


class Safety(unittest.TestCase):
    def test_credit(self):
        t = [(0,10,D(".9")), (10,20,D(".6"))]
        self.assertEqual(credit(15,t,True), 12)
        self.assertEqual(credit(25,t,True), 15)
        self.assertEqual(credit(15,t), 0)
        self.assertEqual(credit(15,[],True), 0)
        self.assertRaises(ValueError, credit, 5, [(0,1,1),(2,3,1)], True)
        self.assertEqual(tables("Binance",[]), {})

    def test_maintenance(self):
        s = spec()
        s["perp"]["scale"] = "10"
        r = [dict(minSz="0", maxSz="5",mmr=".01"),dict(minSz="5",maxSz="20",mmr=".02")]
        self.assertEqual(maintenance("OKX",50,100,s,r), D(".01"))
        self.assertEqual(maintenance("OKX",51,100,s,r), D(".02"))
        self.assertIsNone(maintenance("OKX",201,100,s,r))
        self.assertIsNone(maintenance("Binance",2,1,s,r))
        x = [dict(riskLimitValue="100",maintenanceMargin=".03"),
             dict(riskLimitValue="150",maintenanceMargin=".05")]
        self.assertEqual(maintenance("Bybit",1,101,s,x), D(".05"))

    def test_stress_bound(self):
        shock = STRESS[1]
        a = stress(1,100,100,100,100,shock)
        b = stress(1,100,100,100,150,shock)
        self.assertFalse(a["survive"])
        self.assertTrue(b["survive"])
        self.assertEqual(b["headroom"], 8)
        self.assertEqual(a["cash_required"], D("137.5")/D(".97"))
        self.assertEqual(b["cash_required"],a["cash_required"])
        self.assertGreater(distance(1,100,100,150,shock), D("1.2"))
        self.assertLess(distance(1,100,100,100,shock), D("1.2"))
        self.assertLess(stress(1,100,100,100,150,shock,9)["headroom"], 0)

    def test_binding(self):
        x = STRESS[1]
        for i in range(1,50):
            t = stress(i,60,61,62,200,x)
            self.assertTrue(stress(i,60,61,62,t["cash_required"]+D(".01"),x)["survive"])
            self.assertFalse(stress(i,60,61,62,t["cash_required"]-D(".01"),x)["survive"])
            self.assertGreater(stress(i,60,61,62,200,replace(x,collateral=D(".5")))["headroom"],
                               t["headroom"])

    def test_basket(self):
        r = [stress(1,100,100,100,150,STRESS[1])]
        self.assertFalse(joint_cash([r,r], 200)["pass_joint"])
        self.assertTrue(joint_cash([r,r], 300)["pass_joint"])
        self.assertFalse(joint_cash([r,r], 300, 20)["pass_joint"])

    def test_size(self):
        self.assertEqual(size_cap(1000,100,100,100,".1",100), D("1.5"))
        self.assertEqual(size_cap(1000,100,100,100,".1",2), D(".2"))
        self.assertRaises(ValueError, size_cap, 1000,100,100,100,1,100,
                          replace(STRESS[1], collateral=D(".5")))

    def test_inverse(self):
        for px in (25,50,100,200,1000):
            self.assertEqual(inverse(100,100,px,1)["equity_usd"],100)
        self.assertLess(inverse(100,100,1000,1,D(".11"))["headroom_coin"],0)
        self.assertEqual(inverse(100,100,200,2)["delta"], 1)
