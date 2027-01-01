import unittest
from survival.fxslates import base_for_quote,convert,levels,summarize
from survival.collect_fxslates import terms


class FX(unittest.TestCase):
    def setUp(self):
        self.a=dict(cost=100.,net=1.,entry_gross=80.)
        self.b=[[1.,1000.]]

    def test_real_currency_units(self):
        self.assertAlmostEqual(base_for_quote([[1.,20],[2.,30]],60),40.)
        self.assertIsNone(base_for_quote([[1.,1]],60))
        with self.assertRaises(ValueError):
            base_for_quote(self.b,-10)

    def test_fee_sides(self):
        x=convert(self.a,self.b,self.b,0.,0.)
        self.assertAlmostEqual(x["net_usdc"],1.)
        y=convert(self.a,self.b,self.b)
        self.assertTrue(.68<y["net_usdc"]<.71)
        self.assertLess(y["down_200bp"],0)
        self.assertEqual(convert(self.a,[],self.b)["state"],"FX_UNVERIFIED")

    def test_wrong_side_would_overstate(self):
        x=convert(self.a,[[.99,1000]],[[1.001,1000]],0.,0.)
        self.assertLess(x["net_usdc"],0)
        self.assertLess(x["corrected_edge"],0)

    def test_clock(self):
        b=dict(start=8000,rows=[["OK",7000,1000,1,self.b,self.b]])
        self.assertIsNone(levels(b,8000,True))
        with self.assertRaises(ValueError):
            levels(b,8001,True)
        self.assertEqual(len(terms()),9)

    def test_no_data(self):
        self.assertIsNone(summarize([],"base","case")["revised"])
