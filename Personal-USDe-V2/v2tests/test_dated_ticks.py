import unittest
from survival.dated_ticks import windows, Bounds, test as trial, best_bid, summarize
from survival.collect_dated_ticks import job


class DatedFlows(unittest.TestCase):
    def setUp(self):
        self.row=dict(unit="100",settle="200",pnl="1",face="100",cost="100")
        self.f=windows([[1,105.,1,-1],[1200,104.,2,-1],[4990,103.,1,1]],0,-1,5)
        self.s=windows([[10,99.,4,1],[3400,100.,2,1]],0,1,5)
        self.e=windows([[1,201.,3,-1],[2000,200.,4,-1]],0,-1,5)

    def test_direction_and_worst(self):
        self.assertEqual(self.f[0][:2],[104.,3.])
        self.assertEqual(self.s[0][:2],[100.,6.])
        self.assertEqual(self.e[0][:2],[200.,7.])
        q=trial(self.row,100,(self.f,self.s,self.e),Bounds())
        self.assertEqual(q["state"],"BOTH_FLOW")
        self.assertGreater(q["net"],2.)
        self.assertNotIn("sale",q)
        self.assertGreater(q["sale_price"],0)
        self.assertLess(q["width_ms"],5000)

    def test_capacity(self):
        q=trial(self.row,100,(self.f,self.s,self.e),Bounds(fraction=.1))
        self.assertEqual(q["state"],"NO_JOINT_FLOW")
        z=trial(self.row,100,(self.f,self.s,{}),Bounds())
        self.assertEqual(z["state"],"NO_SALE_FLOW")
        with self.assertRaises(ValueError):
            trial(self.row,99,(self.f,self.s,self.e),Bounds())

    def test_chronological(self):
        a={13:[105.,3,66000,66004]}
        self.assertEqual(trial(self.row,100,(a,a,self.e),Bounds())["state"],"NO_JOINT_FLOW")
        self.assertEqual(trial(self.row,100,(a,a,self.e),Bounds(until=300))["wait_s"],65)

    def test_bid(self):
        y=[[500,100,2,101,1,490],[1200,90,20,95,3,1100]]
        self.assertEqual(best_bid(y,499,1)["status"],"NO_FRAME")
        self.assertEqual(best_bid(y,1100,1)["bid"],100)
        self.assertEqual(best_bid(y,1199,3)["status"],"SMALL")
        self.assertEqual(best_bid(y,2200,3)["status"],"OLD_OR_ASYNC")

    def test_missing_data(self):
        g=dict(policy="BTC",size="100",seconds=5,until=60,fraction=1,friction=.0005)
        r=summarize([dict(**g,state="NO_FILE")])[0]
        self.assertIsNone(r["full_net"])
        self.assertIsNone(r["partial_old"])
        with self.assertRaises(ValueError):
            job({},"private")
