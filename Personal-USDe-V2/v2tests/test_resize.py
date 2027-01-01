"""Coin-first inverse sizing, bounded lots, no network and no real account assumptions."""
import contextlib
from decimal import Decimal as D
import io
import json
from unittest import TestCase
from unittest.mock import patch
from survival.__main__ import main
from survival.common import END,DAY,HOUR
from survival.margin import Tier
from survival.radar import Rules,funding_window
from survival.resize import (required,shrunk,candidate,solve,book)


def example():
    pair=dict(spot={"b":[["99","50"]],"a":[["100","50"]]},
              perp={"b":[["101","20"],["100","10000"]],"a":[["102","20000"]]})
    spot=dict(step="0.001",minimum=".001",notional="5",max_qty="90",max_value="100000",
              scale="1",tick="1")
    fut=dict(priceFilter=dict(tickSize="1"),lotSizeFilter=dict(qtyStep="1",minOrderQty="1",
              minNotionalValue="5",maxMktOrderQty="10000"))
    return pair,spot,fut


class ResizeChecks(TestCase):
    def test_funding_clock(self):
        z=[[i,.0001] for i in range(END-28*DAY,END,4*HOUR)]
        self.assertEqual(funding_window(z,END,240)["receipts"],168)
        del z[50]
        with self.assertRaises(ValueError):
            funding_window(z,END,240)

    def test_funding_below_mark(self):
        self.assertEqual(required(D("2"),D("2.1"),D(".1")),D("2.30710"))
        with self.assertRaises(ValueError):
            required(1.,1.,-.1)
        with self.assertRaises(ValueError):
            shrunk([[(D("1."),D("4"))]],D("1"))

    def test_maximum_same_purchase_and_tiers(self):
        a,b,f=example()
        cfg=Rules(capital=1100,prefund=True,extra_budget=.02)
        tbl=(Tier(5.,.005),Tier(100.,.1))
        large,stress,d=solve(a,b,f,cfg,tbl,.005,"100")
        self.assertEqual(d["worst_mmr"],.1)
        self.assertLessEqual(d["stressed_cash"],198.)
        self.assertLessEqual(d["extra_cost_bound"],22.)
        for report in (large,stress):
            self.assertGreaterEqual(report["base_after_debit"]/report["base"],1.003-1.e-12)
            self.assertAlmostEqual(d["coin_buy"]*(1-.001),report["posted"]+.00055*report["base"])
        self.assertGreaterEqual(large["entry"],stress["entry"])
        s=book(a["spot"],b)
        p=book(a["perp"],dict(scale="1",tick="1"))
        markets=[(s,p),(shrunk(s,D(".001")),shrunk(p,D(1)))]
        accepted=[]
        for i in range(5,230):
            try:
                candidate(D(i),markets,b,D(100),tbl,D(".1"),cfg)
                accepted.append(i)
            except ValueError:
                pass
        self.assertEqual(max(accepted),large["face"])

    def test_double_payment_limits_size(self):
        ex=example()
        tbl=(Tier(100.,.03),)
        single=solve(*ex,Rules(capital=5000,prefund=True),tbl,.005,100)[0]
        double=solve(*ex,Rules(capital=5000,prefund=True,debit_events=2),tbl,.005,100)[0]
        self.assertLess(double["face"],single["face"])
        with self.assertRaises(ValueError):
            solve(*ex,Rules(capital=200,prefund=True),tbl,.025,100)

    def test_incomplete_tier_bounds(self):
        with self.assertRaises(ValueError):
            solve(*example(),Rules(prefund=True),(Tier(.01,.005),),.005,100)
        with self.assertRaises(ValueError):
            solve(*example(),Rules(prefund=True),(Tier(100.,.5),),.005,100)
        for f in (0,-1.,1.1,float("nan")):
            with self.assertRaises(ValueError):
                Rules(prefund=True,extra_budget=f)

    def test_offline_product(self):
        out=io.StringIO()
        with contextlib.redirect_stdout(out),patch("socket.socket.connect",side_effect=AssertionError):
            self.assertEqual(main(["radar","--asset","BTC","--prefund","--json"]),0)
        r=json.loads(out.getvalue())
        self.assertFalse(r["can_trade"] or r["live"] or r["broker_submission"])
        for x in r["rows"]:
            self.assertFalse(x["can_trade"])
            self.assertIsNone(x["stress"]["buffer_price_multiple"])
            self.assertGreaterEqual(x["prefunding"]["min_principal_fraction"],1.003-1.e-12)
            self.assertLessEqual(x["prefunding"]["extra_cost_bound"],25.)
