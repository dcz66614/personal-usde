import unittest
from types import SimpleNamespace as Obj
from survival.collateral_path import demand,extrema,envelope,classify,status


class Bounds(unittest.TestCase):
    def test_overlap_and_possible_only(self):
        b=envelope([(0,1.2)],{0:(1.5,2.)},1.)
        self.assertAlmostEqual(b["floor"],.6)
        self.assertAlmostEqual(b["ceiling"],.8)
        self.assertEqual(classify(b,.6),"FORCED")
        self.assertEqual(classify(b,.8),"AMBIGUOUS")
        self.assertEqual(classify(b,.81),"ABOVE")
        self.assertEqual(classify(b,.8,.2),"FORCED")

    def test_missing_and_compulsory(self):
        b=envelope([(0,1.)],{},1.)
        self.assertEqual(classify(b,.8),"UNKNOWN")
        self.assertEqual(classify(b,0),"FORCED")
        self.assertEqual(classify(envelope([],{},1.),0),"ABOVE")
        b=envelope([(0,1.),(1,1.)],{1:(1.,1.)},1.)
        self.assertEqual(classify(b,.9),"FORCED")
        self.assertIsNone(b["ceiling"])

    def test_all_known_synchronized_intraminute_paths_bounded(self):
        # All known permutations of the index high/low fit inside the stated bracket.
        for path in ((4.,6.,5.),(6.,5.,4.),(5.,4.,6.)):
            b=envelope([(2,1.5)],{2:(min(path),max(path))},1.)
            actual=max(max(0.,q)/y for q,y in zip([.1,1.5,-2.],path))
            self.assertLessEqual(b["floor"],actual)
            self.assertGreaterEqual(b["ceiling"],actual)

    def test_lag_and_zero_print(self):
        z={-1:Obj(l=4.,h=6.,count=0,volume=0.),0:Obj(l=9.,h=12.,count=0,volume=0.)}
        self.assertEqual(extrema({"index":z},"index",1),{0:(4.,4.)})
        self.assertFalse(extrema({"spot":z},"spot",0))
        self.assertFalse(extrema({"index":z},"index",5))

    def test_first_breach(self):
        values,k=demand([Obj(h=v) for v in (1.1,1.51,2.,3.)],1.,1.,1)
        self.assertEqual(k,1)
        self.assertEqual([j for j,v in values],[2,3])
        self.assertAlmostEqual(values[0][1],.17)

    def test_notice_clock(self):
        b=dict(swap={i:Obj(volume=1,count=2) for i in range(543)})
        a=status("ALPACAUSDT","2025-04-30",b)
        self.assertEqual(a["pre_cut_printed"],540)
        self.assertEqual(a["post_cut_printed"],3)
        self.assertEqual(a["trailing_unprinted"],897)
        self.assertTrue(a["excluded_by_known_notice"])
        self.assertFalse(status("ALPACAUSDT","2025-04-24",b)["excluded_by_known_notice"])

    def test_maintenance(self):
        a=[Obj(h=1.81)]
        self.assertFalse(demand(a,1.,1.,1)[0])
        self.assertTrue(demand(a,1.,1.,1,.08)[0])

    def test_scaling(self):
        x=envelope([(3,.5)],{3:(2.,3.)},4.)
        y=envelope([(3,.5)],{3:(20.,30.)},40.)
        self.assertEqual(x,y)
        with self.assertRaises(ValueError):
            classify(x,1.01)


if __name__=="__main__":
    unittest.main()
