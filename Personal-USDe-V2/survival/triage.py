"""Retrospective watch-list budget study, never a cap on actual account risk alerts."""
from __future__ import annotations
import argparse
from bisect import bisect_right
from collections import Counter,defaultdict
from dataclasses import dataclass
from math import log,fsum
from pathlib import Path
from .common import CAPTURE,DAY,HOUR,read,utc,metrics,ratio,artifact,export_csv
from .collect_history import products
from .warning import BINS,signal,forecast,load,collapse

CUTS={
    "hour":(-.05,-.02,-.01,.01,.02,.05,.10),
    "six":(-.10,-.05,-.02,.02,.05,.1,.2),
    "span":(1.03,1.05,1.1,1.15,1.25,1.5,2.),
    "gap":(-.02,-.01,-.003,-.001,.001,.003,.01,.02),
    "turnover":(.25,.5,1.,2.,3.,5.,10.),
    "oi":(-.2,-.1,-.02,.02,.1,.2,.5),
    "last_peak":(.003,.01,.02,.05,.10,.20)
}
BUDGETS={"full":(0,None),"merged":(6,None),"three":(6,3)}
STRATEGIES=("any","two","two_oi","span","risk","risk_wide")
PRIOR=500


@dataclass(slots=True)
class Item:
    t:int
    coin:str
    span:float
    bins:tuple
    flags:tuple
    first:int|None
    score:float=0.


def features(t,m,s,oi):
    row=signal(t,m,s,oi)
    if row is None:
        return None
    a=m[t-HOUR][2]
    span=max(m[t-i*HOUR][0] for i in range(1,25))/min(m[t-i*HOUR][1] for i in range(1,25))
    d=(a/m[t-2*HOUR][2]-1,a/m[t-7*HOUR][2]-1,span,
       a/s[t-HOUR][0]-1,24*s[t-HOUR][1]/sum(s[t-i*HOUR][1] for i in range(2,26)),row[-1],
       m[t-HOUR][0]/m[t-2*HOUR][2]-1)
    bins=tuple(-1 if v is None else bisect_right(cuts,v) for cuts,v in zip(CUTS.values(),d))
    return span,bins,row[:3]


def clock(year,coins):
    a,b=BINS[year]
    items=[]
    hit=[]
    for c in coins:
        m,s,oi=load(c)
        cc=[]
        for t in range(a,b-5*HOUR,HOUR):
            f=features(t,m,s,oi)
            if not f:
                continue
            span,bins,flags=f
            # Unknown outcomes remain eligible for ranking and paging.
            seq=forecast(t,6,m)
            gap=next((i for i,z in enumerate(seq) if z>=.20),-1) if seq else None
            items.append(Item(t,c,span,bins,flags,gap))
            if gap is not None and gap>=0:
                cc.append(t+gap*HOUR)
        hit.extend((c,h) for h in collapse(cc))
    return sorted(items,key=lambda x:(x.t,x.coin)),sorted(hit,key=lambda x:(x[1],x[0]))


def fit(items):
    sample=[a for a in items if a.first is not None]
    n=len(sample)
    base=sum(r.first>0 for r in sample)/n
    if not 0<base<1:
        raise ValueError("no supervised contrast")
    levels=[]
    for j,k in enumerate(CUTS):
        obs=Counter(x.bins[j] for x in sample)
        hit=Counter(x.bins[j] for x in sample if x.first>0)
        scores={}
        for b in range(-1,len(CUTS[k])+1):
            # Missing OI cannot raise a risk score. No raw ticker name or year is a predictor.
            val=(hit[b]+PRIOR*base)/(obs[b]+PRIOR)
            weight=max(-3.,min(3.,log(val/base))) if b!=-1 else 0.
            scores[b]=dict(n=obs[b],events=hit[b],score=weight)
        levels.append(scores)
    return dict(rows=n,prior=PRIOR,base=base,levels=levels)


def rank(items,table):
    for x in items:
        x.score=fsum(table["levels"][j][b]["score"] for j,b in enumerate(x.bins))


def cut(items):
    counts={key:sum(v.flags[j] for v in items) for j,key in enumerate(STRATEGIES[:3])}
    scores=sorted((v.score for v in items),reverse=True)
    spans=sorted((v.span for v in items),reverse=True)
    if not counts["two_oi"] or not counts["any"]:
        raise ValueError("cannot freeze at empty alert quota")
    return dict(risk=scores[counts["two_oi"]-1],span=spans[counts["two_oi"]-1],
                risk_wide=scores[counts["any"]-1],counts=counts)


