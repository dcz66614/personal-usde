"""Observed negative funding and pre-settlement warnings. Never infer receipts from forecasts."""
from __future__ import annotations
from array import array
from collections import Counter
from dataclasses import replace
from pathlib import Path
import argparse
from .common import artifact,export_csv,utc,HOUR,START,read,CAPTURE,metrics
from .hourly import bookkeeper,Clock,prepare,DAYS

GAP=-1
RECENT=6
MASKS=("any","two","spread")
YEAR=("all",2024,2025,2026)


def flags(rows):
    """At the close of hour i. -1 has no evidence. Bits distinguish potentially correlated observations."""
    out=array('b',[GAP])*len(rows)
    for i in range(6,len(rows)):
        if not all(rows[i-6:i+1]):
            continue
        b=rows[i]
        out[i]=(int(10*b.mh>=11*b.ml)
               +2*int(10*abs(b.mc-rows[i-6].mc)>=rows[i-6].mc)
               +4*int(200*b.fc<=199*b.sc)
               +8*int(200*b.mc<=199*b.sc))
    return out


def hit(bits,mode):
    if mode not in MASKS:
        raise ValueError("unknown mask")
    if bits<0:
        return False
    return bits>0 if mode=="any" else bits.bit_count()>=2 if mode=="two" else bool(bits&12)


def gate(bits,mode,lag=1):
    """At open H only use flags i for i+1<=H-lag. Recent gaps are a separate veto."""
    if not 1<=lag<=24:
        raise ValueError("invalid execution lag")
    out=array('b',[GAP])*len(bits)
    n_bad=n_true=0
    yes=[int(hit(x,mode)) for x in bits]
    for i in range(len(bits)-lag-1):
        n_bad+=int(bits[i]<0)
        n_true+=yes[i]
        if i>=RECENT:
            n_bad-=int(bits[i-RECENT]<0)
            n_true-=yes[i-RECENT]
        if i>=RECENT-1 and n_bad==0:
            out[i+1+lag]=int(n_true>0)
    return out


def receipts(venue,c):
    path=(CAPTURE/"core"/(c+"-inverse-fund.json.gz") if venue=="Bybit"
          else CAPTURE/"cm"/(c+"-fund.json.gz"))
    for t,r,*_ in read(path)["rows"]:
        i,j=divmod(int(t)-START,HOUR)
        if not 0<=i<DAYS*24 or j>=60000 or not -1<=float(r)<=1:
            raise ValueError("unexpected settlement")
        yield i,int(t),float(r)


def assess(venue,k,lag,book,signals,cashflows,views):
    """A sampled exit one completed hour before the funding, regardless of actual position."""
    stats={(y,b):Counter() for y in YEAR for b in (10,50,100)}
    rare=[]
    for c,events in cashflows.items():
        for i,t,r in events:
            h=i-1
            year=int(utc(t)[:4])
            g=book[c][h] if h>=0 else GAP
            if r<=-.005:
                indices=range(max(0,h-lag-RECENT),h-lag)
                trail=[(i-j-1,signals[c][j]) for j in indices if hit(signals[c][j],k)]
                b=views[c][h] if h>=0 else None
                rare.append(dict(venue=venue,coin=c,time=utc(t),bps=r*10000,mode=k,lag=lag,
                       visible=None if g<0 else bool(g),hits=trail,
                       first_lead_h=trail[0][0] if trail and g>=0 else None,
                       last_lead_h=trail[-1][0] if trail and g>=0 else None,
                       early_spot=b.so if b else None,early_future=b.fo if b else None,
                       early_basis=b.fo/b.so-1 if b else None))
            for y in ("all",year):
                for b in (10,50,100):
                    a=stats[y,b]
                    a["events"]+=1
                    bad=r<=-b/10000
                    if g<0:
                        a["unknown"]+=1
                        a["unknown_costly"]+=int(bad)
                        continue
                    a["covered"]+=1
                    a["costly"]+=int(bad)
                    a["flags"]+=int(g>0)
                    a["detected"]+=int(g>0 and bad)
                    if g:
                        a["positive_lost"]+=max(r,0.)
                        a["negative_avoided"]-=min(r,0.)
    rows=[]
    for (y,b),a in stats.items():
        rows.append(dict(venue=venue,mode=k,lag=lag,year=y,threshold_bp=b,
             total=a["events"],covered=a["covered"],unknown=a["unknown"],unknown_costly=a["unknown_costly"],
             costly=a["costly"],flags=a["flags"],detected=a["detected"],
             missed=a["costly"]-a["detected"],false_flags=a["flags"]-a["detected"],
             recall=a["detected"]/a["costly"] if a["costly"] else None,
             precision=a["detected"]/a["flags"] if a["flags"] else None,
             lost_positive_sum=a["positive_lost"],avoided_negative_sum=a["negative_avoided"]))
    return rows,rare


