import asyncio
from argparse import Namespace
from io import StringIO
from contextlib import redirect_stdout
import json
from pathlib import Path
import time
import unittest
from unittest.mock import patch
from muse_watch.account_api import Credentials,Unavailable
from muse_watch.account_events import Events
from muse_watch.account_link import public_join
from muse_watch.account_views import View
from muse_watch.account_stream import (Monitor,request,accepted,login,message,client_type,main,control)
from muse_watch.config import ms

A=1000000
KEY="unit-test-key"
SECRET="test-secret-no-value"


def args():
    return Namespace(interval=30,public_root=None,details=False,reserve=.02,limit=.03,focus=(),
                     products=("UM","CM"))


def view(venue="Bybit",line=110):
    v=View(venue,"TEST")
    v.position("COINUSDT","COIN","linear","short",4,70,100,line,2,5,"cross")
    return v


def frame(q=4,seq=10,sym="COINUSDT",**extra):
    item=dict(category="linear",positionIdx=0,symbol=sym,size=str(q),side="Sell" if q else "",
              seq=seq,positionStatus="Normal",markPrice="100",liqPrice="180")
    return dict(topic="position",creationTime=A,data=[dict(item,**extra)])


def market(hi=112,lo=99):
    q=dict(symbol="COINUSDT",mark=100,mark_high=hi,mark_low=lo,ts=A+2100)
    return dict(mode="PUBLIC",fresh=True,effective="REVIEW",at=A+2400,valid_until=A+22400,
                orders_allowed=False,account_known=False,observations=[q],peak_unresolved=1)


