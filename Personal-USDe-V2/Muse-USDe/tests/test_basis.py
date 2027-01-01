from __future__ import annotations
from contextlib import redirect_stdout
import io
import json
import tempfile
import unittest
from unittest.mock import patch

from muse_watch import basis,session
from muse_watch.survey import history


def entry():
    return dict(venue="Bybit",coin="AA",instrument="AAUSDT",kind="linear",assumption="USDT",
                spot_book=[.999,1.,300,300],perp_book=[1.005,1.006,200,200],mark=1.004,
                top_face=200.,exit_face=200.,quality="PAGE_ONLY",visible_rate=-.0002,edge=.005)


class Review(unittest.TestCase):
    def test_spot_discount(self):
        d=basis.split(entry(),1.007)
        self.assertEqual(d["state"],"LOCAL_DISCOUNT_ONLY")
        self.assertAlmostEqual(d["entry_bp"],50)
        self.assertAlmostEqual(d["spot_discount_bp"],70)
        self.assertAlmostEqual(d["swap_premium_bp"],-20)
        self.assertEqual(d["rate_flag"],"SHORT_PAYS_IF_UNCHANGED")
        self.assertFalse(d["executable"] or d["settled"] or d["eligible"])
        self.assertTrue(d["short_below_index"])

    def test_split_screen(self):
        for index,state in [(1.004,"LOCAL_DISCOUNT_LARGER"),(1.001,"CONTRACT_PREMIUM_LARGER_OR_EQUAL")]:
            d=basis.split(entry(),index)
            self.assertEqual(d["state"],state)
            self.assertAlmostEqual(d["spot_discount_bp"]+d["swap_premium_bp"],d["entry_bp"])
        z=entry()
        z.update(perp_book=[.998,1.001,50,50],edge=-.002)
        self.assertEqual(basis.split(z,1.)["state"],"NONPOSITIVE")

    def test_break_even(self):
        d=basis.split(entry(),1.007)
        cover=.999*(1+d["cover_limit_bp"]/10000)
        self.assertAlmostEqual(1.005*(1-.00055)-1.001+.999*.999-cover*1.00055,0)
        self.assertAlmostEqual(d["immediate_roundtrip_bp"],(cover-1.006)*1.00055*10000)
        self.assertLess(d["immediate_roundtrip_bp"],0)

    def test_missing_index(self):
        for val in (None,"",0,"nan",False,-1):
            d=basis.split(entry(),val)
            self.assertEqual(d["state"],"INDEX_UNKNOWN")
            self.assertIsNone(d["spot_discount_bp"])
            self.assertIsNone(d["short_below_index"])
        z=entry()
        z["kind"]="inverse"
        self.assertEqual(basis.split(z,1.)["state"],"SEPARATE_UNITS")
        z=entry()
        z["edge"]=.0031
        with self.assertRaises(ValueError):
            basis.split(z,1.)

    def test_existing_pages(self):
        for venue,key in [("Bybit","linear"),("Binance","linear_mark"),("OKX","linear")]:
            r=entry()
            r["venue"]=venue
            data={key:dict(rows=[dict(symbol="AAUSDT",indexPrice="1.007")])}
            basis.enrich(venue,data,[r])
            self.assertEqual(r["basis_review"]["index_price"],None if venue=="OKX" else 1.007)

    def test_consecutive_only(self):
        z=entry()
        z["basis_review"]=basis.split(z,1.007)
        frames=[(i*300000,300000,[z]) for i in (1,2,3)]
        self.assertEqual(basis.review(frames)["three_samples"],1)
        self.assertEqual(basis.review(frames)["local_discount_only"],1)
        frames[1]=(600000,300000,[])
        self.assertEqual(basis.review(frames)["three_samples"],0)
        self.assertFalse(basis.review(frames)["execution_allowed"])

    def test_plan(self):
        parse=lambda args:session.plan(session.parser().parse_args(args))
        self.assertEqual(parse(["--plan","--feeds","survey"])[0].module,"muse_watch")
        job=parse(["--plan","--feeds","survey","--split-basis"])[0]
        self.assertFalse(job.owner)
        self.assertIn("muse_watch.basis",job.command())
        self.assertEqual(job.rounds,96)
        with self.assertRaises(ValueError):
            parse(["--plan","--feeds","watch","--split-basis"])
        with self.assertRaises(ValueError):
            parse(["--demo","--split-basis"])

    def test_no_extra_requests(self):
        z=entry()
        def fixture(v,k):
            return dict(rows=[dict(symbol="AAUSDT",indexPrice=1.007)])
        with patch.object(basis,"request",side_effect=fixture) as mock,patch.object(basis.time,"sleep"), \
             patch.object(basis,"matched",return_value=(dict(matched=1),[z])):
            info,out=basis.obtain("Bybit")
        self.assertEqual(mock.call_count,len(basis.URL["Bybit"]))
        self.assertEqual(out[0]["basis_review"]["state"],"LOCAL_DISCOUNT_ONLY")

    def test_history_compatible(self):
        z=entry()
        z["basis_review"]=basis.split(z,1.007)
        with tempfile.TemporaryDirectory() as base,patch.object(basis,"obtain",return_value=({},[z])), \
             redirect_stdout(io.StringIO()) as io_:
            self.assertEqual(basis.survey(base,["Bybit"],1,5),0)
            x=json.loads(io_.getvalue())
            self.assertEqual(x["basis_review"]["local_discount_only"],1)
            self.assertEqual(history(base)["historical_top"][0]["basis_review"]["index_price"],1.007)

    def test_no_access_retry(self):
        with tempfile.TemporaryDirectory() as base,patch.object(basis,"obtain",side_effect=PermissionError) as mock, \
             redirect_stdout(io.StringIO()) as io_:
            self.assertEqual(basis.survey(base,["Binance"],3,5),2)
            self.assertEqual(mock.call_count,1)
            self.assertEqual(json.loads(io_.getvalue())["sources"]["Binance"]["status"],"RESTRICTED")
