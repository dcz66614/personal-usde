"""Falsify quarterly OHLC fills against contemporary *observed* market-side flow.

Aggregate prints say nothing about the queue of a hypothetical user. Matched bins
are diagnostics only; they are never substituted for verified execution.
"""
from __future__ import annotations
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from bisect import bisect_right
from pathlib import Path
from .collect_dated_ticks import plan,selection,local,job,BAND
from .common import read,CAPTURE,metrics,artifact,export_csv
from .quarter import coin_account,COIN_PAD,FUT_FEE,SPOT_FEE


@dataclass(frozen=True)
class Bounds:
    seconds:int=5
    until:int=60
    fraction:float=1.
    friction:float=.0005

    def __post_init__(self):
        if (self.seconds not in (1,5) or self.until not in (60,300)
            or self.fraction not in (.1,1.) or self.friction not in (.0005,.002)):
            raise ValueError("diagnostic scope")


def windows(rows,t,sign,duration):
    out={}
    for at,p,q,side in rows:
        if not (t<=at<t+BAND and side==sign):
            continue
        if p<=0 or q<=0 or sign not in (1,-1):
            raise ValueError("trade direction")
        key=(at-t)//(1000*duration)
        if key not in out:
            out[key]=[p,0.,at,at]
        y=out[key]
        y[0]=(max if sign==1 else min)(p,y[0])
        y[1]+=q
        y[2],y[3]=min(y[2],at),max(y[3],at)
    return out


def best_bid(rows,t,q):
    # Use a quote only if both its event time and matching-engine time are known by t.
    j=bisect_right(rows,t,key=lambda x:x[0])-1
    if j<0:
        return dict(status="NO_FRAME")
    event,bid,qty,ask,_,clock=rows[j]
    age=t-min(event,clock)
    fresh=0<=age<=1000 and max(event,clock)<=t
    return dict(status=("OLD_OR_ASYNC" if not fresh else ("SMALL" if qty<q else "VISIBLE")),
                bid=bid,ask=ask,quantity=qty,age_ms=age)


def test(row,face,groups,terms):
    f,s,e=groups
    cap=terms.until//terms.seconds
    unit=float(row["unit"])
    if face<=0 or face%unit:
        raise ValueError("integer contracts")
    lag=terms.friction
    pay=float(row["settle"])
    states=Counter()
    selected=None
    for j in range(cap):
        if j not in f or j not in s:
            continue
        states["overlap"]+=1
        px,qty,at,till=f[j]
        ask,bq,sp,sq=s[j]
        if qty*unit*terms.fraction<face:
            continue
        states["contracts"]+=1
        r=coin_account(face,px*(1-lag),ask*(1+lag),pay,pay)
        if bq*terms.fraction<r["coin0"]:
            continue
        selected=dict(slot=j,wait_s=j*terms.seconds,width_ms=max(till,sq)-min(at,sp),
                      future=px,spot=ask,contract_qty=qty,spot_qty=bq,
                      top_fraction=max(face/(qty*unit),r["coin0"]/bq),sell_qty=r["coin_exit"],
                      net_basis=(px*(1-lag)/(ask*(1+lag))-1),cost=r["cost"])
        break
    if selected is None:
        return dict(state="NO_JOINT_FLOW",**states)
    for j in range(cap):
        if j not in e or e[j][1]*terms.fraction<selected["sell_qty"]:
            continue
        sell=e[j][0]
        r=coin_account(face,selected["future"]*(1-lag),selected["spot"]*(1+lag),
                       sell*(1-lag),pay)
        old=float(row["pnl"])/float(row["face"])*face
        return dict(state="BOTH_FLOW",**selected,sale_price=sell,exit_wait_s=j*terms.seconds,
                    exit_fraction=r["coin_exit"]/e[j][1],exit_slip=sell/pay-1,
                    net=r["pnl"],old=old,change=r["pnl"]-old,extra_cash=r["cost"]-
                    float(row["cost"])*face/float(row["face"]),loss=r["pnl"]<0)
    return dict(state="NO_SALE_FLOW",**selected)


