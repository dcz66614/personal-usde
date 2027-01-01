import unittest
from math import comb
from survival.needle import Bar
from survival.collect_sentinel import key
from survival.sentinel import interval,lower,right,triggers,timing,nonhit


def flat(d,mark):
    return Bar(d,mark,d,d,0,0)


class Sentinel(unittest.TestCase):
    def test_tail(self):
        for n in range(1,11):
            for b in range(n+1):
                for k in range(n+1):
                    for hit in range(b+1):
                        a=sum(comb(k,i)*comb(n-k,b-i) for i in range(hit,b+1))
                        self.assertEqual(a,right(n,k,b,hit))

    def test_coverage(self):
        for n in (5,17,44):
            for b in (1,n//2,n):
                for k in range(n+1):
                    miss=0
                    for x in range(b+1):
                        lo,hi=interval(n,b,x)
                        if not lo<=k<=hi:
                            miss+=comb(k,x)*comb(n-k,b-x)
                    self.assertLessEqual(60*miss,comb(n,b))

    def test_census_and_missing(self):
        self.assertEqual(interval(200,200,54),(54,54))
        self.assertEqual(interval(200,200,54,100),(54,154))
        self.assertEqual(interval(10,6,0,6),(0,10))
        self.assertLess(interval(160773,500,0)[1],2000)
        with self.assertRaises(ValueError):
            interval(10,6,2,5)
        with self.assertRaises(ValueError):
            lower(2,3,1)

    def test_same_bar_not_early(self):
        x={i:flat(1,1.) for i in range(100)}
        x[30]=flat(1,2.)
        a,b=triggers(x,1.)
        self.assertEqual(a,dict(height130=31,height150=31))
        self.assertEqual(b,dict(margin_100=30,two=30))
        self.assertEqual(timing([dict(state="OK",**a,**b)],"height150","two")["same_or_late"],1)

    def test_clocks(self):
        x={i:flat(1,1.) for i in range(70)}
        x[1]=flat(1,1.7)
        x[2]=flat(1.05,1.05)
        x[5]=flat(1.03,1.03)
        x[60]=flat(1.10,1.10)
        a,b=triggers(x,1.)
        self.assertEqual(a,dict(height130=2,height150=2,height120_pace=6,pace=6,
                                height150_pace=6,joint_speed=61))
        self.assertFalse(b)

    def test_strict(self):
        obs=[dict(state="OK",two=30,pace=30-n) for n in (-1,0,1,5,6)]
        obs.extend([dict(state="OK",two=30),dict(state="INCOMPLETE")])
        r=timing(obs,"pace","two")
        self.assertEqual((r["known"],r["gaps"],r["none"]),(6,1,1))
        self.assertEqual((r["strict_1"],r["strict_5"],r["strict_15"]),(2,1,0))

    def test_false_days(self):
        a=[dict(group="allhigh",ratio=1.51,state="INCOMPLETE"),
           dict(group="allhigh",ratio=1.77,state="OK",height150_pace=123),
           dict(group="allhigh",ratio=2.,state="OK",height150_pace=17)]
        r=nonhit("height150_pace","two",[],a,{})
        self.assertEqual((r["false_point"],r["false_low"],r["false_high"]),(None,1,2))
        r=nonhit("height150","two",[],a,{"height150":3,"two":1})
        self.assertEqual(r["false_point"],2)

    def test_hash_is_stable(self):
        self.assertEqual(key("BTCUSDT",1704067200000),int("2ceae05c818e068073dd09ef5dfa0785",16))
