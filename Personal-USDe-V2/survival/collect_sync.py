"""Opt-in, bounded archive collection for the preselected OHLC audit.

Public archives only. No account or platform SDK. Full gz/zip is hashed while local
and then reduced to selected public observations. Do not use as a trading book.
"""
from __future__ import annotations
from bisect import bisect_right
from collections import defaultdict, Counter
import csv
from datetime import datetime
import gzip
import hashlib
import heapq
import io
import json
import math
from pathlib import Path
import time
import tempfile
from urllib.error import HTTPError
from urllib.request import Request,build_opener
import zipfile
from lab.public import NoRedirect, asset, save, read, now, utc
from .common import START, END, DAY, HOUR, day, CAPTURE, timestamp

BOUND=320_000_000
WINDOW=300_000
DELAYS=(3000,60_000,300_000)


def ms(text):
    return round(datetime.fromisoformat(text).timestamp()*1000)


def sample(out):
    with (Path(out)/"premium_trades.csv").open(encoding="utf-8-sig") as f:
        rows=[x for x in csv.DictReader(f) if x["venue"]=="Bybit" and x["year"]=="2024"
              and x["case"]=="base"]
    if not 0<len(rows)<=40:
        raise ValueError("sample differs from registered size")
    return rows


def plan(rows):
    times=defaultdict(set)
    for x in rows:
        coin=asset(x["coin"])
        for tag in ("signal_end","opened","closed"):
            t=ms(x[tag])
            if not START<=t<END or t%HOUR:
                raise ValueError("unaligned time")
            times[(coin,day(t))].add(t)
    if len(times)>52:
        raise ValueError("scope")
    return [{"asset":coin,"day":d,"anchors":sorted(v)} for (coin,d),v in sorted(times.items())]


def urls(item,kind):
    c,d=asset(item["asset"]),item["day"]
    if day(timestamp(d))!=d:
        raise ValueError("date")
    spot=kind.endswith("spot")
    sym=c+("USDT" if spot else "USD")
    if kind.startswith("book"):
        market="spot" if spot else "inverse"
        depth=200 if spot or d>="2025-09-01" else 500
        return [f"https://quote-saver.bycsi.com/orderbook/{market}/{sym}/{d}_{sym}_ob{depth}.data.zip"]
    market="spot" if spot else "trading"
    sep="_" if spot else ""
    return [f"https://public.bybit.com/{market}/{sym}/{sym}{sep}{d}.csv.gz"]


def tape(source,item,spot):
    d=timestamp(item["day"])
    anchors=item["anchors"]
    sym=item["asset"]+("USDT" if spot else "USD")
    out=[]
    n=0
    first=last=None
    late=Counter()
    anomalies=0
    with gzip.GzipFile(fileobj=source) as z:
        rows=csv.reader(io.TextIOWrapper(z,encoding="utf-8-sig",newline=""))
        head=[x.strip().lower() for x in next(rows)]
        tcol,pcol,qcol,scol=[head.index(k) for k in ("timestamp","price","volume" if spot else "size","side")]
        rcol=head.index("rpi") if "rpi" in head else None
        for r in rows:
            n+=1
            if n>18_000_000:
                raise ValueError("row cap")
            t=int(r[tcol]) if spot else int(float(r[tcol])*1000.)
            if not d<=t<d+DAY:
                if abs(t-d)>DAY+5000:
                    raise ValueError("tape clock")
                anomalies+=1
                continue
            if not spot and r[1]!=sym:
                raise ValueError("wrong contract")
            if last is not None and t<last:
                anomalies+=1
            first=min(t,first) if first is not None else t
            last=max(t,last) if last is not None else t
            if spot:
                # All trades for five minutes, plus the next observable timestamp in that hour.
                i=bisect_right(anchors,t)-1
                if i<0 or t>=anchors[i]+HOUR:
                    continue
                if t>=anchors[i]+WINDOW:
                    if late[i]:
                        continue
                    late[i]=1
            p,q,side=float(r[pcol]),float(r[qcol]),r[scol].lower()
            special=rcol is not None and r[rcol].lower() not in ("false","0","")
            if not (math.isfinite(p*q) and min(p,q)>0 and side in ("buy","sell")):
                raise ValueError("tick values")
            out.append([t,p,q,1 if side=="buy" else -1,int(special)])
    out.sort(key=lambda z:z[0])
    return dict(fields="unix_ms,price,qty,taker +/-1,RPI",full_rows=n,first=first,last=last,
                out_of_order_or_bounds=anomalies,rows=out)


