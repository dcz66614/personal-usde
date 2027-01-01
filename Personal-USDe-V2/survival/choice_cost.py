"""Holding-vs-switching experiment, restricted to realized funding.

All returns are simple annual dollars per original dollar with a fixed face.
Missing days stop the panel. Prices, coin deductions, collateral, default and
execution are intentionally absent, so this is never a simulated equity curve.
"""
from __future__ import annotations
import argparse
from dataclasses import dataclass
from math import fsum, isfinite
from pathlib import Path
from .common import DAY, START, day, timestamp, rates, metrics, export_csv, artifact
from .international import CUT, LARGE, BLUE, OBS, public_series, ok_archive

FACE=.87
TARGET=.02
NONE="CASH"
EQUAL="EQUAL"
FAST="leader"
STICKY="hurdle"
RESERVE="cash_gate"
FEES=(0,5,10,20,40,60,100)


@dataclass(frozen=True)
class Frame:
    time:int
    bill:float
    recent:dict
    long:dict
    paid:dict


def panel(data,quote,start,end):
    """History to t-2 inclusive. Only realized amounts live in paid."""
    if len(data)<2 or start>=end or (end-start)%DAY:
        raise ValueError("alignment")
    result=[]
    for t in range(start,end,DAY):
        a,b,c={},{},{}
        for v,x in data.items():
            try:
                h=[x[t-i*DAY] for i in range(2,OBS+2)]
                c[v]=x[t]
            except KeyError as exc:
                raise ValueError("missing prior or actual fee") from exc
            if not all(isfinite(y) and abs(y)<=1 for y in h+[c[v]]):
                raise ValueError("bad fee")
            a[v]=fsum(h[:7])*365/7
            b[v]=fsum(h)*365/OBS
        if t not in quote or not isfinite(quote[t]):
            raise ValueError("missing prior cash benchmark")
        result.append(Frame(t,quote[t],a,b,c))
    return result


def decide(old,policy,names,short,long,bill,toll):
    if old!=NONE and old not in (*names,EQUAL):
        raise ValueError("unknown venue")
    if policy in (NONE,EQUAL,*names):
        return policy
    if policy in (FAST,STICKY):
        best=max(names,key=long.get)
        if policy==STICKY and old in names and (long[best]-long[old])*OBS/365<=toll:
            return old
        return best
    if policy!=RESERVE:
        raise ValueError("unknown policy")
    # Comparing with maintaining an existing position should not recharge
    # the round trip already deducted at entry. Cash wins a tie.
    best=NONE
    threshold=(bill+TARGET)*OBS/365
    for v in names:
        predicted=min(short[v],long[v],.0008*365)*OBS/365
        estimate=FACE*(predicted-(0. if old==v else toll))
        if estimate>threshold:
            best,threshold=v,estimate
    return best


def compare(frames,names,policy,step,bp,phase=0,miss=False,ledger=None):
    if (not frames or step not in (1,7,28) or not isinstance(phase,int) or not 0<=phase<step
            or not 0<=bp<=100 or len(set(names))!=len(names) or len(names)<2):
        raise ValueError("invalid clock")
    changes=starts=stops=on=hits=missed=0
    old=NONE
    cost=income=cash=bench=0.
    toll=bp/10000
    for i,z in enumerate(frames):
        if i and z.time-frames[i-1].time!=DAY:
            raise ValueError("gap")
        trade=False
        if i%step==phase:
            where=decide(old,policy,names,z.recent,z.long,z.bill,toll)
            if old!=where:
                trade=where!=NONE
                if trade:
                    starts+=1
                    cost+=toll*FACE
                    changes+=int(old!=NONE)
                else:
                    stops+=1
            if ledger is not None:
                ledger.append(dict(date=day(z.time),policy=policy,review=step,cost_bp=bp,
                    previous=old,chosen=where,bill=z.bill,paid_now=trade*toll*FACE,
                    trailing_7=z.recent,trailing_28=z.long))
            old=where
        benchmark=z.bill/365
        bench+=benchmark
        if old==NONE:
            cash+=benchmark
            continue
        on+=1
        if trade and miss:
            missed+=1
            continue
        actual=(fsum(z.paid[v] for v in names)/len(names) if old==EQUAL else z.paid[old])
        hits+=int(actual<0.)
        income+=actual*FACE
    years=len(frames)/365
    net=income+cash-cost
    return dict(policy=policy,review=step,cost_bp=bp,phase=phase,skip_day=miss,
                days=len(frames),starts=starts,switch=changes,withdraw=stops,
                on=on,negative=hits,missed=missed,fee_apr=income/years,unallocated=cash/years,
                drag=cost/years,net=net/years,bill=bench/years,edge=(net-bench)/years)


def build(out):
    arch,_=ok_archive()
    bills=rates()
    table,details,checks,phases=[],[],[],[]
    for coin in BLUE:
        data={v:public_series(v,coin,arch) for v in LARGE}
        start=START+(OBS+1)*DAY
        window=OBS*((CUT-start)//(DAY*OBS))
        full=panel(data,bills,start,CUT)
        for date,a,n in (("blocks",start,window),("2025plus",timestamp("2025-01-01"),None),
                         ("2026",timestamp("2026-01-01"),None)):
            frames=full[(a-start)//DAY:][:n]
            meta=dict(coin=coin,period=date,first=day(a),end_exclusive=day(frames[-1].time+DAY))
            for bp in FEES:
                for policy in (NONE,EQUAL,*LARGE,FAST,STICKY,RESERVE):
                    dynamic=policy in (FAST,STICKY,RESERVE)
                    for step in ((28,7,1) if dynamic else (28,)):
                        moves=[] if date=="blocks" and dynamic and bp==60 and step==28 else None
                        result=compare(frames,LARGE,policy,step,bp,ledger=moves)
                        table.append(dict(**meta,**result))
                        if moves:
                            details.extend(dict(coin=coin,**row) for row in moves)
                        if dynamic and bp in (10,60):
                            samples=[result]+[compare(frames,LARGE,policy,step,bp,i) for i in range(1,step)]
                            m=metrics(x["edge"] for x in samples)
                            phases.append(dict(**meta,policy=policy,review=step,cost_bp=bp,
                                               positive=sum(x["edge"]>1.e-12 for x in samples),**m))
                        if dynamic and bp==60:
                            for remove in (None,*LARGE):
                                keep=tuple(x for x in LARGE if x!=remove)
                                for inaccessible in (False,True):
                                    row=compare(frames,keep,policy,step,bp,miss=inaccessible)
                                    checks.append(dict(**meta,omit=remove or "-",**row))
    export_csv(out/"choice_cost_summary.csv",table)
    export_csv(out/"choice_cost_sensitivity.csv",checks)
    export_csv(out/"choice_cost_phase.csv",phases)
    export_csv(out/"choice_cost_decisions.csv",details)
    return artifact(out,"choice_cost",dict(rows=table,phases=phases,face=FACE,
         note="Financing only. Constant initial face. No price, capacity, default, lending, spot or gap guarantee."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    z=build(p.parse_args().out)
    for row in z["rows"]:
        if row["cost_bp"]==60 and row["period"]=="blocks" and row["policy"] in (FAST,STICKY,RESERVE):
            print(row["coin"],row["policy"],row["review"],row["starts"],
                  round(row["net"]*100,3),round(row["edge"]*100,3))
