"""Empirical delays: compare a hypothetical cover at published asks with historical sell flow."""
from __future__ import annotations
import argparse
from bisect import bisect_left
import csv
from math import floor,isfinite
from pathlib import Path
from .common import CAPTURE,HOUR,utc,read,atlas,metrics,artifact,export_csv
from .collect_l2 import DATES,MIN,timeline
from .collect_pair_minutes import DAYS

PATH=CAPTURE/"fills"
DELAYS=(0,100,500,1000,5000,15000,30000,60000,180000,300000)


def sweep(levels,qty,unit,step=1.,retain=1.,skip=0):
    """Input sizes in contracts, return fill quantity in base, no fills beyond visible levels."""
    if (not 0<=retain<=1 or min(qty,unit,step)<=0 or skip<0
        or abs(round(qty/step)-qty/step)>1.e-7):
        raise ValueError("invalid sizes")
    sold=paid=0.
    n=0
    last=None
    for i,(p,z) in enumerate(levels):
        if p<=0 or z<=0 or not isfinite(p+z) or last is not None and p<=last:
            raise ValueError("unsorted or invalid asks")
        last=p
        if i<skip:
            continue
        amount=min(qty-sold,step*floor(z*unit*retain/step+1.e-9))
        if amount>0.:
            sold+=amount
            paid+=amount*p
            n=i+1
        if qty-sold<=1.e-8:
            break
    return dict(filled=sold,full=sold>=qty-1.e-8,vwap=paid/sold if sold else None,levels=n,
                cost_bp=10000*(paid/(sold*levels[0][0])-1) if sold else None)


def tape(data):
    if (len(data)<2 or any(x[1]+1!=y[1] for x,y in zip(data,data[1:]))
        or any(x[4] not in (1,2) or min(x[2],x[3])<=0 for x in data)):
        raise ValueError("missing Gate tape")
    sales=sorted((x for x in data if x[4]==1),key=lambda x:(x[0],x[1]))
    return [x[0] for x in sales],sales


def flow(index,ts,qty,fraction,horizon=60):
    """Time until this share of observed sell prints would cover the quantity. No queue model."""
    if not 0<fraction<=1 or qty<=0 or not 0<horizon<=60:
        raise ValueError("invalid participation")
    times,rows=index
    start=ts*1000
    cursor=bisect_left(times,start)
    size=value=0.
    first=last=None
    while cursor<len(rows):
        at,_,p,z,_=rows[cursor]
        if at>=start+horizon*1000000:
            break
        delta=(at-start)/1000.
        if first is None:
            first=delta
        last=delta
        part=min(qty-size,z*fraction)
        size+=part
        value+=part*p
        cursor+=1
        if qty-size<=1.e-8:
            break
    ok=size>=qty-1.e-8
    return dict(complete=ok,sale_ts=last if ok else None,first_sell_ms=first,filled=size,
                price=value/size if size else None)


def checked(book,t):
    rows=book["kept"]
    if [r[0] for r in rows]!=timeline(t):
        raise ValueError("book timeline mismatch")
    for ts,stamp,a,b,na,nb in rows:
        if (stamp>ts or len(a)!=40 or len(b)!=10 or na<40 or nb<10 or
            b[0][0]>=a[0][0] or not all(a[i][0]<a[i+1][0] for i in range(39))
            or not all(b[i][0]>b[i+1][0] for i in range(9))):
            raise ValueError("unusable depth")
    return {ts:(ts-stamp,a,b) for ts,stamp,a,b,_,_ in rows}


