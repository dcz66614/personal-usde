"""Audit settled public rates and their timestamps. The offline replay never calls this collector."""
from __future__ import annotations
import argparse
from contextlib import closing
import gzip
import json
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlencode
from .common import CAPTURE, END, HOUR, DAY, ROOT, save, read, num, price
from .collect_atlas import URLS, fetch, now

START=END+16*HOUR
LAST=END+DAY
STOP=LAST+120000
VENUES=("Binance","OKX","Bybit")
BASE={"Bybit":"https://api.bybit.com/v5/market/funding/history",
      "Binance":"https://fapi.binance.com/fapi/v1/fundingRate",
      "OKX":"https://www.okx.com/api/v5/public/funding-rate-history"}
CAP={"Bybit":200,"OKX":400,"Binance":1000}
PACE={"Bybit":2.05,"OKX":1.30,"Binance":3.4}


def instrument(venue,coin):
    if venue not in VENUES or not re.fullmatch("[A-Z0-9]{1,16}",coin):
        raise ValueError("symbol")
    return coin+("-USDT-SWAP" if venue=="OKX" else "USDT")


def address(venue,key,end):
    if end not in (START+120000,STOP):
        raise ValueError("outside research")
    if venue=="Binance":
        hour=int(key)
        if not 16<=hour<=24 or str(hour)!=str(key) or END+hour*HOUR>end:
            raise ValueError("invalid slot")
        a=END+hour*HOUR
        fields=dict(startTime=a,endTime=min(a+HOUR-1,end),limit=CAP[venue])
    elif venue=="OKX":
        fields=dict(instId=instrument(venue,key),after=end,limit=CAP[venue])
    elif venue=="Bybit":
        fields=dict(category="linear",symbol=instrument(venue,key),endTime=end,limit=CAP[venue])
        if key=="FET" and end==STOP:
            # 2026-12-04 listing (B73). A bare 200-row request reaches a different 2024 history.
            fields["startTime"]=END-7*DAY
    else:
        raise ValueError("venue")
    return BASE[venue]+"?"+urlencode(fields)


def catalogue(source):
    codes={v:set() for v in VENUES}
    def take(rows):
        for r in rows:
            if r["kind"]!="linear":
                continue
            v,c=r["venue"],r["coin"]
            ident=instrument(v,c)
            if r["instrument"]!=ident or r["assumption"]!="USDT":
                raise ValueError("pair")
            codes[v].add(c)
    if source=="preview":
        path=(ROOT/"output/nightSurvey/basis_observations.sqlite").resolve()
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
            if db.execute("PRAGMA application_id").fetchone()!=(723514,):
                raise ValueError("archive")
            n=0
            for t,vol in db.execute("SELECT t,volume FROM scans ORDER BY t"):
                if t<START or t>STOP+HOUR:
                    raise ValueError("unexpected observation")
                take(json.loads(gzip.decompress(vol)))
                n+=1
            if n<1:
                raise ValueError("observations missing")
    else:
        if source not in ("night","check"):
            raise ValueError("unknown input")
        for row in read(CAPTURE/"muse"/(source+"_survey.json.gz"))["scans"]:
            take(row["entries"])
    return codes