class Slate:
    def __init__(self,sym):
        self.sym=sym
        self.b={}
        self.a={}
        self.at=self.engine=self.seq=self.u=None
        self.stats=Counter()
        self.sound=False

    def update(self,msg):
        data=msg["data"]
        at=int(msg["ts"])
        if data["s"]!=self.sym or msg["type"] not in ("snapshot","delta"):
            raise ValueError("book identity or format")
        u=int(data["u"])
        seq=int(data["seq"]) if data.get("seq") is not None else None
        if msg["type"]=="snapshot":
            self.b.clear()
            self.a.clear()
            self.sound=True
            self.stats["snapshot"]+=1
        elif self.u is None or u<=self.u or (seq is not None and self.seq is not None and seq<self.seq):
            self.stats["reverse_or_no_seed"]+=1
            self.sound=False
        elif u>self.u+1:
            # Not every historical feed promises contiguity. Only an independent snapshot can re-arm.
            self.stats["jump"]+=1
            self.sound=False
        if self.at is not None and at<self.at:
            self.stats["clock_reversal"]+=1
            self.sound=False
        for name,side in (("b",self.b),("a",self.a)):
            for p,q in data[name]:
                p,q=float(p),float(q)
                if not (math.isfinite(p+q) and p>0 and q>=0):
                    raise ValueError("bad level")
                if q==0:
                    side.pop(p,None)
                else:
                    side[p]=q
        self.at=at
        self.engine=int(msg["cts"]) if msg.get("cts") else None
        self.u,self.seq=u,seq
        self.stats["events"]+=1

    def freeze(self,target):
        if not self.at or self.at>target:
            return dict(target=target,status="NO_PRIOR_FRAME")
        b=heapq.nlargest(60,self.b.items())
        a=heapq.nsmallest(60,self.a.items())
        status="OK"
        if not self.sound:
            status="UNVERIFIED_SEQUENCE"
        elif not a or not b:
            status="ONE_SIDE_MISSING"
        elif a[0][0]<=b[0][0]:
            status="CROSSED"
        elif self.engine is not None and self.engine>target:
            status="ENGINE_AHEAD"
        return dict(target=target,status=status,ts=self.at,cts=self.engine,u=self.u,seq=self.seq,
                    b=b,a=a,stats=dict(self.stats))


def book(source,item,spot):
    sym=item["asset"]+("USDT" if spot else "USD")
    requests=sorted(t+x for t in item["anchors"] for x in DELAYS)
    slate=Slate(sym)
    points=[]
    with zipfile.ZipFile(source) as archive:
        entries=archive.infolist()
        if len(entries)!=1 or entries[0].file_size>2_600_000_000 or sym not in entries[0].filename:
            raise ValueError("unexpected archive")
        with archive.open(entries[0]) as f:
            for line in f:
                if len(line)>2_000_000:
                    raise ValueError("frame limit")
                msg=json.loads(line)
                t=int(msg["ts"])
                while requests and t>requests[0]:
                    points.append(slate.freeze(requests.pop(0)))
                if not requests:
                    # Read to EOF so ZipFile checks the original CRC even after the final target.
                    while f.read(1<<20):
                        pass
                    break
                slate.update(msg)
            while requests:
                points.append(slate.freeze(requests.pop(0)))
    return dict(prefix_stats=dict(slate.stats),rows=points)

def reduce_one(kind,item,root):
    spot=kind.endswith("spot")
    url=urls(item,kind)[0]
    h=hashlib.sha256()
    with tempfile.TemporaryFile(dir=root) as f:
        opener=build_opener(NoRedirect)
        req=Request(url,headers={"User-Agent":"public-research-archive/1"})
        with opener.open(req,timeout=65) as r:
            expected=int(r.headers.get("Content-Length") or 0)
            if expected>BOUND:
                raise ValueError("per file budget")
            while True:
                chunk=r.read(1<<20)
                if not chunk:
                    break
                if f.tell()+len(chunk)>BOUND:
                    raise ValueError("per file budget")
                h.update(chunk)
                f.write(chunk)
        length=f.tell()
        if not length or (expected and expected!=length):
            raise ValueError("short archive")
        f.seek(0)
        detail=(tape if kind.startswith("tape") else book)(f,item,spot)
    return dict(kind=kind,source=url,captured=utc(now()),sha256=h.hexdigest(),nbytes=length,
                plan=item,**detail)


def path(root,item,kind):
    return root/(item["asset"]+"-"+item["day"]+"-"+kind+".json.gz")


KINDS=("tape_inverse","book_inverse","tape_spot","book_spot")


def collect(out,root,limit=220):
    root.mkdir(parents=True,exist_ok=True)
    scope=plan(sample(out))
    log=root/"plan.json"
    if log.exists() and read(log)!=scope:
        raise ValueError("plan drift")
    if not log.exists():
        save(log,scope)
    tally=Counter()
    n=0
    for k in KINDS:
        for item in scope:
            dest=path(root,item,k)
            if dest.exists():
                continue
            if n>=limit:
                print("bounded preview",n,dict(tally),flush=True)
                return
            n+=1
            try:
                result=reduce_one(k,item,root)
                tally[k]+=1
            except HTTPError as exc:
                if exc.code!=404:
                    raise
                result=dict(plan=item,kind=k,source=urls(item,k)[0],captured=utc(now()),missing="HTTP_404")
                tally["missing"]+=1
            save(dest,result)
            print(n,dest.name,len(result.get("rows",[])),result.get("missing","ok"),flush=True)
            time.sleep(1.25)
    print("processed",dict(tally),flush=True)


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("dest",type=Path)
    p.add_argument("--limit",type=int,default=220)
    a=p.parse_args()
    if not 1<=a.limit<=220 or a.dest.resolve()!=CAPTURE/"sync":
        p.error("dedicated research destination and budget only")
    collect(a.out,a.dest,a.limit)