def scan(c,q,first,capital,unit,step,books,index):
    anchor=DATES[c]
    series=[]
    delays=[]
    frictions=[]
    link=[]
    for tag,qty in (("reduce",first),("all",q)):
        for when,(age,a,b) in books.items():
            if age>500:
                continue
            full=sweep(a,qty,unit,step)
            row=dict(coin=c,scope=tag,qty=qty,t=utc(when),elapsed_ms=when-anchor,age=age,
                     ask=a[0][0],bid=b[0][0],spread_bp=1.e4*(a[0][0]/b[0][0]-1),
                     displayed_full=full["full"],impact_bp=full["cost_bp"] if full["full"] else None)
            for label,ret,s in (("r10",.1,0),("r01",.01,0),("skip5",1.,5),("skip10",1.,10)):
                val=sweep(a,qty,unit,step,ret,s)
                row[label+"_full"]=val["full"]
                row[label+"_bp"]=val["cost_bp"] if val["full"] else None
            series.append(row)
        for lag in (0,HOUR):
            start=anchor+lag
            for delay in DELAYS:
                at=start+delay
                age,asks,bids=books[at]
                if age>500:
                    continue
                result=sweep(asks,qty,unit,step)
                for part in (.01,.10,1.):
                    sale=flow(index,at,qty,part)
                    pair=sale["complete"] and result["full"]
                    marginal=qty*(sale["price"]*(1-.0015)-result["vwap"]*(1+.0006)) if pair else None
                    r=dict(coin=c,scope=tag,qty=qty,lag_minutes=lag//MIN,ms=delay,t=utc(at),
                         lag_book_ms=age,participation=part,ask=asks[0][0],cover=result["vwap"],
                         impact_bp=result["cost_bp"],cover_full=result["full"],spot_ms=sale["sale_ts"],
                         first_sell_ms=sale["first_sell_ms"],spot_done=sale["complete"],spot_qty=sale["filled"],
                         spot_avg=sale["price"],matched=pair,reversal_value=marginal,
                         cash_bp=10000*marginal/capital if pair else None)
                    delays.append(r)
                if delay==0:
                    for ret,skip in ((1.,0),(.5,0),(.1,0),(.01,0),(0.,0),(1.,5),(1.,10)):
                        v=sweep(asks,qty,unit,step,ret,skip)
                        frictions.append(dict(coin=c,scope=tag,lag_minutes=lag//MIN,qty=qty,
                                           retained=ret,skip=skip,**v))
            for part in (.01,.1,1.):
                segment=[x for x in delays if x["scope"]==tag and x["lag_minutes"]==lag//MIN
                         and x["participation"]==part]
                link.append(dict(coin=c,scope=tag,lag_minutes=lag//MIN,participation=part,n=len(segment),
                            full=sum(x["matched"] for x in segment),
                            cash_bp=metrics(x["cash_bp"] for x in segment),
                            ms=metrics(x["spot_ms"] for x in segment)))
    return series,delays,frictions,link

def build(out):
    with (out/"trim_cases.csv").open(encoding="utf-8-sig",newline="") as f:
        base={x["coin"]:x for x in csv.DictReader(f) if x["start"]==DAYS.get(x["coin"])
              and x["variant"]=="partial" and float(x["target"])==100.}
    with (out/"trim_actions.csv").open(encoding="utf-8-sig",newline="") as f:
        actions=[x for x in csv.DictReader(f) if x["start"]==DAYS.get(x["coin"])
                 and x["variant"]=="partial" and float(x["target"])==100.]
    instruments={x["instId"]:x for x in atlas("ok_swapspec")["data"]}
    profiles=[]
    series=[]
    delays=[]
    haircuts=[]
    summary=[]
    for c,t in DATES.items():
        inst=instruments[c+"-USDT-SWAP"]
        q=float(base[c]["qty"])
        unit=float(inst["ctVal"])*float(inst["ctMult"])
        step=unit*float(inst["lotSz"])
        act=next(x for x in actions if x["coin"]==c)
        if act["decision_close"]!=utc(t) or act["open_at"]!=utc(t+HOUR):
            raise ValueError("decision clock differs")
        first=step*round(q*float(act["fraction_sold"])/step)
        depth=read(PATH/(c+"-400.json.gz"))
        trades=read(PATH/(c+"-deals.json.gz"))
        books=checked(depth,t)
        a,b,d,l=scan(c,q,first,float(base[c]["capital"]),unit,step,books,tape(trades["rows"]))
        series.extend(a)
        delays.extend(b)
        haircuts.extend(d)
        summary.extend(l)
        for tag in ("all","reduce"):
            rows=[x for x in a if x["scope"]==tag]
            profiles.append(dict(coin=c,scope=tag,qty=rows[0]["qty"],raw_lines=depth["records_read"],
                resets=depth["snapshots"],raw_prints=len(trades["rows"]),book_count=len(books),
                usable=len(rows),max_age=max(x["age"] for x in rows),
                spread=metrics(x["spread_bp"] for x in rows),
                full=sum(x["displayed_full"] for x in rows),
                impact=metrics(x["impact_bp"] for x in rows),
                retain10=metrics(x["r10_bp"] for x in rows),
                retain1=metrics(x["r01_bp"] for x in rows),
                skip5=metrics(x["skip5_bp"] for x in rows),skip10=metrics(x["skip10_bp"] for x in rows)))
    export_csv(out/"l2_sweeps.csv",series)
    export_csv(out/"l2_haircut.csv",haircuts)
    export_csv(out/"l2_two_leg.csv",delays)
    return artifact(out,"delay",dict(profiles=profiles,summary=summary,
       at_signal=[x for x in delays if x["scope"]=="reduce" and x["ms"]==0],
       limits="Selected first triggers. Reversal cash only, no entry or carry. Published depth and sell flow are separate proxies."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    z=build(p.parse_args().out)
    for x in z["profiles"]:
        print(x["coin"],x["scope"],x["qty"],x["usable"],x["full"],x["impact"]["high"])
