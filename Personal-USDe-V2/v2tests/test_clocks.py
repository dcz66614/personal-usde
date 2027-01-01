from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from decimal import Decimal as D
from survival.common import timestamp, previous_rates, accrue, day, START, END, DAY, HOUR
from survival.quarter import (coin_account, audit_expiry, plan, estimates, observe,
                              SWITCH, MINUTE, actual)
from survival.pulse import cashflow, choice, hypothetical
from survival.warning import signal, collapse, forecast, cluster
from survival.depth import veto, harmonic, option_cover
from survival.events import jumps, recovery
from survival.collect_notices import select


class TimingTests(unittest.TestCase):
    def test_previous_only(self):
        x=timestamp("2024-01-04")
        r=previous_rates({"2024-01-01":"3","2024-01-03":"4","2024-01-04":"90"},x,x+DAY)
        self.assertEqual(r[x],.04)
        self.assertAlmostEqual(accrue(r,x,x+HOUR),.04/(24*365))
        with self.assertRaises(ValueError):
            previous_rates({"2024-01-04":"90"},x,x+DAY)

    def test_signal_unaffected_by_future_and_lagged_oi(self):
        t=START+48*HOUR
        m={t-i*HOUR:(1.01,.99,1.) for i in range(1,28)}
        s={t-i*HOUR:(1.,20.) for i in range(1,28)}
        o={t-8*HOUR:100,t-4*HOUR:131,t:20}
        s[t-HOUR]=(1.,104.)
        orig=signal(t,m,s,o)
        self.assertEqual(orig[:4],(True,False,True,True))
        m[t]=(3.,1.,2.)
        s[t]=(2.,5000.)
        o[t]=10000
        self.assertEqual(signal(t,m,s,o),orig)
        self.assertEqual(forecast(t,1,m),[2.])
        self.assertIsNone(forecast(t,6,m))
        del m[t-5*HOUR]
        self.assertIsNone(signal(t,m,s,o))

    def test_cluster_clock(self):
        t=START+25*HOUR
        self.assertEqual(collapse([t,t+HOUR,t+7*HOUR,t+14*HOUR]),[t,t+14*HOUR])
        flags={t:(True,False,True),t-2*HOUR:(True,True,False)}
        r=cluster("X",2024,[t],flags)[0]
        self.assertEqual(r["two_lead_h"],2)
        self.assertEqual(r["two_oi_lead_h"],0)

    def test_minute_boundaries(self):
        m={i*MINUTE:(1,2 if i==5 else 1,1,1) for i in range(8)}
        self.assertEqual(jumps(m,5)["move"],1)
        self.assertEqual(recovery(m,0,.99),5)
        del m[MINUTE]
        self.assertEqual(recovery(m,0,.99),7)
        self.assertEqual(jumps(m,5)["move"],0)

    def test_cashflow_sign(self):
        x=cashflow((100,102),(110,111),2,105,-.01,0,0)
        self.assertAlmostEqual(x["basis_dollars"],2.)
        self.assertAlmostEqual(x["funding_dollars"],-2.1)
        self.assertAlmostEqual(x["net"],-.1)
        y=cashflow((100,102),(100,102),2,100,0)
        self.assertAlmostEqual(y["net"],-2*(.2+204*.00055))

    def test_pulse_gap(self):
        t=START+24*HOUR
        def envelope(minute):
            stamp=t+minute*MINUTE-300
            return {"meta":{k:{"server":stamp+i*10} for i,k in enumerate(("spot","linear","inverse"))}}
        valid=[envelope(j) for j in range(-18,13)]
        chosen=choice(valid,t,5)
        self.assertEqual(chosen[0],envelope(-15))
        self.assertEqual(chosen[1],envelope(-14))
        self.assertEqual(chosen[-1],envelope(6))
        valid.remove(envelope(-5))
        with self.assertRaises(ValueError):
            choice(valid,t,5)

    def test_no_inference_when_receipt_missing(self):
        t=START+HOUR
        snapshot=dict(spot={"A":["99","2","100","2"]},
                      linear={"A":["102","3","103","3","102","101",".05",str(t)]},
                      meta={k:dict(server=t) for k in ["spot","linear"]})
        spec={k:dict(step=".01",minimum=".01",notional="5") for k in ("spot","perp")}
        with self.assertRaises(ValueError):
            hypothetical([snapshot]*4,"A",spec,None,100,1,t)
        self.assertAlmostEqual(hypothetical([snapshot]*4,"A",spec,.01,100,1,t)["funding_dollars"],1.02)
        with self.assertRaises(ValueError):
            hypothetical([snapshot]*4,"A",spec,.01,100,.2,t)


