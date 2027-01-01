from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch
import argparse
import json
import unittest

from muse_watch import scout as S
from muse_watch.config import FROZEN,iso
from muse_watch.scout_link import linked
from muse_watch.session import plan,parser,Health,route_internal
from muse_watch.account_views import View
from muse_watch.binance_link import Comparison,exposure,identity

T=1704067200000
A="TESTUSDT"
B="TEST-USDT-SWAP"


def rows(venue="Bybit"):
    if venue=="Bybit":
        return [dict(status="Trading",baseCoin=c,symbol=c+"USDT",quoteCoin="USDT",settleCoin="USDT",
                 contractType="LinearPerpetual") for c in ("BTC","ETH","TEST")]
    return [dict(state="live",ctValCcy=c,instId=c+"-USDT-SWAP",instType="SWAP",ctType="linear",
            settleCcy="USDT",instCategory="1",ruleType="normal",ctMult="1") for c in ("BTC","ETH","TEST")]


def contract(venue):
    v=View(venue,"FIXTURE")
    v.position(A if venue=="Bybit" else B,"TEST","linear","short",1.,100.,100.,160.,2,5,"cross")
    return v


def current(venue):
    return dict(phase="SNAPSHOT",state="REVIEW",venue=venue,source="GET",origin_authenticated=True,
                account_observed=True,span_ms=50,mark_ref=exposure(contract(venue),venue),utc=iso(T))


def market(v,*ticks):
    return dict(venue=v,source="SCOUT",phase="PUBLIC_MARKS",ticks=list(ticks),**FROZEN)


def begin(v,names):
    return dict(venue=v,source="SCOUT",phase="BEGIN",symbols=names,**FROZEN)


def tick(t,typ="snapshot",seq=50,**extra):
    base={"markPrice":"140","indexPrice":"145"} if typ=="snapshot" else {}
    return json.dumps(dict(type=typ,topic="tickers."+A,cs=seq,ts=t,data=dict(base,symbol=A,**extra)))