class TestEvents(unittest.TestCase):
    def test_no_dcp(self):
        self.assertEqual(request("Bybit")["args"],["position","wallet"])
        self.assertEqual([m["channel"] for m in request("OKX")["args"]],
                         ["balance_and_position","liquidation-warning"])
        with self.assertRaises(Unavailable):
            request("Binance")

    def test_message(self):
        with self.assertRaises(ValueError):
            message('{"event":"login","event":"error"}')
        with self.assertRaises(Unavailable):
            message("[]")
        self.assertFalse(accepted("Bybit",{"op":"auth","success":"false"}))
        self.assertFalse(accepted("OKX",{"event":"login","code":"60009"}))

    def test_redirect(self):
        t=client_type()
        e=RuntimeError()
        self.assertIs(t.process_redirect(None,e),e)

    def test_no_clearance_from_ack(self):
        outstanding={"balance_and_position","liquidation-warning"}
        control("OKX",{"event":"subscribe","arg":{"channel":"balance_and_position"}},outstanding)
        self.assertEqual(outstanding,{"liquidation-warning"})
        with self.assertRaises(Unavailable):
            control("OKX",{"event":"channel-conn-count-error"},outstanding)
        with self.assertRaises(Unavailable):
            control("Bybit",{"op":"subscribe","success":False},set())

    def test_reduced_first_push(self):
        a=Events("Bybit").parse(frame(2),A,view())[0]
        self.assertEqual(a["priority"],3)
        self.assertIn("SHORT_DOWN_OR_CLOSED",a["check"])
        self.assertNotIn("size",a)
        self.assertNotIn("quantity",a)

    def test_sequence_not_global(self):
        z=Events("Bybit")
        z.parse(frame(),A)
        a=z.parse(frame(2,sym="OTHERUSDT"),A)[0]
        self.assertNotIn("SHORT_DOWN_OR_CLOSED",a["check"])
        a=z.parse(frame(4,seq=9),A)[0]
        self.assertIn("ORDERING_UNCERTAIN",a["check"])
        a=z.parse(frame(0,seq=11),A)[0]
        self.assertIn("SHORT_DOWN_OR_CLOSED",a["check"])

    def test_no_change_not_execution(self):
        z=Events("Bybit")
        a=z.parse(frame(),A,view())[0]
        self.assertEqual(a["priority"],1)
        self.assertEqual(a["check"],["NO_QUANTITY_CHANGE_CONFIRMED"])
        zero=z.parse(frame(0,seq=11,positionIdx=1,side="Buy"),A,view())[0]
        self.assertNotIn("SHORT_DOWN_OR_CLOSED",zero["check"])

    def test_liq_or_adl(self):
        for status in ("Adl","Liq"):
            a=Events("Bybit").parse(frame(1,positionStatus=status),A)[0]
            self.assertIn("PLATFORM_"+status.upper(),a["check"])
            self.assertEqual(a["priority"],3)
        a=Events("Bybit").parse(frame(1,liqPrice="105"),A)[0]
        self.assertIn("REPORTED_LINE_NEAR",a["check"])
        self.assertEqual(a["priority"],3)

    def test_invalid_positions(self):
        z=Events("Bybit")
        with self.assertRaises(Unavailable):
            z.parse(frame(),A+15001)
        with self.assertRaises(ValueError):
            z.parse(frame(float("nan")),A)
        with self.assertRaises(Unavailable):
            z.parse({"topic":"order","data":[{}],"creationTime":A},A)

    def test_wallet_is_partial(self):
        row=dict(accountType="UNIFIED",accountMMRate="0.82",coin=[dict(coin="BTC",walletBalance="1234")])
        z=Events("Bybit").parse(dict(topic="wallet",data=[row],creationTime=A),A)[0]
        self.assertEqual(z["priority"],3)
        self.assertTrue(z["needs_snapshot"])
        self.assertNotIn("1234",json.dumps(z))

    def test_okx(self):
        z=Events("OKX")
        def parse(kind,**kw):
            p=dict(arg=dict(channel="balance_and_position"),data=[dict(pTime=A,eventType=kind,**kw)])
            return z.parse(p,A)[0]
        a=parse("snapshot",balData=[dict(ccy="BTC",cashBal=123456)])
        self.assertIn("MAY_BE_SPLIT",a["check"])
        self.assertNotIn("123456",json.dumps(a))
        self.assertEqual(parse("adl")["priority"],3)
        b=parse("filled",posData=[dict(instType="SWAP",instId="COIN-USDT-SWAP",pos="0")])
        self.assertEqual(b["priority"],3)
        self.assertNotIn("URL",json.dumps(parse("URL")))
        r=z.parse(dict(arg=dict(channel="liquidation-warning"),data=[dict(instId="TEST-USDT")]),A)[0]
        self.assertEqual(r["priority"],3)

    def test_simulation_no_access(self):
        z=StringIO()
        with patch.object(Credentials,"environment",side_effect=AssertionError()),redirect_stdout(z):
            self.assertEqual(main(["--demo"]),0)
        self.assertEqual(len(z.getvalue().splitlines()),3)


class TestJoin(unittest.TestCase):
    def link(self,s,now=A+3000,v=None):
        return public_join(v or view(),A,A+2000,s,now)

    def test_peak_vs_current(self):
        a=self.link(market())
        self.assertEqual(a["state"],"URGENT")
        r=next(iter(a["linked"].values()))
        self.assertGreater(r["reported_gap_now"],0)
        self.assertLess(r["reported_gap_at_sample_high"],0)
        self.assertIn("SAMPLED_LINE_CROSS",r["check"])
        self.assertFalse(a["liquidation_model_verified"])

    def test_future_and_stale(self):
        a=market()
        self.assertEqual(self.link(a,now=A+2300)["state"],"DATA_GAP")
        self.assertEqual(self.link(a,now=A+65000)["reason"],"STALE_ACCOUNT")
        self.assertEqual(self.link(dict(a,fresh=False))["reason"],"STALE_MARKET")
        self.assertEqual(self.link(dict(a,mode="REPLAY"))["state"],"DATA_GAP")
        a["observations"][0]["ts"]=A-100
        x=self.link(a)
        self.assertEqual(next(iter(x["linked"].values()))["state"],"AWAITING_NEW_MARK")

    def test_gaps_or_other_market(self):
        a=self.link(market(),v=view(line=None))
        self.assertIsNone(next(iter(a["linked"].values()))["reported_gap_now"])
        a=self.link(dict(market(),observations=[]))
        self.assertEqual(a["not_monitored"],["COINUSDT"])
        a=self.link(dict(market(),effective="DATA_GAP"))
        self.assertEqual(a["priority"],3)
        with self.assertRaises(ValueError):
            self.link(market(),v=view("OKX"))


