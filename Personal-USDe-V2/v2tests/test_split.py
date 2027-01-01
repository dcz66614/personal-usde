"""Cash, timestamp and missing-path invariants for the international diagnostics."""
from dataclasses import replace
import unittest
from survival.common import HOUR,DAY,START,timestamp
from survival.international import complete,blocks,score,simple
from survival.pairing import match
from survival.collect_split import pages,requests,decode
from survival.split import Candle,Policy,buffer,contracts,select,trace,simulate


class Rates(unittest.TestCase):
    def test_strict_daily(self):
        x=[(START+k*HOUR+12000,.0001) for k in (0,8,16)]
        self.assertAlmostEqual(.0003,complete(x,START))
        self.assertIsNone(complete(x+x,START))
        self.assertIsNone(complete(x[1:],START))
        self.assertIsNone(complete(x[:2]+[(START+16*HOUR,"None")],START))
        self.assertIsNone(complete(x[:2]+[(START+16*HOUR+70000,.0001)],START))
        self.assertIsNone(complete([(START+i*HOUR,.0001) for i in (0,4,8,16)],START))

    def test_cancelled_clock(self):
        d=timestamp("2026-06-30")
        x=[(d,0.),(d+16*HOUR,.0001)]
        self.assertIsNone(complete(x,d))
        self.assertAlmostEqual(.0001,complete(x,d,"Binance"))

    def test_embargo(self):
        seq=list(blocks())
        self.assertEqual(len(seq),37)
        a,b,c=seq[0]
        self.assertEqual(29*DAY,b-a)
        self.assertEqual(28*DAY,c-b)
        self.assertEqual(c,seq[1][1])
        self.assertIsNone(simple({a:0.},a,c))

    def test_toll(self):
        result=score([dict(symbol="X",prior=.2,forward=x) for x in [.22,.16,-.18,None]])
        self.assertEqual(4,result["high"])
        self.assertEqual(1,result["missing"])
        self.assertEqual(2,result["retained"])
        self.assertEqual(1,result["toll60"])
        self.assertEqual(0,result["toll100"])

    def test_archive_confirmation(self):
        x=[360,350,0,1000000.,["100","110","90","100","1","1","100","0"]]
        y=[360,320,360,800000.,["100","110","98","103","1","1","100","1"]]
        z=match(x,y)
        self.assertTrue(z["turnover"] and z["traded"])
        self.assertFalse(z["confirmed"])
        self.assertAlmostEqual(.03,z["basis"])
        self.assertEqual(800.,z["capacity"])
        self.assertFalse(match(None,x)["present"])


class Separate(unittest.TestCase):
    def test_page_windows(self):
        x=dict(start="2026-01-27",end="2026-02-24")
        for venue,n in (("mark",7),("swap",3),("KuCoin",1),("MEXC",2),("Binance",1),("Gate",1)):
            p=list(pages(x,venue))
            self.assertEqual(n,len(p))
            self.assertEqual(679,sum((b-a)//HOUR for a,b in p))
            self.assertTrue(all(v[1]==w[0] for v,w in zip(p,p[1:])))
            self.assertIn("BTC",requests(venue,"BTC",*p[0]))
            with self.assertRaises(ValueError):
                requests(venue,"BTC/USDT",*p[0])

    def test_order(self):
        t=START//1000
        a=decode("KuCoin",[t,100,102,105,95,10,1000])
        b=decode("Gate",[t,1000,102,105,95,100,10,"true"])
        c=decode("MEXC",[START,100,105,95,102,10,START+HOUR,1000])
        self.assertEqual(a,b)
        self.assertEqual(b,c)
        self.assertTrue(a[-1])

    def test_tier_and_jumps(self):
        x=dict(ctVal=10.,ctMult=1.,lotSz=.1,minSz=.1)
        y=[dict(minSz=0,maxSz=10,mmr=.03),dict(minSz=10,maxSz=50,mmr=.08)]
        r=contracts(x,y,5.,500.)
        self.assertAlmostEqual(10.,r["contracts"])
        self.assertAlmostEqual(.08,r["mm"])
        rule=Policy("5",jump=5.)
        val=rule.posted(.08)
        self.assertAlmostEqual(0.,buffer(val,0,5.,.08,rule)[1])
        self.assertLess(buffer(val,-.001,5.,.08,rule)[1],0.)

    def test_no_lookahead(self):
        t=START
        x=Candle(100,100,99,100,1.e5)
        table={t-i*HOUR:x for i in range(1,7)}
        bad={**table,t:replace(x,c=1.,quote=0.)}
        selected=select({"same":table},bad,table,t,500.)
        self.assertFalse(selected["block"])
        self.assertEqual(selected,select({"same":bad},table,table,t,500.))
        self.assertEqual("PRICE_IDENTITY",select({"other":{**table,t-HOUR:replace(x,c=80.)}},
                                               table,table,t,500.)["block"])

    def test_debit_on_closing_hour(self):
        end=START+2*HOUR
        bar=Candle(100.,110.,99.,100.,None)
        data={t:bar for t in range(START,end+HOUR,HOUR)}
        out=trace(data,{START:.1,START+HOUR:-.001,end:.004},START,end,100.,1.,.05,Policy("x"))
        self.assertAlmostEqual(.003,out["funding_per_face"])
        self.assertAlmostEqual(-.001,out["negative_per_face"])
        self.assertEqual(2,out["n"])
        data[START+HOUR]=replace(bar,h=405.)
        self.assertEqual("FLOOR_BREACH",trace(data,{},START,end,100.,1.,.05,Policy("x"))["state"])
        del data[START+HOUR]
        self.assertEqual("MARK_GAP",trace(data,{},START,end,100.,1.,.05,Policy("x"))["state"])

    def test_late_guard(self):
        t=START
        y=Candle(100.,105.,97.,100.,None)
        z={t+j*HOUR:y for j in range(6)}
        z[t]=replace(y,h=178.)
        r=trace(z,{},t,t+5*HOUR,100,1.,.05,Policy("x",guard=True,lag=1))
        self.assertEqual("EARLY_EXIT",r["state"])
        self.assertEqual(t+2*HOUR,r["end_ms"])
        z[t+HOUR]=replace(y,h=200.)
        self.assertEqual("FLOOR_BREACH",trace(z,{},t,t+5*HOUR,100,1.,.05,Policy("x",guard=True))["state"])

    def test_zero_gross_and_cost(self):
        signal=dict(coin="X",start="2026-01-27",end="2026-02-24",prior=.22,following=.16)
        a=timestamp(signal["start"])-HOUR
        b=a+28*DAY
        bar=Candle(100.,100.,90.,100.,1.e6)
        values={t:bar for t in range(a-6*HOUR,b+HOUR,HOUR)}
        pair=select({"v":values},values,values,a,500.)
        spec=dict(ctVal=1.,ctMult=1.,lotSz=.01,minSz=.01)
        tiers=[dict(minSz=0,maxSz=20,mmr=.03)]
        p=Policy("x",slip=0.,spot_fee=0.,future_fee=0.)
        def calc(rule):
            return simulate(signal,pair,{"v":values},values,values,{},spec,tiers,rule,.003)
        self.assertEqual(0.,calc(p)["profit"])
        self.assertLess(calc(Policy("x"))["profit"],0.)
        del values[b]
        self.assertEqual(calc(p)["state"],"MARK_GAP")
