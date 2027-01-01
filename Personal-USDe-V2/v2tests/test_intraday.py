import unittest
from dataclasses import replace
from survival.intraday import (Print,BASE,NONE,Rule,STEP,START,DAY,END,trace,outcome,interval,
                               portfolio,variants,sizing)
from survival.collect_quarterhour import pages


def sample(i,op=100.,hi=None,cl=None,rate=0.,thin=False):
    return Print(START+i*STEP,op,op,op,hi or op,cl or op,cl or op,cl or op,rate,thin)


def result(rows,spec):
    return outcome(rows,trace(rows,*spec.group),spec)


class IntradayTests(unittest.TestCase):
    def test_selection_pages(self):
        x=[dict(coin="BTC",idx=4,end=32),dict(coin="BTC",idx=32,end=33),
           dict(coin=None,idx=45,end=46)]
        cleaned=list(pages(x))
        self.assertEqual(cleaned,[("BTC",4,14),("BTC",14,24),("BTC",24,34)])
        self.assertEqual(len(variants()),45)

    def test_rate_order(self):
        # The rate at entry belongs to the previous position. The exit receipt is earned.
        x=[sample(0,rate=-.10),sample(1,rate=.006),sample(2,rate=-.002)]
        v=result(x,replace(NONE,slip=0.))
        self.assertEqual(v["state"],"COMPLETE")
        self.assertAlmostEqual(v["funding"],.004)
        self.assertAlmostEqual(v["net"],.004-2*(.001+.00055))
        self.assertAlmostEqual(v["basis"],0)

    def test_jump_before_close_alert(self):
        x=[sample(0,hi=400.,cl=131.),sample(1,op=110.),sample(2)]
        self.assertEqual(result(x,BASE)["state"],"FLOOR")

    def test_completed_alert_and_latency(self):
        rows=[sample(0,hi=131.,cl=131.),sample(1,131.),sample(2,132.,hi=330.),sample(3)]
        self.assertEqual(result(rows,NONE)["state"],"FLOOR")
        self.assertEqual(result(rows,BASE)["state"],"EXIT_RACE")
        a=result(rows,Rule("rise30",0))
        self.assertEqual(a["state"],"COMPLETE")
        self.assertEqual(a["decision_close"],a["target"])
        self.assertEqual(a["max_mark"],131/(100*.9995))
        gap=rows[:1]+[sample(1,255.)]+rows[2:]
        self.assertEqual(result(gap,Rule("rise30",0))["state"],"FLOOR")

    def test_nonexistent_margin_credit(self):
        x=[sample(0),sample(1,rate=.02),sample(2,hi=243.),sample(3)]
        self.assertEqual(result(x,NONE)["state"],"FLOOR")
        self.assertEqual(result(x,replace(NONE,positive_credit=True))["state"],"COMPLETE")
        self.assertEqual(result([sample(0),sample(1,thin=True)],NONE)["state"],"EXIT_PRINT_UNCERTAIN")

    def test_no_lookahead(self):
        a=[sample(0,hi=150.,cl=140.),sample(1,140.),sample(2,140.),sample(3)]
        b=a[:2]+[sample(2,299.),sample(3)]
        self.assertEqual(result(a,Rule("rise30",0)),result(b,Rule("rise30",0)))

    def test_gaps_and_final_close(self):
        bars={START+i*STEP:sample(i) for i in range(97)}
        funds={START+j*STEP:.0 for j in (0,32,64,96)}
        self.assertEqual(interval(bars,funds,START,START+DAY)[1],"OK")
        self.assertEqual(interval(bars,{},START,START+DAY)[1],"BOUNDARY_RATE_MISSING")
        del funds[START+STEP*32]
        self.assertEqual(interval(bars,funds,START,START+DAY)[1],"FUNDING_CALENDAR_GAP")
        del bars[START+8*STEP]
        self.assertEqual(interval(bars,funds,START,START+DAY)[1],"DATA_GAP")
        f=END-DAY
        b={f+i*STEP:replace(sample(i),time=f+i*STEP) for i in range(96)}
        q={f+i*STEP:0. for i in (0,32,64)}
        end,status=interval(b,q,f,END)
        self.assertEqual((status,end[-1].time,end[-1].funding),("OK",END,0.))

    def test_capped_permitted_and_no_inventory_overdraft(self):
        ticket=dict(coin="ADA",policy="rate1",idx=0,end=1,median_usdt=500000)
        x=[sample(0,hi=160,cl=140),sample(1,140),sample(2,145),sample(96,145)]
        val=result(x,BASE)
        self.assertEqual(sizing(val,ticket,5000.),500.)
        v=portfolio([ticket],{("rate1",0,BASE.label):val},{START:.05},BASE,"rate1",end=1)
        self.assertAlmostEqual(v["total"],5000+v["basis"]+v["funding"]-v["fees"]+v["interest"])
        self.assertEqual(v["early_exits"],1)
        self.assertAlmostEqual(v["exposure_days"],2/96)
        r=portfolio([ticket],{("rate1",0,BASE.label):{"state":"FLOOR"}},{START:0.},BASE,"rate1",end=1)
        self.assertIsNone(r["net_return"])
        self.assertIsNone(r["cagr"])
        self.assertEqual(r["failure"]["name"],"ADA")
