import unittest
from unittest.mock import patch
from io import StringIO
from contextlib import redirect_stdout
import json

from muse_watch.account_views import View
from muse_watch.binance_link import exposure,Comparison,main
from muse_watch.session import plan,parser,route_internal,Health
from muse_watch.config import FROZEN,iso

T=1704067200000


def snapshot(spot=100.,line=150.):
    a=View("Binance","TEST")
    a.position("TESTUSDT","TEST","linear","short",10.,104.,spot,line,3,4,"isolated")
    a.position("TESTUSD","TEST","inverse","short",1.,100.,100.,None,None,4,"unknown")
    a.position("ETHUSDT","ETH","linear","long",1.,10.,10.,6.,2,4,"unknown")
    return a


def fake(line=150.,**extra):
    item=dict(venue="Binance",utc=iso(T),span_ms=250,phase="SNAPSHOT",source="GET",
              state="REVIEW",origin_authenticated=True,account_observed=True,
              mark_ref=exposure(snapshot(line=line)))
    return dict(item,**extra)


def public(price=100.,clock=T+300,unit="TESTUSDT"):
    return dict(phase="PUBLIC_MARKS",source="BINANCE_MARK",ticks=[[unit,clock,price]],**FROZEN)


class MarkLink(unittest.TestCase):
    def test_filtered(self):
        a=exposure(snapshot())
        self.assertEqual(a["active"],{"TESTUSDT":[100.,150.]})
        self.assertEqual(a["outside"],["TESTUSD/short/unknown"])
        v=snapshot()
        v.venue="Bybit"
        with self.assertRaises(ValueError):
            exposure(v)

    def test_pressure_below_after_a_second(self):
        z=Comparison()
        old=fake()
        z.account(old,T+50)
        self.assertNotIn("mark_ref",old)
        z.feed(public(152.),T+450)
        z.feed(public(101.,T+1300),T+1550)
        a=z.update(T+1650)
        self.assertEqual(a["state"],"URGENT")
        r=a["rows"]["TESTUSDT"]
        self.assertLess(r["peak_room"],0.)
        self.assertGreater(r["recent_room"],.4)
        self.assertIn("REPORTED_LEVEL_REACHED",r["alerts"])
        self.assertFalse(a["liquidation_model_verified"])
        self.assertNotIn("quantity",json.dumps(a))
        self.assertIsNone(z.update(T+1800))

    def test_different_instrument(self):
        z=Comparison()
        z.account(fake(),T)
        z.feed(public(155.,unit="TESTUSDC"),T+470)
        self.assertEqual(z.update(T+500)["rows"]["TESTUSDT"]["state"],"WAITING")
        self.assertEqual(z.update(T+3750)["state"],"DATA_GAP")
        z.feed(public(130.,T+4000),T+4123)
        self.assertEqual(z.update(T+4200)["priority"],3)
        self.assertEqual(z.update(T+61000)["issue"],"NO_CURRENT_SNAPSHOT")

    def test_gap_erases_references(self):
        z=Comparison()
        z.account(fake(),T)
        z.account(fake(state="DATA_GAP"),T+500)
        z.feed(public(155.),T+500)
        self.assertIsNone(z.selected)
        self.assertEqual(z.update(T+510)["priority"],3)
        self.assertEqual(z.gaps,1)

    def test_visibility(self):
        z=Comparison()
        for x in (fake(origin_authenticated=False),fake(venue="Bybit"),fake(source="LOCAL"),
                  fake(span_ms=18001),fake(utc=iso(T+40000))):
            z.account(x,T)
            self.assertEqual(z.assess(T)["state"],"DATA_GAP")
        z.account(fake(line=None),T)
        z.feed(public(101.),T+900)
        self.assertIn("LIQ_ESTIMATE_UNKNOWN",z.update(T+900)["rows"]["TESTUSDT"]["alerts"])

    def test_old_marks(self):
        z=Comparison()
        z.account(fake(),T)
        z.feed(public(555.,clock=T-50),T)
        self.assertFalse(z.high)
        z.feed(public(102.),T+490)
        with self.assertRaises(ValueError):
            z.feed(public(152.),T+500)
        with self.assertRaises(ValueError):
            z.feed(dict(public(),permission="wrong"),T+500)
        self.assertEqual(z.high["TESTUSDT"],(T+300,102.))

    def test_session_isolation(self):
        a,b=plan(parser().parse_args(["--plan","--feeds","marks",
                                  "--accounts","Binance","--binance-pm"]))
        self.assertEqual(a.owner,"")
        self.assertEqual(b.owner,"Binance")
        self.assertIn("--relay",a.args)
        self.assertIn("--binance-pm",b.args)
        self.assertNotIn("--binance-pm",a.args)
        self.assertEqual(b.module,"muse_watch.binance_link")
        self.assertNotIn("--relay",plan(parser().parse_args(["--plan","--feeds","marks"]))[0].args)
        o=Comparison()
        r=fake()
        with patch("muse_watch.session.ms",return_value=T+600),redirect_stdout(StringIO()) as rows:
            self.assertFalse(route_internal(Health(b,0),r,o))
            self.assertTrue(route_internal(Health(a,0),public(153.),o))
            self.assertNotIn("mark_ref",r)
            self.assertNotIn("mark_ref",rows.getvalue())
            self.assertEqual(json.loads(rows.getvalue().splitlines()[-1])["priority"],3)
        with self.assertRaises(ValueError):
            route_internal(Health(a,0),public(),None)

    def test_clean_exit_or_bad_credentials(self):
        with patch("muse_watch.binance_link.Tracker") as cls,redirect_stdout(StringIO()) as out:
            cls.return_value.disabled=True
            cls.return_value.once.return_value={"venue":"Binance","state":"DATA_GAP",
                                             "issue":"MISSING_VM_SECRET"}
            self.assertEqual(main(["--observe","--seconds","60"]),2)
            self.assertNotIn("mark_ref",json.loads(out.getvalue()))
            cls.return_value.once.assert_called_once()

    def test_reader_equivalence(self):
        with patch("muse_watch.binance_link.Tracker") as cls,redirect_stdout(StringIO()) as out:
            cls.return_value.disabled=True
            cls.return_value.once.return_value={"venue":"Binance","state":"REVIEW"}
            cls.return_value.last=snapshot()
            self.assertEqual(main(["--observe","--seconds","60"]),0)
            self.assertEqual(json.loads(out.getvalue())["mark_ref"],exposure(snapshot()))
