"""T50. Day-ahead triage on known inputs. Evaluate losses and opportunity cost on identical clocks."""
from __future__ import annotations
import argparse
from bisect import bisect_right
from collections import Counter,defaultdict
from dataclasses import dataclass
from math import ceil,log
from pathlib import Path
from .common import START,DAY,rates,timestamp,day,export_csv,artifact,metrics
from .panel import load,signals,N,MAJORS
from .rotation import Scenario,run,POLICY
from .needle import BARRIERS
from .krw import walk,decode,symbols,FOLDER,label,mark

CUTS={
 "history":(60,90,180,365),
 "turnover":(1e6,3e6,1.e7,3.e7,1.e8),
 "surge":(.5,1.,2.,4.,8.),
 "move1":(-.10,-.05,0.,.05,.10,.20),
 "move7":(-.25,-.10,0.,.10,.25,.50),
 "range7":(1.1,1.2,1.35,1.5,2.,3.),
 "range28":(1.3,1.5,1.8,2.5,4.),
 "rate7":(-.50,-.10,0.,.08,.13,.3,.8),
 "rate28":(-.50,-.10,0.,.08,.13,.3,.8),
 "basis":(-.01,-.003,-.001,0.,.001,.003,.01)}
PRIOR=300
YEARS=(("2025",366,731),("2026",731,N))
RULES=("none","prior_flag","new90","top5","top20","krw_history_missing")
OUTCOMES={"twenty":1.20,"fifty":1.50,"floor":BARRIERS["margin_100"],"double":2.}
TOL=1.e-12


@dataclass(frozen=True,slots=True)
class Record:
    coin:str
    i:int
    x:tuple
    flag:bool
    new:bool
    earlier:bool
    first_krw:bool
    carry:bool
    factor:float|None


def features(look,p,age):
    if len(look)!=28 or age<28 or not all(x and x.active and x.funding_ok for x in look):
        raise ValueError("history")
    w=look[-7:]
    return (age,p.volume,look[-1].volume/p.volume,look[-1].mc/look[-2].mc-1,
            look[-1].mc/look[-8].mc-1,max(o.mh for o in w)/min(o.ml for o in w),
            max(o.mh for o in look)/min(o.ml for o in look),p.short*365,p.long*365,p.basis)


def binning(v):
    if len(v)!=len(CUTS):
        raise ValueError("count")
    return tuple(bisect_right(th,x) for x,th in zip(v,CUTS.values()))


def panel(markets,daily):
    active=set(symbols())
    result=[[] for _ in range(N)]
    events=[]
    for c,b in sorted(markets.items()):
        if c in MAJORS:
            continue
        listed=None
        when=None
        if c in active:
            listed,minute,status=walk(c,lambda c,k,t:decode(FOLDER,c,k,t))
            if minute:
                when=(minute-START)//DAY
        m=mark(c)
        age=0
        for i in range(2,N):
            recent=b[i-2]
            age=age+1 if recent and recent.active and recent.funding_ok else 0
            p=daily[i].get(c)
            t=START+i*DAY
            # Target only. Row creation, features, eligibility, ranking and tie breaks never depend on it.
            z=m[t][1]/m[t-DAY][3] if t in m and t-DAY in m else None
            if i==when:
                events.append(dict(symbol=c,date=day(t),sample=p is not None,factor=z))
            if p is None:
                continue
            x=binning(features(b[i-29:i-1],p,age))
            earlier=label(listed,t-DAY)=="PRIOR_CALENDAR"
            result[i].append(Record(c,i,x,p.alert or p.dislocation,age<90,earlier,when==i,
                  min(p.short,p.long)*365>=.13-TOL,z))
    return result,events


def train(rows,first):
    q=Counter()
    hit=Counter()
    n=k=0
    end=-1
    for item in rows:
        if item.i>=first-1:
            raise ValueError("evaluation or skipped day in training")
        if item.factor is None:
            continue
        success=item.factor>=1.20-TOL
        n+=1
        k+=int(success)
        end=max(end,item.i)
        for key in enumerate(item.x):
            q[key]+=1
            hit[key]+=int(success)
    if not 0<k<n:
        raise ValueError("degenerate training")
    base=k/n
    parameters={}
    info=[]
    for j,(name,bounds) in enumerate(CUTS.items()):
        for col in range(len(bounds)+1):
            x=(j,col)
            w=(hit[x]+PRIOR*base)/(q[x]+PRIOR)
            parameters[x]=max(-2.,min(2.,log(w/base)))
            info.append(dict(feature=name,level=col,n=q[x],events=hit[x],coefficient=parameters[x]))
    return parameters,dict(n=n,events=k,last=day(START+end*DAY),table=info)


def ranks(a,model):
    values={r.coin:sum(model[d] for d in enumerate(r.x)) for r in a}
    if len(values)!=len(a):
        raise ValueError("duplicate")
    ordered=sorted(values,key=lambda c:(-values[c],c))
    return values,{c:j+1 for j,c in enumerate(ordered)}


