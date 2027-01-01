"""Fabricated clocks and rates. The local offline tests never use an authorized account."""
from unittest import TestCase
from survival.collect_after import START, STOP, LAST, HOUR, parse,address
from survival.receipt_audit import compare_one,pairs


def sample(v="Bybit",c="BTC",key="BTC"):
    obj={"meta":{"url":address(v,key,STOP),"start":STOP+10,"end":STOP+100}}
    if v=="OKX":
        data=dict(instId=c+"-USDT-SWAP",instType="SWAP",fundingTime=str(LAST),
                  fundingRate="0.002",realizedRate="-0.0005")
        obj["rows"]=dict(code="0",data=[data])
    elif v=="Bybit":
        obj["rows"]=dict(retCode=0,time=STOP+80,result=dict(category="linear",
                list=[dict(symbol=c+"USDT",fundingRateTimestamp=str(LAST),fundingRate="0.00")]))
    else:
        obj["rows"]=[dict(symbol=c+"USDT",fundingTime=LAST+4,fundingRate="0.",markPrice="250")]
    return obj


def terms(v="Bybit",events=(0,4,8),promised=4,m=240):
    key=(v,"BTC")
    view=dict(asof=START+3600*1000,settlement=START+promised*HOUR if promised else None,
              visible_rate=.1 if promised else None,interval_min=m,mark=500.)
    return ({key:[view]},{key:[(START+i*HOUR,0.,None,None) for i in events]})


class Rates(TestCase):
    def test_recovery(self):
        data=sample("OKX")
        a=parse(data,"OKX","BTC",STOP)[0]
        self.assertEqual(a[2:4],[-.0005,.002])
        data["rows"]["data"][0].pop("realizedRate")
        self.assertIsNone(parse(data,"OKX","BTC",STOP)[0][2])

    def test_bybit_real_zero_and_wrong_asset(self):
        self.assertEqual(parse(sample(),"Bybit","BTC",STOP)[0][2],0.)
        with self.assertRaises(ValueError):
            parse(sample(c="ETH"),"Bybit","BTC",STOP)

    def test_grouped_binance(self):
        x=sample("Binance",key=24)
        self.assertEqual(parse(x,"Binance",24,STOP)[0][4],250.)
        x["rows"]*=2
        with self.assertRaises(ValueError):
            parse(x,"Binance",24,STOP)
        x["rows"][0]["rateType"]="Special"
        self.assertEqual(parse(x,"Binance",24,STOP),[])

    def test_paging_truncation(self):
        x=sample("Binance",key=24)
        x["rows"]*=1000
        with self.assertRaisesRegex(ValueError,"truncated"):
            parse(x,"Binance",24,STOP)

    def test_clock_changes_and_intervals(self):
        self.assertEqual(len(pairs(*terms(),[])[0]),1)
        self.assertEqual(pairs(*terms(events=(0,8)),[])[0],{})
        self.assertEqual(pairs(*terms(),[("Bybit","BTC")])[0],{})
        self.assertEqual(len(pairs(*terms("OKX",(-4,2,8),None),[])[0]),1)
        self.assertEqual(len(pairs(*terms("OKX",(0,3,8),None),[])[0]),0)
        self.assertEqual(pairs(*terms("Binance",(0,8),4),[])[0],{})

    def test_conflict_does_not_change_the_record(self):
        k=("OKX","BTC")
        values,errors=compare_one(*k,[(LAST,.002,.001,None)],{(*k,LAST):.001})
        self.assertEqual(values["different"],1)
        self.assertEqual(errors[0]["historical"],.001)
        self.assertEqual(errors[0]["later"],.002)

    def test_not_a_free_url(self):
        with self.assertRaises(ValueError):
            address("Bybit","BTC/USDT",STOP)
        with self.assertRaises(ValueError):
            address("Binance",14,STOP)