class FakeStream:
    def __init__(self,replies):
        self.replies=iter(replies)
        self.commands=[]

    async def send(self,data):
        self.commands.append(json.loads(data)["op"])

    async def recv(self):
        try:
            return json.dumps(next(self.replies))
        except StopIteration:
            raise EOFError()


class TestStream(unittest.IsolatedAsyncioTestCase):
    async def test_auth_denied(self):
        sink=[]
        m=Monitor("Bybit",args(),sink.append)
        sock=FakeStream([{"op":"auth","success":False,"ret_msg":SECRET}])
        with self.assertRaises(Unavailable) as caught:
            await m.receive(sock,Credentials("Bybit",KEY,SECRET),time.monotonic()+1)
        self.assertNotIn(SECRET,str(caught.exception))
        self.assertEqual(sock.commands,["auth"])

    async def test_okx_controls(self):
        sink=[]
        m=Monitor("OKX",args(),sink.append)
        sock=FakeStream([dict(event="login",code="0"),
            dict(event="subscribe",arg=dict(channel="liquidation-warning")),
            dict(event="subscribe",arg=dict(channel="balance_and_position")),
            dict(arg={"channel":"liquidation-warning"},data=[dict(instId="BT-USDT-SWAP",msg=SECRET)])])
        with self.assertRaises(EOFError):
            await m.receive(sock,Credentials("OKX",KEY,SECRET,"dummy"),time.monotonic()+1)
        self.assertEqual(sock.commands,["login","subscribe"])
        self.assertEqual([x["phase"] for x in sink],["SUBSCRIBED","PUSH"])
        self.assertEqual(sink[-1]["priority"],3)
        self.assertNotIn(SECRET,json.dumps(sink))

    async def test_bybit_sequence(self):
        sink=[]
        m=Monitor("Bybit",args(),sink.append)
        sock=FakeStream([dict(op="auth",success=True),dict(op="subscribe",success=True),
                         dict(frame(2),creationTime=ms()),dict(frame(1,11),creationTime=ms())])
        with self.assertRaises(EOFError):
            await m.receive(sock,Credentials("Bybit",KEY,SECRET),time.monotonic()+1)
        self.assertEqual(sock.commands,["auth","subscribe"])
        self.assertTrue(sink[-1]["pending_recheck"])
        self.assertEqual(sink[-1]["state"],"URGENT")
        m.lost("TRANSPORT")
        self.assertFalse(sink[-1]["subscribed"])
        self.assertNotIn(SECRET,json.dumps(sink))

    async def test_event_during_rest(self):
        sink=[]
        m=Monitor("Bybit",args(),sink.append)
        m.tracker.last=view()
        async def during(fn):
            m.signal()
            m.disabled=True
            return {"state":"REVIEW"}
        with patch("asyncio.to_thread",side_effect=during):
            await m.read_account(time.monotonic()+1)
        self.assertTrue(sink[-1]["raced_update"])
        self.assertTrue(sink[-1]["pending_recheck"])
        self.assertLess(m.reviewed,m.pending)

    async def test_missing_configuration_offline(self):
        sink=[]
        with patch.dict("os.environ",{},clear=True):
            p=Monitor("Bybit",args(),sink.append)
            self.assertTrue(await p.run(time.monotonic()+1))
        self.assertEqual(sink[-1]["phase"],"STOPPED")
        self.assertTrue(any(x.get("issue")=="MISSING_VM_SECRET" for x in sink))
        self.assertFalse(any(x["orders_allowed"] for x in sink))


if __name__=="__main__":
    unittest.main()