def vetoes(a,model):
    score,index=ranks(a,model)
    choices={"none":set(),"prior_flag":{r.coin for r in a if r.flag},
             "new90":{r.coin for r in a if r.new},
             "top5":{c for c,j in index.items() if j<=ceil(.05*len(a))},
             "top20":{c for c,j in index.items() if j<=ceil(.2*len(a))},
             "krw_history_missing":{r.coin for r in a if not r.earlier}}
    return choices,score,index

def metrics_rows(bucket,year,i,a,pick):
    for item in a:
        for subset in ("eligible","highcarry") if item.carry else ("eligible",):
            for rule in RULES:
                counter=bucket[year,subset,rule]
                stop=item.coin in pick[rule]
                counter["n"]+=1
                counter["excluded"]+=int(stop)
                counter["krw"]+=int(item.first_krw)
                counter["krw_veto"]+=int(stop and item.first_krw)
                if item.factor is None:
                    counter["missing"]+=1
                    counter["missing_veto"]+=int(stop)
                    continue
                for outcome,x in OUTCOMES.items():
                    shock=item.factor>=x-TOL
                    counter[outcome]+=int(shock)
                    counter[outcome+"_veto"]+=int(stop and shock)


def table(bucket):
    results=[]
    for (yr,subset,rule),q in sorted(bucket.items()):
        n=q["n"]-q["missing"]
        blocked=q["excluded"]-q["missing_veto"]
        row=dict(year=yr,scope=subset,rule=rule,**q)
        row.update(known=n,known_veto=blocked,unknown=q["missing"],unknown_veto=q["missing_veto"])
        for k in OUTCOMES:
            s=q[k+"_veto"]
            row[k+"_recall"]=s/q[k] if q[k] else None
            row[k+"_precision"]=s/blocked if blocked else None
            row[k+"_remaining_rate"]=(q[k]-s)/(n-blocked) if n>blocked else None
        results.append(row)
    return results


def risk_views(matrix):
    bucket=defaultdict(Counter)
    examples=[]
    model_info={}
    labels={r:[set() for _ in range(N)] for r in RULES}
    for yr,a,b in YEARS:
        # One unobserved calendar day stays between last train label and first evaluation day.
        model,meta=train((v for d in matrix[:a-1] for v in d),a)
        model_info[yr]=meta
        for i in range(a,b):
            rows=matrix[i]
            chosen,score,index=vetoes(rows,model)
            metrics_rows(bucket,yr,i,rows,chosen)
            for rule in RULES:
                labels[rule][i]=chosen[rule]
            for item in rows:
                if item.first_krw or (item.factor is not None and item.factor>=1.20-TOL):
                    examples.append(dict(date=day(START+i*DAY),coin=item.coin,score=score[item.coin],
                               rank=index[item.coin],n=len(rows),factor=item.factor,krw=item.first_krw,
                               carry=item.carry,prior_flag=item.flag,last_inputs=day(START+(i-2)*DAY),
                               bins=item.x,blocked=[k for k in RULES if item.coin in chosen[k]]))
    return labels,examples,table(bucket),model_info


def comparison(markets,daily,risk):
    quotes=rates()
    tests=[]
    traded=[]
    for period,a,b in (*YEARS,("2025+",366,N)):
        for label in ("safe28","rate7"):
            p=POLICY[label]
            for margin in (1.55,4.73):
                base=Scenario(venue="Binance",kind="linear",margin=margin,fee_future=.0005)
                for rule in RULES:
                    for action in (("scheduled",) if rule=="none" else ("scheduled","daily")):
                        if action=="scheduled":
                            block=[r if (i-a)%p.interval==0 else () for i,r in enumerate(risk[rule])]
                        else:
                            block=risk[rule]
                        summary,lots,_=run(markets,daily,quotes,base,p,set(),a,b,
                                           include_curve=False,exclusions=block)
                        ident=dict(period=period,rule=rule,action=action)
                        tests.append(dict(**ident,**summary))
                        for lot in lots:
                            traded.append(dict(**ident,policy=p.label,margin=margin,path=summary["status"],
                                               **lot))
    return tests,traded


def build(out):
    markets,_=load("Binance","linear")
    daily=signals(markets)
    matrix,events=panel(markets,daily)
    cases,examples,rows,models=risk_views(matrix)
    tests,traded=comparison(markets,daily,cases)
    scope={}
    for year,a,b in YEARS:
        ev=[x for x in events if x["date"].startswith(year)]
        included=sum(x["sample"] for x in ev)
        scope[year]=dict(days=b-a,first=len(ev),paired=metrics(x["factor"] for x in ev),
                    eligible_first=included,eligible_shocks=sum(x["sample"] and
                    x["factor"] is not None and x["factor"]>=1.2-TOL for x in ev))
    for tag,x in (("events",examples),("listings",events),("budgets",rows),
                  ("veto",tests),("trades",traded)):
        export_csv(out/("dayrisk_"+tag+".csv"),x)
    artifact(out,"dayrisk_model",dict(cuts=CUTS,prior=PRIOR,models=models))
    return artifact(out,"dayrisk",dict(scope=scope,results=rows,portfolios=tests,
          note="Annual fit, retrospective holdouts, overlapping symbols. Score is not a probability. "
               "KRW proxy has present membership bias. Vetoes do not restore unknown exits."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    z=build(p.parse_args().out)
    print(z["scope"],len(z["results"]),len(z["portfolios"]))
