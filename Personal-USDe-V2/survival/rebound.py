"""T41. Within-hour rebounds in the fixed Binance mark panel, including prior-day prefixes.

The high-to-low bound is evaluated only to locate necessary archives, never
to open a position. The moving denominator is the lowest already completed
close, not a low-to-high return extracted from the same minute.
"""
from __future__ import annotations
from collections import deque,Counter,defaultdict
from functools import lru_cache
from pathlib import Path
from .common import DAY,day,utc,CAPTURE,read,artifact,metrics,export_csv
from .collect_rebound import inventory,days,candidate
from .needle import archive,contiguous,MIN

BARRIERS=(1.8,1.84,2.,2.34,5.)
WINDOWS=(1,5,15,60)
TOL=1e-12


def rolling(seq,width):
    """Sorted mark-minute map. A missing candle resets the rolling baseline."""
    if width not in WINDOWS:
        raise ValueError("unsupported reference")
    q=deque()
    last=None
    span=0
    for j,r in seq.items():
        if last is not None and j<=last:
            raise ValueError("ordered tape required")
        if last is None or j!=last+1:
            q.clear()
            span=0
        while q and q[0][0]<j-width:
            q.popleft()
        if j>=0 and span>=width:
            ref,value=q[0]
            yield j,ref,value,r.h/value
        # Tie goes to the most recent completed close (shorter advance window).
        while q and q[-1][1]>=r.c:
            q.pop()
        q.append((j,r.c))
        span+=1
        last=j


def details(b,clock,width,barrier,point):
    j,k,v,reach=point
    ans=dict(window=width,barrier=barrier,at=clock+j*MIN,first=utc(clock+j*MIN),minute=j,
             reference=utc(clock+k*MIN),anchor=k,reference_close=v,minutes_to_high=j-k,
             factor=reach,close_factor=b[j].c/v,instant=b[j].h/b[j-1].c)
    for threshold,key in ((1.5,"150"),(1.8,"180")):
        # Report only earlier closed bars against the same already-observed reference.
        w=next((i for i in range(k+1,j+1) if b[i].h/v>=threshold-TOL),None)
        if threshold<=barrier and w is None:
            raise ValueError("alarm inconsistent")
        ans["alarm_"+key]=utc(clock+(w+1)*MIN) if w is not None else None
        ans["same_"+key]=w==j
        ans["room_"+key]=j-w-1 if w is not None and w<j else None
    return ans


def events(b,clock):
    rows=[]
    for w in WINDOWS:
        hit={}
        peak=0.
        i=0
        for j,k,v,z in rolling(b,w):
            peak=max(peak,z)
            if i==len(BARRIERS) or z<BARRIERS[i]-TOL:
                continue
            while i<len(BARRIERS) and z>=BARRIERS[i]-TOL:
                hit[i]=(j,k,v,z)
                i+=1
        for i,point in hit.items():
            rows.append(dict(peak=peak,**details(b,clock,w,BARRIERS[i],point)))
    return rows


def evaluate(r,files,obtain):
    s,t=r["s"],r["t"]
    today,a=obtain(s,t,files[s,t],True)
    before,b=obtain(s,t-DAY,files[s,t-DAY],False)
    allbars=before|today
    spec=list(map(float,r["ohlc"]))
    prices=list(today.values())
    full=len(prices)==1440 and contiguous(today,0,1440)
    consistent=bool(today and [prices[0].o,max(x.h for x in prices),min(x.l for x in prices),prices[-1].c]==spec)
    prev=bool(-1 in before and before[-1].c==float(r["ref"]) and len(before)==60 and contiguous(before,-60,0))
    confirmed=full and consistent and prev
    reason=("OK" if confirmed else "INCOMPLETE_MARK" if not full else "OHLC_DIFFERENCE" if not consistent
            else "INCOMPLETE_PREFIX")
    d=dict(symbol=s,session=day(t),eligible=confirmed,status=reason,day_status=a,prefix_status=b,
           n=len(today),prefix=len(before),close_match=prev,day_match=consistent,prior=float(r["ref"]),
           high_utc_ratio=spec[1]/float(r["ref"]),low_utc_ratio=spec[2]/float(r["ref"]))
    values=events(allbars,t)
    # A missing prefix must not be treated as proof of no spike. Keep partial hits separately.
    return d,[dict(symbol=s,session=d["session"],eligible=confirmed,status=reason,
              day_factor=d["high_utc_ratio"],hit_vs_utc=d["high_utc_ratio"]>=v["barrier"]-TOL,**v)
              for v in values]


