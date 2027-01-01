"""Use only actual spot trade seconds, aligned to previously audited 1m OHLC and turnover."""
from __future__ import annotations
from collections import Counter
import argparse
import csv
from dataclasses import dataclass
from decimal import Decimal as D
from math import isclose
from pathlib import Path
import re
from .collect_unwind_seconds import HERE,PILOT,query,file,jobs
from .common import CAPTURE,DAY,timestamp,read,metrics,export_csv,artifact,utc
from .needle import archive
from .unwind_loss import dollars,MARGINS,FACE

DELAYS=(0,1,5,15,30,60,300,900)
WINDOWS=(1,5)
SHARES=(0.,.01)
CENT=D(".00000001")


@dataclass(frozen=True,slots=True)
class Second:
    t:int
    o:D
    h:D
    l:D
    c:D
    amount:D
    notional:D
    count:int
    buy_base:D
    buy_quote:D

    @property
    def sellers(self):
        return self.amount-self.buy_base,self.notional-self.buy_quote


def decode(z,when):
    if len(z)!=12 or z[0]!=when or z[6]!=when+999 or type(z[8]) is not int or z[8]<0:
        raise ValueError("second identity")
    a=Second(when,*map(D,z[1:6]),D(z[7]),z[8],D(z[9]),D(z[10]))
    if (not 0<a.l<=min(a.o,a.c)<=max(a.o,a.c)<=a.h or
            not 0<=a.buy_base<=a.amount or not 0<=a.buy_quote<=a.notional):
        raise ValueError("range or amount")
    if (a.count==0)!=(a.amount==0):
        raise ValueError("print count inconsistent")
    for q,v in ((a.amount,a.notional),(a.buy_base,a.buy_quote),a.sellers):
        epsilon=(1+a.count)*CENT
        if v<q*a.l-epsilon or v>q*a.h+epsilon or (q==0 and v!=0):
            raise ValueError("turnover mismatch")
    return a


def match(minute,rows):
    """Exclude carried prices in seconds without prints from the reconstructed OHLC."""
    if len(rows)!=60 or minute is None:
        return False
    printed=[r for r in rows if r.count>0]
    if sum(r.count for r in rows)!=minute.count or not isclose(
            float(sum(r.notional for r in rows)),minute.volume,abs_tol=.000001,rel_tol=1.e-9):
        return False
    if not printed:
        return minute.volume==0 and minute.count==0
    o,h,l,c=printed[0].o,max(x.h for x in printed),min(x.l for x in printed),printed[-1].c
    return tuple(map(float,(o,h,l,c)))==(minute.o,minute.h,minute.l,minute.c)


def page(s,t):
    data=read(file(s,t))
    target,n=query(s,t)
    info=dict(symbol=s,when=utc(t),expected=n,returned=len(data["rows"]),
            status=data["status"],url=data["url"],sha256=data["sha256"],read_at=utc(data["received_ms"]))
    if ((data["symbol"],data["start"],data["url"],data["requested_s"])!=(s,t,target,n) or
             data["from_ms"]>data["received_ms"] or not re.fullmatch("[0-9a-f]{64}",data["sha256"])):
        raise ValueError("unverified request")
    if data["status"]=="UNKNOWN_SYMBOL" and data["http"]==400 and not data["rows"]:
        return info,None
    if data["status"]=="SHORT_PAGE" and data["http"]==200 and len(data["rows"])<n:
        return info,None
    if data["status"]!="COMPLETE" or data["http"]!=200 or len(data["rows"])!=n:
        raise ValueError("archive status")
    rows=[decode(z,t+j*1000) for j,z in enumerate(data["rows"])]
    prior,_=archive(CAPTURE/"needle",s,t-t%DAY,"spot",True)
    first=t%DAY//60000
    minutes=n//60
    accepted=[match(prior.get(first+i),rows[i*60:(i+1)*60]) for i in range(minutes)]
    info.update(matched=sum(accepted),minutes=minutes,no_trade_seconds=sum(x.count==0 for x in rows),
                without_sellers=sum(x.sellers[0]==0 for x in rows))
    if not all(accepted):
        info.update(status="BAR_MISMATCH",failed=[i for i,y in enumerate(accepted) if not y])
        return info,None
    return info,rows


def execution(rows,start,n):
    batch=rows[start:start+n]
    if len(batch)!=n:
        return "END_OF_DAY",None
    q=sum(x.sellers[0] for x in batch)
    v=sum(x.sellers[1] for x in batch)
    if q<=0 or v<=0:
        return "NO_SELLERS",None
    return "PRINTS",dict(price=float(v/q),amount=float(q),notional=float(v),
                 seconds_with_sales=sum(x.sellers[0]>0 for x in batch))


def comparison(rows,s,f,p,delay,width):
    if rows is None:
        return dict(status="PAGE_GAP")
    a,base=execution(rows,60,width)
    b,after=execution(rows,60+delay,width)
    if a!="PRINTS" or b!="PRINTS":
        return dict(status="END_OF_DAY" if "END_OF_DAY" in (a,b) else "NO_SELLERS")
    r0=dollars(s,f,p,base["price"])
    r=dollars(s,f,p,after["price"])
    size=min(base["amount"],after["amount"])*f*.01
    return dict(status="PRINTS",base_price=base["price"],later_price=after["price"],
                base_notional=base["notional"],later_notional=after["notional"],
                base_seconds=base["seconds_with_sales"],later_seconds=after["seconds_with_sales"],
                max_face_at_one_percent=size,room=size>=FACE,
                initial_result=r0,later_result=r,delay_impact=r-r0)


