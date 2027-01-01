import unittest
from survival.stagger import Rule,Treatment,buy,cover,run,summarize,active
from survival.slates import simulate
from survival.hourly import Hour
from survival.common import START


class Legs(unittest.TestCase):
    def setUp(self):
        b=dict(a=[[100.,50.]],b=[[100.,50.]])
        self.edge=(b,dict(b=[[102.,1000.]],a=[[102.1,1000.]]))
        self.flat=(b,dict(b=[[99.9,1000.]],a=[[100.,1000.]]))
        self.grid=[(START+j*15000+3000,.01,self.edge if j<4 else self.flat) for j in range(26)]
        self.spot=[(t,age,pair[0]) for t,age,pair in self.grid]
        self.bars=[Hour(100.,100.,100.,100.,100.,105.,95.,100.,1e6,None,None,0.,False)]
        self.r=Rule(limit=8)

    def replay(self,leg=Treatment()):
        return run(self.grid,self.spot,self.bars,[],self.r,leg)

    def test_lag0(self):
        _,x=self.replay(Treatment(0))
        _,y=simulate(self.grid,self.bars,[],self.r)
        self.assertAlmostEqual(x[0]["net"],y[0]["net"],places=9)
        self.assertAlmostEqual(x[0]["first_gap_effect"],0.)
        self.assertAlmostEqual(x[0]["second_leg_effect"],0.)

    def test_principal_not_reused(self):
        a=self.r
        leg=Treatment(1)
        x=buy(self.edge,a,leg)
        y=cover((self.edge[0],dict(b=[[101.,150]])),x,a,leg)
        self.assertEqual(y["q"],99)
        self.assertGreaterEqual(y["actual_buffer"],.03)
        self.assertIsNone(cover(self.flat,x,a,leg))

    def test_delayed_sell(self):
        _,x=self.replay()
        self.assertTrue(x[0]["done"]>x[0]["bought_back"])
        self.assertTrue(x[0]["covered"]>x[0]["start"])
        t,age,_=self.spot[6]
        self.spot[6]=(t,age,dict(b=[[75.,100.]]))
        _,y=self.replay()
        self.assertLess(y[0]["net"],-20.)
        self.assertAlmostEqual(y[0]["net"]-x[0]["net"],y[0]["second_leg_effect"])

    def test_credit_blocked(self):
        a,b=self.replay(Treatment(1,True))
        self.assertEqual((a["cash_bought"],a["hedges"],a["halted"]),(1,0,1))
        self.assertLess(b[0]["net"],0)
        self.assertEqual(a["aborted_net"],b[0]["net"])

    def test_missing_abort(self):
        t=self.spot[3][0]
        self.spot[3]=(t,None,None)
        a,_=self.replay(Treatment(1,True))
        self.assertEqual(a["status"],"UNHEDGED_SPOT")
        self.assertIsNone(a["qualified"])

    def test_release_gap(self):
        t=self.spot[6][0]
        self.spot[6]=(t,7.,dict(b=[[80,1000]]))
        a,_=self.replay()
        self.assertEqual(a["status"],"COIN_NOT_SOLD")
        x=summarize([dict(group="case",mode="delay",face=100,lag=15,**a)])
        self.assertIsNone(x[0]["comparable"])

    def test_asof(self):
        t,age,book=self.spot[0]
        self.spot[0]=(t-1,age,book)
        with self.assertRaises(ValueError):
            self.replay()
        self.assertIsNone(active(self.grid,30,5))
        with self.assertRaises(ValueError):
            Treatment(-1)
