import gzip
import io
import unittest
from survival.collect_reprice import route,reduce_tape
from survival.reprice import (FS,PAD,capital,carry,flow,net,order_size,trade_prices,summarize,
                              sweep,validate,DAY,END,START)


def leg(buy,price,status="OK",qty=5):
    return dict(status=status,action="in",market="linear",buy=buy,
                touch=price,levels=[(price,qty)])


class Reprice(unittest.TestCase):
    def test_filename(self):
        key=dict(asset="INJ",day="2024-02-26")
        self.assertTrue(route(key,"spot_ticks").endswith("/INJUSDT_2024-02-26.csv.gz"))
        self.assertTrue(route(key,"linear_book").endswith("/2024-02-26_INJUSDT_ob500.data.zip"))
        self.assertTrue(route(dict(key,day="2026-03-02"),"linear_book").endswith("ob200.data.zip"))
        with self.assertRaises(ValueError):
            route(key,"swap_book")

    def test_tape_clock_and_side(self):
        head="timestamp,symbol,side,size,price,RPI\n"
        ticks="1704067200.0019,INJUSDT,Buy,2,1,0\n1704067560.001,INJUSDT,Sell,2,1,1\n"
        val=reduce_tape(io.BytesIO(gzip.compress((head+ticks).encode())),
                        dict(day="2024-01-01",asset="INJ",anchors=[START]),False)
        self.assertEqual(val["full_rows"],2)
        self.assertEqual(val["rows"],[[START+1,1.,2.,1,0]])
        with self.assertRaises(ValueError):
            reduce_tape(io.BytesIO(gzip.compress((head+ticks).encode())),
                        dict(day="2024-01-01",asset="BTC",anchors=[START]),False)

    def test_activity_and_special_prints(self):
        rows=[[100,3,4,1,0],[110,7,2,-1,0],[200,8,2,1,1],[60100,9,1,1,0]]
        self.assertEqual(flow(None,100,True),(None,None,None))
        self.assertEqual(flow([],100,False),(0,None,None))
        self.assertEqual(flow(rows,100,True),(4,3,0))
        self.assertEqual(flow(rows,100,False),(2,7,10))

    def test_depth_order_and_capacity(self):
        self.assertAlmostEqual(sweep([(4.,2.),(3.,4.)],3,1.,False),11/3)
        self.assertIsNone(sweep([(4.,2.),(3.,4.)],3,.2,False))
        with self.assertRaises(ValueError):
            sweep([(4.,2.),(3.,4.)],3,1.,True)
        with self.assertRaises(ValueError):
            sweep([(4.,2.)],0,1.,True)

    def test_buy_enough_to_pay_spot_fee(self):
        ready=[leg(True,30,qty=1),leg(False,30)]
        self.assertEqual(trade_prices(ready,1,1,0)[1],"in_linear_DEPTH")
        self.assertEqual(trade_prices(ready,1-FS,1,0)[0],[30,30])

    def test_old_engine_and_future_frame(self):
        row=dict(status="OK",ts=8000,cts=2999,target=8000,a=[[4,1]],b=[[3,1]])
        self.assertEqual(validate(row,8000),("STALE",5001))
        self.assertEqual(validate(dict(row,cts=3000),8000),("OK",5000))
        self.assertEqual(validate(dict(status="HTTP_404"),8000),("HTTP_404",None))
        with self.assertRaises(ValueError):
            validate(dict(row,cts=9000),8000)

    def test_untouched_cash(self):
        self.assertEqual(carry(100,1,START,END,{i:0 for i in range(START,END,DAY)}),1)
        self.assertAlmostEqual(carry(100,1,END-DAY,END,{END-DAY:.0365}),.99)
        with self.assertRaises(ValueError):
            carry(100,1,START,START,{})

    def test_all_fees_and_legs(self):
        pnl,basis,fees=net([100,101,90,90],2,1)
        self.assertEqual(basis,2)
        self.assertAlmostEqual(fees,2*(100*.001/.999+.09+.00055*191))
        self.assertAlmostEqual(pnl,4-fees)
        self.assertAlmostEqual(capital([100,101],2),2*(100/.999+101*(PAD+.00055)))

    def test_dont_resize_on_exit(self):
        pair=[leg(True,10,qty=100),leg(False,10,qty=100)]
        data=dict(volume_cap=1000)
        a=order_size(pair,data,"risk2",1,.0005)
        b=order_size(pair+[leg(True,0,status="STALE")],data,"risk2",1,.0005)
        self.assertEqual(a,b)
        self.assertEqual(a,(3.9,None))
        self.assertEqual(order_size([leg(True,0,status="STALE"),pair[1]],data,"risk2",1,.0005),
                         (None,"NO_ENTRY"))

    def test_missing_does_not_contribute_zero(self):
        row=summarize([dict(status="STALE")])
        self.assertIsNone(row["new_priced_delta"])
        self.assertIsNone(row["flow_sum"])
        self.assertFalse(row["complete"])
