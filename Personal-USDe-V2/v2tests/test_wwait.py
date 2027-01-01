import unittest
from survival.wwait import DAY,WEEK,schedule,runs,aggregate


class Redemption(unittest.TestCase):
    def test_after_observed(self):
        t,u=100*DAY,107*DAY
        self.assertEqual(schedule(t,u,t//1000-1,u//1000+1,7*86400,True),(t-DAY,u+8*DAY))
        self.assertEqual(schedule(t,u,t//1000-1,u//1000+1,3600,True),(t-DAY,u+2*DAY))
        self.assertEqual(schedule(t,u,t//1000-1,u//1000+1,86400,False),(t,u+DAY))

    def test_invalid(self):
        for a in ((100,200,1,2,-1,True),(10,20,0,10000,100,True)):
            with self.assertRaises(ValueError):
                schedule(*a)

    def setUp(self):
        self.t=100*DAY
        u=self.t+WEEK
        self.u=u
        self.anchors={t:dict(ts=t//1000,rate=v) for t,v in ((self.t,1.),(u,1.002))}
        self.ctx={"rates":{d*DAY:.05 for d in range(50,120)},"prices":{d*DAY:50. for d in range(40,120)}}
        self.temporal={u:86400}

    def test_gaps(self):
        cases,gaps,base=runs(self.ctx,self.anchors,self.temporal,dict(bybit_usdt={self.t:1.,self.u+DAY:1.}))
        self.assertEqual(len(base),0)
        self.assertEqual(len(gaps),1)
        self.assertEqual(gaps[0]["reason"],"NO_PRICE")
        self.assertTrue(all(not r["precaution"] for r in cases))

    def test_cost(self):
        px={t*DAY:1. for t in range(90,115)}
        rows,gaps,base=runs(self.ctx,self.anchors,self.temporal,dict(bybit_usdt=px))
        self.assertEqual(gaps,[])
        self.assertEqual(len(base),1)
        self.assertLess(base[0]["net"],0.)
        self.assertEqual(base[0]["days"],10.)
        low=next(r for r in rows if r["precaution"] and r["case"]=="no_cost")
        self.assertAlmostEqual(low["net"],.002)
        self.assertGreater(low["delta"],0.)
        self.assertTrue(any(r["scope"]=="all" and r["below"]==1 for r in aggregate(rows)))

    def test_invalid_obs(self):
        with self.assertRaises(ValueError):
            runs(self.ctx,self.anchors,{},dict(bybit_usdt={}))
