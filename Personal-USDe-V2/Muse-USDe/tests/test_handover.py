"""Offline handover tests. No sessions or accounts are contacted."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from muse_watch.config import iso
from muse_watch.handover import handover,main,markdown,merged_ms
from muse_watch.receipt import slim,MODE

T=1704067200000


class Handover(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path=Path(d.name)/"receipt.jsonl"

    def make(self,interrupt=False,close=True,urgent=False,drop_end=False):
        seq=[]
        def push(t,lane,kind,level=0,tags=(),**extra):
            obj=dict(utc=iso(T+t*1000),kind=kind,channel=lane,priority=level,**MODE,
                     focus=dict(origin="SESSION",tags=list(tags)),**extra)
            seq.append(slim(obj,len(seq)+1))
        push(0,"session","START",channels=["Bybit","marks"])
        push(1,"Bybit","START")
        push(2,"marks","START")
        push(3,"Bybit","ROW",3 if urgent else 0,
             ["ACCOUNT_VISIBILITY_UNCERTAIN"] if urgent else [],data={"balance":"SENSITIVE"})
        push(4,"marks","ROW")
        if interrupt:
            push(5,"Bybit","STALE",missing=["SNAPSHOT"])
            push(6,"marks","STALE",missing=["MARKS"])
        push(9,"session","HEARTBEAT")
        if interrupt:
            push(12,"Bybit","RECEIVING_AGAIN",receiving=["SNAPSHOT"])
            if close:
                push(14,"marks","RECEIVING_AGAIN",receiving=["MARKS"])
        push(19,"marks","ENDED",result=dict(rows=1,gap_rows=0,exit_code=0))
        push(20,"Bybit","ENDED",result=dict(rows=1,gap_rows=0,exit_code=0))
        if not drop_end:
            push(21,"session","FINISHED",exit_code=0)
        self.path.write_bytes(("".join(json.dumps(r)+"\n" for r in seq)).encode())

    def read(self,**kw):
        return handover(self.path,hours=.005,now=T+24000,**kw)

    def test_disjoint_nested_and_adjacent(self):
        self.assertEqual(merged_ms([(5,9),(1,5),(3,4),(14,16),(14,16)]),10)
        self.assertEqual(merged_ms([]),0)
        with self.assertRaises(ValueError):
            merged_ms([(2,1)])

    def test_overlap_counts_once(self):
        self.make(True)
        r=self.read()
        self.assertEqual((r["stale_union_ms"],r["source_sum_ms"]),(9000,15000))
        self.assertEqual(len(r["lanes"]),2)
        self.assertIn("STALE_RECORDED",r["issues"])
        self.assertFalse(r["liquidation_confirmed"])

    def test_stop_clips_pending(self):
        self.make(True,False)
        r=self.read()
        self.assertEqual((r["stale_union_ms"],r["source_sum_ms"]),(14000,20000))
        self.assertEqual(r["unrecovered_sources"],1)

    def test_no_clearance(self):
        self.make()
        r=self.read(expected=["marks","Bybit"])
        self.assertEqual(r["issues"],[])
        self.assertFalse(r["coverage_confirmed"] or r["live"] or r["delivery_confirmed"])
        self.assertIn("已记录",markdown(r))
        self.assertIn("ELAPSED_SHORT",handover(self.path,now=T+24000)["issues"])

    def test_separate_issues(self):
        self.make(urgent=True)
        r=self.read(expected=["Binance","Bybit"])
        self.assertEqual(r["missing_requested"],["Binance"])
        self.assertEqual((r["level3_rows"],r["uncertain_rows"]),(1,1))
        self.assertIn("REVIEW_PRIORITY_3",r["issues"])
        self.assertNotIn("SENSITIVE",json.dumps(r)+markdown(r))
        self.assertIn("Bybit",markdown(r))

    def test_no_terminal(self):
        self.make(drop_end=True)
        r=self.read()
        self.assertIn("MISSING_END",r["issues"])
        self.assertIsNone(r["exit_code"])

    def test_file_changed(self):
        self.make()
        with patch("muse_watch.handover.info",side_effect=[(1,1,1),(2,1,1)]), self.assertRaises(ValueError):
            self.read()

    def test_corrupt_receipt_no_leak(self):
        self.path.write_bytes(b'{"balance":"SENSITIVE"}\n')
        text=io.StringIO()
        with contextlib.redirect_stdout(text):
            self.assertEqual(main([str(self.path),"--json"]),2)
        self.assertNotIn("SENSITIVE",text.getvalue())
        self.assertEqual(json.loads(text.getvalue())["status"],"RECEIPT_UNVERIFIED")

    def test_bounds(self):
        self.make()
        with self.assertRaises(ValueError):
            handover(self.path,hours=float("nan"))
        with self.assertRaises(ValueError):
            self.read(expected=["fake"])

    def test_new_label_keeps_same_database_and_old_files(self):
        from muse_watch import session
        root=self.path.parent/"history"
        args=["--observe","--feeds","depth","--seconds","60","--save-depth","--receipt","--root",str(root)]
        seen=[]
        async def observe(jobs,source,demo,f):
            seen.append((len(jobs),source,demo))
            f.write("first record\n")
            return 0
        with patch.object(session,"monitor",observe),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(session.main([*args,"--record-id","Day01"]),0)
            p=root/"run-Day01"/"depth.jsonl"
            self.assertEqual(p.read_bytes(),b"first record\n")
            self.assertTrue((p.parent/"receipt.jsonl").is_file())
            self.assertEqual(session.main([*args,"--record-id","Day01"]),2)
            self.assertEqual(p.read_bytes(),b"first record\n")
            self.assertEqual(session.main([*args,"--record-id","Day02"]),0)
            self.assertTrue((root/"run-Day02"/"depth.jsonl").is_file())
            self.assertFalse((root/"depth.jsonl").exists())
        self.assertEqual(seen,[(1,root,False)]*2)

    def test_bound_labels_and_plan_only(self):
        from muse_watch import session
        root=self.path.parent/"history"
        args=["--plan","--root",str(root),"--feeds","marks"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(session.main([*args,"--record-id","first"]),2)
            for value in ("../old","x/y","A.","a"*49,"","a b","_"):
                self.assertEqual(session.main([*args,"--receipt","--record-id",value]),2)
            self.assertEqual(session.main([*args,"--receipt","--record-id","first"]),0)
        self.assertFalse(root.exists())
