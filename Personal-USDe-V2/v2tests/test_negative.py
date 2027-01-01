import unittest
from survival.negative import flags,gate,hit,GAP,assess,START,HOUR
from v2tests.test_hourly import setup_data,h,simulate


class TestNegative(unittest.TestCase):
    def test_boundary_flags(self):
        z=[h()]*6+[h(mh=110,mc=90,fc=99.5)]
        self.assertEqual(flags(z)[6],15)
        self.assertEqual(flags(z)[5],GAP)
        self.assertTrue(hit(1,"any"))
        self.assertFalse(hit(2,"two"))
        self.assertTrue(hit(3,"two"))
        self.assertFalse(hit(3,"spread"))
        self.assertTrue(hit(8,"spread"))
        self.assertFalse(hit(-1,"spread"))

    def test_rolling_cutoff(self):
        x=[0]*50
        x[10]=4
        for lag in (1,3,6):
            z=gate(x,"spread",lag)
            for k in range(8+lag,50):
                self.assertEqual(z[k],int(11+lag<=k<17+lag))
        x[11]=-1
        g=gate(x,"any")
        self.assertEqual(1,g[12])
        self.assertEqual(GAP,g[13])
        self.assertEqual(0,g[19])
        with self.assertRaises(ValueError):
            gate(x,"any",0)

    def test_earliest_eligible_exit(self):
        data=setup_data()
        p=data[2]["BTC"]
        p[29]=h(mh=150.)
        p[31]=h(rate=-.002,coin_payment=-.00002)
        z,entries,_=simulate(data,blackout={"BTC":gate(flags(p),"any")})
        self.assertEqual(entries[0]["end_hour"],31)
        self.assertEqual(entries[0]["reason"],"pre_alert")
        self.assertEqual(1,z["receipts"])
        self.assertLess(entries[0]["funding"],0)

    def test_no_exit_for_post_settlement_alert(self):
        n=30
        x=[0]*n
        x[14]=1
        cash={"X":[(i,START+i*HOUR,-.01) for i in (15,16,17)]}
        rows,tail=assess("Example","any",1,{"X":gate(x,"any")},{"X":x},cash,{"X":[h()]*n})
        self.assertEqual([r["visible"] for r in tail],[False,False,True])
        self.assertEqual([r["first_lead_h"] for r in tail],[None,None,2])
        self.assertEqual(1,rows[1]["detected"])

    def test_veto_and_unknown_differ(self):
        for bit,label in ((-1,"skip_pre_gap"),(1,"skip_pre_alert")):
            data=setup_data()
            g=[0]*len(data[2]["BTC"])
            g[25]=bit
            s,t,_=simulate(data,blackout={"BTC":g})
            self.assertFalse(t)
            self.assertEqual(s["account"][label],1)
