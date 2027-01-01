"""Deribit read-only calendar sample. No settlement endpoints that require an account."""
from datetime import date
from pathlib import Path
import argparse
import json
import re
import time
import urllib.parse
import urllib.request
import hashlib
from lab.public import NoRedirect,now
from .common import CAPTURE,START,END,DAY,HOUR,read,save,day,timestamp,utc

ROOT="https://www.deribit.com/api/v2/public/"
MONTHS="JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()


def get(method,args):
    if method not in ("get_delivery_prices","get_tradingview_chart_data","get_instrument"):
        raise ValueError("not allowed")
    u=ROOT+method+"?"+urllib.parse.urlencode(args)
    time.sleep(1.35)
    begin=now()
    with urllib.request.build_opener(NoRedirect).open(u,timeout=25) as r:
        b=r.read(3000001)
    if len(b)>3000000:
        raise ValueError("size")
    z=json.loads(b)
    if z.get("error") or z.get("result") is None:
        raise ValueError("unavailable "+str(z.get("error"))[:100])
    return z["result"],dict(url=u,start=begin,end=now(),sha256=hashlib.sha256(b).hexdigest())


def dates():
    for p in sorted((CAPTURE/"settle").glob("BTCUSD_*.json.gz")):
        t=read(p)["expiry"]
        d=date.fromisoformat(day(t))
        if d.weekday()!=4 or not (3<=d.month<=12 and d.month%3==0):
            raise ValueError("unexpected maturity")
        for c in ("BTC","ETH"):
            ins=c+"-"+str(d.day)+MONTHS[d.month-1]+str(d.year)[-2:]
            yield c,ins,timestamp(date(d.year,d.month-2,1)),t


def candles(ins,a,b,step="60"):
    if not re.fullmatch(r"(BTC|ETH)(?:_USDC|_USDT|-[0-9]{1,2}[A-Z]{3}[0-9]{2})",ins):
        raise ValueError("unverified product")
    if not START<=a<b<=END or step not in ("60","1"):
        raise ValueError("window")
    k,m=get("get_tradingview_chart_data",dict(instrument_name=ins,start_timestamp=a,end_timestamp=b-1,resolution=step))
    if k["status"]=="no_data":
        return [],m
    if k["status"]!="ok":
        raise ValueError("status")
    keys=("ticks","open","high","low","close","volume","cost")
    rows=[]
    for t,*x in zip(*(k[r] for r in keys),strict=True):
        if t%(int(step)*60000) or not a<=t<b or (rows and t<=rows[-1][0]):
            raise ValueError("timestamp")
        rows.append([int(t),*x])
    return rows,m


def delivery(c):
    if c not in ("BTC","ETH"):
        raise ValueError("currency")
    rows={}
    sources=[]
    for offset in (0,1000,2000):
        y,s=get("get_delivery_prices",dict(index_name=c.lower()+"_usd",count=1000,offset=offset))
        sources.append(s)
        for r in y["data"]:
            if r["date"] in rows:
                raise ValueError("duplicate delivery")
            if "2024-01-01"<=r["date"]<="2026-12-26":
                rows[r["date"]]=r["delivery_price"]
        if len(y["data"])<1000 or min(r["date"] for r in y["data"])<="2024-01-01":
            break
    return dict(coin=c,rows=rows,sources=sources)


def collect(folder):
    folder.mkdir(exist_ok=True,parents=True)
    failures=[]
    for c in ("BTC","ETH"):
        path=folder/(c+"_delivery.json.gz")
        if not path.exists():
            result=delivery(c)
            save(path,result)
            print(c,"delivery",len(result["rows"]),flush=True)
    for c,ins,start,end in dates():
        # Same-venue USDC as primary quote currency. A second spot listing is a control.
        for symbol in (ins,c+"_USDC",c+"_USDT"):
            p=folder/(ins+"_"+symbol+".json.gz")
            if p.is_file():
                continue
            rows=[]
            meta=[]
            cut=end if symbol==ins else end+2*HOUR
            try:
                for a in range(start,cut,40*DAY):
                    current,m=candles(symbol,a,min(cut,a+40*DAY))
                    rows+=current
                    meta.append(m)
                minute=[]
                if symbol!=ins:
                    minute,m=candles(symbol,end-HOUR,end+2*HOUR,"1")
                    meta.append(m)
                miss=(cut-start)//HOUR-len(rows)
                save(p,dict(symbol=symbol,expiry=end,start=start,stop=cut,rows=rows,source=meta,
                            contract=ins,minute=minute,missing=miss))
                print(ins,symbol,len(rows),len(minute),miss,flush=True)
            except Exception as ex:
                failures.append(dict(contract=ins,symbol=symbol,t=now(),error=repr(ex)[:140]))
                save(folder/f"gaps-{failures[0]['t']}.json",failures)
                if len(failures)>=3 or getattr(ex,"code",0) in (401,403,418,429,451) or isinstance(ex,ValueError):
                    raise
    if failures:
        raise SystemExit(2)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("folder",type=Path)
    collect(parser.parse_args().folder)
