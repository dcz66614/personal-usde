"""Bounded Bybit open interest observations, one public field set, no account routes."""
import argparse
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from lab.public import NoRedirect, now, read, save, asset
from .collect_history import CAPTURE, products, START, END, HOUR

URL="https://api.bybit.com/v5/market/open-interest"


def page(c,end,interval="4h"):
    if interval not in ("4h","1d") or not START<=end<END:
        raise ValueError("invalid window")
    args=dict(category="linear",symbol=asset(c)+"USDT",intervalTime=interval,endTime=end,limit=200)
    url=URL+"?"+urllib.parse.urlencode(args)
    start=now()
    with urllib.request.build_opener(NoRedirect).open(url,timeout=15) as r:
        b=r.read(1000001)
    if len(b)>1000000:
        raise ValueError("oversized response")
    d=json.loads(b)
    if d["retCode"]!=0 or d["result"].get("symbol")!=args["symbol"] or d["result"]["category"]!="linear":
        raise ValueError("missing open interest or invalid product "+str(d.get("retMsg"))[:80])
    m=dict(url=url,start=start,end=now(),server=int(d["time"]),sha256=hashlib.sha256(b).hexdigest())
    return [[int(x["timestamp"]),x["openInterest"],x.get("singleOpenInterest")] for x in d["result"]["list"]],m


def series(c,interval):
    step=(4 if interval=="4h" else 24)*HOUR
    last=END
    meta=[]
    rows={}
    for _ in range(36):
        time.sleep(.95)
        data,m=page(c,last-1,interval)
        meta.append(m)
        for r in data:
            t=r[0]
            if t>=last or t%step or t in rows or float(r[1])<0:
                raise ValueError("invalid OI bar")
            if t>=START:
                rows[t]=r
        if not data or len(data)<200 or min(x[0] for x in data)<=START:
            break
        last=min(x[0] for x in data)
    else:
        raise RuntimeError("pagination limit")
    return dict(coin=c,venue="Bybit",ms=step,units="base",start=START,end=END,
                columns=["t","openInterestBothSides","singleOpenInterest"],
                rows=[rows[t] for t in sorted(rows)],sources=meta)


def main(dest,extra):
    dest.mkdir(exist_ok=True,parents=True)
    a,b=products(read(CAPTURE/"pulse"/"spec.json.gz"))
    gaps=[]
    consecutive=0
    for i,c in enumerate(sorted(b if extra else a,key=lambda c:(c not in ["BTC","ETH","SOL"],c))):
        p=dest/f"{c}.json.gz"
        if p.exists():
            continue
        try:
            data=series(c,"1d" if extra else "4h")
            save(p,data)
            consecutive=0
            print(i+1,c,len(data["rows"]),flush=True)
        except Exception as exc:
            consecutive+=1
            gaps.append(dict(coin=c,error=repr(exc)[:160],at=now()))
            save(dest/("gaps-"+str(gaps[0]["at"])+".json"),gaps)
            print(gaps[-1],flush=True)
            if consecutive>=3 or getattr(exc,"code",0) in (401,403,418,429,451):
                raise
    if gaps:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("dest",type=Path)
    cli.add_argument("--extra",action="store_true")
    a=cli.parse_args()
    main(a.dest,a.extra)
