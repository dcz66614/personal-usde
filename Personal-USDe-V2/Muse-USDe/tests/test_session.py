import asyncio
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch,AsyncMock,Mock

from muse_watch.session import Job,Health,plan,parser,environment,decode,main,proof,end_child,run_one


def parsed(*args):
    return plan(parser().parse_args(["--plan",*args]))


def health(s="Bybit"):
    return Health(Job(s,"muse_watch.account_stream",(),s,120),0.)


class ReaderSession(unittest.TestCase):
    def test_public_default(self):
        a,b=parsed()
        self.assertEqual([a.name,b.name],["watch","survey"])
        self.assertEqual((a.live_for,b.rounds,b.survey_step),(86400,96,900))
        self.assertFalse(a.owner or b.owner)
        self.assertIn("muse_watch",a.command())
        with self.assertRaises(ValueError):
            Job("wrong","other",()).command()

    def test_public_optional(self):
        a,b=parsed("--feeds","korea","depth","--upbit-news","--save-depth","--depth-coins","BTC")
        self.assertEqual(a.owner,"Upbit")
        self.assertFalse(b.owner)
        self.assertIn("BTC",b.args)
        self.assertNotIn("--details",b.args)
        self.assertEqual(parsed("--seconds","901")[1].rounds,2)

    def test_private_choices(self):
        jobs=parsed("--feeds","--accounts","Bybit","OKX","Binance","Coinbase","Robinhood",
                    "Hyperliquid","--binance-pm","--details")
        self.assertEqual(len(jobs),6)
        for j in jobs:
            self.assertEqual(j.owner,j.name)
            self.assertNotIn("--public-root",j.args)
            self.assertEqual(j.name=="Binance","--binance-pm" in j.args)
            self.assertIn("--details",j.args)
        self.assertEqual(jobs[0].module,"muse_watch.account_stream")
        self.assertEqual(jobs[-1].module,"muse_watch.account")
        self.assertIn("--public-root",parsed("--accounts","Bybit")[-1].args)
        self.assertEqual(parsed("--poll-only","--accounts","Bybit")[-1].module,"muse_watch.account")
        self.assertEqual(parsed("--mirror","vm.json")[-1].name,"Local")

    def test_reject_inconsistent_plan(self):
        for args in (["--feeds"],["--upbit-news"],["--save-depth"],["--binance-pm"],
                     ["--accounts","Bybit","Bybit"],["--details"],["--mirror","vm.txt"],
                     ["--feeds","depth","--depth-face","1"],["--feeds","watch","watch"],
                     ["--minutes","1"],["--seconds","86401"],["--seconds","29"]):
            with self.subTest(x=args),self.assertRaises(ValueError):
                parsed(*args)
        with self.assertRaises(ValueError):
            plan(parser().parse_args(["--demo","--accounts","Bybit"]))

    def test_environment_roles(self):
        a={"MUSE_BYBIT_KEY":"A","MUSE_BYBIT_SECRET":"B","MUSE_OKX_KEY":"C",
           "MUSE_UPBIT_SECRET":"K","MUSE_BYBIT_WITHDRAWAL":"NEVER","PYTHONPATH":"NEVER",
           "MUSE_COINBASE_GLOBAL":"1","MUSE_COINBASE_PORTFOLIO":"RETIRED","AWS_SOMETHING":"NEVER",
           "MUSE_HYPERLIQUID_ADDRESS":"D","MUSE_OKX_PASSPHRASE":"E"}
        self.assertFalse(environment("",a))
        self.assertEqual(set(environment("Bybit",a).values()),{"A","B"})
        self.assertEqual(set(environment("OKX",a).values()),{"C","E"})
        self.assertEqual(set(environment("Upbit",a).values()),{"K"})
        self.assertEqual(set(environment("Coinbase",a).values()),{"1","RETIRED"})
        self.assertEqual(set(environment("Hyperliquid",a).values()),{"D"})
        with self.assertRaises(ValueError):
            environment("VM",a)

    def test_plan_does_not_run(self):
        with patch("muse_watch.session.monitor") as f,redirect_stdout(StringIO()) as o:
            self.assertEqual(main(["--plan","--accounts","Binance","--binance-pm"]),0)
            self.assertFalse(json.loads(o.getvalue())["started"])
            f.assert_not_called()

    def test_invalid_row(self):
        for raw in (b"",b'{"key":1,"key":2}',b'{"live":true}',b'{"broker_submission":true}',
                    b'{"paper_only":false}',b'{"orders_allowed":1}',b'{"value":NaN}',b'[]'):
            with self.assertRaises(ValueError):
                decode(raw)

    def test_snapshot_clock_and_outage(self):
        h=health()
        observed=dict(venue="Bybit",source="GET",phase="SNAPSHOT",state="REVIEW",
                      priority=1,account_observed=True)
        h.handle(observed,1)
        h.handle(dict(source="ACCOUNT_CHANNEL",venue="Bybit",phase="PUSH",state="OBSERVATION"),60)
        self.assertEqual(h.tick(61.1),(["SNAPSHOT"],[]))
        h.handle(dict(state="OBSERVATION",source="LOCAL_COMPARISON",account_observed=True),62)
        self.assertEqual(h.tick(63),([],[]))
        h.handle(observed,64)
        self.assertEqual(h.tick(64),([],["SNAPSHOT"]))
        self.assertTrue(h.ever_stale)
        rank,_=h.handle(dict(state="DATA_GAP",phase="SNAPSHOT"),72)
        self.assertEqual(rank,3)
        self.assertEqual(h.good["SNAPSHOT"],64)
        with self.assertRaises(ValueError):
            h.handle(dict(observed,venue="OKX"),75)

    def test_foreground_stop(self):
        h=health()
        h.handle(dict(state="DATA_GAP",phase="GAP",issue="READ"),2)
        h.end(22,0)
        self.assertEqual(h.failed,"EARLY_STOP")
        h=health()
        h.handle(dict(phase="PUSH"),6)
        h.end(122,0)
        self.assertEqual(h.failed,"UNOBSERVED_CHANNEL")
        h=health()
        h.end(121,2)
        self.assertEqual(h.failed,"NONZERO")

    def test_survey(self):
        h=Health(parsed("--seconds","901")[1],0.)
        h.handle(dict(round=1,sources=dict(A={"status":"PUBLIC_SAMPLE"})),10.)
        self.assertFalse(h.tick(905.)[0])
        h.end(920,0)
        self.assertEqual(h.failed,"INCOMPLETE_SURVEY")
        with self.assertRaises(ValueError):
            h.handle(dict(round=3,sources={}),1200)

    def test_news_concurrent_clocks(self):
        h=Health(parsed("--feeds","korea","--upbit-news")[0],0)
        h.handle(dict(source="Upbit",state="CATALOG"),1.)
        h.handle(dict(source="Bithumb",state="CATALOG"),1.)
        h.handle(dict(source="BithumbNotices",state="NOTICE_LIST"),44.)
        self.assertEqual(h.tick(60.)[0],["UpbitAnnouncements"])
        self.assertEqual(h.tick(115.)[0],["BithumbNotices"])
        with self.assertRaises(ValueError):
            h.handle(dict(source="Else",state="CATALOG"),115.)

    def test_depth(self):
        h=Health(parsed("--feeds","depth")[0],0)
        packet=dict(phase="SAMPLE",state={"UNVERIFIED":1},review=["TEST"],utc="now",observations=[
               dict(coin="TEST",stage="MANUAL_REVIEW",issues=[],spot={"a":"unnecessary"}),
               dict(coin="TEST2",stage="UNVERIFIED",issues=["STALE"])])
        rank,data=h.handle(packet,4.)
        self.assertEqual(rank,2)
        self.assertNotIn("spot",data["candidates"][0])
        self.assertEqual(data["unverified"],{"TEST2":["STALE"]})
        self.assertFalse(data["account_linked"])
        self.assertIn("spot",packet["observations"][0])

    def test_mark_does_not_mask_urgent(self):
        h=Health(parsed()[0],0)
        h.handle(dict(phase="BEGIN",run="a"),1)
        rank,_=h.handle(dict(state="DATA_GAP",grade=3,phase="ESCALATE"),7)
        self.assertEqual(rank,3)
        self.assertEqual(h.tick(20.5)[0],["JOURNAL"])
        h.handle(dict(phase="STOPPED",shutdown_clean=False),86401)
        h.end(86401,0)
        self.assertEqual(h.failed,"NO_CLEAN_END")

    def test_heartbeat_owner(self):
        with patch("muse_watch.session.read_only") as x:
            x.return_value=dict(run="ours",fresh=True,effective="REVIEW",age_ms=1050)
            self.assertIsNone(proof(Path("unknown"),"old"))
            self.assertEqual(proof(Path("unknown"),"ours")["age"],1.05)
            x.return_value["fresh"]=False
            self.assertIsNone(proof(Path("unknown"),"ours"))