class Select(unittest.TestCase):
    def test_both(self):
        for v,y in (("Bybit",A),("OKX",B)):
            names,missing,n=S.catalog(v,rows(v),"TEST,OTHER")
            self.assertEqual((names,missing,n),([y],["OTHER"],3))
            x=json.loads(S.subscription(v,names))
            self.assertEqual(x["op"],"subscribe")
            self.assertEqual(len(x["args"]),1)
            self.assertEqual(S.catalog(v,rows(v),"ALL")[1],[])

    def test_wrong_selection(self):
        for c in ("a","ALL,BTC","A,,B","BTC,BTC","http://x","", "USD T"):
            with self.assertRaises(ValueError):
                S.select(c)
        with self.assertRaises(ValueError):
            S.subscription("Bybit",["X"*21000])
        with self.assertRaises(ValueError):
            S.subscription("OKX",["X"*64000])
        with self.assertRaises(ValueError):
            S.catalog("OKX",rows("OKX")*2,"ALL")

    def test_restricted(self):
        r=rows()
        r[-1]["isPreListing"]=True
        self.assertEqual(S.catalog("Bybit",r,"ALL")[-1],2)
        r=rows("OKX")
        r[-1]["instCategory"]="3"
        with self.assertRaises(ValueError):
            S.catalog("OKX",r,"TEST")
        r[-1].update(instCategory="1",instId="TEST-USDT")
        with self.assertRaises(ValueError):
            S.catalog("OKX",r,"ALL")

    def test_delta(self):
        p=S.Reader("Bybit",[A])
        with self.assertRaises(ValueError):
            p.parse(tick(T,"delta"))
        self.assertEqual(p.parse(tick(T)),((A,T,140.,145.),))
        self.assertEqual(p.parse(tick(T+40,"delta",markPrice="110"))[0][2:],(110.,145.))
        self.assertEqual(p.parse(tick(T+50,"delta",51,indexPrice="101"))[0][2:],(110.,101.))
        with self.assertRaises(ValueError):
            p.parse(tick(T+70,"delta",21))
        self.assertEqual(p.stats["same_cs"],1)
        self.assertEqual(p.stats["delta_mark_unchanged"],1)
        with self.assertRaises(ValueError):
            p.parse(tick(T+20,"delta",52))
        with self.assertRaises(ValueError):
            p.parse(tick(T+90,"delta",53,markPrice="NaN"))
        self.assertEqual(p.parse('{"op":"subscribe","success":true}'),())
        self.assertFalse(p.waiting)
        with self.assertRaises(PermissionError):
            p.parse('{"op":"subscribe","success":false}')

    def test_okx(self):
        p=S.Reader("OKX",[B])
        ra=dict(channel="mark-price",instId=B)
        good=dict(instId=B,instType="SWAP",markPx="101.50",ts=str(T))
        p.parse(json.dumps(dict(event="subscribe",arg=ra)))
        self.assertFalse(p.waiting)
        self.assertEqual(p.parse("pong"),())
        self.assertEqual(p.parse(json.dumps(dict(arg=ra,data=[good]))),[(B,T,101.5,None)])
        for alt in (dict(instId=A),dict(instType="FUTURES"),dict(ts="45000"),dict(markPx="0")):
            with self.assertRaises(ValueError):
                p.parse(json.dumps(dict(arg=ra,data=[dict(good,**alt)])))

    def test_baseline(self):
        v=S.Track()
        for i in range(6):
            self.assertIsNone(v.put(A,T+i*1000,100.,None))
        q=v.put(A,T+6050,108.,None)
        self.assertIsNone(q["mark_index"])
        self.assertEqual(q["priority"],3)
        self.assertEqual(q["reference_ms"]["5"],5050)
        self.assertAlmostEqual(q["rise"]["5"],.08)
        self.assertIsNone(v.put(A,T+6050,108.,None))
        with self.assertRaises(ValueError):
            v.put(A,T+6050,110.,None)

    def test_outage_no_fill(self):
        v=S.Track()
        v.put(A,T,100.,101.)
        v.put(A,T+5000,100.,101.)
        r=v.put(A,T+19000,103.,103.)
        self.assertEqual(r["criteria"],["AFTER_GAP"])
        self.assertEqual(r["priority"],3)
        self.assertIsNone(r["rise"]["5"])
        self.assertEqual(v.lapses,1)

    def test_long_horizon_roll(self):
        v=S.Track()
        for j in range(3700):
            v.put(A,T+1000*j,100.,None)
        r=v.put(A,T+3700000,115.,None)
        self.assertAlmostEqual(r["rise"]["3600"],.15)
        self.assertEqual(r["reference_ms"]["3600"],3600000)

    def test_data_flow(self):
        f=S.Observations("Bybit",[A],[],True)
        with patch.object(S,"say") as send:
            f.ingest((A,T,100.,100.),T+S.LIMIT+1)
            self.assertEqual(f.seen,0)
            f.ingest((A,T+15000,100.,100.),T+15010)
            f.send_batch()
            self.assertEqual(send.call_args.kwargs["ticks"],[[A,T+15000,100.]])
            f.inspect(T+30000)
            self.assertEqual(f.stale,{A})
            self.assertEqual(f.report(T+30000)["current"],0)
            with self.assertRaises(ValueError):
                f.ingest((A,T+21201,100.,100.),T+18500)

    def test_aggregate_public_clock_only(self):
        names=[str(i)+"USDT" for i in range(25)]
        f=S.Observations("Bybit",names,[],False)
        with patch.object(S,"say") as send:
            f.ingest((names[0],T,100.,100.),T+10)
            f.inspect(T+800)
            self.assertFalse(send.called)
            f.ingest((names[1],T+820,100.,100.),T+900)
            f.inspect(T+1000)
            f.flush_quiet()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[1:3],("MISSING_UPDATES",2))
            self.assertEqual(send.call_args.kwargs["counts"],dict(aging=24,returned=1))
            self.assertFalse(send.call_args.kwargs["account_cleared"])
            self.assertEqual(len(send.call_args.kwargs["stale"]),23)
            f.flush_quiet()
            send.assert_called_once()

    def test_quiet_visible(self):
        x=Comparison("OKX")
        x.account(current("OKX"),T)
        x.feed(market("OKX",(B,T+120,101.)),T+140)
        self.assertEqual(x.update(T+500)["priority"],0)
        r=x.update(T+4000)
        self.assertEqual(r["priority"],2)
        self.assertIn("QUIET_OVER_3_5S",r["rows"][B]["alerts"])
        self.assertEqual(x.update(T+14800)["priority"],3)

