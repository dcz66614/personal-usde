import unittest
from survival.choice_cost import (compare,decide,panel,Frame,DAY,OBS,FACE,NONE,EQUAL,FAST,
                                   STICKY,RESERVE)


class TestChoice(unittest.TestCase):
    def setUp(self):
        self.n=("A","B")
        self.hi={"A":.106,"B":.058}
        self.lo={"B":.12,"A":.035}
        self.earn={"A":.001,"B":-.001}
        self.rows=[Frame(i*DAY,.04,self.hi,self.hi if i<28 else self.lo,self.earn) for i in range(56)]

    def test_conservation(self):
        x=compare(self.rows,self.n,FAST,28,60)
        self.assertEqual((x["on"],x["starts"],x["switch"],x["negative"]),(56,2,1,28))
        self.assertAlmostEqual(x["net"],-.006*2*FACE*365/56)
        self.assertAlmostEqual(x["net"]-x["bill"],x["edge"])

    def test_hurdle_keeps_by_cost(self):
        self.assertEqual(decide("B",STICKY,self.n,None,self.hi,.04,.006),"B")
        self.assertEqual(decide("B",STICKY,self.n,None,self.hi,.04,.002),"A")
        self.assertEqual(decide(NONE,STICKY,self.n,None,self.hi,.04,.006),"A")

    def test_cash_first(self):
        self.assertEqual(decide(NONE,RESERVE,self.n,self.hi,self.hi,.04,.006),NONE)
        self.assertEqual(decide("A",RESERVE,self.n,self.hi,self.hi,.04,.006),"A")
        self.assertEqual(decide("A",RESERVE,self.n,self.lo,self.hi,.04,.006),NONE)
        no=compare(self.rows,self.n,NONE,28,60)
        self.assertEqual((no["edge"],no["starts"],no["on"]),(0.,0,0))

    def test_no_cost_duplication(self):
        x=compare(self.rows,self.n,EQUAL,1,60)
        self.assertEqual(x["starts"],1)
        self.assertAlmostEqual(x["fee_apr"],0.)
        self.assertAlmostEqual(x["drag"],.006*FACE*365/56)

    def test_mark_no_lookahead(self):
        # Today's receipt and yesterday's fee never reach the selector.
        d={v:{i*DAY:.0001 for i in range(30)} for v in self.n}
        t=29*DAY
        d["A"][t]=-.014
        d["A"][t-DAY]=-.022
        z=panel(d,{t:.02},t,t+DAY)[0]
        self.assertEqual(z.recent["A"],z.recent["B"])
        self.assertAlmostEqual(z.long["A"],.0365)
        self.assertAlmostEqual(z.paid["A"],-.014)
        del d["B"][0]
        with self.assertRaises(ValueError):
            panel(d,{t:.02},t,t+DAY)

    def test_fee_once_when_reentering(self):
        a,b=self.hi,self.lo
        rates=(a,b,a)
        z=[Frame(i*DAY,.04,self.hi,r,self.earn) for i,r in enumerate(rates)]
        x=compare(z,self.n,RESERVE,1,1)
        self.assertEqual((x["starts"],x["withdraw"],x["switch"],x["on"]),(2,1,0,2))
        self.assertAlmostEqual(x["unallocated"],.04/3)

    def test_skip(self):
        x=compare(self.rows,self.n,"A",28,60,phase=1,miss=True)
        self.assertEqual((x["missed"],x["on"],x["starts"]),(1,55,1))
        self.assertAlmostEqual(x["fee_apr"],54*.001*FACE*365/56)

    def test_gaps(self):
        for bad in (self.rows[:19]+self.rows[20:],[]):
            with self.assertRaises(ValueError):
                compare(bad,self.n,FAST,1,5)
        with self.assertRaises(ValueError):
            compare(self.rows,self.n,FAST,7,5,phase=7)
