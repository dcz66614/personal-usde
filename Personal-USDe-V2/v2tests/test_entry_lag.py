"""Opposite directions, old clocks, fee denomination and zero-depth stress."""
from unittest import TestCase
from survival.entry_lag import check,price_for

S=dict(amount_precision=0,min_quote_amount=1,max_quote_amount=1.e6,min_base_amount=1,
       market_order_max_money=1.e6,market_order_max_stock=1.e6)
F=dict(ctVal="10",ctMult="1",lotSz="0.1",minSz=".1",maxMktSz="30000")


class Paired(TestCase):
    def pair(self,ts=2000,tf=2000,open=True,retain=1.,debit=False,age=30):
        s={2000:(age,[(10,4),(11,7)],[(9,20)]),3000:(age,[(10,4),(11,7)],[(8,20)])}
        f={2000:(10,[(13,5)],[(12,1)]),3000:(10,[(14,5)],[(13,1)])}
        return check("TEST",s,f,ts,tf,10,(S,F),open,retain,debit)

    def test_crossed_sides(self):
        a=self.pair()
        self.assertEqual(a["spot_vwap"],10.6)
        self.assertEqual(a["swap_vwap"],12)
        self.assertEqual(self.pair(open=False)["spot_vwap"],9.)
        self.assertEqual(self.pair(open=False)["swap_vwap"],13.)
        self.assertAlmostEqual(a["leg_pair_usd"],120*(1-.0006)-106*(1+.0015))

    def test_base_fee_needs_next_lot(self):
        q=self.pair(debit=True)
        self.assertEqual(q["qty_spot"],11)
        self.assertAlmostEqual(q["remainder"],11*(1-.0015)-10)
        self.assertAlmostEqual(q["leg_pair_usd"],120*(1-.0006)-117)

    def test_broken_legs(self):
        self.assertEqual(self.pair(retain=.01)["status"],"BOTH_THIN")
        self.assertEqual(self.pair(age=501)["status"],"STALE")
        self.assertEqual(self.pair(ts=12345)["status"],"NO_CLOCK")

    def test_adverse_wait(self):
        t=self.pair(open=False)["leg_pair_usd"]
        self.assertAlmostEqual(t-self.pair(tf=3000,open=False)["leg_pair_usd"],10*1.0006)
        self.assertAlmostEqual(t-self.pair(ts=3000,open=False)["leg_pair_usd"],10*.9985)

    def test_no_fractional_liquidity_after_reduction(self):
        self.assertEqual(price_for([(2,9),(3,9)],1,1,1,.1),(None,None))
        self.assertAlmostEqual(price_for([(2,.3),(3,.7)],1,1,1,1.)[0],2.7)
        with self.assertRaises(ValueError):
            price_for([(2,9)],1,1,1,0.)
