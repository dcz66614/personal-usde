"""T46. Exact outcome counts for daily marks, finite-population sampling for alarm burden."""
from __future__ import annotations
import argparse
from collections import Counter,defaultdict
from functools import lru_cache
from math import comb
from pathlib import Path
from .collect_sentinel import DIRECTORY,design,YEARS,SAMPLE
from .collect_rebound import days
from .common import CAPTURE,day,metrics,read,export_csv,artifact
from .needle import archive,contiguous,BARRIERS

LINES={k:BARRIERS[k] for k in ("margin_100","two","margin_155")}
NAMES=("height150","pace","joint_speed","height150_pace","height120_pace","height130")
LIMITS=(1,5,15)
EPS=1.e-12


def right(n,k,b,x):
    """Numerator of Pr(X >= x) with n items, k positives and b random draws without replacement."""
    lo=max(0,b+k-n,x)
    hi=min(b,k)
    if lo>hi:
        return 0
    mass=comb(k,lo)*comb(n-k,b-lo)
    total=mass
    for j in range(lo,hi):
        mass,rem=divmod(mass*(k-j)*(b-j),(j+1)*(n-k-b+j+1))
        if rem:
            raise ValueError("count should be integral")
        total+=mass
    return total


@lru_cache(512)
def lower(n,b,x,tail=120):
    """Smallest K not excluded by an equal-tailed hypergeometric test."""
    if not 0<=x<=b<=n or not n or tail<2:
        raise ValueError("stratum counts")
    target=comb(n,b)
    lo,hi=x,n-b+x
    while hi>lo:
        mid=(lo+hi)//2
        if right(n,mid,b,x)*tail<target:
            lo=mid+1
        else:
            hi=mid
    return hi


def interval(n,b,x,gaps=0):
    # Two tails and three strata per rule. Censor gaps in the least and most favorable direction.
    if not 0<=gaps<=b-x:
        raise ValueError("gaps")
    return lower(n,b,x),n-lower(n,b,b-x-gaps)


def triggers(a,ref):
    """The first observation is available at t+1 min. All alerts reset at 00:00 UTC."""
    ts={}
    h=0.
    hit={}
    for j,x in a.items():
        h=max(h,x.h/ref)
        q=j>=5 and x.c/a[j-5].c>=1.03-EPS
        s=j>=60 and x.c/a[j-60].c>=1.10-EPS
        tests=(h>=1.5-EPS,q or s,q and s,h>=1.5-EPS and (q or s),
               h>=1.2-EPS and (q or s),h>=1.3-EPS)
        for k,b in zip(NAMES,tests):
            if b:
                ts.setdefault(k,j+1)
        for k,f in LINES.items():
            if h>=f-EPS:
                hit.setdefault(k,j)
    return ts,hit


def evaluate(x):
    c,t=x["coin"],x["session"]
    a,status=archive(CAPTURE/x["source"],c,t,"mark",True)
    ref=float(x["ref"])
    daybar=list(map(float,x["ohlc"]))
    multiple=daybar[1]/ref
    scope=dict(coin=c,year=x["year"],session=day(t),group=x["group"],source=x["source"],
               file_status=status,ratio=multiple)
    if not contiguous(a,0,1440):
        return dict(scope,state="INCOMPLETE")
    if [a[0].o,max(z.h for z in a.values()),min(z.l for z in a.values()),a[1439].c]!=daybar:
        return dict(scope,state="MISMATCH")
    ts,b=triggers(a,ref)
    if (set(b)!={k for k,v in LINES.items() if multiple>=v-EPS}
            or ("height150" in ts)!=(x["group"]=="allhigh")
            or ("height130" in ts)!=(multiple>=1.30-EPS)):
        raise ValueError("minute vs daily")
    return dict(scope,state="OK",**ts,**b)


def census():
    total=Counter()
    for s,t,r,y in days():
        m=float(r[2])/float(y[4])
        total["N"]+=1
        for key,f in (("height120",1.2),("height130",1.3),("height150",1.5),*LINES.items()):
            total[key]+=int(m>=f-EPS)
    if total["N"]!=401105 or total["height150"]!=1005:
        raise ValueError("selection")
    return dict(total)


