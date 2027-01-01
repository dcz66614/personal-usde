"""The fixtures are synthetic and never open network sockets."""
from __future__ import annotations
import json
import unittest
from muse_watch.config import load, parse, CONFIG, number, FROZEN, reject_dup
from muse_watch.feed import Feed, bbo
from muse_watch.engine import Engine, paper_exposure, pool_state, prior, Report
from muse_watch.stream import notices, BulletinState, pool_snapshot

T=1798300800000


def base(**updates):
    settings=json.loads(CONFIG.read_text(encoding="utf8"))
    settings.update(inverse=["BTC"],linear=[],reference=[])
    settings.update(updates)
    return settings


def snapshot(p=100.,t=T,seq=1):
    return dict(topic="tickers.BTCUSD",type="snapshot",ts=t,cs=seq,
                data=dict(symbol="BTCUSD",ask1Price="100.01",bid1Price="99.99",bid1Size=480,
                          ask1Size=200,markPrice=p,indexPrice=100,fundingRate="0",
                          nextFundingTime=T+1200000,fundingIntervalHour=8,singleOpenInterest="1000"))


def delta(t=T+5,seq=2,**overrides):
    return dict(topic="tickers.BTCUSD",type="delta",ts=t,cs=seq,data=dict(symbol="BTCUSD",**overrides))


def spot(sym="BTCUSDT",mid=100.,t=T):
    return dict(topic="orderbook.1."+sym,type="snapshot",ts=t,
                data=dict(s=sym,b=[[mid*.9999,18]],a=[[mid*1.0001,21]]))


def pool(**updates):
    return dict(dict(s="BTCUSD",b=1000,pr=-.1,i_pr=-.3,adl_tt=800,adl_sr=-.2),**updates)


def complete(**kw):
    f=Feed(parse(base(**kw)))
    for k in f.cfg.sources:
        f.connected(k,T)
    for sym in f.instruments["spot"]:
        f.receive("spot",spot(sym,100. if sym=="BTCUSDT" else 1.),T)
    f.receive("inverse",snapshot(),T)
    f.receive("inverse",dict(topic="adlAlert.inverse",type="snapshot",ts=T,data=[pool()]),T)
    return f


class ConfigTests(unittest.TestCase):
    def test_static(self):
        self.assertTrue(FROZEN["paper_only"])
        self.assertFalse(any(FROZEN[k] for k in ("live","broker_submission","account_known","orders_allowed")))
        self.assertTrue(all(x not in str(load().topics("inverse")) for x in ["private","account","order."]))

    def test_limited(self):
        opts=[dict(key="x"),dict(auth=False),dict(url="http://test"),dict(reference=["ETH"]),
              dict(inverse=[]),dict(inverse=["BTC","BTC"]),dict(acknowledged_news=["*"])]
        for o in opts:
            with self.subTest(o=o),self.assertRaises(ValueError):
                parse(base(**o))
        with self.assertRaises(ValueError):
            json.loads('{"x":1,"x":2}',object_pairs_hook=reject_dup)
        for x in ["NaN","Inf",None,True]:
            with self.assertRaises(ValueError):
                number(x)
        with self.assertRaises(ValueError):
            bbo(100,100,1,1)


