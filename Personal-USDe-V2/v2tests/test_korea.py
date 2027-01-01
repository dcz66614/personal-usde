import unittest
from survival.collect_korea import MINUTE,WINDOW,url,decode,stamp
from survival.common import timestamp
from survival.korea import analyze,group,best,local_press


class Korea(unittest.TestCase):
    def setUp(self):
        self.t=timestamp("2025-08-19")+450*MINUTE
        self.row=dict(sample=self.t,coin="API3",event="2025-08-19",sized=True,jump=1.14,group="hit")

    def test_article_clock(self):
        self.assertEqual(local_press("2025-08-19","16:30"),self.t)
        self.assertEqual(best({"height":{"lead":""},"pace":{"lead":"0"}}),0)
        self.assertIsNone(best({"pace":{"lead":""}}))
        self.assertEqual(best({"height":{"lead":"2"},"pace":{"lead":"17"}}),17)

    def test_zones(self):
        self.assertEqual(stamp(self.t,"Bithumb"),"2025-08-19T16:30:00")
        self.assertEqual(stamp(self.t,"Upbit"),"2025-08-19T07:30:00Z")
        self.assertIn("T19%3A30%3A00",url("Bithumb","KRW-API3",self.t))
        self.assertIn("T07%3A30%3A00Z",url("Upbit","KRW-API3",self.t,True))
        with self.assertRaises(ValueError):
            url("Upbit","KRW-API3/sub",self.t)

    def test_decode(self):
        a=dict(market="KRW-API3",candle_date_time_utc="2025-08-19T07:30:00",
               candle_date_time_kst="2025-08-19T16:30:00",unit=1,candle_acc_trade_volume=.1)
        self.assertEqual([self.t],decode([a],"KRW-API3",self.t+MINUTE,1))
        for vals,t in (([a],self.t),([a,a],self.t+MINUTE),([dict(a,unit=3)],self.t+MINUTE),
                       ([dict(a,candle_acc_trade_volume=0)],self.t+MINUTE)):
            with self.assertRaises(ValueError):
                decode(vals,"KRW-API3",t,200)

    def test_unknown(self):
        self.assertEqual(analyze(self.row,"Upbit",False)["state"],"NO_CURRENT_MATCH")
        x=analyze(self.row,"Upbit",True,lambda *args:[])
        self.assertEqual(x["state"],"NO_EARLY_DATA")

    def test_first(self):
        def read(v,m,t,prior):
            return [] if prior else [t+35*MINUTE]
        a=analyze(self.row,"Upbit",True,read)
        self.assertEqual(a["minutes_to_first"],35)
        self.assertEqual(a["state"],"FIRST_IN_WINDOW")
        self.assertEqual(len(group([a])),5)

    def test_conflict(self):
        with self.assertRaises(ValueError):
            analyze(self.row,"Upbit",True,lambda v,m,t,p:[t-MINUTE] if p else [t])

    def test_before(self):
        a=analyze(self.row,"Upbit",True,lambda v,m,t,p:[t-MINUTE,t])
        self.assertEqual(a["state"],"TRADED_EARLIER")
        self.assertIsNone(a["minutes_to_first"])
