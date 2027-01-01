from unittest import TestCase
from unittest.mock import patch
from muse_watch.early import H,model,convert,observe_at,sample

T=1775001600000


class Early(TestCase):
    def setUp(self):
        self.t=(T//(4*H))*4*H
        t=self.t
        self.m={t-i*H:(110.,99.,100.) for i in range(1,25)}
        self.s={t-i*H:(100.,1000.) for i in range(1,26)}
        self.o={t-i*H:100. for i in (4,8)}

    def test_reference(self):
        r=observe_at(self.t,self.m,self.s,self.o,model())
        self.assertEqual(r["triggers"],[])
        self.assertFalse(r["oi_missing"])
        self.assertIsNone(r["probability"])
        self.m[self.t]=(200.,90.,180.)
        self.assertEqual(observe_at(self.t,self.m,self.s,self.o,model()),r)

    def test_spike(self):
        self.m[self.t-H]=(151.,99.,150.)
        r=observe_at(self.t,self.m,self.s,self.o,model())
        self.assertTrue(r["two_or_more"])
        self.assertTrue(r["review"])
        self.assertIn("gap",r["triggers"])
        self.assertIn("hour",r["triggers"])

    def test_open_interest_gap(self):
        r=observe_at(self.t,self.m,self.s,{},model())
        self.assertTrue(r["oi_missing"])
        self.assertEqual(r["contribution"]["oi"],0)
        self.assertIsNone(r["observed"]["oi"])

    def test_clock(self):
        good=[self.t-H,1,2,1,2,10,14]
        self.assertEqual(convert(self.t,"spot",[good])[self.t-H],(2.,14.))
        with self.assertRaises(ValueError):
            convert(self.t-H,"spot",[good])
        with self.assertRaises(ValueError):
            convert(self.t,"spot",[good,good])
        bad=dict(timestamp=self.t-4*H,openInterest="60",singleOpenInterest="90")
        with self.assertRaises(ValueError):
            convert(self.t,"oi",[bad])

    def test_quota(self):
        with patch("muse_watch.early.page",side_effect=PermissionError("quota")) as p:
            r=sample(["AAA","BBB"])
        self.assertEqual(p.call_count,1)
        self.assertTrue(all(x["state"]=="DATA_GAP" for x in r["rows"]))
        self.assertFalse(r["orders_allowed"])

    def test_stubbed(self):
        f={"spot":self.s,"mark":self.m,"oi":self.o}
        with patch("muse_watch.early.page",side_effect=lambda c,k,t:f[k]), \
             patch("muse_watch.early.ms",return_value=self.t+62000),patch("time.sleep"):
            r=sample(["TEST"])
        self.assertEqual(r["rows"][0]["state"],"OBSERVED")
