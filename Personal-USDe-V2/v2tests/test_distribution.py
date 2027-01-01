import unittest
from survival.distribution import budget,decompose,partial
from survival.holders import nav


def ex(p,s):
    return budget(dict(days=30.,start="2026-01-01",staked_share=s,coin_return=p,
                  btc=.04,holder_apy=(1+p)**(365/30)-1,supply_initial=3500,large_carry=.02,
                  bill=.003,excess=p-.003,supply_change=.08))


class Distribution(unittest.TestCase):
    def test_net(self):
        r=nav(1.01,.996,.991,1.004,5000.,.001,5.)
        self.assertAlmostEqual(r["delta"],r["net"]-.004)
        value=nav(1.01,.996,r["exit_break_even"],1.004,5000.,.001,5.)
        self.assertAlmostEqual(value["delta"],0.)
        with self.assertRaises(ValueError):
            nav(1.01,1.,1.,1.001,5.,.001,6.)

    def test_attribution(self):
        a,b=ex(.01,.5),ex(.02,.25)
        self.assertAlmostEqual(a["income_proxy"],b["income_proxy"])
        self.assertAlmostEqual(a["implied_apy_at_half"],a["holder_apy"])
        split=decompose([a],[b])
        self.assertAlmostEqual(split["payout_budget"],0.)
        self.assertAlmostEqual(split["denominator"],split["delta"])
        self.assertAlmostEqual(decompose([a],[ex(.013,.5)])["denominator"],0.)

    def test_target(self):
        x=ex(1.13**(30/365)-1,.5)
        self.assertAlmostEqual(.5,x["max_share_at13"])
        self.assertAlmostEqual(0.,x["shortfall13"])

    def test_residuals(self):
        rows=[dict(x=i%4,z=i,y0=1.,holder_apy=2*(i%4)-3*i) for i in range(19)]
        self.assertAlmostEqual(partial(rows,"x",["z","y0"]),1.)
        self.assertIsNone(partial(rows,"y0",["z"]))
