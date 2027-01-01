import csv
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace

from survival import reproduce
from survival.capacity import bound,composition,segment,GROUPS


class DepthValidation(TestCase):
    def test_two_units(self):
        q=dict(kind="linear",assumption="USDT",unit=.2,
               spot_book=[19.5,20.,10.,8.],perp_book=[20.1,20.2,50,1],
               edge=.005)
        b=bound(q)
        self.assertEqual(b["four"],4.)
        self.assertAlmostEqual(b["open_only"],159.84)
        self.assertEqual(b["limiting"],["perp_buy"])
        with patch("survival.capacity.room",return_value=dict(four=4.,open_only=160.)):
            with self.assertRaisesRegex(ValueError,"reconciliation"):
                bound(q)

    def test_denominator_is_first_fills(self):
        self.assertIsNone(segment([dict(condition="NONE")])["ratio"])
        data=[dict(condition=q) for q in ("NONE","PAIRED","PARTIAL","FULL_UNPAIRED")]
        self.assertEqual(segment(data)["ratio"],2/3)

    def test_five_groups_and_check(self):
        with TemporaryDirectory() as d:
            out=Path(d)
            with (out/"orphan_decisions.csv").open("w",newline="",encoding="utf-8") as f:
                w=csv.writer(f)
                w.writerow(["symbol","session","method","condition","pre_share"])
                for sym in sorted(set.union(*GROUPS.values())):
                    w.writerow([sym,"roll","HEDGE","PARTIAL" if sym=="INITUSDT" else "PAIRED",
                                .21 if sym=="INITUSDT" else .2])
            grid=out/"orphan_grid.csv"
            row="stress,session,method,policy,possible,pairs,partial,unpaired\nnow,roll,HEDGE,all,5,4,1,0\n"
            grid.write_text(row,encoding="utf-8")
            rec=[r for r in composition(out) if r["session"]=="roll" and r["side"]=="HEDGE"
                 and r["group"]=="all" and r["policy"]=="fifth"]
            self.assertEqual((rec[0]["possible"],rec[0]["ratio"]),(4,0))
            grid.write_text(row.replace(",5,",",6,"),encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"composition"):
                composition(out)


class OutputValidation(TestCase):
    def test_no_reuse_of_prior_results(self):
        def fake(out):
            (out/"base.json").write_text("overwritten",encoding="utf-8")
            (out/"new.csv").write_text("misc",encoding="utf-8")
        with TemporaryDirectory() as d:
            (Path(d)/"base.json").write_text("old",encoding="utf-8")
            with patch.object(reproduce,"import_module",return_value=SimpleNamespace(build=fake)):
                with self.assertRaisesRegex(ValueError,"changed earlier results.*base.json"):
                    reproduce.build(d,["capacity"])

    def test_prerequisites(self):
        order=list(reproduce.STAGES)
        for prereq,target in (("queue","capacity"),("needle","sentinel"),("forward","exitcheck")):
            self.assertLess(order.index(prereq),order.index(target))
