import unittest
from survival.collect_krw import (MINUTE,HOUR,DAY,START,END,timestamp,next_month,
        month,previous_month,stamp,url,ticks,walk)


class KoreanCalendar(unittest.TestCase):
    def setUp(self):
        self.d=timestamp("2025-08-19")
        self.m=month(self.d)
        self.h=self.d+8*HOUR
        self.t=self.h+5*MINUTE

    def test_months(self):
        self.assertEqual(previous_month(START),timestamp("2023-12-01"))
        self.assertEqual(next_month(timestamp("2024-02-29")),timestamp("2024-03-01"))
        self.assertEqual(previous_month(END),timestamp("2026-11-01"))

    def test_routes(self):
        self.assertIn("count=200",url("API3","months",END))
        self.assertIn("/minutes/60?",url("API3","minutes/60",self.d+DAY))
        for c in ("A/B","BTC/","AAA&IP"):
            with self.assertRaises(ValueError):
                url(c,"months",END)
        with self.assertRaises(ValueError):
            url("BTC","days",END+DAY)

    def test_clock(self):
        row=dict(market="KRW-API3",unit=1,candle_date_time_utc=stamp(self.t,"Upbit")[:-1],
                candle_date_time_kst=stamp(self.t,"Bithumb"),candle_acc_trade_volume=1)
        self.assertEqual(ticks("API3","minutes/1",self.t+MINUTE,[row]),[self.t])
        for z in ([row,row],[dict(row,unit=60)],[dict(row,market="KRW-BTC")],
                  [dict(row,candle_date_time_kst=stamp(self.t+MINUTE,"Bithumb"))]):
            with self.assertRaises(ValueError):
                ticks("API3","minutes/1",self.t+MINUTE,z)
        with self.assertRaises(ValueError):
            ticks("API3","months",END,[row])

    def test_first_clock(self):
        pages={"months":[self.m],"days":[self.d],"minutes/60":[self.h],"minutes/1":[self.t]}
        self.assertEqual(walk("API3",lambda c,k,u:pages[k])[1],self.t)
        for k,prior in (("days",self.m-DAY),("minutes/60",self.d-HOUR),("minutes/1",self.h-MINUTE)):
            bad=dict(pages)
            bad[k]=[prior]
            with self.assertRaises(ValueError):
                walk("API3",lambda c,key,u:bad[key])

    def test_no_evidence(self):
        self.assertEqual(walk("TEST",lambda *a:[])[-1],"NO_RECORDED_MONTH")
        self.assertEqual(walk("TEST",lambda *a:[timestamp("2020-01-01")])[-1],"EARLIER_MONTH")


from survival.krw import first,study,label,high,buckets
from survival.needle import BARRIERS


class Exposure(unittest.TestCase):
    def test_history(self):
        d=timestamp("2025-08-19")
        self.assertEqual(label(None,d),"NO_CURRENT_CODE")
        self.assertEqual(label([],d),"NO_HISTORY")
        self.assertEqual(label([month(d)],d),"NO_FULL_MONTH")
        self.assertEqual(label([previous_month(d)],d),"NO_FULL_MONTH")
        self.assertEqual(label([previous_month(d),next_month(d)],d),"NO_FULL_MONTH")
        self.assertEqual(label([START,previous_month(d)],d),"PRIOR_CALENDAR")
        self.assertEqual(label([START,previous_month(d),month(d)],d),"PRIOR_CALENDAR")
        self.assertEqual(label([START,month(d)],d),"LAPSE")

    def test_compare(self):
        d=timestamp("2025-08-19")
        rec={d-k*DAY:(1,1.1,.95,1) for k in (1,14,15,28)}
        rec[d]=(1,BARRIERS["margin_100"],.9,1.5)
        row=first("TEST",[month(d)],d+5*HOUR,"OBSERVED_IN_WINDOW",rec)
        self.assertIsNone(row["prior_28"])
        self.assertEqual(row["prior_14"],1.1)
        self.assertIsNone(high(rec,d-DAY))
        a=study([row,dict(symbol="Y")])
        self.assertEqual(a[0]["event_floor"],1)
        self.assertEqual(a[0]["other_floor"],0)
        self.assertEqual(a[1]["n"],0)

    def test_unknowns(self):
        w=dict(major=False,krw="NO_CURRENT_CODE",coin="A",start="2025-05-01",later=None,
              previous=.15,short=.2,prior_flag=True,factor=2.3)
        rows=buckets([w,dict(w,coin="B",later=.20,factor=None)])
        self.assertFalse(any(x["rule"]=="joint13" for x in rows))
        r=next(x for x in rows if x["rule"]=="over13" and x["period"]=="all")
        self.assertEqual((r["n"],r["mark_known"],r["later_visible"]),(2,1,1))
        self.assertEqual((r["after60"],r["double"],r["floor"]),(0,1,1))
