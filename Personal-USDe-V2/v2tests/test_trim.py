"""Thresholds and two-wallet accounting in the staggered trim experiment."""
from dataclasses import replace
import unittest
from survival.common import timestamp,HOUR,DAY
from survival.split import Candle,Policy
from survival.trim import Trim,remaining,assumed_cash,run


class TrimPaths(unittest.TestCase):
    def setUp(self):
        self.rule=Trim()
        self.a=timestamp("2026-04-21")-HOUR
        self.b=self.a+28*DAY
        self.item=dict(start="2026-04-21",end="2026-05-19",coin="Fixture")
        self.z=Candle(100.,100.,100.,100.,1.e6)
        self.bars={t:self.z for t in range(self.a-6*HOUR,self.b+1,HOUR)}
        self.spot=self.bars.copy()
        self.i=dict(ctVal=.01,ctMult=1.,lotSz=1,minSz=1.)
        self.tiers=[dict(minSz=0.,maxSz=500,mmr=.035)]

    def simulate(self,rule,ev=None):
        return run(self.item,{"spot":self.spot},self.bars,self.bars,
                   ev or {},self.i,self.tiers,.001,100.,rule)

    def test_bad_thresholds(self):
        for kw in (dict(wait=-1),dict(trigger=2.51),dict(reset=10.)):
            with self.assertRaises(ValueError):
                Trim(**kw)

    def test_posted_cash(self):
        p=Policy("five",jump=5.)
        x=assumed_cash(p.posted(.05),100.,-50.,1.,-4.,p)
        self.assertAlmostEqual(x,100*(5*1.115-1)-55)
        self.assertAlmostEqual(assumed_cash(p.posted(.05),100.,10.,0.,0.,p),457.5+9.7)

    def test_reduction_lot(self):
        self.assertIsNone(remaining(457.5,1.,100.,200.,200.,.05,.01,.01,self.rule))
        keep=remaining(457.5,1.,100.,260.,260.,.05,.01,.01,self.rule)
        cost=260.*1.00075*1.0006
        def slack(y):
            return 457.5+(1-y)*(100-cost)+y*(100-2.5*260*1.115)
        self.assertGreater(keep,0.)
        self.assertLess(keep,1.)
        self.assertGreater(slack(keep),0.)
        self.assertLessEqual(slack(keep+.01),0.)
        self.assertEqual(remaining(457.5,1.,100.,260.,260.,.05,.01,.01,
                                   replace(self.rule,flatten=True)),0.)

    def test_lag_and_ledger(self):
        a=self.a
        for i in (0,1,2,3):
            self.bars[a+i*HOUR]=Candle(100. if not i else 270.,270.,100.,270.,1.e6)
        x,actions=self.simulate(self.rule,{a:.01,a+HOUR:.01,a+3*HOUR:-.01})
        self.assertEqual(2,x["events"])
        self.assertEqual("2026-04-21T01:00",actions[0]["open_at"][:16])
        self.assertEqual("2026-04-21T00:00",x["first_warning"][:16])
        self.assertAlmostEqual(sum(r["fraction_sold"] for r in actions),1.)
        self.assertAlmostEqual(x["funding"],2.70*actions[0]["fraction_sold"])
        self.assertAlmostEqual(x["profit"],x["basis"]+x["funding"]-x["fees"])

    def test_jump_beats_exit_and_missing_spot(self):
        a=self.a
        self.bars[a]=Candle(100.,265.,100.,265.,1.e6)
        self.bars[a+HOUR]=Candle(265.,620.,262.,263.,1.e6)
        r,_=self.simulate(self.rule)
        self.assertEqual("FLOOR_INTRAHOUR",r["state"])
        self.assertNotIn("profit",r)
        self.bars[a+HOUR]=self.z
        self.bars[a+2*HOUR]=Candle(620.,640.,600.,620.,1.e6)
        r,_=self.simulate(self.rule)
        self.assertEqual("FLOOR_BEFORE_OPEN_EXIT",r["state"])
        self.bars[a+2*HOUR]=self.z
        self.spot[a+2*HOUR]=replace(self.z,quote=0.)
        self.assertEqual("EXIT_UNKNOWN",self.simulate(self.rule)[0]["state"])

    def test_no_transfer_from_spot(self):
        self.bars[self.a+HOUR]=replace(self.z,h=600.)
        self.spot[self.a+HOUR]=Candle(600.,700.,600.,670.,1.e6)
        self.assertEqual(self.simulate(self.rule)[0]["state"],"FLOOR_INTRAHOUR")
