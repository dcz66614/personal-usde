import unittest
from survival.weekly import (drawdown,span_return,run_below,aggregate,DAY)
from survival.common import timestamp


class Weekly(unittest.TestCase):
    def test_fully_past_draw(self):
        p={i*DAY:100 for i in range(-56,2)}
        p[0]=80
        p[DAY]=1000
        self.assertAlmostEqual(drawdown(p,0),-.2)
        del p[-42*DAY]
        with self.assertRaises(KeyError):
            drawdown(p,0)

    def test_actual_timestamp(self):
        x=dict(ts=1000,rate=1)
        y=dict(ts=1000+10*86400,rate=1.001)
        r,a=span_return(x,y)
        self.assertAlmostEqual(r,.001)
        self.assertAlmostEqual(a,1.001**36.5-1)
        with self.assertRaises(ValueError):
            span_return(y,x)

    def test_streak_break_at_gap_or_new_high(self):
        x=[dict(start="2026-01-"+s,excess=z) for s,z in
           [("01",-1),("08",-.1),("15",0),("22",-.1),("29",-.1)]]
        self.assertEqual(run_below(x),dict(n=2,first="2026-01-01",last_start="2026-01-08"))
        self.assertEqual(run_below(x[1:2]+x[-2:])["n"],2)
        self.assertEqual(run_below([])["n"],0)
        self.assertEqual(aggregate([],4)["observed"],0)
