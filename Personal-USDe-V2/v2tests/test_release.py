"""Release checks use tiny offline fixtures. The archive is checked after extraction too."""
import tempfile
from pathlib import Path
import unittest

from survival.verify import digest, entries, equal, links


class ReleaseTests(unittest.TestCase):
    sha="4"*64

    def entry(self,path):
        return self.sha+"  "+path

    def test_paths(self):
        for name in ["v2results/one.csv","V2-使用说明.md","Muse-USDe/examples/demo.json",".gitignore"]:
            with self.subTest(name=name):
                self.assertEqual(entries([self.entry(name)]),{name:self.sha})

    def test_no_private_paths(self):
        for name in ["../outside","C:/outside","/outside","output/local","survival/../other",
                     ".git/config","v2tests//file","survival/test. ","v2data/./cache",
                     "Muse-USDe\\x.py","v2data/stream:extra","V2-校验清单.sha256"]:
            with self.subTest(name=name),self.assertRaises(ValueError):
                entries([self.entry(name)])

    def test_duplicate(self):
        with self.assertRaises(ValueError):
            entries([self.entry("A.md"),self.entry("a.md")])

    def test_empty(self):
        for data in ([],[""],["4"*63+"  a.md"]):
            with self.assertRaises(ValueError):
                entries(data)

    def test_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            f=p/"V2-使用说明.md"
            f.write_bytes(b"")
            self.assertEqual(digest(f),"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")
            (p/"V2-研究报告.md").write_text("[x](absent.csv)",encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"broken reference"):
                links(p,set())

    def test_recent_fet(self):
        from survival.collect_after import address,STOP,DAY,END,parse
        short=address("Bybit","FET",STOP)
        self.assertIn("startTime="+str(END-7*DAY),short)
        self.assertNotIn("startTime",address("Bybit","BTC",STOP))
        record=dict(fundingRateTimestamp=str(END),symbol="FETUSDT",fundingRate="0")
        obj=dict(result=dict(category="linear",list=[record]),retCode=0,time=STOP)
        page=dict(meta=dict(url=short,start=STOP,end=STOP),rows=obj)
        self.assertEqual(parse(page,"Bybit","FET",STOP)[0][1],END)
        record["fundingRateTimestamp"]=str(END-8*DAY)
        with self.assertRaisesRegex(ValueError,"cross-listing"):
            parse(page,"Bybit","FET",STOP)

    def test_offline_order(self):
        from survival.reproduce import STAGES
        seq=[name for group in STAGES.values() for name in group]
        self.assertEqual(len(seq),len(set(seq)))
        for prev,next_ in [("terms","curve"),("weekly","curve"),("weekly","ptsize"),
                           ("needle","korea"),("unwind_loss","unwind_seconds"),
                           ("rebound","sentinel"),("receipt_audit","forward"),("forward","exitcheck")]:
            self.assertLess(seq.index(prev),seq.index(next_))

    def test_bounds(self):
        equal(1,1+1e-10,"tiny")
        for x in (float("nan"),2.0,float("inf")):
            with self.assertRaises(ValueError):
                equal(x,0,"bad")
