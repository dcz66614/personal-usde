"""Historical Binance COIN-M perpetuals with exact margin-asset and spot checks.
Only public candle and funding endpoints, no parameters for accounts or keys.
"""
import argparse
import json
from pathlib import Path
import time
import urllib.parse
import urllib.request
import hashlib
from lab.public import NoRedirect,asset,now
from .common import CAPTURE,START,END,DAY,HOUR,atlas,read,save,utc

BASE="https://dapi.binance.com/dapi/v1/"
PATH={"trade":"klines","mark":"markPriceKlines","fund":"fundingRate"}
CASH="https://api.binance.com/api/v3/klines"


def universe():
    listed={r["symbol"]:r["baseAsset"] for r in atlas("bn_spotspec")["symbols"]
            if r["status"]=="TRADING" and r["quoteAsset"]=="USDT"}
    return {x["baseAsset"]:x for x in atlas("bn_coinspec")["symbols"]
        if x["contractStatus"]=="TRADING" and x["contractType"]=="PERPETUAL"
        and x["quoteAsset"]=="USD" and x["baseAsset"]==x["marginAsset"]
        and x["symbol"]==asset(x["baseAsset"])+"USD_PERP"
        and listed.get(x["baseAsset"]+"USDT")==x["baseAsset"]}


def get(kind,coin,t,u):
    if not START<=t<u<=END or u-t>200*DAY:
        raise ValueError("time window")
    spot=kind=="spot"
    sym=asset(coin)+("USDT" if spot else "USD_PERP")
    args=dict(symbol=sym,startTime=t,endTime=u-1,limit=1000)
    if kind!="fund":
        args["interval"]="1h"
    url=(CASH if spot else BASE+PATH[kind])+"?"+urllib.parse.urlencode(args)
    start=now()
    with urllib.request.build_opener(NoRedirect).open(url,timeout=20) as r:
        body=r.read(2000001)
    if len(body)>2000000:
        raise ValueError("size")
    data=json.loads(body)
    if not isinstance(data,list):
        raise ValueError("invalid result")
    receipt=dict(url=url,sha256=hashlib.sha256(body).hexdigest(),start=start,end=now())
    rows=[]
    for x in data:
        if kind=="fund":
            if x["symbol"]!=sym:
                raise ValueError("market")
            v=[int(x["fundingTime"]),x["fundingRate"],x.get("markPrice")]
        else:
            v=[int(x[0]),*x[1:5],*([x[7]] if spot else ([x[5],x[8]] if kind=="trade" else []))]
            if v[0]%HOUR or not 0<float(v[3])<=min(float(v[1]),float(v[4]))<=max(float(v[1]),float(v[4]))<=float(v[2]):
                raise ValueError("OHLC")
        if not t<=v[0]<u or rows and rows[-1][0]>=v[0]:
            raise ValueError("timestamp")
        rows.append(v)
    return rows,receipt


def collect_series(c,k,cache):
    series=[]
    sources=[]
    # Use 40-day slices even for rates. This avoids selecting a future observation from a full first page.
    for t in range(START,END,40*DAY):
        u=min(t+40*DAY,END)
        p=cache/f"{c}_{k}_{t}.json.gz"
        if p.is_file():
            x=read(p)
        else:
            time.sleep(1.42)
            r,m=get(k,c,t,u)
            if len(r)>=1000:
                raise ValueError("funding or bar truncation")
            x=dict(rows=r,meta=m)
            save(p,x)
        sources.append(x["meta"])
        series+=x["rows"]
    if any(a[0]>=b[0] for a,b in zip(series,series[1:])):
        raise ValueError("overlap")
    return dict(coin=c,symbol=c+("USDT" if k=="spot" else "USD_PERP"),
                venue="Binance",kind=k,ms=None if k=="fund" else HOUR,
                start=START,end=END,rows=series,sources=sources)


def capture(dest,cache,limit):
    cat=universe()
    dest.mkdir(parents=True,exist_ok=True)
    cache.mkdir(parents=True,exist_ok=True)
    names=sorted(cat,key=lambda c:(c not in ("BTC","ETH","SOL"),c))
    print("targets",len(names),flush=True)
    failures=[]
    for c in names[:limit] if limit else names:
        for k in ("fund","trade","mark","spot"):
            p=dest/(c+"-"+k+".json.gz")
            if p.exists() or k=="spot" and (CAPTURE/"quarters"/p.name).is_file():
                continue
            try:
                result=collect_series(c,k,cache)
                save(p,result)
                print(utc(now()),c,k,len(result["rows"]),flush=True)
            except Exception as exc:
                failures.append(dict(t=now(),c=c,kind=k,error=repr(exc)[:180]))
                save(dest/f"gaps-{failures[0]['t']}.json",failures)
                print(failures[-1],flush=True)
                if (getattr(exc,"code",0) in (401,403,418,429,451) or len(failures)>=3
                    or isinstance(exc,ValueError)):
                    raise
    if failures:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("dest",type=Path)
    cli.add_argument("--limit",type=int,default=0)
    cli.add_argument("--cache",type=Path,default=Path("output/cm_cache"))
    a=cli.parse_args()
    capture(a.dest,a.cache,a.limit)
