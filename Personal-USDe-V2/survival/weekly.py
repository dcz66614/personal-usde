"""Monday-to-Monday sUSDe outcomes. Separate calendar from the monthly tests."""
from __future__ import annotations
import argparse
from pathlib import Path
from .common import (CAPTURE,DAY,START,END,read,timestamp,day,metrics,corr,
                     accrue,ann,export_csv,artifact)
from .macro import context,full_mean

WEEK=DAY*7
MONDAY=timestamp("2024-03-04")
SPANS=(1,4,13,26,52)


def join(ctx,root=CAPTURE/"weekly"):
    anchors=dict(ctx["a"])
    for p in sorted(root.glob("*.json.gz")):
        x=read(p)
        t=timestamp(x["date"])
        if t in anchors or t<MONDAY or t>=END or (t-MONDAY)%WEEK or abs(x["timestamp"]*1000-t)>90000:
            raise ValueError("inconsistent Monday anchor")
        if not 0<int(x["rate"])<5*10**18:
            raise ValueError("invalid sUSDe conversion")
        anchors[t]=dict(rate=int(x["rate"])/1e18,ts=x["timestamp"],block=x["block"])
    used={t:anchors[t] for t in range(MONDAY,END,WEEK) if t in anchors}
    bs=[x["block"] for x in used.values()]
    if bs!=sorted(set(bs)):
        raise ValueError("blocks not strictly increasing")
    return used


def span_return(x,y):
    if y["ts"]<=x["ts"] or not x["rate"]>0 or not y["rate"]>0:
        raise ValueError("nonpositive rate or duration")
    growth=y["rate"]/x["rate"]
    return growth-1,ann(growth,(y["ts"]-x["ts"])/86400)


def drawdown(prices,t,n=56):
    a=[prices[t-i*DAY] for i in range(n+1)]
    if min(a)<=0:
        raise ValueError("price")
    return a[0]/max(a)-1


def rolling(q,observed):
    values=[]
    for h in SPANS:
        for i,t in enumerate(range(MONDAY,END-WEEK*h,WEEK)):
            u=t+WEEK*h
            if t not in observed or u not in observed:
                continue
            profit,apy=span_return(observed[t],observed[u])
            cash=accrue(q["rates"],t,u)
            gs=accrue(q["rates_alt"],t,u)
            btc0=drawdown(q["prices"],t)
            change=q["prices"][u]/q["prices"][t]-1
            def funding(a,b):
                z=[full_mean(q["funds"]["Bybit_"+c],a,b) for c in ("BTC","ETH")]
                return sum(z)*365/2 if None not in z else None
            f0=funding(t-WEEK,t)
            f1=funding(t,u)
            room=profit-cash
            values.append(dict(weeks=h,offset=i%h,start=day(t),end_exclusive=day(u),
                  start_draw=btc0,down20=btc0<=-.20+1e-12,btc=change,holder=profit,annual=apy,benchmark=cash,
                  bill_annual=ann(1+cash,7*h),gs=gs,excess=room,all_in_room_bp=room*10000,
                  prior_carry=f0,concurrent=f1))
    return values


def run_below(rows):
    ordered=sorted(rows,key=lambda r:r["start"])
    worst=n=0
    prior=None
    begin=first=last=None
    for x in ordered:
        if x["excess"]>=0 or prior is None or timestamp(x["start"])-prior!=WEEK:
            n=0
        if x["excess"]<0:
            if n==0:
                begin=x["start"]
            n+=1
        if n>worst:
            worst=n
            first=begin
            last=x["start"]
        prior=timestamp(x["start"])
    return dict(n=worst,first=first,last_start=last)


def aggregate(weekly,h,filter_name="all"):
    rows=[x for x in weekly if x["weeks"]==h and (
        filter_name=="all" or filter_name=="draw20" and x["down20"] or
        filter_name=="other" and not x["down20"] or x["start"].startswith(filter_name))]
    def assoc(k):
        return corr([x["annual"] for x in rows],[x[k] for x in rows])
    return dict(weeks=h,cohort=filter_name,observed=len(rows),
        below=sum(x["excess"]<0 for x in rows),below_gs=sum(x["holder"]<x["gs"] for x in rows),
        reaches13=sum(x["annual"]>=.13 for x in rows),
        below_friction10=sum(x["excess"]<.001 for x in rows),
        streak=run_below(rows),apy=metrics(x["annual"] for x in rows),
        excess_bp=metrics(x["all_in_room_bp"] for x in rows),
        worst=min(rows,key=lambda r:r["excess"],default=None),prior_corr=assoc("prior_carry"),
        concurrent_corr=assoc("concurrent"),btc_corr=assoc("btc"))


def build(out):
    ctx=context()
    observed=join(ctx)
    missing=[day(t) for t in range(MONDAY,END,WEEK) if t not in observed]
    if missing:
        raise ValueError("missing Monday data: "+str(len(missing)))
    events=rolling(ctx,observed)
    summary=[aggregate(events,h,f) for h in SPANS for f in ("all","other","draw20","2024","2025","2026")]
    disjoint=[]
    for h in SPANS:
        for j in range(h):
            s=aggregate([r for r in events if r["offset"]==j],h)
            disjoint.append(dict(weeks=h,offset=j,observed=s["observed"],below=s["below"],reaches13=s["reaches13"]))
    export_csv(out/"week_anchors.csv",[dict(date=day(t),**x) for t,x in observed.items()])
    export_csv(out/"weeks.csv",events)
    export_csv(out/"week_summary.csv",summary)
    export_csv(out/"week_disjoint.csv",disjoint)
    return artifact(out,"weekly",dict(anchors=len(observed),missing=missing,summary=summary,
               note="Rows overlap across starting weeks. No costs in raw rates, no cooldown or depeg pass-through."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    for x in build(p.parse_args().out)["summary"]:
        if x["cohort"] in ("all","draw20"):
            print(x["cohort"],x["weeks"],x["below"],x["observed"],x["streak"]["n"],x["excess_bp"]["low"])
