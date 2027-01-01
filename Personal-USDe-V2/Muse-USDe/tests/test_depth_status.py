import unittest
from copy import deepcopy
from muse_watch.config import FROZEN,iso
from muse_watch.depth import example
from muse_watch.depth_status import inspect,when


class Status(unittest.TestCase):
    def setUp(self):
        self.batch=list(example())
        for row in self.batch:
            row.pop("synthetic")
        start=when(self.batch[0]["utc"])-4000
        self.header=dict(phase="START",utc=iso(start),seconds=50,cadence_s=15,symbols=["BTC"],
                         account_linked=False,**FROZEN)
        self.end=dict(phase="END",utc=iso(start+50000),samples=4,missing=[],verified=dict(BTC=3),
                      review_clocks=dict(BTC=1),shutdown_clean=True,failure=None,**FROZEN)

    def test_review_expiry(self):
        rows=[self.header]+self.batch[:3]
        t=when(rows[-1]["utc"])
        self.assertEqual(len(inspect(rows,t+2000)["current_reviews"]),1)
        self.assertEqual(inspect(rows,t+40000)["current_reviews"],[])
        self.assertEqual(inspect(rows,t+40000)["phase"],"STALE")

    def test_exit(self):
        z=inspect([self.header]+self.batch+[self.end])
        self.assertEqual(z["phase"],"STOPPED_CLEAN")
        self.assertEqual(z["assets"][0]["unverified"],1)
        self.assertEqual(z["review_events"],1)
        self.assertEqual(z["current_reviews"],[])

    def test_stop_record_required(self):
        self.assertEqual(inspect([self.header]+self.batch)["phase"],"NO_END")
        last=dict(self.end,shutdown_clean=False)
        self.assertEqual(inspect([self.header]+self.batch+[last])["phase"],"STOPPED_INCOMPLETE")

    def test_mismatch(self):
        for z in (dict(self.end,samples=2),dict(self.end,live=True),
                  dict(self.end,review_clocks={}),dict(self.end,broker_submission=0)):
            with self.assertRaises(ValueError):
                inspect([self.header]+self.batch+[z])

    def test_no_synthetic_or_fabricated_streak(self):
        with self.assertRaises(ValueError):
            inspect([self.header]+list(example()))
        with self.assertRaises(ValueError):
            inspect([self.header,self.batch[2]])

    def test_time(self):
        with self.assertRaises(ValueError):
            inspect([self.header,self.batch[0],self.batch[0]])
        with self.assertRaises(ValueError):
            when("2026-12-27T12:12:12")
