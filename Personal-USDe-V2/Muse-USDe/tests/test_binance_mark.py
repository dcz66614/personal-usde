import json
import unittest
from muse_watch.binance_mark import symbols,parse,levels,VALID,Track,Tape,AGE,SIZE
from muse_watch.config import dumps

T=1704067200000
S="BTCUSDT"


def info(name="BTC",**changes):
    r=dict(symbol=name+"USDT",baseAsset=name,status="TRADING",quoteAsset="USDT",marginAsset="USDT",
           contractType="PERPETUAL",underlyingType="COIN")
    return dict(r,**changes)


def tick(**changes):
    return dict(dict(e="markPriceUpdate",E=T,st=1,s=S,p="100",i="101"),**changes)


class BinancePublic(unittest.TestCase):
    def test_assets(self):
        rows=[info(),info("ETH"),info("XAU",underlyingType="COMMODITY"),info("老币"),
              info("1000SHIB"),info("BTC",contractType="NEXT_QUARTER")]
        self.assertEqual(symbols(rows),{"BTCUSDT","ETHUSDT","老币USDT","1000SHIBUSDT"})
        for extra in (info("test=>?"),info(),info("0G",symbol="GUSDT")):
            with self.assertRaises(ValueError):
                symbols(rows+[extra])

    def test_split(self):
        self.assertFalse(parse(dumps([tick(s="ABCUSDT")]),{S},T))
        self.assertEqual(parse(dumps([tick()]),{S},T),[(S,T,100.,101.)])
        new=set()
        parse(dumps([tick(s="XYZUSDT"),tick(s="NEWUSDT"),tick(s="BTCUSD",st=2)]),{S},T,new,{"XYZUSDT"})
        self.assertEqual(new,{"NEWUSDT"})

    def test_bad_time_or_shape(self):
        for data in ([tick(st=2)],[tick(st=None)],[tick(p=0)],[tick(i="-1")],[tick(i="nan")],
                     [tick(),tick()],[tick(E=T+2001)],[tick(E=T-AGE-1)],[],[tick(e="trade")]):
            with self.assertRaises(ValueError):
                parse(dumps(data),{S},T)

    def test_joint(self):
        self.assertEqual(levels(None,None,None,None,-.01)[0],2)
        self.assertEqual(levels(.05,None,None,None,0)[0],3)
        self.assertEqual(levels(None,None,.03,None,0.)[0],2)
        self.assertEqual(levels(None,None,.03,.10,0.)[0],3)

    def test_minute_and_missed_pulse(self):
        a=Track()
        for j in range(62):
            self.assertIsNone(a.ingest(S,T+j*1000,100.,100.))
        n=a.ingest(S,T+62000,110.,110.)
        self.assertEqual(n["priority"],3)
        self.assertAlmostEqual(n["rise"]["60"],.1)
        self.assertEqual(n["index"],110.)
        self.assertIsNone(a.ingest(S,T+63000,100.,100.))
        self.assertAlmostEqual(a.maxima[1],.1)
        self.assertEqual(a.mark,100.)

    def test_first_after_gap(self):
        a=Track()
        a.ingest(S,T,100.,100.)
        n=a.ingest(S,T+5000,105.,105.)
        self.assertEqual(n["criteria"],["AFTER_GAP"])
        self.assertEqual(n["priority"],3)
        self.assertIsNone(n["rise"]["5"])
        self.assertEqual(a.skips,1)
        self.assertIsNone(a.ingest(S,T+5000,105.,105.))
        with self.assertRaises(ValueError):
            a.ingest(S,T+5000,106.,105.)

    def test_rotation(self):
        a=Track()
        for j in range(SIZE+80):
            a.ingest(S,T+j*1000,100.,100.)
        y=a.ingest(S,T+(SIZE+80)*1000,115.,115.)
        self.assertAlmostEqual(y["rise"]["3600"],.15)
        self.assertEqual(set(y["criteria"]),{"5S","60S","5M","1H","ONE_UPDATE"})

    def test_warnings_repeat(self):
        a=Track()
        self.assertEqual(a.ingest(S,T,102,100)["priority"],2)
        self.assertIsNone(a.ingest(S,T+1000,102,100))
        self.assertEqual(a.ingest(S,T+2000,103,100)["priority"],3)

    def test_missing_recovery(self):
        a=Tape({S,"ETHUSDT"})
        a.accept([(S,T,100.,100.)],T+300)
        self.assertEqual(a.stale(T+500),(["ETHUSDT"],[]))
        a.accept([],T+1000)
        a.accept([("ETHUSDT",T+1000,101.,101.)],T+1500)
        self.assertEqual(a.stale(T+1500),([],["ETHUSDT"]))
        self.assertEqual(a.report(T+1500)["current"],2)
        _,_,bad=a.accept([(S,T+2000,100.,100.)],T+2500)
        self.assertEqual(bad,[S])
        self.assertTrue(a.issues)

    def test_delayed_valid_array(self):
        from muse_watch.binance_mark import checked,OldBatch
        from unittest.mock import patch
        a=Tape({S})
        a.accept([(S,T-5000,100.,100.)],T-4500)
        with self.assertRaises(OldBatch):
            parse(dumps([tick()]),{S},T+4500)
        with patch("muse_watch.binance_mark.send") as send:
            self.assertIsNone(checked(dumps([tick()]),{S},T+4500,set(),{S},a))
            send.assert_called_once_with("GAP",3,reason="STALE_BATCH")
        self.assertEqual(a.prices,1)
        self.assertEqual(a.stale(T+4500)[0],[S])
        frames=checked(dumps([tick(E=T+5000,p="110",i="110")]),{S},T+5100,set(),{S},a)
        alert,marks,lapse=a.accept(frames,T+5100)
        self.assertEqual(a.stale(T+5100),([],[S]))
        self.assertEqual(lapse,[S])
        self.assertEqual(alert[0]["criteria"],["AFTER_GAP"])
        self.assertEqual(alert[0]["priority"],3)
        self.assertTrue(a.issues["expired_batch"])

    def test_not_a_schema_exception(self):
        from muse_watch.binance_mark import checked,category
        for x in ([tick(E=T+7000)],[tick(p="0")],[tick(),tick()]):
            with self.assertRaises(ValueError):
                checked(dumps(x),{S},T+3999,set(),{S},Tape({S}))
        self.assertEqual(category(ValueError("future mark")),"FUTURE")
        self.assertEqual(category(ValueError("WITHHELD")),"SCHEMA")
