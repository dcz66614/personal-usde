"""Lagged, non-overlapping event audit plus repeated-hour alert statistics.
No inference of guaranteed lead time inside the hit bar. Decisions occur at prior bar end.
"""
from collections import Counter, defaultdict
from pathlib import Path
import argparse
from statistics import mean
from .common import (HOUR, DAY, CAPTURE, START, END, timestamp, utc, metrics,
                     export_csv, artifact, ratio, read)
from .collect_history import products

LIMITS=(.10,.20,.50)
HORIZONS=(1,6)
RULES=("any","two","two_oi")
YEARS=(2024,2025,2026)
BINS={y:(timestamp(f"{y}-01-01"),min(END,timestamp(f"{y+1}-01-01"))) for y in YEARS}


def signal(t,mark,spot,oi):
    """Only candles with open timestamps in [t-25h, t) may affect this value.
    OI is delayed by at least an entire 4h bin. Missing OI never acts like positive OI.
    """
    ref=t-HOUR
    if ref not in mark or ref not in spot:
        return None
    mr=[mark.get(t-i*HOUR) for i in range(1,25)]
    sr=[spot.get(t-i*HOUR) for i in range(1,26)]
    if None in mr or None in sr:
        return None
    close=mr[0][2]
    turnover=sum(x[1] for x in sr[1:])
    if turnover<=0:
        return None
    a=close/mr[1][2]-1
    b=close/mr[6][2]-1
    dev=close/sr[0][0]-1
    volume=sr[0][1]*24/turnover
    span=max(x[0] for x in mr)/min(x[1] for x in mr)
    idx=(t//(4*HOUR)-1)*4*HOUR
    jump=oi[idx]/oi[idx-4*HOUR]-1 if oi.get(idx) and oi.get(idx-4*HOUR) else None
    flags=(a>=.05,b>=.10,abs(dev)>=.01,volume>=5.,span>=1.25)
    count=sum(flags)
    return (count>=1,count>=2,count+int(jump is not None and jump>=.20)>=2,
            jump is not None,flags,jump)


def normalize(rows,kind):
    if kind=="spot":
        return {x[0]:(float(x[4]),float(x[5])) for x in rows if float(x[4])>0 and float(x[5])>=0}
    if kind=="mark":
        return {x[0]:(float(x[2]),float(x[3]),float(x[4])) for x in rows
                if float(x[2])>=float(x[4])>=float(x[3])>0}
    if kind=="oi":
        # single-sided if supplied, else half the both-side count.
        return {x[0]:float(x[2]) if len(x)>2 and x[2] is not None else float(x[1])/2
                for x in rows if float(x[1])>0}
    raise ValueError("unknown feature")


def load(c):
    mark=normalize(read(CAPTURE/"core"/f"{c}-linear-mark.json.gz")["rows"],"mark")
    spot=normalize(read(CAPTURE/"core"/f"{c}-spot-trade.json.gz")["rows"],"spot")
    oi=normalize(read(CAPTURE/"oi"/(c+".json.gz"))["rows"],"oi")
    return mark,spot,oi


def forecast(t,h,mark):
    if t-HOUR not in mark:
        return None
    path=[mark.get(t+i*HOUR) for i in range(h)]
    if None in path:
        return None
    return [x[0]/mark[t-HOUR][2]-1 for x in path]


def empty():
    return [0,0,0,0,0,0,0,0,0,0] # total, OI present, positive labels, alarms and TP per rule, padding


def record(stats,positive,flags):
    stats[0]+=1
    stats[1]+=int(flags[3])
    stats[2]+=int(positive)
    for j in range(len(RULES)):
        if flags[j]:
            stats[3+2*j]+=1
            stats[4+2*j]+=int(positive)


def collapse(times,cooldown=6*HOUR):
    """Connected clusters. Keep the first hit, never the biggest ex post jump."""
    out=[]
    last=None
    for t in sorted(set(times)):
        if last is None or t-last>cooldown:
            out.append(t)
        last=t
    return out


def cluster(c,year,first_hit,signals,threshold=.2):
    events=[]
    for t in collapse(first_hit):
        prior=[(t-i*HOUR,signals.get(t-i*HOUR)) for i in range(6)]
        row=dict(coin=c,year=year,first_hour_utc=utc(t),threshold=threshold,
                 eligible_hours=sum(x is not None for _,x in prior))
        for j,label in enumerate(RULES):
            # t is the OPEN of the first hour that reaches the barrier. Exact intrabar lead is unknown.
            early=[(t-ts)//HOUR for ts,s in prior if s is not None and s[j]]
            row[label+"_lead_h"]=max(early) if early else None
        events.append(row)
    return events


def audit(c,m,s,o):
    signals={}
    stats=defaultdict(empty)
    hits=defaultdict(list)
    miss=Counter()
    largest={}
    rule_days=defaultdict(Counter)
    for y,(start,end) in BINS.items():
        for t in range(start,end,HOUR):
            if t-HOUR not in m:
                miss[(y,"no_prior_mark")]+=1
                continue
            f=signal(t,m,s,o)
            if f is None:
                miss[(y,"no_features")]+=1
                continue
            signals[t]=f
            path=forecast(t,6,m)
            for h in HORIZONS:
                # Calendar split with an embargo at each year end.
                if t+h*HOUR>end:
                    continue
                p=path[:h] if path is not None else forecast(t,h,m)
                if not p:
                    miss[(y,"no_future_"+str(h))]+=1
                    continue
                z=max(p)
                if (y,h) not in largest or z>largest[(y,h)][0]:
                    largest[(y,h)]=(z,t,f)
                for level in LIMITS:
                    positive=z>=level
                    record(stats[(y,h,level)],positive,f)
                    if h==6 and positive:
                        hit=t+next(i for i,v in enumerate(p) if v>=level)*HOUR
                        hits[(y,level)].append(hit)
                if h==6:
                    rule_days[(y,t//DAY)]["n"]+=1
                    rule_days[(y,t//DAY)]["alarms"]+=int(f[2])
                    rule_days[(y,t//DAY)]["outcomes"]+=int(z>=.2)
                    rule_days[(y,t//DAY)]["tp"]+=int(z>=.2 and f[2])
    events=[]
    for (y,level),times in sorted(hits.items()):
        events.extend(cluster(c,y,times,signals,level))
    extremes=[dict(year=y,coin=c,hours=h,mark_jump=x[0],signal_time=utc(x[1]),
                   alert_any=x[2][0],alert_two=x[2][1],alert_oi=x[2][2],
                   triggers=list(x[2][4]),oi_change=x[2][5])
              for (y,h),x in sorted(largest.items())]
    return stats,events,extremes,miss,rule_days


def summarize(stats,events):
    out=[]
    for (y,h,l),vals in sorted(stats.items()):
        ev=[x for x in events if x["year"]==y and x["threshold"]==l]
        for j,k in enumerate(RULES):
            n,oi,positive=vals[:3]
            alarms,tp=vals[3+2*j:5+2*j]
            a=dict(year=y,horizon=h,jump=l,rule=k,hours=n,open_interest_known=oi,
                   positives=positive,base_rate=ratio(positive,n),alerts=alarms,duty=ratio(alarms,n),
                   tp=tp,fp=alarms-tp,fn=positive-tp,precision=ratio(tp,alarms),
                   recall=ratio(tp,positive),false_positive_rate=ratio(alarms-tp,n-positive))
            if h==6:
                leads=[x[k+"_lead_h"] for x in ev if x[k+"_lead_h"] is not None]
                a.update(clusters=len(ev),detected=len(leads),missed=len(ev)-len(leads),
                         cluster_recall=ratio(len(leads),len(ev)),lead_one_or_more=sum(v>=1 for v in leads),
                         lead_three_or_more=sum(v>=3 for v in leads),median_lead=metrics(leads)["median"])
            out.append(a)
    return out

def build(out):
    names=products(read(CAPTURE/"pulse"/"spec.json.gz"))[0]
    combined=defaultdict(empty)
    events=[]
    extremes=[]
    missing=Counter()
    day_stats=defaultdict(Counter)
    per_coin=[]
    for c in names:
        a,ev,ex,skip,ds=audit(c,*load(c))
        for key,x in a.items():
            combined[key]=[u+v for u,v in zip(combined[key],x)]
        events.extend(ev)
        extremes.extend(ex)
        missing.update(skip)
        for key,v in ds.items():
            day_stats[key].update(v)
        per_coin.extend(dict(coin=c,**x) for x in summarize(a,ev) if x["rule"]=="two_oi" and x["horizon"]==6 and x["jump"]==.2)
    rows=summarize(combined,events)
    for x in rows:
        if x["horizon"]!=6:
            continue
        subset=[y for y in events if y["year"]==x["year"] and y["threshold"]==x["jump"]]
        dates=Counter(y["first_hour_utc"][:10] for y in subset)
        x.update(event_dates=len(dates),max_same_day=max(dates.values(),default=0),
                 primary_without_oct10=sum(y["first_hour_utc"][:10] not in ("2025-10-10","2025-10-11") for y in subset))
    flatdays=[dict(year=y,day=utc(d*DAY)[:10],**v) for (y,d),v in sorted(day_stats.items())]
    export_csv(out/"warning_summary.csv",rows)
    export_csv(out/"warning_events.csv",events)
    export_csv(out/"warning_extremes.csv",extremes)
    export_csv(out/"warning_by_day.csv",flatdays)
    export_csv(out/"warning_by_coin.csv",per_coin)
    biggest=sorted((x for x in extremes if x["hours"]==1),key=lambda x:-x["mark_jump"])
    return artifact(out,"warning",dict(summary=rows,assets=names,
            missing={f"{y}_{k}":n for (y,k),n in sorted(missing.items())},largest=biggest[:12],
            missed=[x for x in events if x["threshold"]==.2 and x["two_oi_lead_h"] is None][:12]))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    a=p.parse_args()
    results=build(a.out)
    for r in results["summary"]:
        if r["jump"]==.2 and r["horizon"]==6 and r["rule"]=="two_oi":
            print(r)
