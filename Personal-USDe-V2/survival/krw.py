"""T47. KRW entry clocks, paired daily extremes, opportunity cost of a prior-activity screen.

These are comparisons of historical code labels. Current membership is disclosed
and missing currencies are not inferred to have been unavailable in the past.
"""
from __future__ import annotations
from collections import Counter,defaultdict
from pathlib import Path
from functools import lru_cache
import argparse
from .collect_krw import FOLDER,month,previous_month,walk,symbols,decode,MINUTE
from .common import CAPTURE,START,END,DAY,read,day,utc,metrics,export_csv,artifact
from .panel import MAJORS,N,load_asset,point
from .needle import BARRIERS


@lru_cache(maxsize=1200)
def past(t):
    return previous_month(t)


def label(hist,t):
    if hist is None:
        return "NO_CURRENT_CODE"
    if not hist:
        return "NO_HISTORY"
    if hist[0]<past(t) and past(t) in hist:
        return "PRIOR_CALENDAR"
    if hist[0]>=past(t):
        return "NO_FULL_MONTH"
    return "LAPSE"


def mark(c):
    x=read(CAPTURE/"binance"/"mark"/(c+"USDT.json.gz"))
    rec={a[0]:[float(v) for v in a[1:5]] for a in x["rows"]}
    if (x["symbol"]!=c+"USDT" or len(rec)!=len(x["rows"]) or x["ms"]!=DAY or
            any(t%DAY or not START<=t<END or not 0<l<=min(o,k)<=max(o,k)<=h
                for t,(o,h,l,k) in rec.items())):
        raise ValueError("daily mark")
    return rec


def high(z,t):
    if t not in z or t-DAY not in z:
        return None
    return z[t][1]/z[t-DAY][3]


def first(c,a,observed,state,z):
    row=dict(symbol=c,source=state,first_month=day(a[0]) if a else None,
              months=len(a),first_record=utc(observed) if observed is not None else None)
    if observed is None:
        return row
    t=observed-observed%DAY
    row.update(utc_day=day(t),event_max=high(z,t),prior_14=high(z,t-14*DAY),
               prior_28=high(z,t-28*DAY),previous=high(z,t-DAY),
               next=high(z,t+DAY))
    return row


def study(pairs):
    ans=[]
    for k in ("prior_14","prior_28","previous","next"):
        a=[r for r in pairs if r.get("event_max") is not None and r.get(k) is not None]
        u=[r["event_max"] for r in a]
        v=[r[k] for r in a]
        row=dict(comparator=k,n=len(a),day=metrics(u),other=metrics(v),
                 bigger=sum(x>y for x,y in zip(u,v)),equal=sum(x==y for x,y in zip(u,v)))
        for name,level in (("10",1.10),("20",1.20),("50",1.50),("floor",BARRIERS["margin_100"]),("two",2.)):
            row["event_"+name]=sum(x>=level-1.e-12 for x in u)
            row["other_"+name]=sum(x>=level-1.e-12 for x in v)
        ans.append(row)
    return ans


def forward(c,hist,bars,z):
    # Once a week, with a whole skipped UTC day after the trailing data.
    for i in range(29,N-27,7):
        p=point(c,bars[i-29:i-1])
        if p is None:
            continue
        t=START+i*DAY
        ref=t-DAY
        if ref not in z:
            continue
        hz=bars[i:i+28]
        still=all(b is not None and b.active and b.funding_ok for b in hz)
        mh=max((z[d][1] for d in range(t,t+28*DAY,DAY) if d in z),default=None)
        complete=all(d in z for d in range(t,t+28*DAY,DAY))
        if complete and not mh:
            raise ValueError("zero mark")
        yield dict(coin=c,start=day(t),krw=label(hist,t),major=c in MAJORS,
             previous=p.long*365,short=p.short*365,prior_flag=p.alert or p.dislocation,
             later=sum(b.rate for b in hz)*365/28 if still else None,
             factor=mh/z[ref][3] if complete else None)


def buckets(observations):
    grouped=defaultdict(list)
    for r in observations:
        if r["major"]:
            grouped["major","all","all"].append(r)
            continue
        for period in ("all",r["start"][:4]):
            for rule,match in (("all",True),("over13",r["previous"]>=.13),
                    ("joint13",min(r["previous"],r["short"])>=.13 and not r["prior_flag"])):
                if match:
                    grouped[r["krw"],rule,period].append(r)
    result=[]
    for (group,rule,period),bag in sorted(grouped.items()):
        done=[r for r in bag if r["later"] is not None]
        rates=[r["later"] for r in done]
        high=[r["factor"] for r in bag if r["factor"] is not None]
        result.append(dict(group=group,rule=rule,period=period,n=len(bag),
             names=len(set(x["coin"] for x in bag)),later_visible=len(rates),later=metrics(rates),
             over13=sum(r>=.13 for r in rates),negative=sum(r<0 for r in rates),
             after60=sum(r-.006*365/28>=.13 for r in rates),mark_known=len(high),
             floor=sum(x>=BARRIERS["margin_100"]-1e-12 for x in high),
             double=sum(x>=2.-1e-12 for x in high),five=sum(x>=5.-1e-12 for x in high)))
    return result

def build(out):
    codes=symbols()
    hist={}
    pairs=[]
    for c in codes:
        a,t,status=walk(c,lambda c,k,u:decode(FOLDER,c,k,u))
        # Cache full months as a sorted tuple. A later month doesn't enter the exposure test.
        hist[c]=tuple(a)
        pairs.append(first(c,a,t,status,mark(c)))
    counters=defaultdict(Counter)
    windows=[]
    for f in sorted((CAPTURE/"binance"/"mark").glob("*USDT.json.gz")):
        c=f.name.removesuffix("USDT.json.gz")
        z=mark(c)
        history=hist.get(c)
        for t in sorted(z):
            x=high(z,t)
            if x is None:
                continue
            tag=label(history,t)
            for p in ("all",day(t)[:4]):
                q=counters[p,tag]
                q["n"]+=1
                q["fifty"]+=int(x>=1.5-1.e-12)
                q["floor"]+=int(x>=BARRIERS["margin_100"]-1.e-12)
                q["two"]+=int(x>=2.-1.e-12)
        b,_=load_asset(c,"Binance","linear")
        windows.extend(forward(c,history,b,z))
    days=[dict(period=p,group=k,**q) for (p,k),q in sorted(counters.items())]
    if sum(d["n"] for d in days if d["period"]=="all")!=401105:
        raise ValueError("mark days")
    cases=[r for r in pairs if r.get("event_max") is not None]
    comp=study(pairs)
    tests=buckets(windows)
    for name,items in (("days",days),("listings",pairs),("paired",comp),("forward",windows),("screen",tests)):
        export_csv(out/("krw_"+name+".csv"),items)
    return artifact(out,"krw",dict(n=len(codes),scope=Counter(x["source"] for x in pairs),
        comparable=len(cases),names=[x for x in cases if x["event_max"]>=2.-1.e-12],
        event=metrics(r["event_max"] for r in cases),days=days,matched=comp,screen=tests,
        note="Returned records and current tickers only. Overlapping windows, hindsight and survivorship. No execution."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    x=build(p.parse_args().out)
    print(x["n"],x["scope"],x["comparable"],len(x["names"]))
