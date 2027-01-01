from dataclasses import replace
import unittest
from survival.alert15 import STEP,audit,trigger,leads,reduce_rows
from survival.intraday import Print
from survival.common import START, utc


def series():
    return [Print(START+i*STEP,100,100,100,100,100,100,100,0.,False) for i in range(20)]


class Timing(unittest.TestCase):
    def test_lookback(self):
        x=series()[:5]
        self.assertEqual((False,False,False),trigger(x))
        self.assertIsNone(trigger(x[:4]))
        self.assertIsNone(trigger(x[:-1]+[replace(x[-1],time=x[-1].time+STEP)]))
        x[-1]=replace(x[-1],spot_close=95.)
        self.assertEqual((True,False,True),trigger(x))

    def test_first_hit(self):
        x=series()
        x[8]=replace(x[8],spot_close=94.)
        x[12]=replace(x[12],high=140.)
        s,events,missing=audit("X",{p.time:p for p in x})
        event=next(e for e in events if e["threshold"]==.2)
        self.assertEqual(utc(START+12*STEP),event["utc"])
        self.assertEqual(45,event["one"])
        row=next(r for r in reduce_rows(s,events) if r["signal"]=="one" and r["threshold"]==.2)
        self.assertEqual(4,row["positive_windows"])
        self.assertEqual(1,row["events"])
        self.assertEqual(1,row["min45"])
        self.assertEqual(5,missing["past"])

    def test_hit_without_warning(self):
        x=series()
        x[11]=replace(x[11],high=201.,mark_close=176.)
        _,events,_=audit("X",{p.time:p for p in x})
        self.assertTrue(events)
        for e in events:
            self.assertIsNone(e["one"])

    def test_same_bar_separated(self):
        a=leads(START,{START:(True,False,True)})
        self.assertEqual(0,a["one"])
        self.assertIsNone(a["two"])
