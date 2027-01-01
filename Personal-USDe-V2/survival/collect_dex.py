"""Hourly DEX funding receipts. Read-only Hyperliquid info and dYdX public indexer."""
import time
from pathlib import Path
import argparse
from datetime import datetime, timezone
import json
import hashlib
import urllib.request
import urllib.parse
from lab.public import NoRedirect, asset, now, save, read, utc
from .collect_history import START, END, CAPTURE, HOUR

HYPER="https://api.hyperliquid.xyz/info"
DYDX="https://indexer.dydx.trade/v4/historicalFunding/"
NAMES="BTC ETH SOL HYPE ENA SUI LINK DOGE XRP AAVE ADA NEAR BCH DOT UNI LTC AVAX OP ARB BNB".split()


def page(venue,coin,cursor):
    if coin not in NAMES or not START<=cursor<END:
        raise ValueError("out of scope")
    headers={"User-Agent":"PublicCarryResearch/2","Content-Type":"application/json"}
    if venue=="hl":
        payload=dict(type="fundingHistory",coin=asset(coin),startTime=cursor,endTime=END-1)
        url=HYPER
    elif venue=="dy":
        payload=None
        url=DYDX+asset(coin)+"-USD?"+urllib.parse.urlencode(dict(limit=100,effectiveBeforeOrAt=utc(cursor).replace("+00:00","Z")))
    else:
        raise ValueError("unknown venue")
    req=urllib.request.Request(url,data=json.dumps(payload).encode() if payload else None,headers=headers,
                               method="POST" if payload else "GET")
    before=now()
    with urllib.request.build_opener(NoRedirect).open(req,timeout=15) as r:
        b=r.read(1000001)
    if len(b)>1000000:
        raise ValueError("oversized response")
    obj=json.loads(b)
    m=dict(url=url,payload=payload,start=before,end=now(),sha256=hashlib.sha256(b).hexdigest())
    if venue=="hl":
        if not isinstance(obj,list) or any(x["coin"]!=coin for x in obj):
            raise ValueError("incorrect perpetual")
        data=[[int(x["time"]),x["fundingRate"],x.get("premium")] for x in obj]
    else:
        if any(x["ticker"]!=coin+"-USD" for x in obj["historicalFunding"]):
            raise ValueError("incorrect ticker")
        data=[[round(datetime.fromisoformat(x["effectiveAt"].replace("Z","+00:00")).timestamp()*1000),
               x["rate"],x["price"]] for x in obj["historicalFunding"]]
    return sorted(data),m


def collect_asset(venue,c,cache):
    up=venue=="hl"
    cursor=START if up else END-1
    rows,sources=[],[]
    for _ in range(56 if up else 270):
        if not START<=cursor<END:
            break
        tmp=cache/venue/c/f"{cursor}.json.gz"
        if not tmp.exists():
            time.sleep(1.65)
            data,m=page(venue,c,cursor)
            save(tmp,dict(rows=data,meta=m))
        else:
            x=read(tmp)
            data,m=x["rows"],x["meta"]
        sources.append(m)
        if not data:
            break
        if (up and data[0][0]<cursor) or (not up and data[-1][0]>cursor):
            raise ValueError("pagination moved backwards")
        rows.extend(x for x in data if START<=x[0]<END)
        cursor=data[-1][0]+1 if up else data[0][0]-1
        if len(data)<(500 if up else 100):
            break
    else:
        raise ValueError("page budget reached")
    rows.sort()
    if any(a[0]>=b[0] for a,b in zip(rows,rows[1:])):
        raise ValueError("duplicated rows")
    return dict(coin=c,venue=venue,kind="fund",columns=["ms","rate","premium" if up else "price"],
                rows=rows,sources=sources,start=START,end=END)


def main(dest,cache):
    dest.mkdir(exist_ok=True,parents=True)
    hl={x["name"] for x in read(CAPTURE/"atlas"/"hl_perps.json.gz")["rows"][0]["universe"]}
    dy=set(read(CAPTURE/"atlas"/"dy_markets.json.gz")["rows"]["markets"])
    jobs=[(v,c) for c in NAMES for v in ["hl","dy"] if (v=="hl" and c in hl)
          or (v=="dy" and c in {"BTC","ETH","SOL"} and c+"-USD" in dy)]
    errors=[]
    closed=set()
    for v,c in jobs:
        if v in closed:
            continue
        p=dest/f"{v}-{c}.json.gz"
        if p.exists():
            continue
        try:
            result=collect_asset(v,c,cache)
            save(p,result)
            print(v,c,len(result["rows"]),flush=True)
        except Exception as exc:
            errors.append(dict(venue=v,coin=c,time=now(),error=repr(exc)[:200]))
            save(dest/f"gaps-{errors[0]['time']}.json",errors)
            print(errors[-1],flush=True)
            if getattr(exc,"code",0) in (401,403,418,429,451) or sum(x["venue"]==v for x in errors)>=2:
                closed.add(v)
    print("jobs",len(jobs),"closed",sorted(closed),flush=True)
    if errors:
        raise SystemExit(2)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("dest",type=Path)
    p.add_argument("--cache",type=Path,default=Path("output/dex_cache"))
    a=p.parse_args()
    main(a.dest,a.cache)