def describe(rows):
    result=[]
    for p in MARGINS:
        for w in WINDOWS:
            for d in DELAYS:
                a=[x for x in rows if x["margin"]==p and x["width"]==w and x["delay"]==d]
                for scope in ("sales","room"):
                    q=[x for x in a if x["status"]=="PRINTS" and (scope=="sales" or x["room"])]
                    worst=min(q,key=lambda x:x["delay_impact"],default={})
                    result.append(dict(margin=p,width=w,delay=d,scope=scope,hit=len(a),
                        stages=dict(Counter(x["status"] for x in a)),matched=len(q),
                        distinct=len({x["symbol"] for x in q}),worse=sum(x["delay_impact"]<0 for x in q),
                        worse10=sum(x["delay_impact"]<=-.10 for x in q),
                        start=metrics(x["initial_result"] for x in q),delayed=metrics(x["later_result"] for x in q),
                        change=metrics(x["delay_impact"] for x in q),
                        face_capacity=metrics(x["max_face_at_one_percent"] for x in q),
                        low_symbol=worst.get("symbol"),low_time=worst.get("time")))
    return result


def paths(rows,s,f,p):
    if not rows or len(rows)<120:
        return None
    _,base=execution(rows,60,1)
    if not base:
        return None
    one=[(k,execution(rows,60+k,1)[1]) for k in range(60)]
    prices=[(k,z["price"]) for k,z in one if z]
    loc,low=min(prices,key=lambda x:x[1])
    return dict(low=low,when=loc,valid_seconds=len(prices),drop=low/base["price"]-1,
        low_impact=dollars(s,f,p,low)-dollars(s,f,p,base["price"]))

def event_clock():
    """Bitget's notice as an external clock only. No identity of mark-price series across venues."""
    _,rows=page(*PILOT)
    if rows is None:
        raise ValueError("case not matched")
    series=[]
    for j,r in enumerate(rows):
        base,quote=r.sellers
        series.append(dict(utc=utc(r.t),offset=j-37,trades=r.count,quote=float(r.notional),
                   open=float(r.o) if r.count else None,low=float(r.l) if r.count else None,
                   high=float(r.h) if r.count else None,close=float(r.c) if r.count else None,
                   seller_base=float(base),seller_quote=float(quote),
                   seller_price=float(quote/base) if base else None))
    return series


def build(out):
    keys=jobs(out)
    if len(list(HERE.glob("*.json.gz")))!=len(keys):
        raise ValueError("unexpected coverage")
    with (out/"unwind_loss_hits.csv").open(encoding="utf-8-sig",newline="") as f:
        events=[x for x in csv.DictReader(f) if x["crossed"]=="True"]
    sources=[]
    table=[]
    troughs=[]
    for symbol,t in keys:
        info,rows=page(symbol,t)
        sources.append(info)
        selected=[x for x in events if x["symbol"]==symbol and x["utc"]==utc(t)]
        for h in selected:
            s,f,p=[float(h[k]) for k in ("spot_prior","future_prior","margin")]
            key=dict(symbol=symbol,time=h["utc"],margin=p)
            for width in WINDOWS:
                for d in DELAYS:
                    r=comparison(rows,s,f,p,d,width)
                    table.append(dict(**key,delay=d,width=width,**r))
            path=paths(rows,s,f,p)
            if path:
                troughs.append(dict(**key,**path))
    if len(table)!=len(events)*len(DELAYS)*len(WINDOWS):
        raise ValueError("lost event")
    results=describe(table)
    profile=[]
    for p in MARGINS:
        q=[x for x in troughs if x["margin"]==p]
        profile.append(dict(margin=p,low_impact=metrics(x["low_impact"] for x in q),
            drop=metrics(x["drop"] for x in q),all60=sum(x["valid_seconds"]==60 for x in q),
            worst=min(q,key=lambda x:x["low_impact"],default=None)))
    for tag,data in (("sources",sources),("timing",table),("table",results),
                     ("within",troughs),("tut",event_clock())):
        export_csv(out/("unwind_seconds_"+tag+".csv"),data)
    return artifact(out,"unwind_seconds",dict(distinct=len(keys),hits=len(events),table=results,
            summary=profile,coverage=dict(Counter(r["status"] for r in sources)),
            matched_minutes=sum(r.get("matched",0) for r in sources),
            tested_minutes=sum(r.get("minutes",0) for r in sources),
            no_trades=sum(r.get("no_trade_seconds",0) for r in sources),
            seconds=sum(r["returned"] for r in sources if r["status"]=="COMPLETE"),
            note="All per-response counts before deduplication of overlaps. No inference of fills or liquidation. "
                 "Opening proxy is seller VWAP of actual matched seconds following stress minute."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    a=build(p.parse_args().out)
    print(a["coverage"],a["matched_minutes"],a["tested_minutes"],a["seconds"])
