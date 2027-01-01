"""Shared UTC, descriptive statistics and public-data helpers. Uses the standard library."""
from datetime import date, datetime, timedelta, timezone
from bisect import bisect_left
import csv
import json
from math import isfinite, exp, log1p, sqrt
from pathlib import Path
from statistics import mean, median, fmean
from lab.public import read, save, utc, DAY
from .collect_history import CAPTURE, ROOT, START, END, HOUR

RESULTS=ROOT/"v2results"


def timestamp(d):
    if isinstance(d,str):
        d=date.fromisoformat(d)
    return int(datetime(d.year,d.month,d.day,tzinfo=timezone.utc).timestamp()*1000)


def day(ms):
    return datetime.fromtimestamp(ms/1000,timezone.utc).date().isoformat()


def num(v):
    if v is None or isinstance(v,bool) or v=="":
        return None
    try:
        x=float(v)
    except (TypeError,ValueError):
        return None
    return x if isfinite(x) else None


def price(v):
    x=num(v)
    return x if x is not None and x>0 else None


def avg(xs):
    a=[x for x in xs if x is not None]
    return fmean(a) if a else None


def quantile(xs,p=.5):
    a=sorted(x for x in xs if x is not None)
    if not a:
        return None
    if not 0<=p<=1:
        raise ValueError("invalid quantile")
    j=p*(len(a)-1)
    k=int(j)
    return a[k]+(a[min(len(a)-1,k+1)]-a[k])*(j-k)


def metrics(xs):
    a=[x for x in xs if x is not None]
    return dict(n=len(a),mean=avg(a),p05=quantile(a,.05),p25=quantile(a,.25),median=quantile(a),
                p75=quantile(a,.75),p95=quantile(a,.95),low=min(a,default=None),high=max(a,default=None))


def corr(a,b):
    pairs=[(x,y) for x,y in zip(a,b) if x is not None and y is not None]
    if len(pairs)<3:
        return None
    x,y=zip(*pairs)
    mx,my=fmean(x),fmean(y)
    denom=sqrt(sum((v-mx)**2 for v in x)*sum((v-my)**2 for v in y))
    return None if denom==0 else sum((u-mx)*(v-my) for u,v in pairs)/denom


def ann(growth,days):
    if not days>0 or growth<=0:
        return None
    return growth**(365/days)-1


def ratio(a,b):
    return a/b if b else None


def previous_rates(values,start=START,end=END,max_age=8):
    """Prior date only. No use of same-day closes. Missing overlong weekends block the comparison."""
    keys=sorted(timestamp(k) for k in values if num(values[k]) is not None)
    quotes={timestamp(k):float(v)/100 for k,v in values.items() if num(v) is not None}
    out={}
    for t in range(start,end,DAY):
        j=bisect_left(keys,t)-1
        if j<0 or t-keys[j]>max_age*DAY:
            raise ValueError("stale benchmark at "+day(t))
        out[t]=quotes[keys[j]]
    return out


def rates(series="t_bill"):
    return previous_rates(read(CAPTURE/"macro"/(series+".json.gz"))["rows"])


def accrue(quotes,a,b):
    # Proxy, not a bond total return: roll a previous annual yield at ACT/365.
    if b<a:
        raise ValueError("nonpositive time")
    value=1.
    t=a
    while t<b:
        key=t//DAY*DAY
        u=min(b,key+DAY)
        value*=1+quotes[key]*(u-t)/(DAY*365)
        t=u
    return value-1


def export_csv(path,rows,keys=None):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    cols=keys or list(dict.fromkeys(k for row in rows for k in row))
    if not cols:
        raise ValueError("provide columns for an empty report")
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=cols,extrasaction="ignore",lineterminator="\n")
        w.writeheader()
        for row in rows:
            clean={}
            for k in cols:
                v=row.get(k)
                if isinstance(v,float):
                    if not isfinite(v):
                        raise ValueError("nonfinite cell")
                    v=round(v,12)
                elif isinstance(v,(dict,list)):
                    v=json.dumps(v,ensure_ascii=False,allow_nan=False,separators=(",",":"))
                if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")):
                    v="'"+v
                clean[k]=v
            w.writerow(clean)


def atlas(k):
    return read(CAPTURE/"atlas"/(k+".json.gz"))["rows"]


def artifact(out,name,obj):
    out=Path(out)
    out.mkdir(parents=True,exist_ok=True)
    save(out/(name+".json"),obj)
    return obj
