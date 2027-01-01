"""Fixed, small follow-up on the seven Binance codes from primary $100 observations."""
from __future__ import annotations

import argparse
import math
from pathlib import Path
import time
from urllib.parse import urlencode
from .common import CAPTURE,END,DAY,HOUR,utc,num,save,read
from .collect_atlas import URLS,fetch,now

MIN=60000
ZERO=END+DAY
START=END+16*HOUR+30*MIN
MID=ZERO+30*MIN
STOP=ZERO+101*MIN
COINS=("RUNE","EDU","GUN","METIS","PORTAL","PROM","SFP")
LATE=("RUNE","PROM","SFP")
SPOT="https://data-api.binance.vision/api/v3/klines"
SWAP="https://fapi.binance.com/fapi/v1/"
KIND={"spot":SPOT,"swap":SWAP+"klines","mark":SWAP+"markPriceKlines","index":SWAP+"indexPriceKlines"}
CUTOFFS={"main":(START,MID),"tail":(MID,STOP)}
ROOT=CAPTURE/"exitcheck"


def jobs(phase):
    if phase not in ("main","tail","pilot"):
        raise ValueError("phase")
    a,b=CUTOFFS["main" if phase=="pilot" else phase]
    for coin in (LATE if phase=="tail" else COINS):
        if phase=="pilot" and coin!="RUNE":
            continue
        for kind in KIND:
            yield coin,kind,a,b
    if phase=="tail":
        yield "all","payment",ZERO+HOUR,ZERO+HOUR+2*MIN


def address(coin,kind,a,b):
    if (coin,kind,a,b) not in set(jobs("main"))|set(jobs("tail")):
        raise ValueError("not a selected public series")
    if kind=="payment":
        return SWAP+"fundingRate?"+urlencode(dict(startTime=a,endTime=b-1,limit=1000))
    fields={"pair" if kind=="index" else "symbol":coin+"USDT",
            "interval":"1m","startTime":a,"endTime":b-1,"limit":(b-a)//MIN}
    return KIND[kind]+"?"+urlencode(fields)


def bar(row,kind):
    if kind not in KIND or not isinstance(row,list) or len(row)<11:
        raise ValueError("unexpected kline")
    t=int(row[0])
    if t%MIN or int(row[6])!=t+MIN-1:
        raise ValueError("unexpected open/close")
    o,h,l,c=map(float,row[1:5])
    if not (0<l<=min(o,c)<=max(o,c)<=h and all(math.isfinite(x) for x in (l,o,c,h))):
        raise ValueError("invalid prices")
    r=dict(t=t,open=o,high=h,low=l,close=c)
    if kind in ("spot","swap"):
        qty,quote,buy,buy_quote=map(float,(row[5],row[7],row[9],row[10]))
        trades=int(row[8])
        if not (0<=buy<=qty and 0<=buy_quote<=quote and math.isfinite(qty) and
                math.isfinite(quote) and trades>=0 and (trades>0)==(qty>0)==(quote>0)):
            raise ValueError("trade accounting")
        q,dollars=(qty-buy,quote-buy_quote) if kind=="spot" else (buy,buy_quote)
        px=dollars/q if q>0 else None
        if px is not None and not (l*(1.-1.e-5)<=px<=h*(1.+1.e-5)):
            raise ValueError("side average outside minute")
        r.update(trades=trades,base=qty,quote=quote,side_base=q,side_price=px)
    return r


def page(record,coin,kind,a,b):
    meta=record["meta"]
    if meta["url"]!=address(coin,kind,a,b) or not b<=meta["start"]<=meta["end"]:
        raise ValueError("source/time")
    raw=record["rows"]
    if not isinstance(raw,list) or not raw:
        raise ValueError("empty page")
    ans={}
    if kind=="payment":
        if len(raw)>=1000:
            raise ValueError("uncertain funding coverage")
        for row in raw:
            t=int(row["fundingTime"])
            if not a<=t<b:
                raise ValueError("payment clock")
            symbol=row["symbol"]
            if symbol not in {c+"USDT" for c in COINS}:
                continue
            c=symbol[:-4]
            r,m=num(row.get("fundingRate")),num(row.get("markPrice"))
            if (c in ans or t>=a+MIN or row.get("rateType","Regular")!="Regular"
                or m is None or m<=0 or r is None or abs(r)>1):
                raise ValueError("payment record")
            ans[c]=(t,r,m)
        return ans
    for row in raw:
        r=bar(row,kind)
        t=r["t"]
        if not a<=t<b or t in ans:
            raise ValueError("duplicate or out-of-range minute")
        ans[t]=r
    return ans


def dest(coin,kind,a,b):
    return ROOT/(coin+"-"+kind+"-"+str(a)+".json.gz")


def collect(phase):
    if now()<max(b for _,_,_,b in jobs(phase)):
        raise ValueError("unfinished public interval")
    ROOT.mkdir(parents=True,exist_ok=True)
    kept=0
    gaps=0
    for task in jobs(phase):
        coin,kind,a,b=task
        p=dest(*task)
        if p.exists():
            z=read(p)
        else:
            key="exit60_"+p.stem
            URLS[key]=address(*task)
            time.sleep(3.55)
            try:
                z=fetch(key)
                save(p,z)
            except Exception as error:
                save(ROOT/("failure-"+str(now())+".json"),dict(coin=coin,kind=kind,a=a,b=b,
                        url=URLS[key],reason=repr(error)[:145]))
                raise
        data=page(z,*task)
        kept+=len(data)
        missing=0 if kind=="payment" else (b-a)//MIN-len(data)
        gaps+=missing
        print(coin,kind,len(data),"missing",missing,flush=True)
    print(phase,"retained",kept,"missing minutes",gaps,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("phase",choices=("pilot","main","tail"))
    collect(p.parse_args().phase)
