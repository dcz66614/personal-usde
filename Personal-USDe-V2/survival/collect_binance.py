"""Binance public archive directory and historical receipts. No exchange account.
The published directory preserves disappeared symbols, but not immutable asset identities.
"""
import argparse
from pathlib import Path
import re
import time
import hashlib
import urllib.request
import urllib.parse
import urllib.error
from xml.etree import ElementTree as ET
from lab.public import now, read, save, NoRedirect, fetch, DAY
from .collect_history import CAPTURE, START, END

INDEX="https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
CATEGORIES={"perp":"data/futures/um/monthly/fundingRate/","spot":"data/spot/monthly/klines/",
            "coin":"data/futures/cm/monthly/klines/"}
REGEX=re.compile("[A-Z0-9]{1,22}USDT")
PREFERRED="BTC ETH SOL BNB DOGE ENA WIF SUI XRP ADA LINK FTM OM EOS RAVE SIREN AAVE AVAX OP HYPE LUNA2 PEPE NEIRO ENJ ZEC FIGHT FF HEI".split()


def directory(key):
    prefix=CATEGORIES[key]
    params=dict(delimiter="/",prefix=prefix)
    symbols,sources=[],[]
    for _ in range(10):
        before=now()
        url=INDEX+"?"+urllib.parse.urlencode(params)
        with urllib.request.build_opener(NoRedirect).open(url,timeout=25) as r:
            b=r.read(3000001)
        if len(b)>3000000:
            raise ValueError("oversized index response")
        root=ET.fromstring(b)
        if root.findtext("{*}Prefix")!=prefix:
            raise ValueError("wrong directory")
        sources.append(dict(url=url,start=before,end=now(),sha256=hashlib.sha256(b).hexdigest()))
        for a in root.findall("{*}CommonPrefixes"):
            x=a.findtext("{*}Prefix")
            if not (x.startswith(prefix) and x.endswith("/") and "/" not in x[len(prefix):-1]):
                raise ValueError("unexpected index field")
            symbols.append(x[len(prefix):-1])
        if root.findtext("{*}IsTruncated")=="false":
            break
        marker=root.findtext("{*}NextMarker")
        if not marker or marker==params.get("marker") or not marker.startswith(prefix):
            raise ValueError("truncated page without next marker")
        params["marker"]=marker
        time.sleep(1)
    else:
        raise RuntimeError("directory pagination budget")
    if not symbols or len(symbols)!=len(set(symbols)):
        raise ValueError("missing or repeated symbols")
    return dict(rows=sorted(symbols),sources=sources)


def universe(dest):
    dest.mkdir(parents=True,exist_ok=True)
    d={}
    for key in CATEGORIES:
        path=dest/f"index-{key}.json.gz"
        if not path.exists():
            save(path,directory(key))
        d[key]=set(read(path)["rows"])
    cur=read(CAPTURE/"atlas"/"bn_catalog.json.gz")["rows"]["symbols"]
    current={x["symbol"]:x for x in cur}
    spot=read(CAPTURE/"atlas"/"bn_spotspec.json.gz")["rows"]["symbols"]
    active_spot={s["symbol"] for s in spot if s["status"]=="TRADING" and s["isSpotTradingAllowed"]
                 and s["quoteAsset"]=="USDT" and s["baseAsset"]+"USDT"==s["symbol"]}
    eligible={}
    for s in sorted(d["perp"] | set(current)):
        if not REGEX.fullmatch(s):
            continue
        x=current.get(s)
        if x and (x.get("underlyingType")!="COIN" or x.get("contractType")!="PERPETUAL"
                  or x.get("quoteAsset")!="USDT" or x["baseAsset"]+"USDT"!=s):
            continue
        eligible[s]=dict(current=x.get("status") if x else "NOT_IN_CATALOG",archive=s in d["perp"],
                         spot_archive=s in d["spot"],spot_active=s in active_spot,
                         onboard=x.get("onboardDate") if x else None)
    print("indices", {k:len(v) for k,v in d.items()},"USDT",len(eligible),
          "spot history",sum(r["spot_archive"] for r in eligible.values()),
          "out of catalog",sum(r["current"]=="NOT_IN_CATALOG" for r in eligible.values()),flush=True)
    path=dest/"universe.json.gz"
    if path.exists() and read(path)!=eligible:
        raise ValueError("snapshot membership changed")
    if not path.exists():
        save(path,eligible)
    return eligible


