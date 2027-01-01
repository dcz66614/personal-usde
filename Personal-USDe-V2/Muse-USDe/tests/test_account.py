"""No network. Official field shapes with made-up quantities only. No access to the real environment."""
from __future__ import annotations
from argparse import Namespace
from unittest.mock import patch
import base64
import contextlib
import hashlib
import hmac
import io
import json
import os
import unittest
from muse_watch.account import Tracker,demo_snapshot,main
from muse_watch.account_api import Credentials,Reader,Unavailable,signed,unpack,ENDPOINTS
from muse_watch.account_risk import summarize,mirror
from muse_watch.account_views import collect,by_pages,View

T=1700000000123


def creds(v):
    return Credentials(v,"FAKE_A","dummy-secret","dummy-pass")


def cfg(**kw):
    return Namespace(**dict(dict(products=["UM","CM"],focus=[],details=False,reserve=.02,limit=.03),**kw))


def sign(s):
    return hmac.digest(b"dummy-secret",s.encode(),"sha256")


def codes(r):
    return {z["code"] for z in r["warnings"]}


class Api(unittest.TestCase):
    def test_closed_allowlist(self):
        self.assertEqual(len(ENDPOINTS),23)
        for name,(venue,host,path,private,keys) in ENDPOINTS.items():
            self.assertNotRegex(path.lower(),"withdraw|order|trade|cancel|leverage|transfer")
            a,b,h=signed(creds(venue),name,{},T)
            self.assertEqual((host,path),(a,b.split("?")[0]))
            if not private:
                self.assertNotIn("FAKE_A",repr((a,b,h)))
        for evil in ("../positions","trade","https://example.org/"):
            with self.assertRaises(Unavailable):
                signed(creds("OKX"),evil,{},T)
        with self.assertRaises(Unavailable):
            signed(creds("Bybit"),"cm_balance",{},T)
        with self.assertRaises(Unavailable):
            signed(creds("Binance"),"cm_balance",{"redirect":"x"},T)

    def test_bybit_get_bytes(self):
        host,path,h=signed(creds("Bybit"),"by_positions",dict(cursor="10=3:4",category="inverse"),T)
        self.assertEqual("api.bybit.com",host)
        q="category=inverse&cursor=10%3D3%3A4"
        self.assertEqual("/v5/position/list?"+q,path)
        self.assertEqual(sign(str(T)+"FAKE_A5000"+q).hex(),h["X-BAPI-SIGN"])
        self.assertEqual(str(T),h["X-BAPI-TIMESTAMP"])

    def test_binance_get_bytes(self):
        host,path,h=signed(creds("Binance"),"bn_spot",dict(omitZeroBalances="true"),T)
        q="omitZeroBalances=true&recvWindow=5000&timestamp="+str(T)
        self.assertEqual("/api/v3/account?"+q+"&signature="+sign(q).hex(),path)
        self.assertEqual("api.binance.com",host)
        self.assertEqual(h["X-MBX-APIKEY"],"FAKE_A")

    def test_okx_get_bytes(self):
        host,path,h=signed(creds("OKX"),"ok_balance",{},T)
        self.assertEqual(host,"www.okx.com")
        self.assertEqual(path,"/api/v5/account/balance")
        self.assertEqual(h["OK-ACCESS-TIMESTAMP"],"2023-11-14T22:13:20.123Z")
        self.assertEqual(base64.b64decode(h["OK-ACCESS-SIGN"]),sign("2023-11-14T22:13:20.123ZGET"+path))
        self.assertEqual(h["OK-ACCESS-PASSPHRASE"],"dummy-pass")
        self.assertNotIn("dummy",repr(creds("OKX")))

    def test_redaction(self):
        for v,code,raw in [
            ("Bybit",200,b'{"retCode":10002,"retMsg":"dummy-secret"}'),
            ("OKX",200,b'{"code":"50011","msg":"dummy-secret"}'),
            ("Binance",400,b'{"code":-2015,"msg":"dummy-secret"}'),
            ("Bybit",200,b'{"retCode":0,"time":0,"result":{}}'),
            ("Binance",200,b'{"x":1,"x":2}'),("OKX",403,b"dummy-secret"),
            ("Binance",200,b'{"x":NaN}'),("OKX",200,b'{"data":null,"code":"0"}')]:
            with self.assertRaises(Unavailable) as err:
                unpack(v,code,raw,T)
            self.assertNotIn("dummy",str(err.exception))

    def test_redirect_not_followed(self):
        with patch("muse_watch.account_api.HTTPSConnection") as mock:
            c=mock.return_value
            c.getresponse.return_value.status=302
            c.getresponse.return_value.read.return_value=b"private data"
            with self.assertRaises(Unavailable):
                Reader(creds("Bybit")).get("by_info")
            self.assertEqual(mock.call_count,1)
            self.assertEqual(c.request.call_args.args[:2],("GET","/v5/account/info"))
            c.close.assert_called_once()

    def test_public_cache_only(self):
        with patch("muse_watch.account_api.HTTPSConnection") as mock:
            c=mock.return_value
            c.getresponse.return_value.status=200
            c.getresponse.return_value.read.return_value=b'{"ok":true}'
            r=Reader(creds("Binance"))
            for _ in range(2):
                r.get("cm_contract")
                r.get("cm_balance")
            self.assertEqual(mock.call_count,3)
            self.assertEqual(list(r.cache),["/dapi/v1/exchangeInfo"])

    def test_missing_key_gap_no_fallback(self):
        with patch.dict(os.environ,{},clear=True),patch("muse_watch.account_api.HTTPSConnection") as mock:
            output=io.StringIO()
            with contextlib.redirect_stdout(output):
                code=main(["--venues","Bybit","OKX","Binance"])
            self.assertEqual(2,code)
            self.assertEqual(len(output.getvalue().splitlines()),3)
            self.assertIn("MISSING_VM_SECRET",output.getvalue())
            mock.assert_not_called()


