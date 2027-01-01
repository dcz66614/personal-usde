"""Fixed-quote stress tests. Never open sockets."""
import unittest
from dataclasses import replace
from survival.reversion import (D, MINUTE, Mode, Quote, trial, scan, size, rules)
from survival.reproduce import offline


def row(i, edge=.005):
    return Quote(1790000000000+i*MINUTE,1790014400000,edge,(),
        ["99.98","10","100","10"],
        [str(100*(1+edge)),"10",str(100*(1+edge)+.02),"10","100","100"],
        D(".01"),D(".01"),D(5),D(5))


def frames(k=22):
    return [{"X":row(i,.01 if i<=1 else .0)} for i in range(k)]


class TestReversion(unittest.TestCase):
    def test_target_is_delayed(self):
        s=frames()
        r=trial(s,0,"X",D(1),Mode())
        self.assertEqual((r["state"],r["entry"],r["final"],r["reason"]),("MODELED",1,3,"TARGET"))
        self.assertAlmostEqual(r["net"],.96-.19998-.00055*201.02)
        self.assertEqual(r["funding_dollars"],0.)
        # A reversal in the intervening minute must count.
        s[3]["X"]=row(3,.05)
        self.assertLess(trial(s,0,"X",D(1),Mode())["net"],-4)

    def test_avoid_funding_and_vanishing_entry(self):
        s=frames()
        s[1]["X"]=row(1,.002)
        self.assertEqual(trial(s,0,"X",D(1),Mode())["state"],"VANISHED")
        s[1]["X"]=replace(row(1),next=row(1).t+10*MINUTE)
        self.assertEqual(trial(s,0,"X",D(1),Mode())["state"],"OPEN_FUNDING_NEAR")
        s[1]["X"]=replace(row(1),t=row(1).t+MINUTE)
        self.assertEqual(trial(s,0,"X",D(1),Mode())["state"],"OPEN_CLOCK")

    def test_no_return_assumed_on_gap(self):
        s=frames(32)
        s[2]={}
        s[6]["X"]=row(6,.03)
        s[7]["X"]=row(7,.03)
        result,episodes=scan(s,Mode())
        self.assertEqual(episodes[0]["state"],"HOLD_GAP")
        self.assertEqual(result["closed"],1)
        self.assertEqual(result["sequence_pairs"],0)
        self.assertFalse(result["sequence_complete"])
        self.assertIsNone(result["modeled_sum"])

    def test_order_size_and_exit_queue(self):
        self.assertEqual(size(row(0),Mode()),D(1))
        self.assertIsNone(size(row(0),Mode(target=250,retain=.2)))
        s=frames()
        s[3]["X"]=replace(row(3),spot=["99.99",".1","100","10"])
        self.assertEqual(trial(s,0,"X",D(1),Mode())["state"],"EXIT_TOO_THIN")

    def test_late_cutoff_blocks_and_review_is_conditional(self):
        s=frames(17)
        s[0]["X"]=replace(row(0),flags=("MANUAL",))
        self.assertEqual(scan(s,Mode())[0]["counts"],{"quoted":1,"notice":1})
        self.assertEqual(scan(s,Mode(filter_alerts=False))[0]["closed"],1)
        self.assertFalse(scan(s[:-1],Mode())[0]["counts"])
        self.assertEqual(len(set(x.name for x in rules())),20)
        with self.assertRaises(ValueError):
            Mode(lag=0)

    def test_detect_sampled_break(self):
        s=frames()
        s[2]["X"]=replace(row(2),future=["599","10","601","10","600","100"])
        self.assertEqual(trial(s,0,"X",D(1),Mode())["state"],"SAMPLED_FLOOR")

    def test_network_fence(self):
        import socket
        with offline(), self.assertRaises(RuntimeError):
            socket.getaddrinfo("test.invalid",0)
