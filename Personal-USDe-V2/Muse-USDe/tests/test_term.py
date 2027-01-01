import unittest
from copy import deepcopy
from datetime import datetime,timezone
from unittest.mock import patch
from urllib.parse import urlsplit
from muse_watch.term_data import (catalog_routes,quote_routes,dates,parse_book,levels,
                unwrap,VENUES,COINS,futures,spot_spec)
from muse_watch.term import sample,Limits,calculate,report,DAY
from muse_watch.config import iso


def utc(y,m,d):
    return int(datetime(y,m,d,8,tzinfo=timezone.utc).timestamp()*1000)


class TermTests(unittest.TestCase):
    def setUp(self):
        self.t=t=utc(2026,12,27)
        self.a=Limits(bill_pct=4.)
        e=t+90*DAY
        self.s=dict(venue="TEST",coin="BTC",contract="TEST",expiry=e,step=100,minimum=100,
              delivery_utc=iso(e),delivery_fee=.0005,delivery_source="assumption",step_coin=.000001,
              min_coin=.000001,min_spot_value=5.,spot_grid_assumed=False)
        def book(b,a):
            return dict(a=[(a,1e7)],b=[(b,1e7)],t=t)
        self.m=dict(spot=book(99.99,100.),future=book(104.,104.01),fx=book(.9999,1.0001),
            quote_start=t-250,quote_end=t,mark=104.,index=100.,clock_lead=0,span=1,max_age=1,
            times=dict(spot=t,future=t,index=t,mark=t,fx=t))

    def test_known_venue_names(self):
        t=utc(2027,3,26)
        for v,sym in zip(VENUES,("BTCUSD_270326","BTC-USD-270326","BTCUSDH27","BTC-26MAR27")):
            self.assertEqual(dates(v,"BTC",sym,t),t)
            with self.assertRaises(ValueError):
                dates(v,"ETH",sym,t)
            with self.assertRaises(ValueError):
                dates(v,"BTC",sym,t+DAY)
            routes=list(catalog_routes(v,COINS).values())+list(quote_routes(v,"BTC",sym).values())
            for url in routes:
                p=urlsplit(url)
                self.assertEqual(p.scheme,"https")
                self.assertIsNone(p.username)
                self.assertNotIn("private",url)
                self.assertNotIn("account",url)
                self.assertNotIn("apiKey",url)
                self.assertNotIn("trade/",url)
                self.assertIn(p.hostname,("api.binance.com","dapi.binance.com",
                    "www.deribit.com","api.bybit.com","www.okx.com"))

    def test_ineligible(self):
        for v,c,s in (("BTC","BTC","test"),("OKX","BTC","BTC-USDT-SWAP"),
                      ("Binance","ETH","ETHUSD_PERP"),("Bybit","SOL","SOLUSDH27"),
                      ("Deribit","BTC","../lookup")):
            with self.assertRaises(ValueError):
                quote_routes(v,c,s)
        with self.assertRaises(ValueError):
            dates("Deribit","ETH","ETH-19MAR27",utc(2027,3,19))

    def test_stale(self):
        self.m["span"]=3001
        q=calculate(self.s,self.m,self.a)
        self.assertEqual(q["mode"],"CLOCK_UNVERIFIED")
        self.assertIn("TIME_MISMATCH",q["issues"])
        self.m["times"]["spot"]=None
        self.assertIn("MISSING_VENUE_CLOCK",calculate(self.s,self.m,self.a)["issues"])

    def test_money_and_stress(self):
        q=calculate(self.s,self.m,self.a)
        self.assertGreaterEqual(q["initial_extra_coin"],q["coin_principal"]*.003)
        self.assertGreater(q["net_flat_usdc"],q["net_exit_50_usdc"])
        self.assertGreater(q["net_exit_50_usdc"],q["net_exit_200_usdc"])
        self.assertLess(q["net_exit_1000_usdc"],0)
        self.assertLess(q["both_close_net_usdc"],0)
        self.assertEqual(q["mode"],"MANUAL_REVIEW")
        self.assertFalse(q["orders_allowed"])
        self.assertGreater(q["tolerance_to_1000_bp"],50)
        self.assertAlmostEqual(q["gross_simple_pct"],4*365/90)
        self.assertAlmostEqual(q["need_usdc"],q["full_single_leg_usdc"]*.06*90/365)

    def test_worse_price(self):
        q=calculate(self.s,self.m,self.a)
        self.m["future"]["b"]=[(104.,50.),(102.,100.)]
        z=calculate(self.s,self.m,self.a)
        self.assertGreater(z["full_single_leg_usdc"],q["full_single_leg_usdc"])
        self.assertAlmostEqual(z["contract_bid"],100/(50/104+50/102))
        self.assertNotIn("REFERENCE_DIVERGENCE",z["issues"])
        self.m["future"]["b"]=[(104.,50.),(101.,100.)]
        self.assertIn("REFERENCE_DIVERGENCE",calculate(self.s,self.m,self.a)["issues"])

    def test_budgets_and_charges(self):
        q=calculate(self.s,self.m,self.a)
        r=calculate(self.s,self.m,Limits(leg_budget=50,bill_pct=4.,wire_bp=20))
        self.assertIn("SINGLE_LEG_BUDGET",r["issues"])
        self.assertAlmostEqual(q["net_flat_usdc"]-r["net_flat_usdc"],r["full_single_leg_usdc"]*.002)
        self.assertEqual(calculate(self.s,self.m,Limits(face=50))["mode"],"INCOMPATIBLE_FACE")
        self.assertIn("BILL_UNKNOWN",sample(Limits())["issues"])

    def test_no_usdt(self):
        self.m["fx"]=None
        q=calculate(self.s,self.m,self.a)
        self.assertEqual(q["spot_quote"],"USDC")
        self.assertAlmostEqual(q["full_single_leg_usdc"],q["spot_paid_quote"])
        self.assertGreater(q["net_flat_usdc"],2.)

    def test_bad_settings(self):
        for args in (dict(face=True),dict(spot_bp=-1.),dict(delivery_bp=105.),
                     dict(fx_bp=float("nan")),dict(bill_pct=44.),dict(leg_budget=0.)):
            with self.assertRaises(ValueError):
                Limits(**args)

    def test_incomplete(self):
        for key in ("future","spot","fx"):
            m=deepcopy(self.m)
            m[key]["b"][0]=(m[key]["b"][0][0],.000001)
            r=calculate(self.s,m,self.a)
            self.assertEqual(r["mode"],"INSUFFICIENT_DEPTH")
            self.assertNotIn("simple_apr_pct",r)

    def test_stable(self):
        self.m["fx"]["b"]=[(.99,1e7)]
        self.assertIn("STABLE_PROXY",calculate(self.s,self.m,self.a)["issues"])

    def test_binance_depth(self):
        x=dict(lastUpdateId=352,T=self.t,E=self.t+5,bids=[["40000","2"]],asks=[["40001","3"]])
        m=parse_book("Binance","BTCUSD_270326",x,"future",100)
        self.assertEqual(m["b"][0][1],200.)
        self.assertEqual(m["t"],self.t)
        self.assertIsNone(parse_book("Binance","BTCUSDT",x,"spot",1.)["t"])
        x["asks"]=[["39999","30"]]
        with self.assertRaises(ValueError):
            parse_book("Binance","BTCUSD_270326",x,"future",100)

    def test_data_gaps(self):
        with self.assertRaises(ValueError):
            levels([(10,2),(10,3)],1,1.)
        with self.assertRaises(ValueError):
            unwrap({"s":"public"},{})
        g=list(report("Bybit",["BTC"],[],self.a))
        self.assertEqual(g[0]["mode"],"PUBLIC_DATA_GAP")

    def test_quarter_filter(self):
        z=dict(instType="FUTURES",instId="BTC-USD-270326",state="live",ctType="inverse",ctValCcy="USD",
               ctVal="100",ctMult="1",settleCcy="BTC",lotSz=".1",minSz=".1",expTime=str(utc(2027,3,26)))
        f=futures("OKX","BTC",dict(data=[z]),self.t)[0]
        self.assertEqual((f["step"],f["minimum"]),(10.,10.))
        self.assertEqual(futures("OKX","BTC",dict(data=[dict(z,settleCcy="USDT")]),self.t),[])
        with self.assertRaises(ValueError):
            futures("OKX","BTC",dict(data=[z,z]),self.t)

    def test_mismatched_spot(self):
        with self.assertRaises(ValueError):
            spot_spec("OKX","BTC",dict(data=[dict(instId="BTC-USDT",instType="SPOT",
                state="live",baseCcy="ETH",quoteCcy="USDT")]))

    def test_synthetic(self):
        with patch("socket.socket.connect",side_effect=RuntimeError("not offline")):
            q=sample(self.a)
            self.assertTrue(q["synthetic"])
            self.assertFalse(q["account_known"])
            self.assertTrue(q["paper_only"])
