import unittest
import io
import json
import time
from contextlib import redirect_stdout
from threading import Event
from unittest.mock import patch
from muse_watch.account_risk import mirror,summarize
from muse_watch import account

T=1800000000000


def item(px,liq):
    a=account.demo_snapshot(T)
    a["positions"][0].update(mark=px,liq=liq)
    return mirror(a,T)


class Waiting(unittest.TestCase):
    def test_distance(self):
        r=summarize(item(100,200),T,item(90,200),origin="LOCAL")
        obj=next(iter(r["positions"].values()))
        self.assertEqual(obj["crossing_mark_multiples"],[2,3,5,10])
        self.assertFalse(obj["liquidation_model_verified"])
        self.assertIn("TWO_FOLD_REACHES_REPORTED_LIQ",[x["code"] for x in r["warnings"]])
        self.assertIn("ADVERSE_MOVE_SINCE_READ",[x["code"] for x in r["warnings"]])
        self.assertAlmostEqual(r["coins"]["TEST"]["after_two_debits_proxy"],-.008)
        self.assertFalse(r["account_observed"])
        self.assertEqual(r["priority"],3)

    def test_missing_line_is_not_infinite(self):
        r=summarize(item(100,None),T,origin="SIMULATED")
        self.assertIsNone(next(iter(r["positions"].values()))["crossing_mark_multiples"])
        self.assertIn("LIQUIDATION_PRICE_UNKNOWN",[x["code"] for x in r["warnings"]])

    def test_slow_reader_does_not_hide_urgent_venue(self):
        done=Event()
        class Sink(io.StringIO):
            def write(self,x):
                if "Binance" in x:
                    done.set()
                return super().write(x)
        def fake(tracker):
            if tracker.venue=="Bybit":
                done.wait(2)
            return dict(venue=tracker.venue,state="URGENT",ready=done.is_set())
        s=Sink()
        with patch.object(account.Tracker,"once",fake),redirect_stdout(s):
            rc=account.main(["--venues","Bybit","Binance"])
        self.assertEqual(0,rc)
        a,b=map(json.loads,s.getvalue().splitlines())
        self.assertEqual("Binance",a["venue"])
        self.assertTrue(b["ready"])