def summarize(rows):
    keys=("policy","size","seconds","until","fraction","friction")
    sets={}
    for x in rows:
        sets.setdefault(tuple(x[k] for k in keys),[]).append(x)
    summary=[]
    for vals,sub in sets.items():
        complete=[x for x in sub if x["state"]=="BOTH_FLOW"]
        labels=dict(zip(keys,vals))
        old=sum(x["old"] for x in complete) if complete else None
        net=sum(x["net"] for x in complete) if complete else None
        summary.append(dict(**labels,n=len(sub),states=dict(Counter(x["state"] for x in sub)),
                            matched=len(complete),wins=sum(x["net"]>0 for x in complete),
                            verified_delivery=sum(x["source"]=="REPORTED" for x in complete),
                            extra_cash_max=max((x["extra_cash"] for x in complete),default=None),
                            entry_wait=metrics(x["wait_s"] for x in complete),
                            exit_wait=metrics(x["exit_wait_s"] for x in complete),
                            partial_old=old,partial_net=net,full_net=net if len(complete)==len(sub) else None))
    return summary


def audit(out):
    root=CAPTURE/"dated_ticks"
    ledger=selection(out)
    scope=plan(ledger)
    if read(root/"plan.json")!=scope:
        raise ValueError("contract selection drift")
    inventory=[]
    values=[]
    tops=[]
    observations=[]
    for c in scope:
        data={}
        for k in ("inverse","spot_entry","spot_exit","bid"):
            x=read(local(root,c,k))
            if x["plan"]!=c or x["kind"]!=k or x["clock"]!=job(c,k)[1]:
                raise ValueError("contract identity")
            data[k]=x
            inventory.append(dict(contract=c["contract"],kind=k,status=x["status"],clock=x["clock"],
                                **{n:x["source"][n] for n in ("url","sha256","length")},
                                records=len(x.get("rows",[])),reversals=x.get("reversed_time"),
                                time_divisor=x.get("divisor")))
        ready=all(data[k]["status"]=="VERIFIED" for k in ("inverse","spot_entry","spot_exit"))
        trades=[x for x in ledger if x["contract"]==c["contract"]]
        if not trades or any(r["executed"]!="True" for r in trades):
            raise ValueError("calendar changed")
        entry=c["entry"]
        for k in ("inverse","spot_entry","spot_exit"):
            target=data[k]["clock"]
            want=1 if k=="spot_entry" else -1
            ticks=[x for x in data[k].get("rows",[]) if x[0]>=target]
            directional=[x for x in ticks if x[3]==want]
            sample=trades[0]
            ref={"inverse":float(sample["entry"])/.9995,"spot_entry":float(sample["buy"])/1.0005,
                 "spot_exit":float(sample["spot_exit"])}[k]
            observations.append(dict(contract=c["contract"],leg=k,
                      first_ms=ticks[0][0]-target if ticks else None,ref=ref,
                      error_bp=1e4*(ticks[0][1]/ref-1) if ticks else None,
                      correct_side_ms=directional[0][0]-target if directional else None,
                      correct_side_price=directional[0][1] if directional else None))
        @lru_cache(maxsize=2)
        def prepare(sec):
            return (windows(data["inverse"]["rows"],entry,-1,sec),
                    windows(data["spot_entry"]["rows"],entry,1,sec),
                    windows(data["spot_exit"]["rows"],c["sale"],-1,sec))
        for row in trades:
            for size in ("100","1000","original"):
                face=int(float(row["face"])) if size=="original" else int(size)
                label=dict(contract=c["contract"],policy=row["policy"],size=size,face=face,
                           coin=c["coin"],source=row["source"],year=row["year"])
                for off in (0,3000,10000):
                    t=entry+off
                    top=best_bid(data["bid"]["rows"],t,face/float(row["unit"])) if (
                        data["bid"]["status"]=="VERIFIED") else dict(status="NO_ARCHIVE")
                    tops.append(dict(**label,off=off,**top))
                for sec in (1,5):
                    for until in (60,300):
                        for fraction in (1.,.1):
                            for slip in (.0005,.002):
                                a=Bounds(sec,until,fraction,slip)
                                state=test(row,face,prepare(sec),a) if ready else dict(state="NO_FILE")
                                values.append(dict(**label,**vars(a),**state))
    return inventory,observations,tops,values


def build(out):
    inventory,obs,tops,values=audit(out)
    summary=summarize(values)
    for name,rows in (("archives",inventory),("first",obs),("bids",tops),("trades",values),("summary",summary)):
        export_csv(out/("dated_ticks_"+name+".csv"),rows)
    normal=[v for v in summary if v["friction"]==.0005 and v["seconds"]==5 and v["until"]==60]
    return artifact(out,"dated_ticks",dict(coverage=dict(Counter(x["status"] for x in inventory)),
                    best_bid=dict(Counter(x["status"] for x in tops if x["size"]=="original" and x["off"]==3000)),
                    ordinary=normal,note="Observed taker prints per bin, not filled orders or actual portfolio P&L."))


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    build(p.parse_args().out)
