"""No account access. Validate the 2026 Coinbase Global Derivatives wire schema using synthetic data."""
import json
import os
from unittest import TestCase,skipUnless
from unittest.mock import patch
from importlib.util import find_spec
from muse_watch.account_api import Unavailable
from muse_watch.account_global import GlobalReader,decode,margin_group,AUTH,HOST
from muse_watch.account_extra import collect_extra,coinbase_header,prepare
from muse_watch.account_views import View
from muse_watch.account_risk import summarize
from muse_watch.config import ms


def margin():
    return dict(currency="USDC",margin_balance=100.,maintenance_margin=20.,available_funds=33.)


def position():
    return dict(average_price=82,mark_price=100,size=-200.,size_currency=-2.,kind="future",
        direction="sell",maintenance_margin=5.,instrument_name="ETH_USDC-PERPETUAL",
        user_id=845672,isolated=True,estimated_liquidation_price=1000000.)


class Fixture:
    def __init__(self):
        self.store=dict(spot=dict(accounts=[],has_next=False),positions=[position()],
            summaries=dict(email="TEST_PRIVATE",summaries=[margin()],
                 isolated_account_summaries=[dict(id=845672,summaries=[margin()])]))
    def start(self):
        pass

    def get(self,name,cursor=None):
        return self.store[name]


