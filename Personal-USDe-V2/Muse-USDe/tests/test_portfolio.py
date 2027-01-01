"""Binance Portfolio Margin isolated from classic and Pro account shapes."""
from unittest import TestCase
from unittest.mock import patch
import io
from contextlib import redirect_stderr
from muse_watch.account import main
from muse_watch.account_views import collect
from muse_watch.account_risk import summarize
from muse_watch.account_api import ENDPOINTS,Unavailable

T=1790000000000


class Source:
    def __init__(self):
        self.seen=[]
        self.margin=dict(accountStatus="NORMAL",uniMMR="2.5",accountMaintMargin="400",
                        accountEquity="1000",actualEquity="1200",totalAvailableBalance="420")
        self.wallet=dict(asset="BTC",totalWalletBalance="1.03",crossMarginAsset="0.2",
                   umWalletBalance="0",cmWalletBalance=".83",crossMarginLocked="0",
                   negativeBalance="0",crossMarginBorrowed="0",crossMarginInterest="0")

    def start(self):
        pass

    def get(self,k,**kw):
        self.seen.append(k)
        if k=="pm_info":
            return self.margin
        if k=="pm_balance":
            return [self.wallet]
        um=k in ("pm_um_positions","um_contract","pm_um_adl")
        s="ETHUSDT" if um else "BTCUSD_PERP"
        if k in ("pm_um_positions","pm_cm_positions"):
            return [dict(symbol=s,positionAmt=-.5 if um else -100,positionSide="SHORT",
                   entryPrice="1000" if um else "10000",markPrice="1000" if um else "15000",
                   liquidationPrice="0" if um else "34000")]
        if k in ("um_contract","cm_contract"):
            return dict(symbols=[dict(symbol=s,underlyingType="COIN",baseAsset="ETH" if um else "BTC",
                   quoteAsset="USDT" if um else "USD",marginAsset="USDT" if um else "BTC",
                   contractSize=100,status="TRADING",contractStatus="TRADING")])
        if k in ("pm_um_adl","pm_cm_adl"):
            return [dict(symbol=s,adlQuantile=dict(SHORT=1 if um else 2,LONG=0,HEDGE=0))]
        raise AssertionError(k)


def inspect(source):
    return summarize(collect("Binance",source,("UM","CM"),portfolio=True),T,details=True)


class PM(TestCase):
    def test_shared_wallet(self):
        src=Source()
        x=inspect(src)
        self.assertEqual(8,len(src.seen))
        self.assertNotIn("bn_spot",src.seen)
        self.assertTrue(all(ENDPOINTS[k][1]=="papi.binance.com" for k in src.seen if k.startswith("pm_")))
        p=x["coins"]["BTC"]
        self.assertAlmostEqual(1.03,p["observed_coin"])
        self.assertAlmostEqual(1.,p["short_principal"])
        self.assertAlmostEqual(.03,p["coin_gap_fraction"])
        self.assertIsNone(p["inverse_debit_capacity_proxy"])
        self.assertIsNone(p["margin_credit"])
        self.assertEqual(2,x["positions"]["BTCUSD_PERP/short/portfolio"]["adl"])
        self.assertAlmostEqual(.4,x["margins"]["PAPI_UNIFIED_USD"]["mm_usage"])
        self.assertIn("PM_NATIVE_ALLOCATION_UNKNOWN",{w["code"] for w in x["warnings"]})

    def test_unverified_not_zero(self):
        for field,val in (("negativeBalance",1),("crossMarginInterest",.001),
                          ("crossMarginBorrowed",.1),("cmWalletBalance",1.02),("totalWalletBalance",None)):
            s=Source()
            s.wallet[field]=val
            z=inspect(s)
            self.assertIsNone(z["coins"]["BTC"]["coin_gap_fraction"])

    def test_status_and_risk(self):
        s=Source()
        s.margin["accountStatus"]="REDUCE_ONLY"
        self.assertEqual("URGENT",inspect(s)["state"])
        s.margin.update(accountStatus="NORMAL",uniMMR="1.2")
        self.assertIn("PM_AT_OR_BELOW_120",[x["code"] for x in inspect(s)["warnings"]])
        s.margin["accountStatus"]="unexpected"
        with self.assertRaises(ValueError):
            inspect(s)
        with self.assertRaises(Unavailable):
            collect("Bybit",Source(),("UM",),portfolio=True)
        with self.assertRaises(SystemExit),redirect_stderr(io.StringIO()),patch("muse_watch.account.Tracker") as p:
            main(["--demo","--binance-pm"])
        p.assert_not_called()