def lower_counts(a,year,rule,n):
    obs=[r for r in a if r["group"]=="lower" and r["year"]==year]
    if len(obs)!=SAMPLE or any(r["ratio"]>=1.5-EPS for r in obs):
        raise ValueError("allocation")
    k=sum(r.get(rule) is not None for r in obs)
    u=sum(r["state"]!="OK" for r in obs)
    lo,hi=interval(n,len(obs),k,u)
    return dict(year=year,rule=rule,frame=n,sample=len(obs),gap=u,observed=k,
                estimate=k*n/len(obs) if not u else None,low=lo,high=hi)

def timing(hit,rule,line):
    known=[r for r in hit if r["state"]=="OK"]
    gaps=len(hit)-len(known)
    leads=[r[line]-r[rule] for r in known if rule in r]
    before=[v for v in leads if v>=0]
    return dict(known=len(known),gaps=gaps,none=len(known)-len(leads),
                same_or_late=sum(x<0 for x in leads),zero=leads.count(0),
                nonnegative=metrics(before),
                **{"strict_"+str(z):sum(x>z for x in leads) for z in LIMITS})


def nonhit(rule,line,subsets,a,universe):
    if rule in ("height150","height130"):
        v=universe[rule]-universe[line]
        return dict(false_point=v,false_low=v,false_high=v,method="CENSUS_DAILY")
    higher=[r for r in a if r["group"]=="allhigh" and r["ratio"]<LINES[line]-EPS]
    k=sum(r.get(rule) is not None for r in higher)
    gaps=sum(r["state"]!="OK" for r in higher)
    if rule=="height150_pace":
        return dict(false_point=k if not gaps else None,false_low=k,false_high=k+gaps,
                    method="CENSUS_INTRADAY")
    lo=k+sum(r["low"] for r in subsets)
    hi=k+gaps+sum(r["high"] for r in subsets)
    est=None if gaps or any(r["gap"] for r in subsets) else k+sum(r["estimate"] for r in subsets)
    if rule=="height120_pace":
        hi=min(hi,universe["height120"]-universe[line])
        if lo>hi:  # The predeclared 95% set can miss. Do not erase such a disagreement.
            raise ValueError("design interval excludes daily upper bound")
    return dict(false_point=est,false_low=lo,false_high=hi,method="STRATIFIED")


def compute(a,frames,universe):
    estimates=[]
    table=[]
    for rule in NAMES:
        subs=[]
        if rule not in ("height150","height130","height150_pace"):
            subs=[lower_counts(a,y,rule,frames[y+":lower"]) for y in YEARS]
            estimates.extend(subs)
        for line,k in LINES.items():
            hit=[x for x in a if x["ratio"]>=k-EPS]
            if len(hit)!=universe[line]:
                raise ValueError("missing extreme")
            row=dict(rule=rule,line=line,level=k,events=len(hit),other_days=universe["N"]-len(hit),
                     **timing(hit,rule,line),**nonhit(rule,line,subs,a,universe))
            table.append(row)
    return estimates,table


def build(out):
    a=design()
    if a!=read(DIRECTORY/"inventory.json.gz"):
        raise ValueError("inventory")
    stats=census()
    obs=[evaluate(q) for q in a["records"]]
    estimates,table=compute(obs,a["total"],stats)
    for k,x in (("days",obs),("strata",estimates),("summary",table)):
        export_csv(out/("sentinel_"+k+".csv"),x)
    return artifact(out,"sentinel",dict(census=stats,frames=a["total"],
          status=Counter(q["state"] for q in obs),file_status=Counter(q["file_status"] for q in obs),
          strata=estimates,table=table,note="UTC reset, one first signal per symbol-day, previous mark close. "
          "Randomization intervals for this fixed population only and separately per rule."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    q=p.parse_args()
    print(build(q.out)["status"])