class Source:
    def __init__(self,**rows):
        self.rows=rows
    def start(self):
        pass
    def get(self,route,**q):
        z=self.rows[route]
        return z(q) if callable(z) else z


def bn():
    return Source(
        bn_spot=dict(accountType="SPOT",balances=[dict(asset="ETH",free=1.,locked=.01),
                      dict(asset="BTC",free=.02,locked=0.)]),
        um_balance=dict(totalMarginBalance="10.",totalMaintMargin="8.5",availableBalance="0",assets=[]),
        cm_balance=dict(assets=[dict(asset="BTC",walletBalance=".08",availableBalance=".005",
                                marginBalance=".08",maintMargin=".001")]),
        um_positions=[dict(symbol="ETHUSDT",positionAmt="-1",positionSide="BOTH",entryPrice="1000",
             markPrice="1100",liquidationPrice="1150",isolatedWallet="2",isolatedMargin="1",adl=4)],
        um_contract=dict(symbols=[dict(symbol="ETHUSDT",underlyingType="COIN",baseAsset="ETH",status="TRADING",
                                       marginAsset="USDT",quoteAsset="USDT")]),
        cm_positions=[dict(symbol="BTCUSD_PERP",positionAmt="-5",positionSide="SHORT",entryPrice="5000",
             markPrice="4200",liquidationPrice="0",marginType="cross")],
        cm_contract=dict(symbols=[dict(symbol="BTCUSD_PERP",underlyingType="COIN",baseAsset="BTC",quoteAsset="USD",
             marginAsset="BTC",contractStatus="TRADING",contractSize=100)]),
        cm_adl=[dict(symbol="BTCUSD_PERP",adlQuantile=dict(LONG=0,SHORT=3,HEDGE=0))])


def by():
    return Source(
        by_info=dict(marginMode="REGULAR_MARGIN",unifiedMarginStatus=6),
        by_balance=dict(list=[dict(accountType="UNIFIED",accountMMRate=".70",totalMaintenanceMargin="7",
            totalMarginBalance="10",totalAvailableBalance="3",
            coin=[dict(coin="BTC",walletBalance=1.1,spotBorrow=.10,borrowAmount=.10,
                       marginCollateral=True,collateralSwitch=False)])]),
        by_positions=dict(category="inverse",list=[dict(symbol="BTCUSD",size=5000,side="Sell",avgPrice="5000",
                markPrice=8000,liqPrice="",positionStatus="Normal",adlRankIndicator=4,isReduceOnly=True)],
                nextPageCursor=""),
        by_instrument=dict(list=[dict(symbol="BTCUSD",settleCoin="BTC",baseCoin="BTC",quoteCoin="USD",
                                      status="Trading")]))


