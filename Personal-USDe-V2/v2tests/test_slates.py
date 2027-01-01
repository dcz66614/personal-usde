import json
import unittest
from survival.collect_slates import sample_frames, plan, DAY, RESOLUTION
from survival.common import START
from survival.hourly import Hour
from survival.slates import simulate, Rule, opening, selections, checks, receipts


class Grid(unittest.TestCase):
    def setUp(self):
        self.end=25
        b=dict(a=[[100.,50.]],b=[[100.,50.]])
        self.good=(b,dict(b=[[102.,1000.]],a=[[102.1,1000.]]))
        self.flat=(b,dict(b=[[99.9,1000.]],a=[[100.,1000.]]))
        self.grid=[(START+j*RESOLUTION+3000,.01,self.good if j<3 else self.flat)
                   for j in range(self.end)]
        self.bars=[Hour(100.,100.,100.,100.,100.,105.,95.,100.,1e6,None,None,0.,False)]
        self.r=Rule(limit=8)

    def test_signal(self):
        status,orders=simulate(self.grid,self.bars,[],self.r)
        self.assertEqual(status["signals"],1)
        self.assertEqual(status["state"],"COMPLETE")
        self.assertEqual(orders[0]["holding_seconds"],30.)
        self.assertGreater(orders[0]["net"],1.)
        self.assertEqual(orders[0]["envelope"],"ABOVE")

    def test_confirmation_not_immediate(self):
        self.grid[2]=(self.grid[2][0],.02,self.flat)
        status,orders=simulate(self.grid,self.bars,[],self.r)
        self.assertEqual(status["vanished"],1)
        self.assertEqual(orders,[])

    def test_exit_lag(self):
        self.grid[4]=(self.grid[4][0],.02,self.good)
        status,orders=simulate(self.grid,self.bars,[],self.r)
        self.assertEqual(status["closed"],1)
        self.assertGreater(orders[0]["at_signal"],0)
        self.assertLess(orders[0]["net"],0)

    def test_unpriced_skipped(self):
        self.grid[4]=(self.grid[4][0],10.,self.flat)
        status,orders=simulate(self.grid,self.bars,[],self.r)
        self.assertEqual(status["state"],"EXIT_UNVERIFIED")
        self.assertIsNone(status["comparable"])

    def test_blind(self):
        for j in range(3,7):
            self.grid[j]=(self.grid[j][0],None,None)
        status,orders=simulate(self.grid,self.bars,[],self.r)
        self.assertEqual(orders[0]["longest_blind_s"],60)
        self.assertEqual(orders[0]["reason"],"blind")

    def test_expiry(self):
        grid=[(t,age,self.good) for t,age,_ in self.grid]
        _,orders=simulate(grid,self.bars,[],self.r)
        self.assertEqual(orders[0]["reason"],"timeout")
        self.assertEqual(orders[0]["holding_seconds"],135.)

    def test_debit_only(self):
        p=[(10,.004),(15,-.002),(20,.003)]
        self.assertEqual(receipts(p,10,20),(.001,-.002,2))
        self.assertIsNone(receipts([(10,None)],9,10))
        self.assertEqual(checks(self.bars,START+20,START+40,100.,-.0002)["envelope"],"LOW_BUFFER")

    def test_volume(self):
        self.assertIsNone(opening(self.good,Rule(face=1200)))
        with self.assertRaises(ValueError):
            Rule(wait=0)

    def test_selected_dates(self):
        self.assertEqual(len(plan()),86)
        self.assertEqual(len(selections()),40)
        self.assertEqual(DAY//RESOLUTION,5760)

    def test_clock(self):
        f=lambda t: json.dumps(dict(ts=t,cts=t,type="snapshot",
                          data=dict(s="AUSD",u=100,b=[[10,20]],a=[[11,30]])))
        row=sample_frames([f(5000),f(8000)],"AUSD",3000,9000,3000)
        self.assertEqual([z[0] for z in row["rows"]],["NO_PRIOR_FRAME","OK"])
        self.assertEqual(row["rows"][1][1],5000)
        z=sample_frames([f(8000),f(5000)],"AUSD",3000,9000,3000)
        self.assertEqual(z["missing"],"REVERSED_CLOCK")