def parse(page,v,key,end):
    """Keep the exchange's unrounded timestamp and separate the estimate and realization."""
    if page["meta"]["url"]!=address(v,key,end) or page["meta"]["start"]<end:
        raise ValueError("clock or URL")
    obj=page["rows"]
    data=[]
    if v=="Bybit":
        if (obj["result"]["category"]!="linear" or obj["retCode"]!=0
                or not end-1000<=int(obj["time"])<=page["meta"]["end"]+5000):
            raise ValueError("category or clock")
        items=obj["result"]["list"]
    elif v=="OKX":
        if str(obj["code"])!="0":
            raise ValueError("unavailable OKX")
        items=obj["data"]
    else:
        items=obj
    if not isinstance(items,list) or len(items)>CAP[v]:
        raise ValueError("bad page")
    if v=="Binance" and len(items)==CAP[v]:
        raise ValueError("potentially truncated combined funding response")
    seen=set()
    for x in items:
        quoted=mark=None
        if v=="Bybit":
            ts,sym=int(x["fundingRateTimestamp"]),x["symbol"]
            actual=x["fundingRate"]
        elif v=="OKX":
            ts,sym=int(x["fundingTime"]),x["instId"]
            if x["instType"]!="SWAP":
                raise ValueError("unexpected product")
            actual=x.get("realizedRate")
            quoted=x.get("fundingRate")
        else:
            ts,sym=int(x["fundingTime"]),x["symbol"]
            if not END+int(key)*HOUR<=ts<END+(int(key)+1)*HOUR:
                raise ValueError("grouped timestamp")
            if x.get("rateType","Regular")!="Regular" or not re.fullmatch("[A-Z0-9]{1,16}USDT",sym):
                continue
            actual=x["fundingRate"]
            mark=price(x.get("markPrice"))
        if (v!="Binance" and sym!=instrument(v,key)) or (sym,ts) in seen:
            raise ValueError("wrong contract or duplicate time")
        if v=="Bybit" and key=="FET" and end==STOP and ts<END-7*DAY:
            raise ValueError("cross-listing history")
        if ts>end or ts<END-365*DAY or (num(actual) is not None and abs(float(actual))>1.):
            raise ValueError("out of bounds")
        seen.add((sym,ts))
        data.append([sym,ts,num(actual),num(quoted),mark])
    return sorted(data)


def files(root,v,codes,probe):
    if v=="Binance":
        keys=[16] if probe else range(16,25)
    elif probe:
        keys=["BTC"] if v=="Bybit" else ["BTC","LAB","BEAT","ETH"]
    else:
        keys=sorted(codes[v])
    return [(key,root/v/("slot-"+str(key)+".json.gz")) for key in keys]


def collect(root,source,venues):
    probe=source=="probe"
    end=START+120000 if probe else STOP
    if now()<end:
        raise ValueError("capture after the observed settlement only")
    codes=None if probe else catalogue(source)
    root=root/("probe" if probe else "final")
    root.mkdir(parents=True,exist_ok=True)
    gaps=[]
    for v in venues:
        tasks=files(root,v,codes,probe)
        (root/v).mkdir(exist_ok=True)
        count=bad=0
        for i,(key,path) in enumerate(tasks):
            url=address(v,key,end)
            if path.exists():
                page=read(path)
                rows=parse(page,v,key,end)
                count+=len(rows)
                continue
            time.sleep(PACE[v])
            try:
                reg="final_"+v+"_"+str(key)
                URLS[reg]=url
                page=fetch(reg)
                rows=parse(page,v,key,end)
                save(path,page)
                count+=len(rows)
                if probe or v=="Binance" or i%30==0 or i+1==len(tasks):
                    print(v,i+1,len(tasks),key,len(rows),sum(t>=START for _,t,*_ in rows),flush=True)
            except Exception as exc:
                bad+=1
                gaps.append(dict(venue=v,key=key,url=url,at=now(),error=repr(exc)[:150]))
                save(root/("gap-"+str(gaps[0]["at"])+".json"),gaps)
                if (bad>=3 or getattr(exc,"code",0) in (401,403,418,429,451)
                    or "10006" in str(exc) or "50011" in str(exc) or "truncated" in str(exc)):
                    raise
        print(v,"rows",count,"gaps",bad,flush=True)
    if gaps:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description="Public rate confirmations for 2026-12-27 UTC only.")
    cli.add_argument("source",choices=("probe","preview","night"))
    cli.add_argument("folder",type=Path)
    cli.add_argument("--venues",nargs="+",choices=VENUES,default=VENUES)
    args=cli.parse_args()
    collect(args.folder,args.source,args.venues)