def ok():
    return Source(
        ok_info=[dict(acctLv="3",perm="read_only")],
        ok_balance=[dict(mgnRatio="1.25",adjEq="125",mmr="100",availEq="34",
                         details=[dict(ccy="BTC",cashBal="0.1",availBal=".04",liab="0")])],
        ok_positions=[dict(instId="BTC-USD-SWAP",instType="SWAP",posSide="net",pos="-3",mgnMode="cross",
                     avgPx=6000,markPx=7200,liqPx="",adl="5",mgnRatio="1.25")],
        ok_contract=[dict(instId="BTC-USD-SWAP",instType="SWAP",ctType="inverse",ctVal="100",ctMult="2",
                     ctValCcy="USD",settleCcy="BTC",state="live")])


class Accounts(unittest.TestCase):
    def test_binance_does_not_credit_spot_twice(self):
        v=collect("Binance",bn(),("CM","UM"))
        r=summarize(v,T,details=True)
        btc=r["coins"]["BTC"]
        self.assertAlmostEqual(0.,btc["coin_gap_fraction"])
        self.assertAlmostEqual(-.168,btc["inverse_debit_capacity_proxy"])
        self.assertTrue({"INVERSE_PRINCIPAL_DEFICIT","HIGH_MM_USAGE","LIQUIDATION_NEAR","ADL_PRIORITY",
                         "LOCKED_COIN","NO_FREE_MARGIN"}.issubset(codes(r)))
        self.assertEqual(3,r["priority"])
        self.assertEqual(3,r["positions"]["BTCUSD_PERP/short/cross"]["adl"])
        self.assertIsNone(r["positions"]["BTCUSD_PERP/short/cross"]["liq"])

    def test_no_fabricated_balance(self):
        x=bn()
        x.rows["bn_spot"]["balances"]=[]
        v=collect("Binance",x,("UM",))
        report=summarize(v,T)
        self.assertIsNone(report["coins"]["ETH"]["coin_gap_fraction"])
        self.assertIn("BALANCE_UNKNOWN",codes(report))
        self.assertFalse(report["entire_account_covered"])

    def test_uta_wallet_debt(self):
        v=collect("Bybit",by(),("CM",))
        r=summarize(v,T,details=True)
        self.assertAlmostEqual(1.,r["coins"]["BTC"]["observed_coin"])
        self.assertTrue({"BORROWED_COIN_REVIEW","COLLATERAL_SWITCH_OFF","INVERSE_RESERVE_UNKNOWN",
                         "VENUE_REDUCE_ONLY","LIQUIDATION_PRICE_UNKNOWN","MM_USAGE_WATCH"}.issubset(codes(r)))
        self.assertFalse(r["collateral_verified"])

    def test_okx_multiplier_and_coverage(self):
        v=collect("OKX",ok(),("CM","UM"))
        r=summarize(v,T,details=True)
        self.assertAlmostEqual(.80,r["margins"]["CROSS_USD"]["mm_usage"])
        self.assertAlmostEqual(.10,r["coins"]["BTC"]["short_principal"])
        self.assertIn("HIGH_MM_USAGE",codes(r))
        self.assertEqual(3,r["priority"])
        self.assertNotIn("PREFER_READ_ONLY_KEY",codes(r))

    def test_okx_linear_and_no_pid(self):
        x=ok()
        x.rows["ok_positions"][0].update(posSide="short",pos="2",instId="BTC-USDT-SWAP",posId="PRIVATE_UID")
        x.rows["ok_contract"][0].update(instId="BTC-USDT-SWAP",ctType="linear",ctValCcy="BTC",
                                         settleCcy="USDT",ctMult="1",ctVal=".05")
        x.rows["ok_info"][0].update(perm="trade,read_only",uid="PRIVATE_UID")
        r=summarize(collect("OKX",x,("CM","UM")),T)
        self.assertAlmostEqual(0.,r["coins"]["BTC"]["coin_gap_fraction"])
        self.assertIn("PREFER_READ_ONLY_KEY",codes(r))
        self.assertNotIn("PRIVATE_UID",json.dumps(r))
        self.assertNotIn("entry",json.dumps(r))
        self.assertNotIn("quantity",json.dumps(r))
        self.assertNotIn("cashBal",json.dumps(r))

    def test_missing_page_is_never_accepted(self):
        for cursor in (None,"duplicate"):
            f=Source(by_positions=dict(category="inverse",list=[],nextPageCursor=cursor))
            with self.assertRaises(Unavailable):
                list(by_pages(f,"inverse"))
        p=by()
        p.rows["by_positions"]["list"]*=2
        with self.assertRaises(Unavailable):
            collect("Bybit",p,("CM",))

    def test_mirror_ttl_and_exchange_scopes(self):
        d=demo_snapshot(T)
        for t in (T+21000,T-3000):
            with self.assertRaises(Unavailable):
                mirror(d,t)
        with self.assertRaises(Unavailable):
            mirror(dict(d,accountID="x"),T)
        with self.assertRaises(Unavailable):
            summarize(mirror(d,T),T,View("OKX","ignored"))

    def test_shrink_and_disappearance(self):
        a=demo_snapshot(T)
        p=mirror(a,T)
        a["positions"][0].update(units=80.,adl=5)
        q=mirror(a,T)
        r=summarize(q,T,p)
        self.assertTrue({"ADL_RISING","SHORT_SHRANK_CHECK_BOTH_LEGS","QUANTITY_MISMATCH"}.issubset(codes(r)))
        self.assertNotIn("VENUE_ADL",codes(r))
        a["positions"]=[]
        z=summarize(mirror(a,T),T,q)
        self.assertIn("SHORT_DISAPPEARED_CHECK_BOTH_LEGS",codes(z))
        self.assertIn("SPOT_WITHOUT_OBSERVED_SHORT",codes(z))

    def test_hold_after_gap_and_recovery(self):
        f=by()
        a=Tracker("Bybit",cfg(products=["CM"]))
        a.reader=f
        self.assertTrue(a.once()["positions"])
        f.rows["by_positions"]["list"]=None
        r=a.once()
        self.assertEqual(r["state"],"DATA_GAP")
        self.assertIsNone(r["positions"])
        f.rows["by_positions"]["list"]=[]
        z=a.once()
        self.assertIn("PRIOR_READ_GAP",codes(z))
        self.assertIn("SHORT_DISAPPEARED_CHECK_BOTH_LEGS",codes(z))
        self.assertEqual(a.once()["unresolved_missing_shorts"],["BTC"])

    def test_unsuitable_venue_position(self):
        x=bn()
        x.rows["um_contract"]["symbols"][0]["underlyingType"]="EQUITY"
        v=collect("Binance",x,("UM",))
        r=summarize(v,T)
        self.assertIn("UNMAPPED_CONTRACT",codes(r))
        self.assertFalse(r["positions"])

    def test_reject_bad_side_and_duplicates(self):
        f=bn()
        f.rows["cm_positions"][0]["positionSide"]="LONG"
        with self.assertRaises(Unavailable):
            collect("Binance",f,("CM",))
        with self.assertRaises(Unavailable):
            collect("Binance",f,("CM","CM"))

    def test_synthetic_demo_offline(self):
        with patch.dict(os.environ,{},clear=True),patch("muse_watch.account_api.HTTPSConnection") as mock:
            s=io.StringIO()
            with contextlib.redirect_stdout(s):
                self.assertEqual(0,main(["--demo"]))
            rows=[json.loads(x) for x in s.getvalue().splitlines()]
            self.assertTrue(all(not x["live"] and not x["account_observed"] for x in rows))
            self.assertEqual(["REVIEW","URGENT","URGENT","DATA_GAP"],[x["state"] for x in rows])
            mock.assert_not_called()