class Combined(unittest.TestCase):
    def test_exact_mode(self):
        self.assertTrue(identity("OKX",B))
        self.assertFalse(identity("OKX",A))
        self.assertFalse(identity("Binance",B))
        self.assertFalse(identity("OKX","TEST-USDT-270326"))
        with self.assertRaises(ValueError):
            exposure(contract("OKX"),"Bybit")

    def test_separate_data(self):
        for v,s in (("Bybit",A),("OKX",B)):
            x=Comparison(v)
            x.directory(begin(v,[s]))
            x.account(current(v),T)
            x.feed(market(v,(s,T+123,150.),(s,T+240,110.)),T+400)
            r=x.update(T+595)
            self.assertEqual(r["priority"],3)
            self.assertEqual(r["venue"],v)
            self.assertAlmostEqual(r["rows"][s]["peak_room"],160/150-1)
            self.assertAlmostEqual(r["rows"][s]["recent_room"],160/110-1)
            self.assertEqual(x.update(T+15000)["state"],"DATA_GAP")
            with self.assertRaises(ValueError):
                x.feed(market("Binance",(s,T+300,188.)),T+555)
            with self.assertRaises(ValueError):
                x.directory(begin("Other",[s]))

    def test_unknown_or_outside(self):
        x=Comparison("OKX")
        x.directory(begin("OKX",["ETH-USDT-SWAP"]))
        x.account(current("OKX"),T)
        self.assertEqual(x.update(T+25000)["rows"][B]["state"],"NOT_SUBSCRIBED")
        with self.assertRaises(ValueError):
            x.feed(market("OKX",(B,T+300,188.)),T+550)
        x.account(dict(current("OKX"),state="DATA_GAP"),T+350)
        self.assertTrue(x.blind)

    def test_observation_only(self):
        x=Comparison("Bybit")
        x.account(dict(current("Bybit"),raced_update=True),T)
        x.feed(market("Bybit",(A,T+200,101.)),T+350)
        r=x.update(T+550)
        self.assertEqual(r["state"],"REVIEW")
        self.assertTrue(r["push_pending"])

    def test_job_selection(self):
        jobs=plan(parser().parse_args("--observe --feeds watch marks --accounts Binance Bybit OKX --scout OKX Bybit --scout-coins ALL".split()))
        self.assertEqual(len(jobs),7)
        table={j.name:j for j in jobs}
        for v in ("Bybit","OKX"):
            self.assertEqual(table[v].module,"muse_watch.scout_link")
            self.assertEqual(table[v].owner,v)
            self.assertNotIn("--relay",table[v].args)
            self.assertIn("--relay",table["scout_"+v].args)
            self.assertEqual(table["scout_"+v].owner,"")
            self.assertNotIn("--poll-only",table[v].args)
        self.assertIn("--public-root",table["Bybit"].args)
        self.assertNotIn("--public-root",table["OKX"].args)
        jobs=plan(parser().parse_args("--observe --feeds --accounts OKX --scout OKX Bybit --poll-only".split()))
        self.assertNotIn("--relay",jobs[1].args)
        self.assertIn("--poll-only",jobs[2].args)
        for args in ("--demo --scout OKX","--plan --scout-coins ALL","--plan --scout OKX OKX"):
            with self.assertRaises(ValueError):
                plan(parser().parse_args(args.split()))

    def test_route(self):
        a,b=plan(parser().parse_args("--plan --feeds --scout OKX --accounts OKX".split()))
        h=Health(a,0)
        m=Health(b,0)
        link=Comparison("OKX")
        with patch("muse_watch.session.ms",return_value=T+400),redirect_stdout(StringIO()) as out:
            row=current("OKX")
            route_internal(h,begin("OKX",[B]),link)
            self.assertFalse(route_internal(m,row,link))
            self.assertNotIn("mark_ref",row)
            self.assertTrue(route_internal(h,market("OKX",(B,T+180,158.)),link))
            self.assertNotIn("mark_ref",out.getvalue())
            self.assertNotIn("ticks",out.getvalue())
            r=json.loads(out.getvalue().splitlines()[-1])
            self.assertEqual(r["channel"],"OKX_vs_mark")
            self.assertEqual(r["priority"],3)
        self.assertEqual(h.limits(),{"MARKS":30})
        h.handle(dict(begin("OKX",[B]),phase="SAMPLE",current=1),2.)
        self.assertEqual(h.good["MARKS"],2.)
        with self.assertRaises(ValueError):
            h.handle(begin("Bybit",[A]),2.)

    def test_poll_only_fixture(self):
        import asyncio
        async def fake(m,end):
            m.tracker.last=contract(m.venue)
            r=current(m.venue)
            r.pop("mark_ref")
            m.emit(r)
        with patch("muse_watch.scout_link.Monitor.read_account",new=fake):
            messages=[]
            opt=argparse.Namespace(venues=["Bybit"],poll_only=True,seconds=60)
            self.assertEqual(asyncio.run(linked(opt,messages.append)),0)
            self.assertEqual(messages[0]["mark_ref"]["active"],{A:[100.,160.]})

    def test_get_failure(self):
        import asyncio
        async def fake(m,end):
            m.emit(dict(state="DATA_GAP",phase="SNAPSHOT"))
        with patch("muse_watch.scout_link.Monitor.read_account",new=fake):
            messages=[]
            opt=argparse.Namespace(venues=["Bybit"],poll_only=True,seconds=60)
            self.assertEqual(asyncio.run(linked(opt,messages.append)),2)
            self.assertNotIn("mark_ref",messages[0])


if __name__=="__main__":
    unittest.main()
