"""Different venue clocks, identity veto and independently funded legs."""
from unittest import TestCase
from survival.cross_survey import link,replay
from survival.forward import START,PERIOD


def both(delta_ms=4000):
    t=START+120000
    s=dict(step=".1",minimum=".1",maximum="1e5",min_value="1")
    a=dict(asof=t,clocks=[t-200,t-100],venue="Bybit",quality="PAGE_ONLY",coin="ABC",
           kind="linear",assumption="USDT",unit=1.,mark=10.,spot_book=[9.999,10.,100.,100.],
           perp_book=[9.,9.6,100.,100.],spot_rules=s,contract_rules=s)
    b=dict(a,venue="OKX",quality="EXCHANGE_STAMPS",asof=t+delta_ms,unit=.1,
           clocks=[k+delta_ms for k in a["clocks"]]+[t+delta_ms],mark=10.01,
           spot_book=[10.8,11.,10.,10.],perp_book=[10.1,10.15,1000.,1000.])
    return a,b


class Cross(TestCase):
    def test_direction_and_independent_units(self):
        a,b=both()
        r=link(a,b,5000)
        self.assertAlmostEqual(r["edge"],.01)
        self.assertAlmostEqual(r["reverse_edge"],10.15/9.999-1)
        self.assertEqual(r["unit"],.1)
        self.assertLess(link(b,a,5000)["edge"],0)

    def test_timestamp_disposition(self):
        a,b=both(6100)
        self.assertIsNone(link(a,b,5000))
        self.assertIsNotNone(link(a,b,20000))
        self.assertIsNone(link(*both(21000),20000))

    def test_no_alias(self):
        a,b=both()
        for bad in (dict(b,coin="1000ABC"),dict(b,kind="inverse"),a,dict(b,assumption="USD")):
            with self.assertRaises(ValueError):
                link(a,bad,5000)

    def test_two_output_wallets(self):
        by={("Bybit","ABC"):{},("OKX","ABC"):{}}
        dates=[]
        for i in range(8):
            a,b=both()
            dates.append(a["asof"]+i*PERIOD)
            if i>=4:
                b["perp_book"]=[10.,10.001,1000.,1000.]
            for x in (a,b):
                x["asof"]+=i*PERIOD
                x["clocks"]=[t+i*PERIOD for t in x["clocks"]]
                by[x["venue"],"ABC"][i]=x
        reports,rows,stats,items=replay(dates,by,{k:[] for k in by})
        hits=[r for r in rows if r["state"]=="MODELED"]
        self.assertTrue(hits)
        self.assertTrue(all(r["cross_credit"]==0 and not r["identity_verified"] for r in hits))
        self.assertEqual(len(stats),6)