def group(rows):
    result=[]
    for w in WINDOWS:
        for level in BARRIERS:
            whole=[x for x in rows if x["window"]==w and x["barrier"]==level]
            verified=[x for x in whole if x["eligible"]]
            count=Counter(r["session"] for r in verified)
            r=dict(window=w,barrier=level,events=len(verified),
                incomplete_hits=len(whole)-len(verified),names=len(set(x["symbol"] for x in verified)),
                dates=len(count),max_cluster=max(count.values(),default=0),
                largest_day=count.most_common(1)[0][0] if count else None,
                outside_utc=sum(not x["hit_vs_utc"] for x in verified),
                gone_before_close=sum(x["close_factor"]<level-TOL for x in verified),
                within_minute=sum(x["instant"]>=level-TOL for x in verified))
            for key in ("150","180"):
                r["same_"+key]=sum(x["same_"+key] for x in verified)
                for lag in (1,5,15):
                    r["lead_"+key+"_"+str(lag)]=sum(x["room_"+key] is not None and
                              x["room_"+key]>=lag for x in verified)
            result.append(r)
    return result


def utc_table():
    hist=defaultdict(list)
    n=0
    for s,t,x,y in days():
        n+=1
        factor=float(x[2])/float(y[4])
        for a in (1.15,1.25,1.5,1.75,1.8):
            if factor>=a-TOL:
                hist[a].append((s,t,factor))
    totals=[]
    for a,sub in sorted(hist.items()):
        totals.append(dict(warning=a,total=n,warnings=len(sub),days=len(set(t for _,t,_ in sub)),
                      names=len(set(s for s,_,_ in sub)),reaches_two=sum(v>=2.-TOL for _,_,v in sub),
                      not_two=sum(v<2.-TOL for _,_,v in sub),
                      same_day_share=sum(v>=2.-TOL for _,_,v in sub)/len(sub)))
    return totals


def build(out):
    needed,subset=inventory()
    if read(CAPTURE/"rebound"/"plan.json.gz")!=needed:
        raise ValueError("plan disagreement")
    files={(x["s"],x["t"]):x["cache"] for x in needed}
    @lru_cache(4)
    def obtain(s,t,key,full):
        return archive(CAPTURE/key,s,t,"mark",full)
    daily=[]
    ledger=[]
    for r in subset:
        d,l=evaluate(r,files,obtain)
        daily.append(d)
        ledger.extend(l)
    rows=group(ledger)
    univ=utc_table()
    if any(r["reaches_two"]!=174 for r in univ):
        raise ValueError("reference population")
    for label,vals in (("days",daily),("hits",ledger),("table",rows),("utc",univ)):
        export_csv(out/("rebound_"+label+".csv"),vals)
    selected=[x for x in ledger if x["eligible"] and x["window"]==60 and x["barrier"]==2.]
    info=dict(screened=401105,needed=len(files),candidates=len(daily),
              verification=dict(Counter(x["status"] for x in daily)),results=rows,
              utc=univ,clusters=Counter(r["session"] for r in selected).most_common(10),
              extreme=sorted(selected,key=lambda q:-q["peak"])[:10],
              note="First qualifying minute per UTC symbol-day. Lowest prior completed mark close. Not customer losses.")
    return artifact(out,"rebound",info)


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    x=build(p.parse_args().out)
    print(x["candidates"],x["verification"],x["clusters"])
