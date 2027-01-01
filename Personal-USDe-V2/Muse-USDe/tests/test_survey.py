from __future__ import annotations
from contextlib import closing
from tempfile import TemporaryDirectory
from unittest import TestCase
from muse_watch.survey import (symbols,matched,writer,history,run_length,commit,URL,survey)
from muse_watch.journal import Journal
from muse_watch.engine import Report
from muse_watch.feed import Feed
from muse_watch.config import load
from muse_watch.brief import brief

T=1798300800000


def data():
    def page(*rows):
        return dict(rows=list(rows),ts=T,received=T+30)
    asset=dict(baseCoin="BTC",quoteCoin="USDT",symbol="BTCUSDT",status="Trading")
    short=dict(asset,contractType="LinearPerpetual",settleCoin="USDT")
    cm=dict(asset,contractType="InversePerpetual",settleCoin="BTC",quoteCoin="USD",symbol="BTCUSD")
    quote=dict(symbol="BTCUSDT",ask1Price="100",bid1Price=99.99,bid1Size="10",ask1Size=3)
    p=dict(quote,ask1Price=101.01,bid1Price=101,bid1Size=5,markPrice=100,fundingRate=".00005",
           nextFundingTime=T+300000)
    return dict(s=page(asset),l=page(short),i=page(cm),spot=page(quote),linear=page(p),
                inverse=page(dict(p,symbol="BTCUSD",bid1Size=222)))


def samples():
    return matched("Bybit",data(),T+300)


class SurveyTests(TestCase):
    def test_other_side_and_lot_units(self):
        m=data()
        m["s"]["rows"][0]["lotSizeFilter"]={"basePrecision":"0.0001","minOrderAmt":"5"}
        m["l"]["rows"][0]["lotSizeFilter"]={"qtyStep":"0.001","minNotionalValue":"10"}
        _,q=matched("Bybit",m,T+300)
        left,right=q
        self.assertEqual("0.0001",left["spot_rules"]["step"])
        self.assertEqual("10",left["contract_rules"]["min_value"])
        self.assertEqual(99.99,left["spot_book"][0])
        self.assertEqual(101.01,left["perp_book"][1])
        self.assertEqual(3,right["exit_face"])
        self.assertEqual(100,right["mark"])
        self.assertIsNone(right["contract_rules"]["minimum"])
        self.assertAlmostEqual(101.01/99.99-1,left["reverse_edge"])

    def test_static_endpoints(self):
        self.assertEqual(3,len(URL))
        for mapping in URL.values():
            for url in mapping.values():
                self.assertTrue(url.startswith("https://"))
                self.assertNotIn("private",url)
        for counts,minutes in [(1,2),(2000,5),(0,15)]:
            with self.assertRaises(ValueError):
                survey("unused",["Bybit"],counts,minutes)

    def test_sizes_and_units(self):
        info,rows=samples()
        self.assertEqual(info["matched"],2)
        self.assertEqual(300,rows[0]["top_face"])
        self.assertEqual(222,rows[1]["top_face"])
        self.assertEqual("PAGE_ONLY",rows[0]["quality"])
        self.assertAlmostEqual(.01,rows[1]["edge"])

    def test_market_selection(self):
        p=data()
        p["l"]["rows"][0].update(symbolType="stock")
        self.assertEqual(1,len(list(symbols("Bybit",p))))
        p["i"]["rows"][0]["contractType"]="InverseFutures"
        self.assertEqual([],list(symbols("Bybit",p)))
        p=data()
        p["s"]["rows"][0]["stTag"]="1"
        self.assertEqual([],list(symbols("Bybit",p)))

    def test_uneven_timestamps(self):
        p=data()
        p["linear"]["ts"]=T-7500
        stats,rows=matched("Bybit",p,T)
        self.assertEqual(1,stats["gaps"]["STALE_OR_SKEWED"])
        self.assertEqual("inverse",rows[0]["kind"])
        with self.assertRaises(ValueError):
            matched("Bybit",data(),T+25000)

    def test_binance(self):
        c=dict(status="TRADING",isSpotTradingAllowed=True,baseAsset="BTC",quoteAsset="USDT",symbol="BTCUSDT")
        f=dict(c,contractType="PERPETUAL",marginAsset="USDT",underlyingType="COIN")
        a=dict(symbol="BTCUSDT",time=T,bidPrice=100,askPrice=101,bidQty=40,askQty=2)
        b=dict(symbol="BTCUSDT",time=T,markPrice=100,lastFundingRate=.0001,nextFundingTime=T+3600000)
        sources={k:dict(rows=[r],received=T+20) for k,r in
                    [("s",c),("l",f),("spot",a),("linear",a),("linear_mark",b)]}
        _,out=matched("Binance",sources,T+30)
        self.assertEqual("NO_SPOT_CLOCK",out[0]["quality"])

    def test_okx(self):
        a=dict(baseCcy="ETH",quoteCcy="USDT",state="live",instId="ETH-USDT")
        f=dict(instId="ETH-USD-SWAP",state="live",instCategory="1",ctMult="1",ruleType="normal",
               ctType="inverse",settleCcy="ETH",ctValCcy="USD",ctVal="10")
        x=dict(instId=a["instId"],bidPx=100,askPx=101,bidSz=10,askSz=5,ts=T)
        y=dict(x,instId=f["instId"])
        m=dict(instId=f["instId"],markPx=101,ts=T)
        sources={k:dict(rows=[r]) for k,r in [("s",a),("l",f),("spot",x),("linear",y),("mark",m)]}
        stats,z=matched("OKX",sources,T+10)
        self.assertEqual("EXCHANGE_STAMPS",z[0]["quality"])
        self.assertIsNone(z[0]["visible_rate"])
        self.assertEqual(100,z[0]["top_face"])

    def test_duration(self):
        _,rows=samples()
        info=[(T+n*300000,300000,rows) for n in (0,1,2)]
        self.assertEqual(3,run_length(info)[0]["n"])
        self.assertEqual(1,run_length([info[0],info[2]])[0]["n"])
        self.assertFalse(run_length(info,min_face=800))
        self.assertFalse(run_length(info,friction=.011))
        self.assertFalse(run_length(info+[(T+900000,300000,[])]))

    def test_database(self):
        info,rows=samples()
        with TemporaryDirectory() as root:
            for i in range(3):
                t=T+i*300000
                with closing(writer(root,t)) as db:
                    commit(db,t,300000,{"Bybit":dict(info,status="PUBLIC_SAMPLE")},rows)
            with self.assertRaises(RuntimeError):
                writer(root,T+620000)
            result=history(root,at=T+630000)
            self.assertEqual(2,result["count"])
            self.assertFalse(result["orders_allowed"])
            self.assertIsNone(history(root,at=T+1500000)["count"])


class BriefTests(TestCase):
    def test_severity(self):
        with TemporaryDirectory() as root:
            w=Journal(root,"PUBLIC",T)
            try:
                r=Report(T)
                r.add("ETH","UP",3,"demo")
                w.record(r,Feed(load()))
                self.assertEqual("URGENT",brief(root,T)["stage"])
                self.assertTrue(brief(root,T+30000)["also_check_urgent"])
            finally:
                w.close(at=T+30001)
            self.assertEqual("UNAVAILABLE",brief(root,T+30002)["stage"])
