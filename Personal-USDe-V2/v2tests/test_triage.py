import unittest
from survival.triage import (Item,fit,rank,shortlist,tally,features,CUTS)
from survival.common import HOUR,DAY,START


def item(hour,coin="A",score=1,first=-1,flag=True):
    return Item(START+hour*HOUR,coin,1.2,(1,)*len(CUTS),(flag,flag,flag),first,score)


class Triage(unittest.TestCase):
    def test_data_after_cut_does_not_change_score(self):
        m={START-i*HOUR:(110.,90.,99.) for i in range(30)}
        s={START-i*HOUR:(99.,1000.) for i in range(30)}
        a=features(START,m,s,{})
        m[START]=[5000.,.01,4000.]
        s[START]=[1.,1.e14]
        self.assertEqual(a,features(START,m,s,{}))

    def test_missing_is_not_training_zero(self):
        items=[item(1,first=1),item(2),item(3,first=None)]
        table=fit(items)
        self.assertEqual(table["base"],.5)
        self.assertEqual(table["levels"][5][-1]["score"],0)
        rank(items,table)
        self.assertEqual(items[0].score,items[1].score)

    def test_first_hour_no_reaction(self):
        sample=[item(2,first=0),item(1,first=3),item(3,first=None)]
        r,_=tally(2024,[("A",START+4*HOUR)],sample,"risk","full")
        self.assertEqual(r["positive"],1)
        self.assertEqual(r["unobserved"],1)
        self.assertEqual(r["precision"],.5)
        self.assertEqual(r["early_same_reference"],1)

    def test_misses_same_hour_and_too_early(self):
        sample=[item(5),item(11,first=0)]
        r,_=tally(2024,[("A",START+11*HOUR)],sample,"risk","full")
        self.assertEqual(r["early"],0)

    def test_budget_causal(self):
        sample=[item(1,"A"),item(1,"C"),item(1,"B",2),item(6,"D",5),item(24,"Z")]
        r=list(shortlist(sample,"risk","three",{"risk":1}))
        self.assertEqual([x.coin for x in r],["B","A","C","Z"])
        sample[1].first=4
        self.assertEqual([x.coin for x in shortlist(sample,"risk","three",{"risk":1})],["B","A","C","Z"])

    def test_cooldown_spans_midnight(self):
        sample=[item(22),item(24),item(28)]
        self.assertEqual(list(shortlist(sample,"two_oi","merged",{})),[sample[0],sample[2]])


if __name__=="__main__":
    unittest.main()
