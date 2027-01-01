import unittest
from survival.rebudget import gate, factor, Budget, envelope
from types import SimpleNamespace


class Budgets(unittest.TestCase):
    def setUp(self):
        self.b=[dict(a=[[100.,1000.]],b=[[100.,1000.]])]*2

    def test_partial_cash(self):
        t=86_400_000
        values={0:.05,t:.04}
        a=factor(values,0,t//2)
        b=factor(values,t//2,t*2)
        self.assertAlmostEqual(a*b,(1+.05/365)*(1+.04/365))
        with self.assertRaises(ValueError):
            factor(values,t,0)

    def test_cost_and_cap(self):
        p,z,_=gate(self.b,5000,2000,.9,Budget(cap=25),.0005,.04,84)
        self.assertEqual(z,"SELECTED")
        self.assertEqual(p[0],25)
        small,_,_=gate(self.b,200,1000,.2,Budget(),.0005,.04,84)
        self.assertLessEqual(small[1]["cost"],40.)
        self.assertEqual(gate(self.b,10.,100,.2,Budget(),.001,.04,84)[1],"SIZE")

    def test_forecast(self):
        self.assertEqual(gate(self.b,5000,100,.9,Budget(forecast=28),.0003,.04,84)[1],"NOT_PAID")
        self.assertEqual(gate(self.b,5000,100,.9,Budget(forecast=84),.0008,.04,84)[1],"SELECTED")
        self.assertEqual(gate(self.b,5000,100,.9,Budget(forecast=84),.0008,.04,2)[1],"NOT_PAID")

    def test_exit_only_open(self):
        h=SimpleNamespace(ml=95.,mh=110.,mo=100.,coin_payment=0.)
        end=SimpleNamespace(ml=1.,mh=1000.,mo=90.,coin_payment=-.0001)
        v=envelope(dict(hours=[h,end]),100)
        self.assertAlmostEqual(v,.018)

    def test_limits(self):
        for data in (dict(share=1.),dict(forecast=365),dict(cap=0)):
            with self.assertRaises(ValueError):
                Budget(**data)
