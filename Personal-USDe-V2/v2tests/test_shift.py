import unittest
from survival.shift import assess,episodes,calendar,Terms,START,DAY
from survival.collect_shift import deferred
from v2tests.test_slices import fixture


def zero(a,b):
    return 0.


class Shifting(unittest.TestCase):
    def setUp(self):
        self.r,self.b=fixture()
        self.t=self.r["entry"]
        for d in (1,3):
            new=deferred(self.r,d)
            new["tenor"]-=d
            self.b[d]=(new,{k:self.b[k] for k in ("inverse","spot_entry","spot_exit","flatten")})
        self.grid={self.t:[self.t,self.t+7*DAY],self.t+91*DAY:[self.t+91*DAY,self.t+98*DAY]}
        self.plan=episodes([(self.r,self.b)],self.grid)

    def run_case(self,lag,fee=0):
        return assess(self.plan,"weekly",Terms(),lag,fee,zero,.0,True)

    def test_dates(self):
        q=calendar()
        self.assertEqual(len(q),12)
        self.assertTrue(all(8<len(y)<12 for y in q.values()))
        self.assertEqual(deferred(self.r,1)["entry"],self.t+DAY)
        with self.assertRaises(ValueError):
            deferred(self.r,2)
        with self.assertRaises(ValueError):
            deferred(dict(self.r,sale=self.t+5*DAY),1)

    def test_every_check(self):
        a,r,p,z=self.run_case(0)
        self.assertEqual(a["cycles"],2)
        self.assertEqual(a["checks"],3)
        self.assertEqual(a["invitations"],1)
        self.assertGreater(a["days"],78)
        self.assertEqual(len(z),2)
        self.assertEqual(z[-1]["selected"],0)

    def test_post_signal(self):
        for delay in (1,3):
            a,r,p,z=self.run_case(delay)
            self.assertEqual(a["cycles"],1)
            self.assertEqual(a["checks"],3)
            self.assertEqual(a["pairs"],1)
            self.assertLess(a["days"],65.)
            self.assertEqual(r[0]["tenor"],60-delay)

    def test_transfers(self):
        x=self.run_case(3)[0]
        a=self.run_case(3,20)[0]
        self.assertAlmostEqual(x["profit"]-a["profit"],2.)
        self.assertAlmostEqual(x["profit"],x["same_size_cost_per_cycle"])
        self.assertAlmostEqual(a["same_size_cost_per_cycle"],x["same_size_cost_per_cycle"])

    def test_transit(self):
        t=self.r["sale"]+2*DAY
        b=fixture(t)
        self.plan.append((t,t,1,[b]))
        a,r,p,z=self.run_case(1)
        self.assertEqual(a["missed_rows"],1)
        self.assertEqual(z[-1]["state"],"PRIOR_CASH_IN_TRANSIT")
        self.assertEqual(len(r),1)

    def test_open(self):
        self.b["spot_exit"].clear()
        a=self.run_case(1)[0]
        self.assertEqual(a["status"],"OPEN")
        self.assertIsNone(a["cagr"])
        self.assertIsNone(a["excess"])
        self.assertIsNone(a["same_size_bp"])

    def test_bad_calendar(self):
        with self.assertRaises(ValueError):
            episodes([(self.r,self.b)],{})
        with self.assertRaises(ValueError):
            episodes([(self.r,self.b)]*2,self.grid)

    def test_real_shrink(self):
        near=dict(self.r,entry=self.t+7*DAY)
        q=episodes([(near,self.b)],self.grid)
        x=assess(q,"weekly",Terms(),0,0,zero,.1)[0]
        self.assertEqual(x["checks"],4)
        self.assertLess(x["same_size_bp"],0)
