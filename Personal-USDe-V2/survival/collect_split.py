"""Read only narrowly scoped hourly bars on frozen OKX high-rate observation windows."""
from __future__ import annotations
import argparse
from collections import Counter
import csv
from pathlib import Path
import time
import re
from urllib.parse import urlencode
from .collect_atlas import URLS, fetch, now
from .common import (DAY, HOUR, timestamp, day, utc, read, save, atlas, num)

HISTORY={
    "mark":("https://www.okx.com/api/v5/market/history-mark-price-candles",100),
    "swap":("https://www.okx.com/api/v5/market/history-candles",300),
    "KuCoin":("https://api.kucoin.com/api/v1/market/candles",1500),
    "MEXC":("https://api.mexc.com/api/v3/klines",500),
    "Gate":("https://api.gateio.ws/api/v4/spot/candlesticks",1000),
    "Binance":("https://api.binance.com/api/v3/klines",1000),
}


def spot_lists():
    return {"KuCoin":{x["symbol"][:-5] for x in atlas("kc_spot")["data"]["ticker"]
                      if x["symbol"].endswith("-USDT")},
            "Gate":{x["base"] for x in atlas("gt_spotspec") if x["quote"]=="USDT"
                    and x["trade_status"]=="tradable"},
            "MEXC":{x["symbol"][:-4] for x in atlas("mx_spot") if x["symbol"].endswith("USDT")},
            "Binance":{x["baseAsset"] for x in atlas("bn_spotspec")["symbols"]
                       if x["quoteAsset"]=="USDT" and x["status"]=="TRADING"}}


def freeze(directory):
    names=spot_lists()
    with (directory/"okx_pair_tests.csv").open(encoding="utf-8-sig",newline="") as f:
        result=[]
        for r in csv.DictReader(f):
            if (r["quote"]!="USDT" or not r["start"].startswith("2026") or r["kind"]!="crypto"
                    or r["segment"]!="other" or float(r["prior"])<=.13):
                continue
            c=r["symbol"][:-10]
            if not re.fullmatch("[A-Z0-9]{1,20}",c) or r["symbol"]!=c+"-USDT-SWAP":
                raise ValueError("asset name")
            result.append(dict(coin=c,start=r["start"],end=r["end"],
                   prior=float(r["prior"]),following=num(r["forward"]),
                   spots=sorted(k for k,v in names.items() if c in v)))
    result.sort(key=lambda x:(x["start"],x["coin"]))
    if len({(x["start"],x["coin"]) for x in result})!=len(result):
        raise ValueError("repeated signal")
    return result


def pages(item,venue):
    t=timestamp(item["start"])-7*HOUR
    end=timestamp(item["end"])
    if end-t!=679*HOUR:
        raise ValueError("timeframe")
    for left in range(t,end,HISTORY[venue][1]*HOUR):
        right=min(end,left+HISTORY[venue][1]*HOUR)
        yield left,right


def requests(venue,coin,t,end):
    n=(end-t)//HOUR
    if n<1 or n>HISTORY[venue][1] or not re.fullmatch("[A-Z0-9]{1,20}",coin):
        raise ValueError("request scope")
    if venue in ("swap","mark"):
        params=dict(instId=coin+"-USDT-SWAP",bar="1H",before=t-1,after=end,limit=n)
    elif venue=="KuCoin":
        params=dict(symbol=coin+"-USDT",type="1hour",startAt=t//1000,endAt=(end-1)//1000)
    elif venue=="Gate":
        params=dict(currency_pair=coin+"_USDT",interval="1h",**{"from":t//1000,"to":(end-1)//1000})
    elif venue in ("Binance","MEXC"):
        params=dict(symbol=coin+"USDT",interval="1h" if venue=="Binance" else "60m",
                    startTime=t,endTime=end-1,limit=n)
    else:
        raise ValueError("bad venue")
    return HISTORY[venue][0]+"?"+urlencode(params)


def decode(venue,line):
    if venue=="KuCoin":
        t,o,c,h,l,_,quote=line
        return int(t)*1000,o,h,l,c,quote,True
    if venue=="Gate":
        t,quote,c,h,l,o,*other=line
        return int(t)*1000,o,h,l,c,quote,len(other)>=2 and str(other[-1]).lower()=="true"
    t,o,h,l,c=line[:5]
    if venue=="mark":
        return int(t),o,h,l,c,None,line[5]=="1"
    if venue=="swap":
        return int(t),o,h,l,c,line[7],line[8]=="1"
    if venue not in ("Binance","MEXC"):
        raise ValueError("venue")
    return int(t),o,h,l,c,line[7],int(line[6]) in (int(t)+HOUR,int(t)+HOUR-1)


def path(root,venue,coin,t):
    return root/venue/(coin+"-"+str(t)+".json.gz")


def get(root,venue,coin,t,u):
    dest=path(root,venue,coin,t)
    key=venue+"_"+coin+"_"+str(t)
    URLS[key]=requests(venue,coin,t,u)
    result=fetch(key)
    payload=result["rows"]
    rows=payload["data"] if isinstance(payload,dict) else payload
    ts=set()
    for entry in rows:
        stamp,*_=decode(venue,entry)
        if not t<=stamp<u or stamp%HOUR or stamp in ts:
            raise ValueError("unmatched timestamps on "+key)
        ts.add(stamp)
    save(dest,result)
    return len(rows)


def capture(root,mode,pace):
    plan=read(root/"selection.json")
    if pace<1.0:
        raise ValueError("use a low request rate")
    missing=Counter()
    stopped=set()
    pulled=0
    errors=[]
    for i,item in enumerate(plan):
        venues=item["spots"] if mode=="spot" else ("mark","swap")
        coin=item["coin"]
        for venue in venues:
            for t,u in pages(item,venue):
                if venue in stopped or path(root,venue,coin,t).exists():
                    continue
                time.sleep(pace)
                try:
                    count=get(root,venue,coin,t,u)
                    pulled+=1
                    missing[venue]+=(u-t)//HOUR-count
                except Exception as ex:
                    gap=dict(venue=venue,coin=coin,t=t,u=u,utc=utc(now()),description=repr(ex)[:180])
                    errors.append(gap)
                    save(root/("gaps-"+mode+"-"+str(errors[0]["t"])+"-"+str(now())+".json"),errors)
                    print(gap,flush=True)
                    status=getattr(ex,"code",0)
                    if (status in (401,403,418,429,451) or "50011" in str(ex) or
                          "limit" in str(ex).lower() or isinstance(ex,(ValueError,KeyError,IndexError))):
                        stopped.add(venue)
                        if mode=="derivative":
                            raise
                    if len(errors)>=5:
                        raise
        if i%10==0:
            print(i+1,len(plan),pulled,dict(missing),utc(now()),flush=True)
    print("end",pulled,dict(missing),sorted(stopped),flush=True)
    if errors:
        raise SystemExit(2)


if __name__=="__main__":
    c=argparse.ArgumentParser()
    c.add_argument("mode",choices=["plan","spot","derivative"])
    c.add_argument("root",type=Path)
    c.add_argument("--screen",type=Path)
    c.add_argument("--pace",type=float,default=1.35)
    a=c.parse_args()
    if a.mode=="plan":
        p=a.root/"selection.json"
        q=freeze(a.screen)
        if p.exists():
            if q!=read(p):
                raise ValueError("universe changed")
        else:
            save(p,q)
        print(len(q),len({r["coin"] for r in q}),Counter(v for r in q for v in r["spots"]))
    else:
        capture(a.root,a.mode,a.pace)
