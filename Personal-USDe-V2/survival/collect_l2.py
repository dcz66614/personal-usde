"""Two selected post-mortems. Public L2 prefix only, no tar file extraction to disk."""
from __future__ import annotations
import argparse
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import tarfile
from urllib.parse import urlencode
from urllib.request import build_opener,Request
from .collect_atlas import NoRedirect,URLS,fetch,now
from .collect_okarchive import PATH
from .collect_gate_archive import address
from .common import DAY,HOUR,utc,day,read,save,timestamp

DATES={"LAB":timestamp("2026-05-02")+4*HOUR,"BEAT":timestamp("2026-06-04")+19*HOUR}
PREFIX="https://static.okx.com/cdn/okx/match/orderbook/L2/400lv/daily/"
MIN=60000


def timeline(t):
    stamps=set(range(t-MIN,t+HOUR+6*MIN+1,10000))
    for when in [t,t+HOUR]:
        stamps.update(range(when-5000,when+MIN+1,100))
        stamps.update(range(when+MIN,when+5*MIN+1,1000))
    return sorted(stamps)


def fileinfo(c,anchor=None):
    t=(DATES[c] if anchor is None else anchor)//DAY*DAY
    key="liquidity_"+c
    URLS[key]=PATH+"?"+urlencode(dict(module=4,instType="SWAP",instFamilyList=c+"-USDT",
                                     dateAggrType="daily",begin=t,end=t))
    data=fetch(key)
    [[z]]=[x["details"] for x in data["rows"]["data"]]
    info,=z["groupDetails"]
    name=f"{c}-USDT-SWAP-L2orderbook-400lv-{day(t)}"
    expected=PREFIX+day(t).replace("-","")+"/"+name+".tar.gz"
    if not (info["url"]==expected and int(info["dateTs"])==t and
            0<float(info["sizeMB"])<=780. and info["filename"]==name+".tar.gz"):
        raise ValueError("wrong archive")
    return data,expected,name+".data"


def adjust(book,rows):
    for item in rows:
        p=float(item[0])
        z=float(item[1])
        if not p>0 or z<0 or not math.isfinite(p+z):
            raise ValueError("price or size")
        if z==0:
            book.pop(p,None)
        else:
            book[p]=z


def sample(f,c,times,anchor=None,bid_levels=10):
    start=(DATES[c] if anchor is None else anchor)//DAY*DAY
    bids={}
    asks={}
    counter=snap=0
    series=[]
    prev=None
    digest=hashlib.sha256()
    maxspan=0
    contract=c+"-USDT-SWAP"
    for line in f:
        counter+=1
        if len(line)>200000 or counter>11000000:
            raise ValueError("bad rows")
        digest.update(line)
        x=json.loads(line)
        t=int(x["ts"])
        if (x["instId"]!=contract or not start<=t<start+DAY or (prev and t<prev)
            or x["action"] not in ("update","snapshot")):
            raise ValueError("tick identity or clock")
        if prev:
            maxspan=max(maxspan,t-prev)
        # The last published book at or before the requested time is used.
        while len(series)<len(times) and times[len(series)]<t:
            if not asks or not bids:
                raise ValueError("no book")
            a=sorted(asks.items())
            b=sorted(bids.items(),reverse=True)
            series.append([times[len(series)],prev,a[:40],b[:bid_levels],len(a),len(b)])
        if len(series)==len(times):
            break
        if x["action"]=="snapshot":
            snap+=1
            asks.clear()
            bids.clear()
        if snap==0:
            raise ValueError("begin at full depth")
        adjust(bids,x["bids"])
        adjust(asks,x["asks"])
        if len(asks)>1600 or len(bids)>1600:
            raise ValueError("retention drift")
        prev=t
        if counter%1000000==0:
            print(c,counter,utc(t),len(asks),len(bids),flush=True)
    if not series or len(series)!=len(times):
        raise ValueError("incomplete requested clocks")
    return dict(kept=series,records_read=counter,snapshots=snap,first_unused=t,
                largest_interval_ms=maxspan,sha256_uncompressed_prefix=digest.hexdigest())


def read_book(c,path,*,anchor=None,clocks=None,bid_levels=10):
    data,url,member=fileinfo(c,anchor)
    print(c,"book",url,flush=True)
    start=now()
    with build_opener(NoRedirect).open(Request(url),timeout=120) as response:
        if response.status!=200:
            raise ValueError("HTTP partial")
        with tarfile.open(mode="r|gz",fileobj=response,bufsize=1<<17) as archive:
            part=archive.next()
            if (part is None or not part.isfile() or part.name!=member or
                    not 0<part.size<=15500000000):
                raise ValueError("invalid member")
            with archive.extractfile(part) as f:
                result=sample(f,c,timeline(DATES[c]) if clocks is None else clocks,anchor,bid_levels)
    save(path,dict(index=data,start=start,end=now(),url=url,member=member,**result))
    print(c,"book snapshots",len(result["kept"]),"prefix lines",result["records_read"],flush=True)


def read_prints(c,cache,path):
    t=DATES[c]
    m=day(t).replace("-","")[:6]
    url=address(c,m)
    src=cache/url.split("/")[-1]
    meta=read(src.with_suffix(".json"))
    with src.open("rb") as f:
        if meta["url"]!=url or hashlib.file_digest(f,"sha256").hexdigest()!=meta["sha256"]:
            raise ValueError("unverified prints")
    rows=[]
    with gzip.open(src,"rb") as f:
        for line in f:
            ts,i,p,qty,s=line.strip().split(b",")
            us=round(float(ts)*1e6)
            if (t-2*MIN)*1000<=us<(t+HOUR+8*MIN)*1000:
                rows.append([us,int(i),float(p),float(qty),int(s)])
    if len(rows)<2 or any(y[1]!=x[1]+1 for x,y in zip(rows,rows[1:])):
        raise ValueError("missing prints")
    save(path,dict(meta=meta,rows=rows))
    print(c,"prints",len(rows),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("gate_cache",type=Path)
    args=p.parse_args()
    for coin in DATES:
        prints=args.out/(coin+"-deals.json.gz")
        depth=args.out/(coin+"-400.json.gz")
        if not prints.exists():
            read_prints(coin,args.gate_cache,prints)
        if not depth.exists():
            read_book(coin,depth)