def screen(v,rule,cuts):
    if rule=="span":
        return v.span>=cuts["span"]
    if rule in ("risk","risk_wide"):
        return v.score>=cuts[rule]
    return v.flags[STRATEGIES.index(rule)]


def shortlist(items,rule,policy,cuts):
    delay,max_n=BUDGETS[policy]
    active=defaultdict(list)
    # The only choices are among signals available at this same timestamp.
    for x in items:
        if screen(x,rule,cuts):
            active[x.t].append(x)
    next_time={}
    taken=Counter()
    for t,batch in sorted(active.items()):
        day=t//DAY
        for x in sorted(batch,key=lambda z:(-z.span if rule=="span" else
                                    -z.score if rule.startswith("risk") else -sum(z.flags),z.coin)):
            if next_time.get(x.coin,0)>t or max_n is not None and taken[day]>=max_n:
                continue
            next_time[x.coin]=t+delay*HOUR
            taken[day]+=1
            yield x


def tally(year,hit,selected,rule,policy):
    a,b=BINS[year]
    answer={(x.coin,x.t):x for x in selected}
    covered=[]
    for c,t in hit:
        flags=[j for j in range(1,6) if (c,t-j*HOUR) in answer]
        strict=[j for j in flags if answer[c,t-j*HOUR].first==j]
        covered.append(dict(year=year,coin=c,event=utc(t),rule=rule,mode=policy,
               lead=max(flags,default=None),from_same_reference=max(strict,default=None)))
    count=Counter(x.t//DAY for x in selected)
    known=[x for x in selected if x.first is not None]
    positive=sum(x.first>0 for x in known)
    early=sum(x.first==0 for x in known)
    days=list(range(a//DAY,b//DAY))
    feat=[x["lead"] for x in covered if x["lead"] is not None]
    strict=[x["from_same_reference"] for x in covered if x["from_same_reference"] is not None]
    return dict(year=year,rule=rule,mode=policy,alerts=len(selected),unobserved=len(selected)-len(known),
             hit_already_first_hour=early,positive=positive,precision=ratio(positive,len(known)),
             no_later_threshold=len(known)-positive,non_hits=sum(v.first==-1 for v in known),
             clusters=len(hit),early=len(feat),early_same_reference=len(strict),
             days_with_alerts=len(count),days=len(days),burden=metrics([count[d] for d in days]),
             max_lead=metrics(feat),confirmed_lead=metrics(strict)),covered


def build(out):
    coins=products(read(CAPTURE/"pulse"/"spec.json.gz"))[0]
    summary=[]
    clusters=[]
    details=[]
    for y in BINS:
        items,hit=clock(y,coins)
        if y==2024:
            model=fit(items)
        rank(items,model)
        if y==2024:
            threshold=cut(items)
        for name in STRATEGIES:
            for policy in BUDGETS:
                selected=list(shortlist(items,name,policy,threshold))
                state,sample=tally(y,hit,selected,name,policy)
                summary.append(state)
                clusters+=sample
                if name in ("risk","two_oi") and policy=="merged":
                    details.extend(dict(year=y,coin=x.coin,time=utc(x.t),rule=name,
                                      score=x.score if name=="risk" else None,
                                      path_first_hour=x.first) for x in selected)
        del items
    export_csv(out/"triage_summary.csv",summary)
    export_csv(out/"triage_events.csv",clusters)
    export_csv(out/"triage_pages.csv",details)
    publish=dict(version=1,trained_on=2024,cuts=list(CUTS.values()),categories=list(CUTS),
                 weights=[{str(k):v["score"] for k,v in table.items()} for table in model["levels"]],
                 watch=threshold["risk_wide"],review=threshold["risk"],venue="Bybit",kind="linear",
                 description="Historical review priority only. Never use to suppress alerts.")
    artifact(out,"triage_model",publish)
    return artifact(out,"triage",dict(training="2024",cuts=CUTS,model=model,threshold=threshold,rows=summary,
           warning="Alert ranking, not a probability. Simulated review limits must never hide risk on actual positions."))


if __name__=="__main__":
    a=argparse.ArgumentParser()
    a.add_argument("out",type=Path)
    print(build(a.parse_args().out)["threshold"])
