import unittest
from survival.corebook import spot_print, precheck, study, reprice, summarize


class CoreBook(unittest.TestCase):
    def test_historical_taker_print(self):
        r={"rows":[[11000,99,5,1,0],[12001,100,3,1,0],[13000,85,2,-1,0],
                   [19555,101,4,1,0],[19900,108,1,1,1],[20001,180,2,1,0]]}
        p=spot_print(r,20000,1,8)
        self.assertEqual(p["a"],[(101,7)])
        self.assertEqual(p["ts"],19555)
        self.assertEqual(spot_print(r,20000,-1,8)["b"],[(85,2)])
        self.assertIsNone(spot_print(r,20000,-1,3))

    def setUp(self):
        s={"a":[[100.,10.]],"b":[[99.9,10.]]}
        f={"a":[[100.,5000.]],"b":[[99.8,5000.]],"ts":6990,"cts":1000,"status":"OK"}
        self.legs=[dict(f=f,s=s,t=7000,alt=None,display=dict(status="OK",spot_age=.1,future_age=6.))]*2
        self.tr=dict(funding=.5,exit_spot=100.,face=100.,pnl=1.,used=103.)

    def test_no_cross_mode(self):
        self.assertTrue(precheck(self.legs[0]["f"],7000,60))
        self.assertFalse(precheck(self.legs[0]["f"],7000,5))
        self.assertIsNone(study(self.legs[0],"PRINT_ONLY",60))
        with self.assertRaises(ValueError):
            study(self.legs[0],"ANY",60)

    def test_separate_cases(self):
        z=reprice(self.legs,self.tr,"BOOK_ONLY",5,100,0.)
        self.assertEqual(z["result"],"UNVERIFIED")
        p=reprice(self.legs,self.tr,"BOOK_ONLY",60,100,0.)
        self.assertEqual(p["result"],"PRICED")
        self.assertLess(p["net"],0.)
        self.assertTrue(p["changed_sign"])
        self.assertEqual(p["change"],p["net"]-1)

    def test_unavailable_not_zero(self):
        z=reprice(self.legs,self.tr,"PRINT_ONLY",60,100,0.)
        a=summarize([dict(year=2024,delay=3000,method="PRINT_ONLY",age=60,scale="100",slip=0.,**z)])
        self.assertEqual(a[0]["incomplete"],1)
        self.assertIsNone(a[0]["net"])
