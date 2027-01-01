import unittest
from muse_watch.depth import Paired, coins, example
from muse_watch.depth_math import Assumptions, LossOfBook, Depth, SYMBOLS, walk, convert, calculate


class BookTests(unittest.TestCase):
    def setUp(self):
        self.t=1798390800000
        self.s=dict(b=[[100.,100.]],a=[[100.01,100.]],at=self.t,engine=True)
        self.f=dict(b=[[102.,1000.]],a=[[102.01,1000.]],at=self.t,engine=True)
        self.fx=dict(b=[[1.,1000.]],a=[[1.0001,1000.]],at=self.t,engine=True)
        self.m=dict(at=self.t,mark=100.,index=100.,rate=.0001,next=self.t+300000)
        self.r=Assumptions()

    def result(self):
        return calculate(self.s,self.f,self.fx,self.m,self.t,self.r)

    def test_candidates_never_orders(self):
        p=list(example())
        self.assertEqual([x["review"] for x in p],[[],[],["BTC"],[]])
        self.assertTrue(all(x["paper_only"] and not x["live"] and not x["orders_allowed"] for x in p))
        self.assertEqual(p[-1]["state"],{"UNVERIFIED":1})

    def test_cost(self):
        r=self.result()
        self.assertEqual(r["stage"],"CHECK_AGAIN")
        self.assertLess(r["round_trip_bp"],-50)
        self.assertLess(r["round_fx_bp"],r["round_trip_bp"])
        self.assertGreater(r["flat_fx_scenario_bp"],0)
        self.assertGreater(r["spot_paid_usdt"],100)

    def test_asynchronous(self):
        self.m["at"]-=4000
        self.assertIn("CLOCK_SKEW",self.result()["issues"])
        self.m["at"]+=6000
        self.assertIn("TIMING_MARK",self.result()["issues"])

    def test_inverse_uses_harmonic(self):
        self.assertAlmostEqual(walk([[101.,1],[99.,1]],2,True),2/(1/101+1/99))
        self.assertEqual(convert([[1,5],[2,10]],15),10)
        self.assertIsNone(convert([[1,5]],15))
        self.assertIsNone(walk([[1,5]],15))
        self.f["a"][0][1]=2
        self.assertIn("INVERSE_DEPTH",self.result()["issues"])

    def test_clock_and_mark(self):
        self.m.update(mark=110.,rate=-.02,next=self.t+3000)
        self.assertTrue({"SETTLEMENT_CLOCK","NEGATIVE_ESTIMATE","INDEX_BASIS"}<=set(self.result()["issues"]))

    def test_legs(self):
        self.r=Assumptions(loss_limit=5.)
        self.assertIn("FULL_SINGLE_LEG_NOTIONAL",self.result()["issues"])
        self.fx["b"]=[[.98,1000.]]
        self.assertIn("USD_PROXY",self.result()["issues"])

    def test_universe(self):
        self.assertEqual(len(coins("ALL")),18)
        for s in ("BTC,BTC","UNKNOWN","ALL,ETH","USDC"):
            with self.assertRaises(ValueError):
                coins(s)
        for k in (0,1,5001):
            with self.assertRaises(ValueError):
                Assumptions(face=k)
        with self.assertRaises(ValueError):
            Assumptions(slip_bp=float("nan"))

    def msg(self,u,typ="snapshot"):
        return dict(type=typ,ts=self.t,cts=self.t-8,topic="orderbook.200.BTCUSD",
                    data=dict(s="BTCUSD",u=u,seq=100+u,b=[["10","25"],["9","8"]],a=[["11","5"]]))

    def test_delta(self):
        b=Depth("BTCUSD")
        b.add(self.msg(4),self.t)
        msg=self.msg(5,"delta")
        msg["data"]["b"]=[["10","0"]]
        b.add(msg,self.t)
        self.assertEqual(b.view(self.t)["b"],[(9.,8.)])
        with self.assertRaises(LossOfBook):
            b.add(self.msg(8,"delta"),self.t)
        b.add(self.msg(9),self.t)
        self.assertEqual(b.view(self.t)["b"][0][1],25.)

    def test_crossed(self):
        b=Depth("BTCUSD")
        msg=self.msg(5)
        msg["data"]["a"]=[["9","1"]]
        with self.assertRaises(LossOfBook):
            b.add(msg,self.t)

    def test_reset(self):
        v=Paired(SYMBOLS,self.r)
        self.assertEqual(len(v.topics("inverse")),36)
        self.assertIn("orderbook.200.USDCUSDT",v.topics("spot"))
        v.connected("inverse",self.t)
        v.receive("inverse",self.msg(3),self.t)
        self.assertTrue(v.quote("BTCUSD",self.t))
        self.assertIsNone(v.ticker("BTCUSD"))
        v.clear("inverse","RECONNECT")
        self.assertIsNone(v.quote("BTCUSD",self.t))

    def test_unknown_reject(self):
        v=Paired(["ETH"],self.r)
        v.connected("inverse",self.t)
        with self.assertRaises(ValueError):
            v.receive("inverse",self.msg(3),self.t)
        with self.assertRaises(ValueError):
            v.receive("inverse",{"success":False},self.t)
