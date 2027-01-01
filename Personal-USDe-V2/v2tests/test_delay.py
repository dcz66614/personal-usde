"""Offline fixtures for fill bounds, price clocks, exhausted liquidity and unreconciled exits."""
from dataclasses import replace
from io import BytesIO
import json
import unittest
from survival.common import HOUR
from survival.collect_l2 import DATES,sample
from survival.collect_gate_archive import aggregate
from survival.delay import flow,tape,sweep
from survival.pair_minutes import Clock,Candle,MIN,experiments,jumps,lots,reconcile,simulate


class Liquidity(unittest.TestCase):
    def test_ask_walk(self):
        a=[(10,1.1),(11,2),(12,3)]
        self.assertAlmostEqual(sweep(a,16,10)["vwap"],165/16)
        self.assertFalse(sweep(a,16,10,retain=.01)["full"])
        self.assertIsNone(sweep(a,2,10,retain=0)["vwap"])
        self.assertAlmostEqual(sweep(a,20,10,skip=1)["vwap"],11)
        self.assertEqual(sweep(a,8,10,retain=.1)["filled"],6)
        with self.assertRaises(ValueError):
            sweep(list(reversed(a)),100,10)
        with self.assertRaises(ValueError):
            sweep(a,7.5,10)

    def test_depth_clock(self):
        at=DATES["LAB"]
        def rec(action,dt,ask):
            x=dict(action=action,instId="LAB-USDT-SWAP",ts=at+dt,asks=ask,bids=[[1,5,1]])
            return (json.dumps(x)+"\n").encode()
        text=(rec("snapshot",0,[[2,4,1],[3,6,2]])+rec("update",10,[[2,0,0],[3,8,1]])+
              rec("snapshot",20,[[5,5,1]])+rec("update",50,[]))
        result=sample(BytesIO(text),"LAB",[at+9,at+10,at+49])
        self.assertEqual([x[2][0] for x in result["kept"]],[(2,4),(3,8),(5,5)])
        self.assertEqual(2,result["snapshots"])
        with self.assertRaises(ValueError):
            sample(BytesIO(rec("update",0,[])),"LAB",[at])

    def test_flow_clock_direction_and_deadline(self):
        r=[[0,11,12,1,1],[1000,12,12,9,2],[1010,13,10,2,1],[1500,14,11,4,1],[60001000,15,15,1,1]]
        data=tape(r)
        z=flow(data,1,3,.5)
        self.assertTrue(z["complete"])
        self.assertAlmostEqual(z["price"],32/3)
        self.assertAlmostEqual(z["sale_ts"],.5)
        self.assertFalse(flow(data,1,3.5,.5)["complete"])
        with self.assertRaises(ValueError):
            tape(r[::2])

    def test_gate_minute(self):
        z=aggregate([b"60.123456,4,2,5,1",b"73.45,5,4,3,2",b"120,6,99,2,1"],60000,120000)
        row,=z["rows"]
        self.assertEqual(z["kept"],2)
        self.assertEqual(row[:10],[60000,2,4,2,4,22,2,123,13450,10])
        self.assertEqual(row[10:14],[10,10,2,4])


class Anatomy(unittest.TestCase):
    def setUp(self):
        self.a=DATES["BEAT"]
        a=self.a
        self.b=self.a+MIN*10
        self.z=Candle(1.,1.,1.,1.,1.e6)
        self.bars={t:self.z for t in range(a-MIN,self.b+MIN,MIN)}
        self.s={t:[t,1,1,1,1,1.e6,7,10,123,1.e5,1.e4,1.e5] for t in self.bars}
        self.i=dict(ctVal="10",ctMult="1",lotSz=".1",minSz=".1",maxMktSz="100")
        self.g=dict(amount_precision=0,min_quote_amount=3,max_quote_amount=2.e3,min_base_amount=1)
        self.tiers=[dict(minSz=0,maxSz=20,mmr=.02)]

    def play(self,clock):
        return simulate("BEAT",self.a,self.b,self.s,self.bars,self.bars,{},self.i,
                        self.tiers,self.g,clock)

    def test_lots_and_grid(self):
        names=[x.name for x in experiments()]
        self.assertEqual(len(names),len(set(names)))
        self.assertFalse(lots(1.5,self.g,20,self.i))
        self.assertFalse(lots(2,self.g,1.,self.i))
        self.assertTrue(lots(10,self.g,1.,self.i))
        self.assertFalse(lots(1001,self.g,1.,self.i))
        with self.assertRaises(ValueError):
            Clock("x",lag=-1)

    def test_no_after_the_fact_fill(self):
        self.bars[self.a]=Candle(1.,2.8,1.,2.8,5.e5)
        self.bars[self.a+MIN]=Candle(2.8,2.9,2.7,2.8,4.e5)
        r,n=self.play(Clock("fast"))
        self.assertEqual("END",r["state"])
        self.assertAlmostEqual(1,sum(x["fraction"] for x in n))
        self.assertEqual(n[0]["cover_time"][11:16],"19:02")
        self.bars[self.a+3*MIN]=replace(self.z,h=6.)
        self.assertEqual(self.play(Clock("spot",first="spot",delay=4))[0]["state"],"FLOOR_WITHIN_MINUTE")
        y,_=self.play(Clock("future",first="future",delay=4))
        self.assertEqual(y["state"],"END")
        self.assertEqual(y["unhedged_min"],4)
        self.assertNotIn("profit",self.play(Clock("fixed",first="fixed"))[0])

    def test_one_leg(self):
        self.bars[self.a]=Candle(1.,2.8,1.,2.8,5.e5)
        r,_=self.play(Clock("one",first="stuck"))
        self.assertEqual("UNPAIRED_END",r["state"])
        self.assertNotIn("window",r)
        self.assertLess(r["left_spot"],r["left_short"])

    def test_covered_short_remaining_spot_risk(self):
        a=self.a
        self.bars[a]=Candle(1.,2.8,1.,2.8,5.e5)
        self.bars[a+3*MIN]=replace(self.z,h=8.)
        self.assertEqual(self.play(Clock("part",first="future",delay=4))[0]["state"],"END")
        self.bars[a+3*MIN]=replace(self.z,h=12.)
        self.s[a+3*MIN][3]=.4
        del self.s[a+4*MIN]
        z,_=self.play(Clock("all",first="future",delay=4,flat=True))
        self.assertEqual(z["state"],"EARLY")
        self.assertAlmostEqual(z["left_short"],0.)
        self.assertEqual(z["missing_spot_when_long"],1)
        self.assertLess(z["unpaired_spot_low_delta"],0)
        z,_=self.play(Clock("part",first="future",delay=4))
        self.assertTrue(z["state"].startswith("FLOOR"))

    def test_hour_comparison(self):
        s={self.a:self.z}
        r=reconcile(s,s,self.a,self.a)
        self.assertEqual(0,r["different"])
        self.bars[self.a+MIN]=replace(self.z,h=3.)
        self.assertEqual(jumps(self.bars,self.a,self.b,1)["high"],2.)
        self.assertEqual(reconcile(s,self.bars,self.a,self.a)["different"],1)
