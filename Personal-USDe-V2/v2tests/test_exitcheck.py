import unittest
from survival.collect_exitcheck import MIN,MID,START,STOP,ZERO,bar,address,page
from survival.exitcheck import timed,fee_window,move,decompose,summarize


class Followup(unittest.TestCase):
    def setUp(self):
        self.kline=[START,"10","12","8","11","10",START+MIN-1,"100",2,"4","44","0"]
        self.p={"observed_ms":START-20000,"spot":10.,"swap":10.1,"q":.025}
        self.books={k:{START:bar(self.kline,k)} for k in ("spot","swap","mark","index")}

    def test_sell_buy(self):
        self.assertAlmostEqual(self.books["spot"][START]["side_price"],56/6)
        self.assertEqual(self.books["swap"][START]["side_price"],11)
        self.assertNotIn("side_price",self.books["index"][START])

    def test_contract(self):
        self.assertIn("pair=RUNE",address("RUNE","index",START,MID))
        self.assertIn("symbol=RUNE",address("RUNE","mark",START,MID))
        with self.assertRaises(ValueError):
            address("EDU","spot",MID,STOP)
        with self.assertRaises(ValueError):
            address("BTC","swap",START,MID)

    def test_bad_bar(self):
        for key,val in [(0,START+1),(5,1),(6,START+MIN),(9,0.01),(8,0),(1,"nan")]:
            d=self.kline[:]
            d[key]=val
            with self.assertRaises(ValueError):
                bar(d,"swap")

    def test_no_time_travel(self):
        p=dict(rows=[self.kline],meta=dict(url=address("RUNE","swap",START,MID),start=MID-1,end=MID))
        with self.assertRaises(ValueError):
            page(p,"RUNE","swap",START,MID)
        p["meta"]["start"]=MID
        self.assertEqual(len(page(p,"RUNE","swap",START,MID)),1)
        p["rows"].append(self.kline)
        with self.assertRaises(ValueError):
            page(p,"RUNE","swap",START,MID)

    def test_cash(self):
        self.assertAlmostEqual(move(self.p,10,10.1,0),-31.11)
        self.assertAlmostEqual(move(self.p,10,10.1,.01),-21.11)
        z=timed(self.p,self.books,[],1)
        self.assertEqual(z["exit_ms"],START)
        self.assertLess(z["lower_bp"],z["side_net"])
        self.assertLess(z["side_net"],z["upper_bp"])
        self.assertTrue(z["one_percent"])
        self.assertFalse(timed(dict(self.p,q=1),self.books,[],1)["one_percent"])

    def test_missing(self):
        z=timed(self.p,self.books,[],2)
        self.assertFalse(z["side_prints"])
        self.assertIsNone(z["upper_bp"])
        self.books["spot"][START]["trades"]=0
        self.assertFalse(timed(self.p,self.books,[],1)["paired_prints"])
        with self.assertRaises(ValueError):
            timed(self.p,self.books,[],0)

    def test_uncertain_uses_favourable_bound_only(self):
        fees=[(START,-.005,10)]
        z=timed(self.p,self.books,fees,1)
        self.assertIsNone(z["side_net"])
        self.assertLess(z["side_lo"],z["side_hi"])
        self.assertEqual(fee_window(fees,START-2*MIN,START+8*MIN),(-.05,-.05,0))
        self.assertEqual(fee_window(fees,START+2*MIN,START+3*MIN),(0,0,0))

    def test_components(self):
        self.books["index"][START]["close"]=12.
        z=decompose({"A":self.books})[0]
        self.assertGreater(z["index_minus_spot_bp"],0)
        self.assertEqual(z["total_bp"],0)
        self.assertLess(z["swap_minus_index_bp"],0)

    def test_counts(self):
        z=timed(self.p,self.books,[],1)
        d=summarize([dict(z,threshold=31)])
        self.assertEqual(d[5]["sized"],1)
        self.assertEqual(d[5]["selected"],1)
        self.assertEqual(d[0]["selected"],0)
        self.assertIsNone(d[0]["median_proxy"])
