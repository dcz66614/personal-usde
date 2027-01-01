import unittest
from survival.slices import (Terms,sequence,strategy,dispose,transfer_ranges,
                             COIN_PAD,F,S,START,DAY,LEN)


def fixture(when=START+4*DAY,lag=15):
    r=dict(coin="BTC",unit=100,settle=120,tenor=60,bill=.04,
           entry=when,sale=when+60*DAY,policy="weekly",contract="BTCUSD_240329")
    k=2+lag//5
    frames=dict(inverse={0:(104.,100,0,0),k:(104.,100,0,0)},
                spot_entry={i:(100.,100,0,0) for i in (0,1)},
                flatten={k+3:(98.,100,0,0)},spot_exit={0:(120.,100,0,0)})
    return r,frames


class TestSlices(unittest.TestCase):
    def setUp(self):
        self.r,self.b=fixture()
        self.p=Terms()

    def one(self,budget=1000):
        return sequence(self.r,self.b,budget,self.p)

    def test_qualified(self):
        q,rows=self.one()
        x=rows[0]
        self.assertEqual(q["pairs"],1)
        self.assertGreaterEqual(x["extra"],COIN_PAD)
        self.assertEqual(x["buy_bin"],1)
        self.assertEqual(x["inverse_bin"],5)
        self.assertGreater(q["net"],2)
        self.assertLess(q["net"],5)
        returned=x["qty"]*(1-S)-100/x["inverse"]*(1+F)+100/120*(1-F)
        self.assertAlmostEqual(q["settled"]["sold"]+q["settled"]["remainder"],returned)
        self.assertAlmostEqual(q["net"],q["proceeds"]-x["paid"])

    def test_budget(self):
        x,rows=self.one(50)
        self.assertEqual(x["paid"],0.)
        self.assertEqual(rows,[])
        with self.assertRaises(ValueError):
            self.one(-1.)
        with self.assertRaises(ValueError):
            Terms(lag=0)

    def test_prior_flow_mandatory(self):
        self.b["inverse"][0]=(104.,1,0,0)
        self.assertFalse(self.one()[1])

    def test_too_early_to_pair(self):
        self.b["inverse"][4]=self.b["inverse"].pop(5)
        q,rows=self.one()
        self.assertEqual(q["state"],"ONLY_SPOT")
        self.assertLess(q["net"],-2)
        self.assertEqual(q["net"],q["failed_leg_net"])

    def test_insufficient_coin(self):
        self.b["inverse"][5]=(103.5,80,0,0)
        q,_=self.one()
        self.assertEqual(q["pairs"],0)
        self.assertLess(q["failed_leg_net"],0)

    def test_failed_unwind(self):
        self.b["inverse"].pop(5)
        self.b["flatten"]={}
        q,_=self.one()
        self.assertEqual(q["state"],"OPEN_RETURN")
        self.assertIsNone(q["net"])

    def test_spot_miss(self):
        self.b["spot_entry"][1]=(110.,200,0,0)
        self.assertEqual(self.one()[1],[])

    def test_exit_does_not_affect_selection(self):
        q,rows=self.one()
        self.b["spot_exit"]={}
        self.r["settle"]=1200.
        r,b=self.one()
        self.assertEqual(b,rows)
        self.assertTrue(q["settled"]["closed"])
        self.assertEqual(r["state"],"OPEN_DELIVERY")
        self.assertIsNone(r["net"])

    def test_multiple_sale(self):
        books={i:(100.,1.,1,1) for i in range(10)}
        x=dispose(1.,books,0,self.p,.001)
        self.assertEqual(x["used_bins"],10)
        self.assertTrue(x["closed"])
        self.assertAlmostEqual(x["sold"],1.)
        self.assertLessEqual(x["peak_share"],.1000001)
        self.assertFalse(dispose(2.,books,0,self.p,.001)["closed"])
        self.assertTrue(dispose(1.03,books,0,self.p,.001)["closed"])
        self.assertFalse(dispose(.03,{},0,self.p,.001)["closed"])

    def test_never_duplicate(self):
        for k in range(LEN):
            self.b["spot_entry"][k]=(100.,100,0,0)
            self.b["inverse"][k]=(104.,100,0,0)
        q,rows=self.one(210)
        self.assertEqual(q["pairs"],2)
        self.assertLess(rows[0]["inverse_bin"],rows[1]["signal"])
        self.assertLessEqual(q["paid"],210.)

    def test_total_interest(self):
        x,d,b=strategy("weekly",[(self.r,self.b)],self.p,.07,lambda a,b:.01)
        self.assertAlmostEqual(x["revenue"],d[0]["net"])
        self.assertGreater(x["transfer_cagr"],x["permanent_cagr"])
        self.assertAlmostEqual(x["venue_idle_interest"],20.1+.01*d[0]["net"])
        with self.assertRaises(ValueError):
            strategy("weekly",[(self.r,self.b)]*2,self.p,.07,lambda a,b:0)

    def test_open_has_no_returns(self):
        self.b["spot_exit"]={}
        x,_,_=strategy("weekly",[(self.r,self.b)],self.p,.07,lambda a,b:.01)
        self.assertEqual(x["status"],"OPEN")
        for k in ("cash_zero_cagr","permanent_cagr","transfer_cagr","revenue"):
            self.assertIsNone(x[k])

    def test_merge(self):
        a=dict(self.r,pairs=1)
        b=dict(a,entry=a["sale"]+DAY,sale=a["sale"]+3*DAY)
        self.assertEqual(len(transfer_ranges([a,b])),1)