class QuarterTests(unittest.TestCase):
    def test_hedge_identity_and_cost_decomposition(self):
        for settlement in (1.,50.,110.,220.,1e6):
            x=coin_account(110,110,100,settlement,settlement,0,0,0)
            self.assertAlmostEqual(x["pnl"],10.,places=7)
            y=coin_account(110,110,100,settlement*.97,settlement)
            self.assertAlmostEqual(y["pnl"],y["raw_basis"]+y["settle_mismatch"]+y["pad_pnl"]-y["cost_total"],places=7)

    def test_switch_and_proxy(self):
        for t,n in [(SWITCH-DAY,60),(SWITCH,30)]:
            x=dict(expiry=t,index=[[t-k*MINUTE,10,11,9,10] for k in range(60,0,-1)],spot=[[t,10.]])
            y=audit_expiry(x,10.,10.01)
            self.assertFalse(y["index_conflict"])
            self.assertEqual(y["minutes"],n)
            self.assertAlmostEqual(y["mark_error_bp"],10.)
            self.assertTrue(audit_expiry(x,12.,12.)["index_conflict"])
            self.assertIsNone(audit_expiry(x,None,10.01)["mark_error_bp"])

    def test_hurdle_uses_no_ex_post_price(self):
        t=START+8*HOUR
        m=dict(first=START,c="BTC",symbol="test",expiry=t+90*DAY,unit=100,year=2024,quarter=1,
               f={t-k*HOUR:(100.,105.,1000.) for k in range(8)},
               m={t-k*HOUR:(105.,105.,105.,105.) for k in range(8)},
               s={t-k*HOUR:(100.,100.) for k in range(8)},report=dict(source="REPORTED"))
        x=observe(m)
        m["f"][t]=(1,1,1)
        m["f"][t-HOUR]=(1,1,1)
        self.assertEqual(observe(m),x)
        self.assertEqual(plan("all_hurdle",[x],5000,.0005,.04),[x])
        self.assertEqual(plan("all_hurdle",[x],5000,.0005,.25),[])
        self.assertIsNone(estimates({**x,"previous_median_face":100},5000))

    def test_inverse_levels_and_missing_depth(self):
        book=[(D(100),D(50)),(D(90),D(50))]
        self.assertAlmostEqual(float(harmonic(book,100)),100/(.5+50/90))
        with self.assertRaises(ValueError):
            harmonic(book,100,D(".2"))

    def test_option_lot_and_credit(self):
        r=dict(index=50000,step=.01,minimum=.01,ask=1500,ask_size=.005,fee_per_unit=15,dte=30)
        v=option_cover(r,1000)
        self.assertEqual(v["cover"],.01)
        self.assertGreater(v["excess"],.4)
        self.assertEqual(v["credited_to_margin"],0)
        self.assertFalse(v["size_visible"])

    def test_title_is_veto_only(self):
        row=dict(title="Removal of INITUSDT as collateral",tags=[],url="https://announcements.bybit.com/en/example/",
                 publishTime=START)
        hit=select(row,{"USDT","INIT"})
        self.assertEqual(hit["mentioned"],["INIT"])
        news=dict(sources=[dict(end=START+DAY)],rows=[hit])
        self.assertIn("TITLE_REVIEW",veto("Bybit","INIT",START+DAY,[],news))
        self.assertIn("NO_CURRENT_NOTICE_SNAPSHOT",veto("Bybit","BTC",START,[],news))
        self.assertIsNone(select({**row,"url":"https://example.org"} ,{"INIT"}))