def variants():
    yield "none",1
    for x in MASKS:
        for wait in (1,3,6):
            yield x,wait


def build(out):
    raw_rows,tail,systems,shifts=[],[],[],[]
    for venue in ("Bybit","Binance"):
        daily,signals,raw,rates,cfg=prepare(venue)
        observations={c:flags(z) for c,z in raw.items()}
        funding={c:list(receipts(venue,c)) for c in sorted(raw)}
        for mode,lag in variants():
            alerts=None
            if mode!="none":
                alerts={c:gate(z,mode,lag) for c,z in observations.items()}
                rows,extremes=assess(venue,mode,lag,alerts,observations,funding,raw)
                raw_rows.extend(rows)
                tail.extend(extremes)
            for pad,need in ((.02,.01),(.03,.02)):
                for first in (0,731):
                    r,orders,_=bookkeeper(daily,signals,raw,rates,replace(cfg,pad=pad),Clock(prepaid=need),
                                          first=first,blackout=alerts)
                    z=dict(venue=venue,mode=mode,lag=lag,pad=pad,first=r["first"])
                    for key in ("status","issue","annual","benchmark","drawdown","held_hours","depleted_hours",
                                "closed_pnl","interest","trades","guard_count"):
                        z[key]=r[key]
                    for key in ("skip_pre_alert","skip_pre_gap","pre_alert","pre_gap","thin_exit"):
                        z[key]=r["account"].get(key,0)
                    z["fees"]=sum(x["fees"] for x in orders)
                    systems.append(z)
            if lag==1:
                for d in range(28):
                    r,o,_=bookkeeper(daily,signals,raw,rates,replace(cfg,pad=.02),Clock(prepaid=.01),
                                      offset=d,blackout=alerts)
                    shifts.append(dict(venue=venue,mode=mode,offset=d,
                                  **{k:r[k] for k in ("status","issue","trades","annual","depleted_hours",
                                                      "benchmark","held_hours","drawdown")}))
        del raw,daily,observations
    export_csv(out/"negative_by_venue.csv",raw_rows)
    export_csv(out/"negative_severe.csv",tail)
    export_csv(out/"negative_cost.csv",systems)
    export_csv(out/"negative_offsets.csv",shifts)
    paired=[]
    for v in ("Bybit","Binance"):
        base={x["offset"]:x for x in shifts if x["venue"]==v and x["mode"]=="none" and x["status"]=="COMPLETE"}
        for k in MASKS:
            good=[x for x in shifts if x["venue"]==v and x["mode"]==k and x["status"]=="COMPLETE"
                  and x["offset"] in base]
            paired.append(dict(venue=v,mode=k,n=len(good),
                     principal_breached=sum(x["depleted_hours"]>0 for x in good),
                     base_breached=sum(base[x["offset"]]["depleted_hours"]>0 for x in good),
                     annual=metrics(x["annual"] for x in good),
                     change=metrics(x["annual"]-base[x["offset"]]["annual"] for x in good)))
    return artifact(out,"negative",dict(funding=raw_rows,systems=systems,paired=paired,
                     note="Unweighted events, overlapping markets. Timing screen only. No claim of executable liquidity."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    report=build(p.parse_args().out)
    for x in report["funding"]:
        if x["year"]=="all" and x["threshold_bp"]==50 and x["lag"]==1:
            print(x["venue"],x["mode"],x["detected"],x["costly"],x["flags"],x["unknown_costly"])
