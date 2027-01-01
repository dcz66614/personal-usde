"""Unit fixtures only. No network, broker or use of the local research archives."""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from survival.common import DAY,HOUR,START,day
from survival.hourly import Hour,Clock,available_six,guard,bookkeeper,delayed_adl
from survival.rotation import Scenario,Position
from survival.panel import Point
from survival.transit import Transfer,estimate_account
from survival.mix import combine,impairment


def h(**kw):
    return replace(Hour(100.,100.,100.,100.,100.,100.,100.,100.,1.e6,1.e6,None,0.,False),**kw)


def account():
    return Position("BTC",0,100.,100.,100.,101.,.1,0.)


def setup_data():
    n=29
    prices=[h() for i in range(n*24)]
    days=[SimpleNamespace(funding_ok=True) for i in range(n)]
    signals=[{"BTC":Point("BTC",.0008,.0008,0.,0.,1.e8,False,False,100.,100.)} for i in range(n)]
    quotes={START+i*DAY:.04 for i in range(n)}
    model=Scenario(kind="inverse",capital=1000.)
    return {"BTC":days},signals,{"BTC":prices},quotes,model


def simulate(data,**kw):
    return bookkeeper(*data,offset=1,end=29,detail=True,**kw)


class Hourly(unittest.TestCase):
    def test_lookback(self):
        rows=[h() for i in range(7)]
        rows[-1]=h(turnover=0.)
        self.assertEqual(6.e6,available_six(rows,6))
        rows[0]=None
        self.assertIsNone(available_six(rows,6))

    def test_inverted_margin(self):
        cfg=Scenario(kind="inverse")
        bar=h(mh=2000,ml=5)
        p=account()
        self.assertGreater(guard(p,bar,cfg,Clock())[0],0.)
        p.withheld=-.1
        p.income=.4
        self.assertLess(guard(p,bar,cfg,Clock())[0],0)
        self.assertGreater(guard(p,bar,cfg,Clock(positive_credit=True))[0],0.)

    def test_jump_rule(self):
        g=Clock(veto=True,shock=.025,shock_low=.5,shock_high=20.)
        c=Scenario(kind="inverse")
        self.assertLess(guard(account(),h(),c,g)[3],0)
        self.assertGreater(guard(account(),h(),replace(c,pad=.01),g)[3],0)
        self.assertLess(guard(account(),h(),c,replace(g,shock=.005,shock_low=.05))[3],0)

    def test_adl_is_an_incremental_loss(self):
        p=account()
        x=[h(mo=25.),h(mo=5.,so=5.)]
        self.assertAlmostEqual(-.4,delayed_adl(p,x,0,1))
        self.assertIsNone(delayed_adl(p,x,0,2))
        self.assertIsNone(delayed_adl(p,[h(),h()],0,1))

    def test_guard_precedes_exit(self):
        data=setup_data()
        t=data[2]["BTC"]
        t[25]=h(rate=.25,coin_payment=.0025)
        t[26]=h(rate=-.01,coin_payment=-.0001)
        r,z,curve=simulate(data)
        self.assertEqual("COMPLETE",r["status"])
        self.assertEqual(1,r["receipts"])  # entry is after that hour's settlement
        self.assertEqual(1,r["depleted_hours"])
        self.assertEqual(27,z[0]["end_hour"])
        self.assertEqual("guard",z[0]["reason"])
        self.assertAlmostEqual(curve[-1]["nav"],1000.+r["closed_pnl"]+r["interest"])

    def test_wick_before_rebalance(self):
        data=setup_data()
        data[2]["BTC"][26]=h(rate=-.1,coin_payment=-.001,mh=2000.)
        r,rows,_=simulate(data)
        self.assertEqual("MODEL_FLOOR_BREACH",r["status"])
        self.assertEqual([],rows)
        self.assertIsNone(r["annual"])

    def test_incomplete_path_has_no_return(self):
        data=setup_data()
        data[2]["BTC"][148]=None
        r,_,_=simulate(data)
        self.assertEqual("HELD_DATA_GAP",r["status"])
        self.assertIsNone(r["total_return"])
        data=setup_data()
        data[0]["BTC"][3].funding_ok=False
        self.assertEqual("HELD_DATA_GAP",simulate(data)[0]["status"])

    def test_unverified_exit(self):
        data=setup_data()
        raw=data[2]["BTC"]
        raw[27]=h(rate=-.01,coin_payment=-.0001)
        raw[28]=h(face_traded=0.)
        self.assertEqual("EXIT_UNVERIFIED",simulate(data)[0]["status"])

    def test_charged_even_if_cancelled(self):
        data=setup_data()
        data[1][4]={}
        r,orders,curve=simulate(data,travel=Transfer())
        self.assertFalse(orders)
        self.assertEqual(1,len(r["transit"]))
        self.assertEqual(1,r["account"]["cancelled_recheck"])
        self.assertEqual(145,r["locked_hours"])
        self.assertGreater(r["transfer_cost"],2.5)
        self.assertAlmostEqual(curve[-1]["nav"],1000.-r["transfer_cost"]+r["interest"])

    def test_no_interest_inside(self):
        data=setup_data()
        r,z,curve=simulate(data,travel=Transfer())
        self.assertEqual(4*24+1,z[0]["start_hour"])
        self.assertLess(r["interest"],.12)
        self.assertEqual("VALUED_ON_RETURN",r["terminal_value"])
        self.assertEqual(28*24,r["locked_hours"])
        self.assertAlmostEqual(curve[-1]["nav"],1000.+r["closed_pnl"]+r["interest"]-r["transfer_cost"])

    def test_quarterly_gate(self):
        x=dict(available=True,tenor_days=16,unit=10.,signal_future=106.,signal_spot=100.,
               signal_mark=106.,signal_basis=.06,previous_median_face=500000.,previous_active=5)
        self.assertIsNone(estimate_account(x,1000.,2.,3,.0005,.04))
        self.assertGreater(estimate_account(x,1000.,2.,3,.0005,.04,arrived=True),0.)
        self.assertIsNone(estimate_account(x,1000.,100.,3,.0005,.04,arrived=True))
        self.assertIsNone(estimate_account(dict(x,signal_future=95.,signal_mark=95.,signal_basis=-.05),1000.,2.,0,.0005,.04))
        with self.assertRaises(ValueError):
            Transfer(days=-1)


class IndependentSleeves(unittest.TestCase):
    def test_no_reuse(self):
        result,_=combine(1000.,[dict(date=day(START),nav=200.,coin=None)],[(200.,None)],
                         {START:.0365},(.2,.2),START,START+DAY)
        self.assertAlmostEqual(1000.06,result["nav"])
        self.assertAlmostEqual(-.04,result["difference"])
        self.assertLess(result["end_impairment"]["Bybit"]["drag_to_parity"],0)
        with self.assertRaises(ValueError):
            combine(1000.,[],[],{},(.8,.3),START,START+DAY)

    def test_losses(self):
        result=impairment(1.15,1.10,{"Bybit":.25,"Binance":.30},365)
        self.assertAlmostEqual(.2,result["Bybit"]["drag_to_parity"])
        self.assertAlmostEqual(-.4,result["both"]["lost_all"])
