import unittest
from survival.collect_unwind_seconds import query,PILOT
from survival.unwind_seconds import decode,match,execution,page,comparison,event_clock,paths
from survival.needle import Bar

S,T=PILOT


def sec(i,price=100,qty=100,active=60):
    return decode([T+i*1000,str(price),str(price),str(price),str(price),str(qty),T+i*1000+999,
            str(qty*price),int(qty>0),str(active),str(active*price),"0"],T+i*1000)


class Settlement(unittest.TestCase):
    def test_public_only(self):
        self.assertEqual(query(*PILOT)[1],1000)
        self.assertEqual(query(S,T-430*60000+1439*60000)[1],60)
        for s in ("TUT","TUTUSDC","https://example.us/TUTUSDT"):
            with self.assertRaises(ValueError):
                query(s,T)
        with self.assertRaises(ValueError):
            query(S,T+1)

    def test_timestamp_and_amount(self):
        with self.assertRaises(ValueError):
            sec(1,price=123,qty=100,active=101)
        with self.assertRaises(ValueError):
            decode([T,"100","100","100","100","1",T+999,"100",1,"1","0","0"],T)
        with self.assertRaises(ValueError):
            decode([T,"100","100","100","100","1",T+998,"100",1,"1","100","0"],T)

    def test_no_false_high(self):
        a=[sec(0,500,0,0)]+[sec(i,100) for i in range(1,60)]
        self.assertTrue(match(Bar(100,100,100,100,590000,59),a))
        self.assertFalse(match(Bar(100,500,100,100,590000,59),a))
        self.assertFalse(match(Bar(100,100,100,100,590000,60),a))
        self.assertEqual(execution(a,0,1),("NO_SELLERS",None))
        self.assertEqual(execution(a,60,1),("END_OF_DAY",None))

    def test_prices(self):
        a=[sec(0,100),sec(1,120,120,0),sec(2,140,100,100)]
        s,r=execution(a,0,3)
        self.assertEqual(s,"PRINTS")
        self.assertEqual(r["amount"],160.)
        self.assertEqual(r["seconds_with_sales"],2)
        self.assertEqual(r["price"],115.)

    def test_delay(self):
        a=[sec(j,200 if j==60 else 100,1000,0) for j in range(121)]
        self.assertLess(comparison(a,100,100,1.,1,1)["delay_impact"],0)
        self.assertEqual(comparison(a,100,100,1.,0,1)["delay_impact"],0)
        self.assertTrue(comparison(a,100,100,1.,1,1)["room"])
        self.assertEqual(paths(a,100,100,1.)["drop"],-.5)
        self.assertEqual(comparison(None,100,100,1.,30,5)["status"],"PAGE_GAP")

    def test_known_event(self):
        info,data=page(*PILOT)
        self.assertEqual(info["matched"],16)
        self.assertEqual(len(data),1000)
        r=event_clock()
        self.assertEqual(r[37]["offset"],0)
        self.assertEqual(r[60]["open"],.28953)
        self.assertIsNone(r[480]["open"])
