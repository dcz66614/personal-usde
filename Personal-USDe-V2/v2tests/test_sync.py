import gzip
import io
import json
import unittest
import zipfile

from survival.collect_sync import Slate, urls, plan, tape, book
from survival.common import timestamp
from survival.sync import ticks, point, quote, fresh, walk, price


def msg(ts,u,tag="delta",b=(),a=()):
    return dict(ts=ts,cts=ts-15,type=tag,data=dict(s="XYZUSD",u=u,seq=u*2,b=b,a=a))


class Sync(unittest.TestCase):
    def setUp(self):
        self.day="2026-12-25"
        self.t=timestamp(self.day)
        self.item=dict(asset="XYZ",day=self.day,anchors=[self.t])
        self.s=Slate("XYZUSD")
        self.s.update(msg(100,1,"snapshot",[["12","25"],["11","10"]],[["13","20"]]))

    def test_delta(self):
        self.s.update(msg(120,2,b=[["12","0"],["11","22"]],a=[["13","4"]]))
        q=self.s.freeze(150)
        self.assertEqual(q["status"],"OK")
        self.assertEqual(q["b"],[(11.,22.)])
        self.assertEqual(q["a"],[(13.,4.)])

    def test_gap_rearm(self):
        self.s.update(msg(130,4))
        self.assertEqual(self.s.freeze(140)["status"],"UNVERIFIED_SEQUENCE")
        self.s.update(msg(150,7,"snapshot",[[10,1]],[[11,2]]))
        q=self.s.freeze(160)
        self.assertEqual(q["status"],"OK")
        self.assertEqual(q["b"],[(10.,1.)])

    def test_cross(self):
        self.s.update(msg(120,2,b=[[13,1]]))
        self.assertEqual(self.s.freeze(150)["status"],"CROSSED")

    def test_never_look_ahead(self):
        f=io.BytesIO()
        a=[msg(self.t+2000,5,"snapshot",[[10,1]],[[11,2]]),msg(self.t+3001,6,b=[[10.9,1]])]
        with zipfile.ZipFile(f,"w") as z:
            z.writestr("XYZUSD.data","".join(json.dumps(x)+"\n" for x in a))
        data=book(f,self.item,False)
        self.assertEqual(point(data,self.t+3000)["b"][0][0],10)
        self.assertEqual(point(data,self.t+60000)["b"][0][0],10.9)

    def test_ages(self):
        b=self.s.freeze(5101)
        q=quote(b,b)
        self.assertFalse(fresh(q,5))
        self.assertTrue(fresh(q,60))
        self.assertFalse(fresh(dict(status="HTTP_404"),None))
        with self.assertRaises(ValueError):
            quote(b,self.s.freeze(5102))

    def test_empty_book(self):
        self.assertEqual(Slate("XYZUSD").freeze(200)["status"],"NO_PRIOR_FRAME")
        self.assertEqual(point(dict(missing="HTTP_404"),123)["status"],"HTTP_404")

    def test_tick_subset(self):
        raw=("id,timestamp,price,volume,side,rpi\n"
             f"1,{self.t+24},9,7,buy,0\n2,{self.t+27},10,6,buy,1\n"
             f"3,{self.t+300000},9,7,buy,0\n4,{self.t+300001},10,6,buy,1\n")
        y=tape(io.BytesIO(gzip.compress(raw.encode())),self.item,True)
        self.assertEqual(len(y["rows"]),3)
        self.assertEqual(ticks(y,self.t,1)["side_5min"],7)
        self.assertEqual(ticks(y,self.t+3600000,1)["status"],"NO_PRINT")

    def test_inverse(self):
        raw="timestamp,symbol,side,size,price\n"+f"{self.t//1000}.03,XYZUSD,Sell,100,12\n"
        y=tape(io.BytesIO(gzip.compress(raw.encode())),self.item,False)
        self.assertEqual(ticks(y,self.t,-1)["side_5min"],100)
        self.assertEqual(ticks(y,self.t,1)["side_5min"],0)

    def test_averages(self):
        self.assertAlmostEqual(walk([(10,10),(20,10)],20,True),20/1.5)
        self.assertEqual(walk([(10,10),(20,10)],20),15)
        self.assertIsNone(walk([(10,10)],20,True))

    def test_cash(self):
        book_flat=dict(a=[[100,1000]],b=[[100,1000]])
        book_entry=dict(a=[[103,1000]],b=[[102,1000]])
        p=[[book_flat,book_entry],[book_flat,book_flat]]
        r=price(p,100,0)
        self.assertEqual(r["result"],"PRICED")
        self.assertGreater(r["net"],1.5)
        self.assertLess(price(p,100,0,.0005)["net"],r["net"])
        self.assertEqual(price(p,1001,0)["result"],"SMALL_FUTURE_ENTRY")
        self.assertLess(price([p[1],p[1]],100,0)["net"],0)

    def test_sources(self):
        self.assertIn("_ob200.",urls(self.item,"book_inverse")[0])
        self.assertIn("/spot/XYZUSDT/XYZUSDT_",urls(self.item,"tape_spot")[0])
        with self.assertRaises(ValueError):
            plan([dict(coin="XYZ",signal_end="2026-12-25T06:30:00+00:00")])
