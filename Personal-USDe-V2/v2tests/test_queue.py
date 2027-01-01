import unittest
from decimal import Decimal as D
from survival.collect_queue import parse,requests_for
from survival.queue_tape import Tape,Quote,Trade,decode,clocks
from survival.queue_study import (Scenario,CASES,Asset,attempt,queue,
                                  summarize,economics,plan,required,samples)


def row(t=9700,p="99",a="100",bq="2",aq="2",age=0):
    return Quote(t,t-age,D(p),D(bq),D(a),D(aq))


def trade(t=10200,p="99",q="3.1",sell=True,pub=None):
    return Trade(pub or t,t,D(p),D(q),sell)


def asset(inverse=False):
    return Asset("inverse" if inverse else "linear","XUSD" if inverse else "XUSDT",
                 "X",D(".0001"),D(".0001"),D(5),D(500),
                 D("1") if inverse else D(".01"),D(1),D(5),D(500))


class TestTape(unittest.TestCase):
    def test_topics(self):
        self.assertEqual(len(requests_for("spot")),10)
        self.assertTrue(all(r.startswith(("publicTrade.","orderbook.1.")) for r in requests_for("spot")))

    def test_non_public(self):
        with self.assertRaises(ValueError):
            parse("spot",dict(topic="private.data"),10)
        with self.assertRaises(PermissionError):
            parse("inverse",dict(op="subscribe",success=False),10)

    def test_duplicate_update_cannot_refresh_change(self):
        d=dict(topic="orderbook.1.BTCUSDT",ts=10000,cts=9998,type="snapshot",
               data=dict(s="BTCUSDT",seq=11,u=5,b=[["99","1"]],a=[["100","1"]]))
        first=parse("spot",d,10100)
        second=parse("spot",dict(d,ts=13000,cts=12999),13100)
        t,stats=decode(first+second,"BTCUSDT",0,"spot")
        self.assertEqual(stats["repeated"],1)
        self.assertIsNone(t.at(13001))
        self.assertIsNone(t.at(10000))
        self.assertIsNotNone(t.at(10001))

    def test_repeat_conflict(self):
        r=(10000,9999,9900,"Q","X",5,4,99,1,100,1,"","")
        with self.assertRaises(ValueError):
            decode([r,(*r[:7],98,*r[8:])],"X",1,"spot")

    def test_block_and_rpi_not_used(self):
        r=dict(s="BTCUSDT",i="T",T=1000,seq=1,p="101",v="1",S="Buy",BT=False,RPI=False)
        d=dict(topic="publicTrade.BTCUSDT",type="snapshot",ts=1001,
               data=[r,dict(r,i="T2",BT=True),dict(r,i="T3",RPI=True)])
        t,stats=decode(parse("linear",d,1100),"BTCUSDT",0,"linear")
        self.assertEqual(len(t.trades),1)
        self.assertFalse(t.trades[0].sells)
        self.assertEqual(stats["filtered"],2)

    def test_strict_boundaries(self):
        x=Tape([row()],[trade(t=100),trade(t=101),trade(t=102)])
        self.assertEqual([r.match for r in x.between(100,102)],[101])
        self.assertIsNone(Tape([row(a="99")],[]).at(9900))

    def test_reconnect_embargo(self):
        events=[]
        for k in ("spot","linear","inverse"):
            for t,s in [(100,"ACK"),(24000,"TimeoutError"),(29000,"ACK"),(60000,"END")]:
                events.append(dict(t=t,state=s,group=k))
        c=clocks(dict(begin=0,until=60000,events=events),0,1)
        self.assertIn(15000,c)
        self.assertNotIn(20000,c)
        self.assertNotIn(30000,c)
        self.assertIn(35000,c)


class TestQueue(unittest.TestCase):
    def sim(self,trades,cfg=CASES[0],buy=True,arrival_row=None):
        return queue(Tape([arrival_row or row()],trades),10100,D(99 if buy else 100),D(1),buy,cfg)

    def test_self_side_not_a_fill(self):
        self.assertEqual(self.sim([trade(sell=False)])["result"],"NO_PRINT_FILL")
        self.assertEqual(self.sim([trade(p="100")])["result"],"NO_PRINT_FILL")

    def test_only_excess_counts(self):
        d=self.sim([trade(q="2.1")])
        self.assertEqual(d["result"],"PARTIAL")
        self.assertEqual(d["fill_fraction"],.1)
        self.assertEqual(self.sim([trade(q="2")])["result"],"NO_PRINT_FILL")
        self.assertEqual(self.sim([trade(q="2")],Scenario("front",ahead=D(0)))["result"],"COMPLETE")

    def test_through_caps(self):
        r=self.sim([trade(p="98",q=".2")])
        self.assertEqual(r["fill_fraction"],.2)
        self.assertTrue(r["through"])
        self.assertEqual(self.sim([trade(p="101",sell=False)],buy=False)["result"],"COMPLETE")
        self.assertEqual(self.sim([trade(p="99",sell=False)],buy=False)["result"],"NO_PRINT_FILL")

    def test_latency_and_cancel(self):
        r=self.sim([trade(t=10100),trade(q="2.25",pub=13160),trade(t=13150,q="1")])
        self.assertEqual(r["exposure_ms"],13160+200-10200)
        self.assertTrue(r["late"])
        self.assertEqual(self.sim([trade(t=13200)])["result"],"NO_PRINT_FILL")

    def test_post_only(self):
        self.assertEqual(self.sim([],arrival_row=row(p="98",a="99"))["result"],"POST_CANCEL")
        self.assertEqual(self.sim([],arrival_row=row(p="98"))["result"],"MOVED")

    def test_matched_costs(self):
        d=economics(asset(),D(1),row(),row(),D(100),D(100),D(".00055"),D(1))
        self.assertAlmostEqual(d["entry_bp"],(1-.00055)*.999*1e4-1e4)
        self.assertLess(d["unwind_bp"],d["entry_bp"])
        b=economics(asset(True),D(100),row(),row(),D(100),D(100),D(".00055"),D(1))
        self.assertAlmostEqual(b["entry_bp"],.999/1.00055*1e4-1e4)
        self.assertIsNone(b["unwind_bp"])

    def test_full_and_exposure(self):
        r=list(samples(asset(),Tape([row()],[trade()]),Tape([row()],[trade(sell=False,p="100")]),
                       10000,CASES[0]))
        self.assertEqual([x["result"] for x in r],["PAIRED"]*3)
        self.assertGreater(r[1]["gain_bp"],0)
        self.assertEqual(r[1]["exposure_ms"],200)
        self.assertEqual(summarize(r)["unpaired_full"],0)

    def test_thin_hedge_does_not_become_profit(self):
        r=attempt(asset(),Tape([row()],[trade()]),Tape([row(bq=".1")],[]),10000,CASES[0],"SPOT")
        self.assertEqual(r["result"],"HEDGE_THIN")
        self.assertNotIn("entry_bp",r)
        self.assertEqual(summarize([r])["unpaired_full"],1)

    def test_inverse_insufficient_if_bid_falls(self):
        f=Tape([row(bq="100"),row(t=10300,p="95",bq="100")],[])
        r=attempt(asset(True),Tape([row()],[trade()]),f,10000,CASES[0],"SPOT")
        self.assertEqual(r["result"],"RESERVE_GAP")
        self.assertLess(r["spare_usd"],0)


if __name__=="__main__":
    unittest.main()
