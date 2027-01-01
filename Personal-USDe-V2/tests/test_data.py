import ast
import asyncio
import unittest
import urllib.parse
from decimal import Decimal as D
from unittest.mock import AsyncMock, patch

from lab import public
from lab.history import settled, history_page, bins, complete
from lab.instruments import ok_leg
from lab.pricing import price
from lab.public import DATA, DAY, read, VENUES, PANEL, BASKET
from lab.risk import tables, credit
from lab.scan import assess, scan
from tests.test_math import pair, spec


class Adapters(unittest.IsolatedAsyncioTestCase):
    async def test_history_pages(self):
        api = AsyncMock()
        def row(t):
            return dict(instId="X-USDT-SWAP",fundingTime=t,realizedRate=".0001",fundingRate=".9")
        api.get.side_effect = [([row(10),row(6)],{}), ([row(1)],{})]
        r = await settled(api,"OKX","X",1,15)
        self.assertEqual(r["rates"],[(1,".0001"),(6,".0001"),(10,".0001")])
        self.assertEqual(api.get.await_args.kwargs["after"],6)

    async def test_history_conflict(self):
        api = AsyncMock()
        api.get.return_value = ([dict(symbol="XUSDT",fundingTime=1,fundingRate=x)
                                 for x in (".1",".2")],{})
        with self.assertRaises(ValueError):
            await settled(api,"Binance","X",0,50)
        with self.assertRaises(ValueError):
            await settled(api,"Binance","X",0,100*DAY)

    async def test_pair_validation(self):
        c = public.Client()
        c.get = AsyncMock(return_value=({"s":"YUSDT"},{}))
        with self.assertRaises(ValueError):
            await c.book("Bybit","X",True)
        with self.assertRaises(ValueError):
            await c.book("OKX","../foo",True)

    async def test_fail_closed(self):
        with patch("lab.scan.instruments",side_effect=TimeoutError("fixture timeout")):
            s = await scan(["X"],VENUES,100,1000)
        self.assertTrue(all(r["direction"] == "BLOCK" for r in s["rows"]))
        self.assertFalse(s["broker_submission"] or s["live"])
        with patch("lab.scan.instruments",return_value={"pairs":{}}):
            s = await scan(["X"],["OKX"],100,1000)
        self.assertIn("DATA_ERROR",s["rows"][0]["flags"])

    def test_nonannualized(self):
        a = history_page("Bybit","X",dict(list=[
            dict(symbol="XUSDT",fundingRateTimestamp=0,fundingRate=".0001"),
            dict(symbol="XUSDT",fundingRateTimestamp=3600000,fundingRate="-.0002")]))
        self.assertEqual(bins(a,0,DAY),[D(-1)])
        self.assertFalse(complete(a,0,DAY))
        self.assertFalse(complete([],0,DAY))
        self.assertRaises(ValueError,history_page,"Binance","X",[
            dict(symbol="YUSDT", fundingTime=1,fundingRate=".0002")])

    def test_contract_scale(self):
        r = dict(state="live",ctValCcy="DOGE",ctType="linear",settleCcy="USDT",ctMult="1",
                 instType="SWAP",instId="DOGE-USDT-SWAP",ctVal="1000",lotSz=".01",minSz=".01",
                 tickSz=".00001")
        self.assertEqual(D(ok_leg(r,False)[1]["step"]),10)
        for k,x in [("state","suspend"),("ctType","inverse"),("expTime","123"),("ctMult","2")]:
            self.assertIsNone(ok_leg({**r,k:x},False))

    def test_gate_cannot_authorize(self):
        m = dict(ts=1090,mark=100,rate=".0001",next=999999)
        h = [(i*DAY//3,".001") for i in range(84)]
        margins = ([(0,100,D(".9"))],[dict(minSz="0", maxSz="100", mmr=".005")],False,[])
        args = (pair(),spec(),m,h,0,28*DAY,margins,150,2000)
        r = assess(*args,None,1100)
        self.assertEqual(r["direction"],"REVIEW_ONLY")
        self.assertFalse(r["orders_enabled"])
        self.assertEqual(r["credited_weight"],0)
        self.assertIn("VETO",assess(*args,"VETO",1100)["flags"])
        self.assertIn("STALE_OR_CLOCK",assess(*args,None,9999)["flags"])
        m["mark"] = 103
        self.assertIn("MARK_GAP",assess(*args,None,1100)["flags"])
        h.clear()
        self.assertIn("HISTORY_GAP",assess(*args,None,1100)["flags"])

    def test_allowlist(self):
        allowed = {"www.okx.com","api.bybit.com","api.binance.com","fapi.binance.com"}
        for url in public.ROUTES.values():
            parsed = urllib.parse.urlsplit(url)
            self.assertEqual(parsed.scheme,"https")
            self.assertIn(parsed.hostname,allowed)
            self.assertNotRegex(parsed.path, r"/(account|private|trade|order|wallet|position/|sapi)(/|$)")
        self.assertIsNone(public.NoRedirect().redirect_request(None))
        paths = list((DATA.parent / "lab").glob("*.py"))
        for path in paths:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for x in ast.walk(tree):
                if isinstance(x,ast.Call) and isinstance(x.func,ast.Attribute):
                    self.assertNotIn(x.func.attr,("post","put","delete","getenv","system","Popen"))
                    if x.func.attr == "Request":
                        self.assertEqual(path.name,"public.py")
                        self.assertEqual(next(y.value.value for y in x.keywords if y.arg=="method"),"GET")


class DatedEvidence(unittest.TestCase):
    def test_records(self):
        total = 0
        for v in VENUES:
            for c in PANEL:
                row = read(DATA / "panel" / f"{v}-{c}.json.gz")
                good = complete(row.get("rates",[]),**read(DATA / "panel/period.json"))
                self.assertEqual(good,c!="TON")
                if good:
                    total += len(row["rates"])
        self.assertEqual(total,19420)

    def test_public_bands(self):
        for v,n in [("OKX",276),("Bybit",267)]:
            raw = read(DATA / "panel" / (v+"-tiers.json.gz"))
            t = tables(v,raw["result"])
            self.assertEqual(sum(credit(1,b,True)>0 for b in t.values()),n)
            self.assertEqual(credit(100,t["SOL"]),0)
            if v=="OKX":
                self.assertEqual(credit(8000,t["SOL"],True),7740)

    def test_raw_book(self):
        raw = read(DATA / "tape/r000.json.gz")
        for v in VENUES:
            s = read(DATA / "catalog" / (v+".json.gz"))["pairs"]
            for c in BASKET:
                x = next(x for x in raw if x["venue"]==v and x["coin"]==c)
                z = price(x,s[c],200)
                self.assertGreater(z["cost_bp"],29)
                self.assertLessEqual(z["used"],200)
                self.assertEqual(z["q"] % z["step"],0)