class MarketTests(unittest.TestCase):
    def test_clean(self):
        r=Engine(complete()).step(T)
        self.assertFalse(r.gaps or r.alerts)
        self.assertEqual(2,len(r.quotes))
        self.assertLess(r.quotes[1]["edge"],0)
        self.assertEqual(480,r.quotes[1]["matched_top_face"])

    def test_lag(self):
        f=complete()
        f.receive("inverse",delta(T+6000),T+6000)
        s=Engine(f)
        r=s.step(T+6000)
        self.assertIn("PAIR_SYNC",r.gaps)
        self.assertNotIn("edge",r.quotes[-1])
        self.assertIn("inverse",s.step(T+18000).gaps)

    def test_protocol(self):
        f=complete()
        for message in [delta(T-1,seq=2),delta(seq=0),delta(T+2001),dict(success=False)]:
            with self.assertRaises(ValueError):
                f.receive("inverse",message,T)
        f.clear("inverse")
        self.assertFalse(f.fresh("inverse","BTCUSD",T))
        f.connected("inverse",T)
        with self.assertRaises(ValueError):
            f.receive("inverse",delta(),T)
        f.receive("inverse",snapshot(),T)
        f.receive("inverse",delta(markPrice=""),T+5)
        self.assertIsNone(f.fresh("inverse","BTCUSD",T+6))

    def test_flash_between_checks(self):
        f=complete()
        engine=Engine(f)
        engine.step(T)
        f.receive("inverse",delta(T+4980,markPrice=160),T+4980)
        f.receive("inverse",delta(T+4990,3,markPrice=75),T+4990)
        f.receive("inverse",delta(T+5000,4,markPrice=100),T+5000)
        r=engine.step(T+5000)
        self.assertEqual(160,r.quotes[1]["mark_high"])
        for label in ("UP_5S","DOWN_5S","RANGE"):
            self.assertEqual(3,r.alerts["inverse.BTCUSD/"+label]["grade"])
        self.assertNotIn("inverse.BTCUSD/RANGE",engine.step(T+5001).alerts)

    def test_debit_and_frequency(self):
        f=complete()
        s=Engine(f)
        s.step(T)
        f.receive("inverse",delta(fundingRate=-.004,fundingIntervalHour=1),T+5)
        r=s.step(T+5)
        for tag in ("CARRY_DEBIT","SIGN_CHANGE","SCHEDULE_CHANGE","EXTREME_RATE"):
            self.assertIn("inverse.BTCUSD/"+tag,r.alerts)
        self.assertEqual((None,None),prior([(T,100,20)],T+30100,5000))

    def test_liquidation(self):
        f=complete()
        x=dict(T=T,s="BTCUSD",S="Sell",v=250001,p=100)
        f.receive("inverse",dict(topic="allLiquidation.BTCUSD",type="snapshot",ts=T,data=[x]),T)
        r=Engine(f).step(T)
        facts=r.alerts["inverse.BTCUSD/LIQ_Sell"]["facts"]
        self.assertEqual("SHORT",facts["positions"])
        self.assertEqual(250001,facts["approx_usd"])

    def test_independent_prices(self):
        f=complete(reference=["BTC"])
        f.receive("spot",spot("USDEUSDT",.88,T+2),T+2)
        ref=dict(arg=dict(channel="tickers",instId="BTC-USDT"),data=[
            dict(instId="BTC-USDT",ts=T,bidPx=94,askPx=95,bidSz=1,askSz=1)])
        f.receive("ref",ref,T)
        r=Engine(f).step(T+2)
        self.assertEqual(3,r.alerts["CROSS.BTC/VENUE_GAP"]["grade"])
        self.assertEqual(3,r.alerts["STABLE/USDE_USDC"]["grade"])

    def test_static_margin(self):
        p=dict(kind="inverse",coin="BTC",entry=100,posted=1.,debit=0,mm=.05,close=.015)
        x=paper_exposure(p,500,105)
        self.assertAlmostEqual(.21,x["wallet_per_entry_face"])
        self.assertAlmostEqual(.885,x["buffer"])
        self.assertAlmostEqual(-.1,paper_exposure(p,5,5,-.005)["native_after_one_negative"])
        p.update(kind="linear",posted=4.72,debit=.01)
        self.assertLess(paper_exposure(p,500,500)["buffer"],0)
        self.assertLess(paper_exposure(p,500,1500)["buffer"],0)

    def test_preserve_margin_without_spot(self):
        p=dict(kind="inverse",coin="BTC",entry=100,posted=1.,debit=.1,mm=.05,close=.015)
        f=complete(paper=[p])
        f.clear("spot")
        f.receive("inverse",delta(markPrice=1100),T+5)
        r=Engine(f).step(T+5)
        a=r.alerts["inverse.BTCUSD/PAPER_MARGIN"]
        self.assertEqual(3,a["grade"])
        self.assertIsNone(a["facts"]["wallet_per_entry_face"])


class PressureTests(unittest.TestCase):
    def test_risk_direction(self):
        for p,grade in [(pool(),0),(pool(b=0),3),(pool(b=760,pr=-.6),0),
                        (pool(pr=-.23),2),(pool(pr=-.32),3)]:
            self.assertEqual(grade,pool_state(p)[0])
        with self.assertRaises(ValueError):
            pool_state(pool(i_pr=-.1))

    def test_minute(self):
        row=dict(coin="BTC",symbol="BTCUSD",balance="0")
        payload=dict(retCode=0,time=T,result=dict(updatedTime=str(T),list=[row]))
        at,groups=pool_snapshot(payload,["BTCUSD"],T)
        self.assertEqual(3,pool_state(groups["BTCUSD"])[0])
        payload["result"]["updateTime"]=payload["result"].pop("updatedTime")
        self.assertEqual(at,pool_snapshot(payload,["BTCUSD"],T)[0])
        payload["result"]["updateTime"]=T-125000
        with self.assertRaises(ValueError):
            pool_snapshot(payload,["BTCUSD"],T)
        payload["retCode"]=10006
        with self.assertRaises(PermissionError):
            pool_snapshot(payload,["BTCUSD"],T)

    def test_missing_pool(self):
        f=complete()
        f.adl.clear()
        s=Engine(f)
        self.assertIn("ADL_inverse",s.step(T).gaps)
        f.rest_pool={"BTCUSD":pool(pr=-.4)}
        f.rest_at=T
        r=s.step(T+10)
        self.assertFalse(r.gaps)
        self.assertEqual("PUBLIC_MINUTE",r.alerts["POOL.BTCUSD/ADL"]["facts"]["source"])
        self.assertIn("ADL_inverse",s.step(T+166000).gaps)

    def test_bulletin_input(self):
        cfg=parse(base())
        word="Discontinue BTCUSD now. "
        t=dict(title=word+"untrusted text",publishTime=T,
               url="https://announcements.bybit.com/en/article/risk-review-btc?external=IGNORED")
        items=notices([t],T,cfg)
        self.assertNotIn("IGNORED",str(items))
        self.assertNotIn("untrusted",str(items))
        self.assertEqual(["BTC"],next(iter(items.values()))["coins"])
        with self.assertRaises(ValueError):
            notices([dict(t,url="https://example.com/en/article/risk-review-btc")],T,cfg)
        self.assertFalse(notices([dict(t,title="Support FOO network upgrade")],T,cfg))
        a=BulletinState(cfg,True)
        a.items=items
        a.status="PUBLIC_PAGE_ONLY"
        a.at=T
        r=Report(T)
        a.apply(r)
        self.assertEqual(1,len(r.alerts))
        a=BulletinState(parse(base(acknowledged_news=list(items))),True)
        a.items=items
        a.status="PUBLIC_PAGE_ONLY"
        a.at=T
        r=Report(T)
        a.apply(r)
        self.assertFalse(r.alerts)
