import unittest
from collections import Counter,defaultdict
from dataclasses import replace
from types import SimpleNamespace
from survival.dayrisk import (CUTS,Record,binning,features,metrics_rows,ranks,
                                  table,train,vetoes)


def row(c="AA",i=40,move=1.2,x=0):
    return Record(c,i,(x,)*len(CUTS),False,False,False,False,True,move)


class Veto(unittest.TestCase):
    def test_train_cut(self):
        good=[row("A",98),row("B",75,1.1),row("C",74,None)]
        model,info=train(good,100)
        self.assertEqual(info["n"],2)
        self.assertEqual(info["events"],1)
        self.assertEqual(model[0,0],0.)
        with self.assertRaises(ValueError):
            train(good+[row("NEW",99)],100)
        with self.assertRaises(ValueError):
            train(good+[row("NEW",100)],100)

    def test_shrink_and_unknown(self):
        a=[row("X",40+i,1.,0) for i in range(50)]+[row("Y",42,1.2,1)]
        q,_=train(a,100)
        self.assertGreater(q[0,1],q[0,0])
        self.assertLess(q[0,1],2.)
        self.assertEqual(q[0,2],0.)

    def test_exclude_labels_from_sort(self):
        model,_=train([row("X",40,1.,0),row("Y",42,1.4,1)],100)
        a=[row(str(i),101,1.,i%2) for i in range(100)]
        x,score,rank=vetoes(a,model)
        self.assertEqual((len(x["top5"]),len(x["top20"])),(5,20))
        b=[replace(r,factor=10.-r.i*.01,first_krw=True,earlier=True) for r in a[::-1]]
        y,s,k=vetoes(b,model)
        self.assertEqual((s,k),(score,rank))
        self.assertEqual(x["top20"],y["top20"])
        self.assertNotEqual(x["krw_history_missing"],y["krw_history_missing"])
        with self.assertRaises(ValueError):
            ranks(a+a,model)

    def test_active_history(self):
        bars=[SimpleNamespace(active=True,funding_ok=True,mc=100.,mh=101.,ml=99.,volume=5.)]*28
        p=SimpleNamespace(volume=5.,short=.01,long=.01,basis=.001)
        z=features(bars,p,90)
        self.assertEqual(len(z),len(CUTS))
        self.assertEqual(z[3:5],(0.,0.))
        self.assertEqual(binning(z)[0],2)
        with self.assertRaises(ValueError):
            features(bars+[bars[-1]],p,91)
        with self.assertRaises(ValueError):
            features(bars,p,27)
        with self.assertRaises(ValueError):
            binning(z[:-1])

    def test_denominators(self):
        model,_=train([row("A",40,1.,0),row("B",42,1.6,1)],100)
        items=[row("A",110,1.),row("B",110,2.1,1),row("C",110,None)]
        risk,_,_=vetoes(items,model)
        counters=defaultdict(Counter)
        metrics_rows(counters,"2026",110,items,risk)
        v=next(x for x in table(counters) if x["scope"]=="eligible" and x["rule"]=="top20")
        self.assertEqual((v["known"],v["unknown"],v["known_veto"],v["double_veto"]),(2,1,1,1))
        self.assertEqual(v["floor_remaining_rate"],0.)
        self.assertEqual(v["twenty_precision"],1.)

    def test_no_training_label(self):
        with self.assertRaises(ValueError):
            train([row("X")],100)
