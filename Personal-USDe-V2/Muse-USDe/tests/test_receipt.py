import asyncio
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from muse_watch.config import iso
from muse_watch.receipt import MODE,SINK,Record,capture,read_shift,record,slim
from muse_watch.session import emit,main

T=1704000000000


class Receipt(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path=Path(d.name)/"receipt.jsonl"

    def write(self,gap=False,complete=True):
        with capture(self.path) as sink:
            def push(t,ch,k,priority=0,**more):
                with patch("muse_watch.session.ms",return_value=T+t*1000):
                    result=io.StringIO()
                    with contextlib.redirect_stdout(result):
                        emit(ch,k,priority,**more)
                    self.assertEqual(json.loads(result.getvalue())["receipt_seq"],sink.count)
            push(0,"session","START",channels=["Bybit"],accounts=["Bybit"])
            push(1,"session","HEARTBEAT",lanes={"Bybit":{}})
            push(2,"Bybit","START")
            push(3,"Bybit","ROW",3,data=dict(phase="SNAPSHOT",source="GET",amount=54321,
                 warnings=[dict(asset="SENSITIVE",code="SHORT_SHRANK_CHECK_BOTH_LEGS")]))
            if gap:
                push(9,"Bybit","STALE",3,missing=["SNAPSHOT"])
                if complete:
                    push(14,"Bybit","RECEIVING_AGAIN",1,receiving=["SNAPSHOT"])
            push(17,"session","HEARTBEAT")
            if complete:
                push(22,"Bybit","ENDED",2 if gap else 0,result=dict(rows=1,exit_code=0,gap_rows=0))
                push(23,"session","FINISHED",2 if gap else 0,exit_code=2 if gap else 0)
            self.assertFalse(sink.error)

    def test_clean_and_private(self):
        self.write()
        s=self.path.read_text("utf-8")
        self.assertNotIn("54321",s)
        self.assertNotIn("SENSITIVE",s)
        r=read_shift(self.path,now=T+30000)
        self.assertFalse(r["issues"])
        self.assertEqual(r["priority_counts"]["3"],1)
        self.assertEqual(r["review_by_origin"]["ACCOUNT_SNAPSHOT"],1)
        self.assertEqual(r["heartbeats"],2)
        self.assertFalse(r["existing_incidents_cleared"])
        self.assertFalse(r["owner_delivery_confirmed"])
        self.assertIn("ELAPSED_SHORT",read_shift(self.path,hours=24)["issues"])

    def test_cursor(self):
        self.write(gap=True)
        r=read_shift(self.path,limit=2)
        self.assertTrue(r["more"])
        self.assertEqual(r["records_after_cursor"],5)
        self.assertEqual(r["next_after"],5)
        n=read_shift(self.path,after=r["next_after"])
        self.assertEqual(n["review_page"][0]["kind"],"RECEIVING_AGAIN")
        self.assertEqual(n["stale_closed_ms"],{"Bybit/SNAPSHOT":5000})
        self.assertIn("STALE_RECORDED",n["issues"])
        self.assertFalse(n["more"])
        after=read_shift(self.path,after=n["next_after"])
        self.assertEqual(after["records_after_cursor"],0)

    def test_lost_reader(self):
        self.write(complete=False)
        self.assertIn("MISSING_END",read_shift(self.path)["issues"])
        self.assertIn("HEARTBEAT_GAP",read_shift(self.path,now=T+43000,running=True)["issues"])
        self.assertFalse(read_shift(self.path,now=T+42000,running=True)["issues"])

    def test_missing_recovery(self):
        self.write(gap=True,complete=False)
        x=read_shift(self.path,now=T+20000,running=True)
        self.assertEqual(x["stale_without_recovery"]["Bybit/SNAPSHOT"]["until_record_end_or_read_ms"],11000)
        self.assertTrue(x["issues"])

    def test_no_overwrite(self):
        self.write()
        with self.assertRaises(FileExistsError),capture(self.path):
            self.fail()

    def test_skip_or_damage(self):
        self.write()
        raw=self.path.read_bytes()
        lines=raw.splitlines(keepends=True)
        for data in (raw[:-1],b"".join(lines[:2]+lines[3:]),raw+lines[-1],b"x"*8200,raw.replace(b"ACCOUNT_SNAPSHOT",b"abc")):
            self.path.write_bytes(data)
            with self.assertRaises(ValueError):
                read_shift(self.path)

    def test_sink_failure_does_not_stop_stdout(self):
        class Full:
            def write(self,value):
                raise OSError("disk full")

        r=Record(Full())
        lease=SINK.set(r)
        f=io.StringIO()
        try:
            with contextlib.redirect_stdout(f):
                emit("session","START",0,channels=["watch"])
                emit("session","FINISHED",0,exit_code=0)
        finally:
            SINK.reset(lease)
        rows=[json.loads(z) for z in f.getvalue().splitlines()]
        self.assertTrue(all(x["receipt_gap"] and x["priority"]==3 for x in rows))
        self.assertEqual(rows[-1]["exit_code"],2)

    def test_context_isolation(self):
        async def demo():
            await asyncio.sleep(0)
            with contextlib.redirect_stdout(io.StringIO()):
                emit("session","START",0,channels=["watch"])
        with capture(self.path) as sink:
            asyncio.run(demo())
            self.assertEqual(sink.count,1)
        self.assertIsNone(SINK.get())

    def test_reject_unknown_fields_and_invalid_plan(self):
        with self.assertRaises(ValueError):
            slim(dict(utc=iso(T),channel="Bybit",kind="ROW",priority=2,
                      focus=dict(origin="ACCOUNT_PUSH",tags=["private"]),**MODE),1)
        f=io.StringIO()
        with contextlib.redirect_stdout(f):
            code=main(["--plan","--receipt","--feeds","marks"])
        self.assertEqual(code,0)
        self.assertTrue(json.loads(f.getvalue())["receipt_file"])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--demo","--receipt"]),2)


if __name__=="__main__":
    unittest.main()