class Throttle:
    def __init__(self,delay,max_calls):
        self.delay=delay
        self.last=0
        self.max_calls=max_calls
        self.calls=0

    def get(self,key,fields):
        if self.calls>=self.max_calls:
            raise RuntimeError("local request budget")
        time.sleep(max(0,self.last+self.delay-time.monotonic()))
        self.calls+=1
        self.last=time.monotonic()
        return fetch(key,fields)


def fund(s,api):
    rows,sources=[],[]
    t=START
    for _ in range(31):
        raw,m=api.get("n_hist",dict(symbol=s,limit=1000,startTime=t,endTime=END-1))
        sources.append(m)
        for x in raw:
            ts=int(x["fundingTime"])
            if not (t<=ts<END) or x["symbol"]!=s or (rows and ts<=rows[-1][0]):
                raise ValueError("untrusted funding event")
            rows.append([ts,x["fundingRate"],x.get("markPrice"),x.get("rateType")])
        if len(raw)<1000:
            break
        t=rows[-1][0]+1
        if t>=END:
            break
    else:
        raise RuntimeError("fund page budget")
    return dict(symbol=s,kind="fund",start=START,end=END,venue="Binance",rows=rows,sources=sources)


def prices(s,kind,api,start=START,end=END,interval="1d"):
    key={"mark":"n_mc","spot":"n_sc","trade":"n_fc"}[kind]
    step={"1d":DAY,"1h":DAY//24,"1m":60000,"5m":300000}[interval]
    rows,sources=[],[]
    t=start
    for _ in range(36):
        raw,m=api.get(key,dict(symbol=s,limit=1000,interval=interval,startTime=t,endTime=end-1))
        sources.append(m)
        for x in raw:
            ts=int(x[0])
            if ts%step or not t<=ts<end or (rows and ts<=rows[-1][0]):
                raise ValueError("unaligned or invalid bars")
            rows.append([ts,*x[1:5],*([x[7]] if kind=="spot" else [])])
        if len(raw)<1000:
            break
        t=rows[-1][0]+step
        if t>=end:
            break
    else:
        raise RuntimeError("price page budget")
    return dict(symbol=s,kind=kind,start=start,end=end,venue="Binance",ms=step,rows=rows,sources=sources)


def capture(dest,phase):
    pool=universe(dest)
    if phase=="list":
        return
    gaps=[]
    priority={c+"USDT":idx for idx,c in enumerate(PREFERRED)}
    tasks=sorted(pool,key=lambda s:(priority.get(s,999),not pool[s]["spot_archive"],s))
    api=Throttle(1.52 if phase=="fund" else .92,6200)
    consecutive=0
    for i,s in enumerate(tasks):
        if phase=="price" and not (pool[s]["spot_archive"] or pool[s]["spot_active"]):
            continue
        for kind in (["fund"] if phase=="fund" else ["spot","trade","mark"]):
            path=dest/kind/(s+".json.gz")
            if path.exists():
                continue
            try:
                result=fund(s,api) if kind=="fund" else prices(s,kind,api)
                save(path,result)
                consecutive=0
            except Exception as exc:
                gaps.append(dict(error=repr(exc)[:160],s=s,kind=kind,t=now()))
                save(dest/f"gaps-{phase}-{gaps[0]['t']}.json",gaps)
                print(gaps[-1],flush=True)
                if getattr(exc,"code",0)!=400:
                    consecutive+=1
                if (getattr(exc,"code",0) in (401,403,418,429,451) or consecutive>=3
                        or len(gaps)>120 or api.calls>=api.max_calls):
                    raise
        if i%40==0:
            print(i+1,len(pool),s,api.calls,flush=True)
    print("done",phase,"calls",api.calls,"gaps",len(gaps),flush=True)
    if gaps:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("phase",choices=["list","fund","price"])
    cli.add_argument("dest",type=Path)
    args=cli.parse_args()
    capture(args.dest,args.phase)
