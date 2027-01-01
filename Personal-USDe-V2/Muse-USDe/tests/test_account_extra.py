"""Tests are performed with transient in-memory fixtures, never an owner credential or address."""
import base64
import json
import os
from unittest import TestCase,skipUnless
from unittest.mock import patch
from importlib.util import find_spec
from muse_watch.account_api import Unavailable,unpack
from muse_watch.account_extra import collect_extra,prepare,coinbase_header,next_robin,RH_PATH,pages,robin_header
from muse_watch.account_risk import summarize
from muse_watch.config import ms


class Fixture:
    def __init__(self,**pages):
        self.pages=pages
    def start(self):
        pass
    def get(self,which,cursor=None):
        return self.pages[which]


class Extra(TestCase):
    def test_robin_url_allowlist(self):
        path="https://trading.robinhood.com"+RH_PATH
        self.assertEqual("abc",next_robin(path+"?cursor=abc"))
        for v in ("https://bad.example"+RH_PATH+"?cursor=abc",path+"?evil=1",path+"?cursor=1&cursor=2",
                  path.replace("trading/","trades/")+"?cursor=1"):
            with self.assertRaises(Unavailable):
                next_robin(v)
        with self.assertRaises(Unavailable):
            list(pages("Robinhood",Fixture(spot={"results":[],"next":path+"?cursor=same"})))

    def test_multiple_holdings(self):
        r=Fixture(spot={"next":None,"results":[dict(account_number=n,asset_code="ETH",total_quantity=.3,
                                                    quantity_available_for_trading=.2) for n in ["PRIV1","PRIV2"]]})
        v=collect_extra("Robinhood",r)
        q=summarize(v,ms(),focus=["ETH"],details=True)
        self.assertAlmostEqual(.6,q["coins"]["ETH"]["observed_coin"])
        self.assertNotIn("PRIV1",json.dumps(q))
        self.assertFalse(any("WITHOUT" in a["code"] for a in q["warnings"]))

    def test_cb_spot_private_projection(self):
        a=dict(uuid="PRIVATE",currency="BTC",available_balance={"currency":"BTC","value":"1.10"},
               hold={"currency":"BTC","value":"0.02"})
        r=Fixture(spot=dict(accounts=[a],has_next=False))
        with patch.dict(os.environ,{},clear=True):
            v=collect_extra("Coinbase",r)
        t=summarize(v,ms(),focus=["BTC"],details=True)
        self.assertAlmostEqual(1.12,t["coins"]["BTC"]["observed_coin"])
        self.assertNotIn("PRIVATE",json.dumps(t))
        self.assertEqual(t["scope"],"SPOT ONLY")

    def test_hl_post_has_no_signing(self):
        with patch.dict(os.environ,{"MUSE_HYPERLIQUID_ADDRESS":"0x"+"1"*40},clear=True):
            host,method,path,h,body=prepare("Hyperliquid","perps")
            self.assertEqual(("api.hyperliquid.xyz","POST","/info"),(host,method,path))
            self.assertEqual({"Content-Type":"application/json"},h)
            self.assertEqual("clearinghouseState",json.loads(body)["type"])
            with self.assertRaises(Unavailable):
                prepare("Hyperliquid","exchange")
        with patch.dict(os.environ,{"MUSE_HYPERLIQUID_ADDRESS":"invalid"},clear=True),self.assertRaises(Unavailable):
            prepare("Hyperliquid","spot")

    def test_hl_balance_is_not_mapped_from_wrapped(self):
        d=dict(time=ms(),crossMarginSummary={"accountValue":"5"},crossMaintenanceMarginUsed=".5",withdrawable=2,
            assetPositions=[dict(position=dict(szi="-3",positionValue="300",entryPx=100,
                            leverage=dict(type="cross"),coin="BTC",liquidationPx=124))])
        r=Fixture(spot=dict(balances=[dict(coin="UBTC",total="3",hold="0")]),perps=d)
        v=collect_extra("Hyperliquid",r)
        t=summarize(v,ms(),origin="PUBLIC_ADDRESS")
        self.assertFalse(t["origin_authenticated"])
        self.assertIsNone(t["coins"]["BTC"]["coin_gap_fraction"])
        self.assertAlmostEqual(next(iter(v.contracts.values()))["mark"],100)
        d["time"]-=30000
        with self.assertRaises(Unavailable):
            collect_extra("Hyperliquid",r)

    def test_reject_empty_errors(self):
        for v in ("Coinbase","Hyperliquid","Robinhood"):
            with self.assertRaises(Unavailable):
                unpack(v,200,b'{"error": "sensitive"}',ms())
            self.assertEqual({},unpack(v,200,b'{}',ms()))

    @skipUnless(find_spec("cryptography") and find_spec("jwt"),"optional crypto libraries unavailable")
    def test_es256_claims(self):
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import serialization as st
        import jwt
        key=ec.generate_private_key(ec.SECP256R1())
        pem=key.private_bytes(st.Encoding.PEM,st.PrivateFormat.PKCS8,st.NoEncryption()).decode()
        with patch.dict(os.environ,{"MUSE_COINBASE_KEY":"sample","MUSE_COINBASE_SECRET":pem},clear=True):
            _,method,route,h,_=prepare("Coinbase","spot","a?b")
            self.assertEqual("GET",method)
            self.assertTrue(route.endswith("?cursor=a%3Fb"))
            encoded=h["Authorization"].split(" ")[1]
            c=jwt.decode(encoded,key.public_key(),algorithms=["ES256"])
            self.assertEqual(c["exp"]-c["nbf"],120)
            self.assertEqual(c["uri"],"GET api.coinbase.com/api/v3/brokerage/accounts")
            self.assertEqual(jwt.get_unverified_header(encoded)["kid"],"sample")
            with self.assertRaises(Unavailable):
                coinbase_header("/other")

    @skipUnless(find_spec("cryptography"),"optional crypto library unavailable")
    def test_robin_authorized_get(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        k=Ed25519PrivateKey.generate()
        raw=base64.b64encode(k.private_bytes_raw()).decode()
        with patch.dict(os.environ,{"MUSE_ROBINHOOD_KEY":"sample","MUSE_ROBINHOOD_SECRET":raw},clear=True):
            h=robin_header(RH_PATH)
            text="sample"+h["x-timestamp"]+RH_PATH+"GET"
            k.public_key().verify(base64.b64decode(h["x-signature"]),text.encode())
            with self.assertRaises(Unavailable):
                robin_header("/other")

class Cross(TestCase):
    def setUp(self):
        from types import SimpleNamespace
        from muse_watch.account_views import View
        self.a=SimpleNamespace(venue="Coinbase",gap=False,last=View("Coinbase","SPOT ONLY"))
        self.a.last.balance("BTC","SPOT",.1)
        self.b=SimpleNamespace(venue="Bybit",gap=False,last=View("Bybit","UNIFIED"))
        self.b.last.position("BTCUSDT","BTC","linear","short",.1,50000.,53000.,61100.,2,5,"cross")

    def test_lower_confidence_cross(self):
        from muse_watch.account import compare_pair
        z=compare_pair("BTC",self.a,self.b,3000)
        self.assertEqual(z["state"],"REVIEW")
        self.assertEqual(z["external_margin_credit"],0)
        self.assertEqual(z["coin_gap_fraction"],0.)
        self.assertFalse(z["asset_identity_confirmed"])
        self.a.last.holdings["BTC"]["SPOT"]["amount"]=.08
        self.assertEqual(compare_pair("BTC",self.a,self.b,3000)["state"],"URGENT")

    def test_no_silent_merge(self):
        from muse_watch.account import compare_pair
        self.assertEqual(compare_pair("BTC",self.a,self.b,5001)["state"],"DATA_GAP")
        self.b.last.balance("BTC","UTA",.1)
        self.assertEqual(compare_pair("BTC",self.a,self.b,20)["issue"],"ADDITIONAL_INVENTORY")

    def test_cannot_duplicate_pair(self):
        from muse_watch.account import comparisons
        with self.assertRaises(ValueError):
            comparisons(["BTC:Coinbase:Bybit","BTC:Coinbase:Binance"],["Coinbase","Bybit","Binance"])