class TestGlobal(TestCase):
    def collect(self,f):
        with patch.dict(os.environ,{"MUSE_COINBASE_GLOBAL":"1"},clear=True):
            return collect_extra("Coinbase",f)

    def test_project(self):
        v=self.collect(Fixture())
        self.assertEqual(2,len(v.margins))
        p=next(iter(v.contracts.values()))
        self.assertEqual(("short","isolated",2.,None),(p["side"],p["mode"],p["base"],p["liq"]))
        z=json.dumps(summarize(v,ms(),details=True))
        for word in ("TEST_PRIVATE","845672","1000000"):
            self.assertNotIn(word,z)
        self.assertIn("LIQUIDATION_PRICE_UNKNOWN",z)

    def test_retired(self):
        with patch.dict(os.environ,{"MUSE_COINBASE_PORTFOLIO":"old"},clear=True):
            with self.assertRaisesRegex(Unavailable,"INTX_RETIRED"):
                collect_extra("Coinbase",Fixture())
            with self.assertRaisesRegex(Unavailable,"NO_ROUTE"):
                prepare("Coinbase","portfolio")

    def test_derivative_missing(self):
        f=Fixture()
        f.store.pop("positions")
        with self.assertRaises(KeyError):
            self.collect(f)

    def test_legacy_size_unconfirmed(self):
        f=Fixture()
        for u in (None,0,25):
            f.store["positions"][0]["size_currency"]=u
            v=self.collect(f)
            self.assertFalse(v.contracts)
            self.assertIn("UNCONFIRMED_SIZE",v.flags)

    def test_linear(self):
        f=Fixture()
        f.store["positions"][0].update(size=-2.,isolated=False)
        v=self.collect(f)
        self.assertEqual(2.,next(iter(v.contracts.values()))["base"])

    def test_instrument(self):
        f=Fixture()
        for code in ("BTC-PERPETUAL","ETH-USD","ETH_USDT-PERPETUAL"):
            f.store["positions"][0]["instrument_name"]=code
            v=self.collect(f)
            self.assertFalse(v.contracts)
            self.assertIn("UNMAPPED_CONTRACT",v.flags)

    def test_isolation(self):
        f=Fixture()
        f.store["summaries"].pop("isolated_account_summaries")
        self.assertIn("ISOLATED_SCOPE_UNPROVEN",self.collect(f).flags)

    def test_margin_once(self):
        a=dict(margin(),total_margin_balance_usd=500.,total_maintenance_margin_usd=25.)
        b=dict(a,currency="ETH")
        v=View("Coinbase","TEST")
        margin_group(v,[a,b],"GLOBAL")
        self.assertEqual(1,len(v.margins))
        self.assertEqual(.05,v.margins["GLOBAL_CROSS_USD"]["mm_usage"])
        b["total_margin_balance_usd"]=300.
        with self.assertRaises(Unavailable):
            margin_group(View("Coinbase","TEST"),[a,b],"GLOBAL")

    def test_margin_warning(self):
        f=Fixture()
        f.store["summaries"]["isolated_account_summaries"][0]["summaries"][0]["margin_balance"]=5.
        r=summarize(self.collect(f),ms())
        self.assertEqual("URGENT",r["state"])

    def test_rpc_fails(self):
        for bad in ({"id":0,"result":[]},{"error":{}},{"id":1},{"id":True,"result":[]}):
            with self.assertRaises(Unavailable):
                decode({"jsonrpc":"2.0",**bad},1)
        with self.assertRaises(Unavailable):
            GlobalReader(None).get("unsupported")

    @patch("muse_watch.account_global.HTTPSConnection")
    @patch("muse_watch.account_extra.coinbase_header",return_value={"Authorization":"Bearer demo-auth"})
    def test_private_reads_only(self,header,make):
        resp=make.return_value.getresponse.return_value
        resp.status=200
        reply=lambda result: json.dumps(dict(id=1,jsonrpc="2.0",result=result)).encode()
        resp.read.side_effect=[
              reply(dict(access_token="demo-opaque",expires_in=900,token_type="bearer")),
              reply(dict(summaries=[margin()])),reply([position()])]
        reader=GlobalReader(None)
        reader.get("summaries")
        reader.get("positions")
        header.assert_called_once_with(AUTH)
        calls=make.return_value.request.call_args_list
        self.assertEqual(3,len(calls))
        self.assertTrue(all(m.args[0]=="drb.coinbase.com" for m in make.call_args_list))
        self.assertEqual(("POST","/api/v2/public/auth"),calls[0].args)
        params=json.loads(calls[0].kwargs["body"])["params"]
        self.assertEqual(params,dict(grant_type="coinbase_cdp",token="demo-auth"))
        self.assertNotIn("Authorization",calls[0].kwargs["headers"])
        for name,c in zip(("get_account_summaries","get_positions"),calls[1:]):
            self.assertEqual(("GET","/api/v2/private/"+name+"?include_isolated=true"),c.args)
            self.assertEqual(c.kwargs["headers"]["Authorization"],"Bearer demo-opaque")
            self.assertIsNone(c.kwargs["body"])
        self.assertNotIn("demo",str(reader))

    def test_server_environment_and_freshness(self):
        good=dict(jsonrpc="2.0",result=[],usOut=ms()*1000,testnet=False)
        self.assertEqual(decode(good),[])
        for x in (dict(testnet=True),dict(usOut=(ms()-30000)*1000),dict(usOut="bad")):
            with self.assertRaises(Unavailable):
                decode({**good,**x})

    def test_reset_on_failure(self):
        r=GlobalReader(None)
        with patch.object(r,"_request",side_effect=[dict(access_token="demo-opaque",expires_in=900),
                                                     Unavailable("PERMISSION_OR_REGIONAL")]):
            with self.assertRaises(Unavailable):
                r.get("positions")
            self.assertIsNone(r._bearer)

    @skipUnless(find_spec("jwt") and find_spec("cryptography"),"optional dependencies")
    def test_local_jwt(self):
        import jwt
        from cryptography.hazmat.primitives import serialization as ser
        from cryptography.hazmat.primitives.asymmetric.ec import generate_private_key,SECP256R1
        k=generate_private_key(SECP256R1())
        pem=k.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption()).decode()
        with patch.dict(os.environ,{"MUSE_COINBASE_KEY":"fixture","MUSE_COINBASE_SECRET":pem},clear=True):
            signed=coinbase_header(AUTH)["Authorization"].split(" ")[1]
            body=jwt.decode(signed,k.public_key(),algorithms=["ES256"])
            self.assertEqual(body["uri"],"POST drb.coinbase.com/api/v2/public/auth")
            with self.assertRaises(Unavailable):
                coinbase_header("/api/v2/private/unlisted")
