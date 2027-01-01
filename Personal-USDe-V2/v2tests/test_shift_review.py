import unittest
from survival.shift_review import DELAYS,CELLS,conditioned,timing_audit,omit


class Reviews(unittest.TestCase):
    def setUp(self):
        self.a=[dict(policy="core",amount=5000,venue=.20,fraction=.1,
                     lag=lag,slip=slip,after_days=1,transfer_bp=5,status="CONDITIONAL",excess=1.)
                for lag,slip in sorted(DELAYS)]

    def test_exact(self):
        self.assertTrue(conditioned(self.a)[0]["all_six"])
        for q in (self.a[:-1],self.a+[self.a[1]]):
            with self.assertRaises(ValueError):
                conditioned(q)

    def test_open_or_even(self):
        for change in (dict(status="OPEN",excess=None),dict(excess=0.),dict(excess=-1.)):
            q=conditioned([dict(self.a[0],**change)]+self.a[1:])[0]
            self.assertEqual(q["wins"],5)
            self.assertFalse(q["all_six"])

    def test_both(self):
        groups=conditioned([dict(r,after_days=d,transfer_bp=f) for r in self.a for d,f in sorted(CELLS)])
        q=timing_audit(groups)[0]
        self.assertTrue(q["every_time"])
        with self.assertRaises(ValueError):
            timing_audit(groups[:-1])
        groups[-1]["all_six"]=False
        q=timing_audit(groups)[0]
        self.assertTrue(q["both_reaction_0"])
        self.assertFalse(q["both_reaction_20"])
        self.assertFalse(q["both_reaction_all"])

    def test_omit_keeps_invitation_and_other_data(self):
        f=dict(inverse={0:1},spot_entry={0:2},spot_exit={2:5})
        f[1]=("shift",dict(f))
        p=[(1,1,2,[("original",f)]),(2,4,1,[])]
        x=omit(p,1,1)
        self.assertEqual(x[0][:3],p[0][:3])
        self.assertEqual(x[0][-1][0][1][1][1]["inverse"],{})
        self.assertEqual(x[0][-1][0][1][1][1]["spot_exit"],{2:5})
        self.assertEqual(f[1][1]["inverse"],{0:1})
        with self.assertRaises(ValueError):
            omit(p,4,0)
