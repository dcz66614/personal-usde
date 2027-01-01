from contextlib import redirect_stdout,redirect_stderr
from io import StringIO
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from muse_watch.config import load
from muse_watch.engine import Report
from muse_watch.feed import Feed
from muse_watch.journal import Journal,read_only,update,DBNAME
from muse_watch.__main__ import audit,demo,main

T=1798300800000


def report(delta=0,level=0,clock=None):
    r=Report(T+delta)
    if level is None:
        r.health("inverse",["BTCUSD"],0)
        return r
    r.verified("CHECK",clock if clock is not None else r.at)
    r.health("inverse",[],r.at)
    if level:
        r.add("CHECK","BASIS",level,"fixture")
    r.quotes.append(dict(symbol="BTCUSD",edge=-.002,cross_bp=10.,estimate=-.0002))
    return r


class Lifecycle(unittest.TestCase):
    def test_demo(self):
        self.assertEqual(["OPEN","ESCALATE","CLEARED_SIGNAL"],[x["phase"] for x in demo()["output"]])

    def test_data_gap_cannot_clear(self):
        a={}
        self.assertTrue(update(a,report(0,2)))
        self.assertFalse(update(a,report(2000,2)))
        self.assertEqual("ESCALATE",update(a,report(3000,3))[0]["phase"])
        update(a,report(4000))
        update(a,report(9000))
        update(a,report(14000,None))
        self.assertIn("CHECK/BASIS",a)
        for t in [15000,19000,25000]:
            update(a,report(t,clock=T+15000))
        self.assertIn("CHECK/BASIS",a)
        update(a,report(25500))
        self.assertIn("CHECK/BASIS",a)
        update(a,report(27000))
        self.assertFalse(a)

    def test_reminder(self):
        a={}
        update(a,report(0,2))
        self.assertFalse(update(a,report(3599500,2)))
        self.assertEqual("REMIND",update(a,report(3600000,2))[0]["phase"])


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.d=TemporaryDirectory()
        self.root=Path(self.d.name)/"观察"
        self.f=Feed(load())
        self.addCleanup(self.d.cleanup)

    def writer(self):
        j=Journal(self.root,"PUBLIC",T)
        self.addCleanup(j.close,at=T+600000)
        return j

    def test_stale_and_stop(self):
        a=self.writer()
        self.assertFalse(read_only(self.root,at=T)["fresh"])
        a.record(report(),self.f)
        self.assertEqual("OBSERVING",read_only(self.root,at=T+1000)["effective"])
        self.assertEqual("UNAVAILABLE",read_only(self.root,at=T+20000)["effective"])
        self.assertFalse(read_only(self.root,at=T-1)["fresh"])
        a.record(report(25000,None),self.f)
        self.assertEqual("DATA_GAP",read_only(self.root,at=T+25000)["effective"])
        a.close(at=T+25001)
        self.assertEqual("UNAVAILABLE",read_only(self.root,at=T+25001)["effective"])

    def test_cursors(self):
        a=self.writer()
        a.record(report(0,2),self.f)
        x=read_only(self.root,0,1)
        self.assertEqual("START",x["items"][0]["phase"])
        y=read_only(self.root,x["next"])
        self.assertEqual("OPEN",y["items"][0]["phase"])
        self.assertFalse(read_only(self.root,y["next"])["items"])
        with self.assertRaises(ValueError):
            read_only(self.root,-1,1)
        a.record(report(60000,3),self.f)
        z=audit(self.root,24,T+62000)
        self.assertEqual(2,z["samples"])
        self.assertEqual(60.,z["within_max_gap_s"])
        self.assertEqual(2,z["snapshot_metrics"][0]["negative_displayed"])
        self.assertEqual(1,z["event_counts"]["ESCALATE"])

    def test_process_lock(self):
        a=self.writer()
        a.record(report(0,3),self.f)
        with self.assertRaises(RuntimeError):
            Journal(self.root,"PUBLIC",T+20000)
        b=Journal(self.root,"PUBLIC",T+30001)
        self.addCleanup(b.close,at=T+35000)
        self.assertIn("CHECK/BASIS",b.active)
        with self.assertRaises(RuntimeError):
            a.record(report(32000),self.f,True)
        with self.assertRaises(RuntimeError):
            a.close(at=T+33000)
        self.assertIn("RESTART_AFTER_GAP",[e["phase"] for e in read_only(self.root,0)["items"]])

    def test_foreign_file(self):
        self.root.mkdir(parents=True)
        db=sqlite3.connect(self.root/DBNAME)
        db.execute("CREATE TABLE unknown(x)")
        db.close()
        with self.assertRaises(ValueError):
            Journal(self.root,"PUBLIC",T)
        with self.assertRaises(ValueError):
            read_only(self.root)

    def test_mode_separation(self):
        a=Journal(self.root,"OFFLINE",T)
        a.record(report(),self.f)
        self.assertFalse(read_only(self.root,at=T+1)["fresh"])
        a.close(at=T+10)
        with self.assertRaises(ValueError):
            Journal(self.root,"PUBLIC",T+11)

    def test_cli(self):
        out=StringIO()
        with redirect_stderr(out):
            self.assertEqual(2,main(["status","--root",str(self.root)]))
        self.assertFalse(json.loads(out.getvalue())["orders_allowed"])
        self.assertFalse(self.root.exists())
        a=self.writer()
        a.close(at=T+5)
        out=StringIO()
        with redirect_stdout(out):
            self.assertEqual(0,main(["events","--root",str(self.root),"--after","0"]))
        self.assertEqual("STOPPED",json.loads(out.getvalue())["items"][-1]["phase"])
