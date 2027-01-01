import unittest
from survival.rebound import candidate,rolling,details,events,group,DAY
from survival.needle import Bar


def bar(close,hi=None,low=None):
    return Bar(close,hi or close,low or close,close,0.,0)


class Intrahour(unittest.TestCase):
    def test_precheck(self):
        a=[0,"1","1.2","1","1"]
        b=[0,"1","1.8","1","1"]
        self.assertTrue(candidate(b,a))
        self.assertFalse(candidate(a,b))
        self.assertTrue(candidate(a,[0,"1","1",".6","1"]))

    def setUp(self):
        self.t=20000*DAY
        self.rows={i:bar(100.) for i in range(-60,20)}

    def test_no_low_high_lookahead(self):
        self.rows[0]=bar(70.,100.,10.)
        self.assertEqual(events(self.rows,self.t),[])

    def test_midnight(self):
        self.rows[-2]=bar(45.)
        r=events(self.rows,self.t)
        x=next(d for d in r if d["window"]==60 and d["barrier"]==2.)
        self.assertEqual(x["anchor"],-2)
        self.assertEqual(x["minute"],0)
        self.assertEqual(x["room_180"],0)
        self.assertFalse(x["same_150"])
        self.assertLess(x["instant"],2)

    def test_earlier_close_latest_tie(self):
        self.rows[0]=bar(100.,201.)
        out=events(self.rows,self.t)
        self.assertEqual(len(out),12)
        self.assertTrue(all(x["same_180"] and x["anchor"]==-1 for x in out))
        self.assertTrue(all(x["room_150"] is None for x in out))

    def test_space(self):
        self.rows[0]=bar(100.,180.)
        self.rows[6]=bar(100.,200.)
        # The equal minimum at minute 5 resets the baseline. Earlier announcements
        # about another reference don't get to count.
        z=next(r for r in events(self.rows,self.t) if r["barrier"]==2 and r["window"]==60)
        self.assertTrue(z["same_180"])
        self.rows[-1]=bar(99.)
        z=next(r for r in events(self.rows,self.t) if r["barrier"]==2 and r["window"]==60)
        self.assertEqual(z["room_180"],5)

    def test_first_only(self):
        for j in (0,2,5,6):
            self.rows[j]=bar(110.,220.)
        hits=events(self.rows,self.t)
        self.assertEqual(len(hits),12)
        self.assertEqual({r["minute"] for r in hits},{0})
        rows=[dict(symbol="X",session="Y",eligible=True,hit_vs_utc=False,**r) for r in hits]
        line=next(x for x in group(rows) if x["barrier"]==2 and x["window"]==1)
        self.assertEqual(line["events"],1)
        self.assertEqual(line["outside_utc"],1)
        self.assertEqual(line["gone_before_close"],1)

    def test_clock(self):
        del self.rows[-1]
        self.rows[0]=bar(100.,300.)
        self.assertEqual(events(self.rows,self.t),[])
        with self.assertRaises(ValueError):
            list(rolling({1:bar(1),0:bar(1)},1))
