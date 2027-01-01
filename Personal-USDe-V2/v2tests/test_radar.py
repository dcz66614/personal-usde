import contextlib
import io
import json
import unittest
from unittest.mock import patch
from survival.__main__ import main
from survival.radar import (Rules, debit_stress, validate_levels, archive,
                            funding_window, bill_rate)
from survival.common import DAY, HOUR, END, read, CAPTURE
from survival.margin import Tier
from survival.pulse import two_book_flags, clock_notes


class RadarTests(unittest.TestCase):
    def test_cli_json_no_trade(self):
        text=io.StringIO()
        with contextlib.redirect_stdout(text),patch("socket.socket.connect",side_effect=AssertionError):
            self.assertEqual(main(["stress","--json"]),0)
        d=json.loads(text.getvalue())
        self.assertFalse(d["can_trade"] or d["live"] or d['broker_submission'])
        self.assertGreater(d["inverse"]["buffer_surplus"],0)
        self.assertLess(d["inverse"]["spot_value"],.25)
        self.assertAlmostEqual(d["ideal_adl"]["wallet"],.6)
        self.assertAlmostEqual(d["face_at_threshold"],785.570,places=1)

    def test_crisis_uses_real_units(self):
        q=dict(base=.1,posted=.1003)
        c=Rules()
        table=(Tier(1.,.005),Tier(10.,.06))
        case=debit_stress(q,table,.005,c)
        self.assertEqual(case['path'][1]['mm'],.06)
        self.assertEqual(case['path'][2]['state'],"ABOVE_BUFFER")
        self.assertEqual(case['path'][3]['state'],"FLOOR_BREACH")
        self.assertAlmostEqual(case["minimum_extra_coin"],(.1-.003-.885/20)*.1)
        dated=debit_stress(q,table,0,c)
        self.assertAlmostEqual(dated["minimum_extra_coin"],0.)
        self.assertFalse(dated["blockers"])
        missing=debit_stress(q,table[:1],0,c)
        self.assertIn("UNKNOWN_TIER",missing["blockers"])
        self.assertIsNone(missing["minimum_extra_coin"])
        self.assertIsNone(missing["buffer_price_multiple"])

    def test_invalid_config(self):
        for params in [dict(capital=-1.),dict(venue_fraction=1.1),dict(venue_fraction=0),
                       dict(capital=float("nan")),dict(close=.4,mm=.4),dict(down=0),
                       dict(debit_events=0),dict(horizon=1.5),dict(reserve=1)]:
            with self.assertRaises(ValueError):
                Rules(**params)
        with self.assertRaises(ValueError):
            validate_levels("ETHUSD",[dict(symbol="BTCUSD")])

    def test_funding_gap_or_future(self):
        rows=[(h,.0001) for h in range(END-28*DAY,END,8*HOUR)]
        r=funding_window(rows+[(END,1.)],END)
        self.assertEqual(r["receipts"],84)
        self.assertAlmostEqual(r["carry_estimate_per_day"],.0003)
        for invalid in [rows[:-1],rows[1:],rows[:5]+rows[6:],rows[:1]+rows]:
            with self.assertRaises(ValueError):
                funding_window(invalid,END)

    def test_prior_bill_only(self):
        self.assertEqual(bill_rate(END,Rules())[1],"2026-12-24")
        self.assertIsNone(bill_rate(END+30*DAY,Rules())[0])
        self.assertEqual(bill_rate(END+30*DAY,Rules(bill=.06)),(.06,"USER_SCENARIO"))

    def test_public_archive_sizing_roundoff(self):
        rows=archive(Rules(),"BTC",combined=False)
        self.assertEqual(len(rows),3)
        for row in rows:
            self.assertFalse(row["can_trade"])
            self.assertLessEqual(row["cost"],900.)
            self.assertAlmostEqual(row["remaining_cash"]+row["cost"]+row["unallocated"],5000.)
            self.assertAlmostEqual(row["face"]/row["entry"],row["base"])
            self.assertGreaterEqual(row["posted"],row["base"]*1.003-1e-10)
            self.assertIn("ACCOUNT_MODE_UNCONFIRMED",row["checks"])
            self.assertIn("MARK_NOT_CONTEMPORANEOUS",row["flags"])
            if row["symbol"]=="BTCUSD":
                self.assertGreaterEqual(row["receipts"],84)
                self.assertIn("FLOOR_BREACH",row["flags"])
            else:
                self.assertNotIn("receipts",row)
                self.assertNotIn("estimate_next",row)
                self.assertLess(row["if_2pct_exit_gap"],row["scenario_net"])

    def test_no_identity_or_quote_invention(self):
        data=archive(Rules(capital=1),"BTC",combined=False)
        self.assertTrue(all(z["state"]=="DATA_BLOCK" for z in data))
        with self.assertRaises(ValueError):
            archive(Rules(),"../BTC",combined=False)

    def test_time_diagnostics_on_exit(self):
        entry=read(CAPTURE/"case12"/"0-BTC.json.gz")
        last=read(CAPTURE/"case12"/"4-BTC.json.gz")
        last["read_ms"]+=10000
        cfg=read(CAPTURE/"pulse"/"spec.json.gz")["linear"]["pairs"]["BTC"]
        self.assertIn("EXIT_STALE_OR_CLOCK",two_book_flags(entry,last,cfg,.001,.2))
        r=read(CAPTURE/"pulse"/"sample043.json.gz")
        self.assertFalse(clock_notes([r]*4))
        self.assertIn("EXIT_STALE",clock_notes([r]*3+[dict(r,read_ms=r["read_ms"]+5000)]))