class Foreground(unittest.IsolatedAsyncioTestCase):
    async def test_kill_if_necessary(self):
        child=Mock()
        child.returncode=None
        child.wait=AsyncMock(side_effect=[TimeoutError,0])
        await end_child(child)
        child.terminate.assert_called_once()
        child.kill.assert_called_once()

    async def test_bad_child_no_exception_text(self):
        h=Health(Job("demo","muse_watch.account",("--demo",)),0.)
        child=Mock()
        child.returncode=0
        child.stdout.readline=AsyncMock(side_effect=[b'{"live":true,"secret":"FAKE_TEXT"}',b""])
        with patch("asyncio.create_subprocess_exec",new=AsyncMock(return_value=child)),\
                redirect_stdout(StringIO()) as out:
            await run_one(h,Path("."))
        self.assertNotIn("FAKE_TEXT",out.getvalue())
        self.assertEqual(h.failed,"READER_ValueError")
        self.assertEqual(h.rows,0)

    async def test_depth_does_not_write_private_rows(self):
        h=Health(Job("Local","muse_watch.account",("--demo",)),0.)
        child=Mock()
        child.returncode=0
        child.wait=AsyncMock(return_value=0)
        x=b'{"state":"REVIEW","venue":"Local","source":"LOCAL","priority":1}'
        child.stdout.readline=AsyncMock(side_effect=[x,b""])
        file=StringIO()
        with patch("asyncio.create_subprocess_exec",new=AsyncMock(return_value=child)),\
                redirect_stdout(StringIO()):
            await run_one(h,Path("."),file)
        self.assertFalse(h.failed)
        self.assertFalse(file.getvalue())
