"""Public Bybit L1 tape integrity, separate receipt, publish and match clocks."""
from __future__ import annotations
from bisect import bisect_left,bisect_right
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal as D
import csv
import gzip
from hashlib import sha256
from .common import read,utc,metrics
from .collect_queue import PART,TICKERS,SOURCES,HEADER


@dataclass(frozen=True,slots=True)
class Quote:
    pub:int
    change:int
    bid:D
    bq:D
    ask:D
    aq:D


@dataclass(frozen=True,slots=True)
class Trade:
    pub:int
    match:int
    price:D
    qty:D
    sells:bool


class Tape:
    def __init__(self,quotes,prints):
        self.books=sorted(quotes,key=lambda v:v.pub)
        self.times=[v.pub for v in self.books]
        self.trades=sorted(prints,key=lambda v:v.match)
        self.clock=[v.match for v in self.trades]

    def at(self,t,age=3000):
        i=bisect_left(self.times,t)-1
        if i<0:
            return None
        q=self.books[i]
        if q.change<=0 or not 0<=t-q.change<=age or not 0<t-q.pub<=age:
            return None
        if not 0<q.bid<q.ask or min(q.bq,q.aq)<=0:
            return None
        return q

    def between(self,begin,end):
        return self.trades[bisect_right(self.clock,begin):bisect_left(self.clock,end)]


def decode(rows,k,part,group):
    totals=Counter()
    seen=set()
    quotes,prints=[],[]
    prev=None
    lag,age=[],[]
    for row in rows:
        if len(row)!=len(HEADER) or row[4]!=k:
            raise ValueError("ticker or column conflict")
        t,p,c,tag,_,seq,u,b,q,a,n,bt,rpi=row
        t,p,c=int(t),int(p),int(c)
        if abs(p-t)>30000 or c>p+500 or c<0:
            raise ValueError("clock conflict")
        lag.append(t-p)
        if tag=="T":
            if not u or u in seen:
                raise ValueError("duplicate public tape trade")
            seen.add(u)
            if c==0 or str(bt)!="0" or str(rpi)!="0":
                totals["filtered"]+=1
                continue
            if a not in ("Sell","Buy") or min(D(b),D(q))<=0:
                raise ValueError("trade")
            prints.append(Trade(max(p,c),c,D(b),D(q),a=="Sell"))
            continue
        if tag!="Q" or not seq or not u:
            raise ValueError("row")
        b,q,a,n=(D(x or "0") for x in (b,q,a,n))
        change=c
        if prev:
            pu,pseq,last=prev
            if int(seq)<int(pseq) or (int(u)<int(pu) and int(u)!=1):
                totals["regressed"]+=1
            if u==pu:
                totals["repeat"]+=1
                if (last.bid,last.bq,last.ask,last.aq)!=(b,q,a,n):
                    raise ValueError("conflicting same update")
                # A periodic republication cannot restart the quote age.
                change=min(c,last.change)
        if not c or not 0<b<a or min(q,n)<=0:
            totals["unusable"]+=1
        if c:
            age.append(p-change)
        obj=Quote(max(p,c),change,b,q,a,n)
        quotes.append(obj)
        prev=(u,seq,obj)
    tape=Tape(quotes,prints)
    result=dict(part=part,market=group,symbol=k,books=len(quotes),prints=len(prints),
                filtered=totals["filtered"],repeated=totals["repeat"],regressed=totals["regressed"],
                unusable=totals["unusable"],recv_minus_pub=metrics(lag),published_age=metrics(age))
    return tape,result


def verify(folder):
    meta=read(folder/"index.json")
    if meta["endpoints"]!=SOURCES or meta["subjects"]!={k:list(v) for k,v in TICKERS.items()}:
        raise ValueError("wrong sample")
    if meta["finished"]+100<metadata_end(meta):
        raise ValueError("incomplete tape")
    n=(meta["until"]-meta["begin"]+PART-1)//PART
    expected={f"{k}-{i:03}.csv.gz" for k in TICKERS for i in range(n)}
    if set(meta["archives"])!=expected or {a.name for a in folder.glob("*.csv.gz")}!=expected:
        raise ValueError("part inventory")
    for name,row in meta["archives"].items():
        f=folder/name
        if f.stat().st_size!=row["bytes"] or sha256(f.read_bytes()).hexdigest()!=row["sha256"]:
            raise ValueError("checksum mismatch")
    return meta,n


def metadata_end(meta):
    a,b=meta["begin"],meta["until"]
    if not 15000<=b-a<=7200000:
        raise ValueError("duration")
    return b


def clocks(meta,i,n):
    a=meta["begin"]+i*PART
    b=min(a+PART,meta["until"])
    # Omit edges of each independently encoded part. No carry across file boundaries.
    grid=5000
    stamps=set(range(((a+10000+grid-1)//grid)*grid,b-10000,grid))
    for k in TICKERS:
        # No trading trial spans a possible reconnect, even if both quotes look fresh.
        spans=[]
        ack=None
        for x in meta["events"]:
            if x["group"]!=k:
                continue
            if x["state"]=="ACK":
                ack=x["t"]
            elif ack is not None:
                spans.append((ack+5000,x["t"]-5000))
                ack=None
        stamps={t for t in stamps if any(s<=t<=e for s,e in spans)}
    return sorted(stamps)


def chunks(folder):
    meta,n=verify(folder)
    counts=Counter()
    for i in range(n):
        tapes={}
        evidence=[]
        for k,syms in TICKERS.items():
            batches={s:[] for s in syms}
            fname=folder/f"{k}-{i:03}.csv.gz"
            with gzip.open(fname,"rt",encoding="utf-8",newline="") as f:
                lines=csv.reader(f)
                if tuple(next(lines))!=HEADER:
                    raise ValueError("schema")
                for row in lines:
                    s=row[4]
                    counts[f"{k}:{s}:{row[3]}"]+=1
                    batches[s].append(row)
            for s in sorted(syms):
                line,stats=decode(batches.pop(s),s,i,k)
                evidence.append(stats)
                tapes[k,s]=line
        stamps=clocks(meta,i,n)
        yield tapes,evidence,stamps
    if dict(counts)!=meta["public_rows"]:
        raise ValueError("row counts")
