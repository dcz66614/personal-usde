"""Synthetic tape for clock, lot, side, payment and censored episode checks."""
from unittest import TestCase
from survival.forward import (START,PERIOD,Study,batches,lot,rules,size,qualifies,executable,settled,
                         seat,valid,frames,episode,analyze,scenarios)


def book(i,spread=.005,spot=10.):
    at=START+125000+i*PERIOD
    bid=spot*(1+spread)
    s=dict(step="0.1",minimum="0.1",maximum="1000",min_value="5",max_value="100000")
    f=dict(s,step="0.01",minimum="0.01",min_value=None)
    return dict(kind="linear",venue="OKX",instrument="ABC-USDT-SWAP",spot="ABC-USDT",
        quality="EXCHANGE_STAMPS",assumption="USDT",coin="ABC",asof=at,mark=bid,unit=10.,
        clocks=[at-100,at-400,at-200],spot_book=[spot-.001,spot,100.,100.],
        perp_book=[bid,bid+.001,10.,10.],edge=bid/spot-1,reverse_edge=(bid+.001)/(spot-.001)-1,
        mark_edge=bid/spot-1,contract_rules=f,spot_rules=s)


def tape(n=9):
    z=[book(i,.005 if i<4 else 0.) for i in range(n)]
    return [x["asof"] for x in z],dict(enumerate(z))


def replay(t,m=Study(),fees=()):
    dates,by=t
    return episode(dates,("OKX","ABC"),by,2,m,fees)


class OrdersOfObservation(TestCase):
    def test_contiguous_first_trigger(self):
        dates,b=tape()
        self.assertEqual(list(batches(b,Study())),[2])
        del b[1]
        self.assertEqual(list(batches(b,Study())),[])
        self.assertEqual(list(batches(b,Study(consecutive=1))),[0,2])

    def test_validate_observations(self):
        _,z=tape()
        a=z[0]
        valid(a)
        with self.assertRaises(ValueError):
            valid(dict(a,edge=10))
        with self.assertRaises(ValueError):
            valid(dict(a,clocks=[a["asof"],a["asof"]-7000]))
        with self.assertRaises(ValueError):
            frames([dict(t=a["asof"],period=PERIOD,entries=[a,a])])

    def test_lattice_and_limits(self):
        self.assertEqual(lot("0.15","0.01",10.,None,None),.3)
        self.assertEqual(lot("0.01","0.1",10.,"2.5",None),5.)
        x=book(0)
        self.assertEqual(size(x,Study()),(10.,None))
        x["contract_rules"]["min_value"]="150"
        self.assertEqual(size(x,Study())[1],"TRADE_SIZE")
        x["contract_rules"]["maximum"]=None
        self.assertIsNone(rules(x))
        self.assertFalse(qualifies(x["spot_rules"],.2,2))

    def test_spread_uses_next_opposing_quotes(self):
        dates,z=tape()
        a=replay((dates,z))
        self.assertEqual(a["state"],"MODELED")
        self.assertEqual((a["signal"],a["attempt"],a["final"]),(2,3,5))
        self.assertAlmostEqual(a["basis"],10*(10.05-10+9.999-10.001))
        self.assertAlmostEqual(a["fee"],10*((10+9.999)*.001+(10.05+10.001)*.00055))
        z[5]=book(5,.01)
        self.assertLess(replay((dates,z))["profit"],0.)

    def test_unknown_rates_and_charges(self):
        t=tape()
        event=t[0][4]
        r=replay(t,fees=[(event,-.01,None,11.)])
        self.assertAlmostEqual(r["funding"],-1.1)
        self.assertEqual(r["mark_proxies"],0)
        self.assertEqual(replay(t,fees=[(event,.01,None,None)])["mark_proxies"],1)
        self.assertEqual(replay(t,fees=None)["state"],"RATE_GAP")
        self.assertEqual(replay(t,fees=[(t[0][3],.01,None,None)])["state"],"SETTLEMENT_EDGE")
        self.assertEqual(replay(t,fees=[(event,None,None,None)])["state"],"RATE_GAP")

    def test_no_optimistic_exit(self):
        t=tape()
        t[1][5]["perp_book"][3]=.2
        r=replay(t)
        self.assertEqual(r["state"],"EXIT_PERP_THIN")
        self.assertNotIn("profit",r)
        self.assertIsNone(seat([r])["profit"])
        t=tape()
        t[1][4]["mark"]=70.
        self.assertEqual(replay(t)["state"],"OBSERVED_PRESSURE")
        self.assertEqual(replay(tape(5))["state"],"RIGHT_CENSORED")

    def test_next_round_and_late_rejection(self):
        t=tape()
        t[1][3]=book(3,0.)
        self.assertEqual(replay(t)["state"],"VANISHED")
        del t[1][3]
        self.assertEqual(replay(t)["state"],"OPEN_TIME_GAP")
        t=tape()
        t[1][5]["asof"]+=900000
        self.assertEqual(replay(t)["state"],"HOLD_TIME_GAP")

    def test_timeout(self):
        z={i:book(i) for i in range(29)}
        r=replay(([x["asof"] for x in z.values()],z))
        self.assertEqual((r["final"],r["duration_ms"],r["exit_reason"]),(27,7200000,"TIMEOUT"))

    def test_feasible_only(self):
        t=tape()
        t[1][3]["spot_book"][3]=2.
        self.assertEqual(replay(t)["state"],"OPEN_SPOT_THIN")
        a=book(0)
        a["spot_book"][2]=1.
        self.assertIsNone(executable(a,10.,Study()))
        self.assertEqual(executable(a,10.,Study(),True),"SPOT_THIN")
        self.assertEqual(executable(a,10.,Study(keep=.01)),"BOTH_THIN")

    def test_scenarios(self):
        t=tape()
        k=("OKX","ABC")
        res,z=analyze(t[0],{k:t[1]},{k:[]})
        self.assertEqual(len(scenarios()),21)
        self.assertEqual(len(res),48)
        self.assertTrue(all(a["episodes"]==sum(a["states"].values()) for a in res))
        self.assertEqual(len([r for r in z if r["name"]=="primary" and r["threshold"]==31]),3)
        with self.assertRaises(ValueError):
            Study(lag=-1)
