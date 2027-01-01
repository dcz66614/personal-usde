"""Short-lived basis signals away from funding events. Uses simultaneous public book snapshots only."""
from __future__ import annotations
from collections import Counter
from dataclasses import dataclass,replace
from pathlib import Path
import argparse
from .pulse import (D,positive,grid,floor_step,dec,valid_quotes,time_span,MINUTE,
                    observations,cashflow)
from .common import CAPTURE, read,utc,metrics,export_csv,artifact
from .depth import veto


@dataclass(frozen=True)
class Mode:
    name:str="review"
    target:float=100.
    barrier:float=.0031
    lag:int=1
    limit:int=15
    retain:float=1.
    recheck:bool=True
    filter_alerts:bool=True
    gain_bp:int=10

    def __post_init__(self):
        if (not 5<=self.target<=100000 or not 0<=self.barrier<=.10 or not 1<=self.lag<=5 or
            not 5<=self.limit<=60 or not 0<self.retain<=1 or not 0<=self.gain_bp<=1000):
            raise ValueError("replay parameters")


def rules():
    safe=Mode()
    all_quotes=replace(safe,name="all",filter_alerts=False)
    result=[]
    for mode in (safe,all_quotes):
        for label,changes in [
              ("",{}),("_size25",dict(target=25.)),("_size250",dict(target=250.)),
              ("_size1000",dict(target=1000.)),("_less_depth",dict(retain=.20)),
              ("_stale_entry",dict(recheck=False)),("_later",dict(lag=3)),
              ("_hold30",dict(limit=30)),("_low",dict(barrier=.001)),("_high",dict(barrier=.005))]:
            result.append(replace(mode,name=mode.name+label,**changes))
    return result


@dataclass(frozen=True)
class Quote:
    t:int
    next:int
    edge:float
    flags:tuple
    spot:list
    future:list
    step:D
    minimum:D
    smin:D
    fmin:D


def clock(items):
    return [None if "error" in row else max(x["server"] for x in row["meta"].values()) for row in items]


def tape(items,config,notices,bulletins):
    quotes=[]
    stats=Counter()
    for sample in items:
        frame={}
        quotes.append(frame)
        if "error" in sample:
            continue
        for c,spec in sorted(config["linear"]["pairs"].items()):
            try:
                a,b=valid_quotes(sample,c)
                when=max(sample["meta"][k]["server"] for k in ("linear","spot"))
                next_=int(b[7])
                if not 0<next_-when<=8*60*MINUTE+1000:
                    stats["no_clock"]+=1
                    continue
                edge=float(positive(b[0])/positive(a[2])-1)
                if edge>=.001:
                    stats["10bp"]+=1
                    if edge>=.0031:
                        stats["31bp"]+=1
                positive(b[4])
                positive(b[5])
                s,f=spec["spot"],spec["perp"]
                flags=tuple(veto("Bybit",c,when,notices,bulletins)) if edge>=.001 else ()
                step=grid(s["step"],f["step"])
                frame[c]=Quote(when,next_,edge,flags,a,b,step,max(positive(s["minimum"]),positive(f["minimum"])),
                               dec(s["notional"]),dec(f["notional"]))
            except (ValueError,KeyError,ArithmeticError,TypeError):
                stats["invalid"]+=1
    return quotes,stats


def enough(z,q,mode,closing=False):
    i,j=(0,2) if closing else (2,0)
    return (q>0 and q>=z.minimum and q*positive(z.spot[i])>=z.smin and q*positive(z.future[j])>=z.fmin
            and q<=positive(z.spot[i+1])*dec(mode.retain) and q<=positive(z.future[j+1])*dec(mode.retain))


def size(z,mode):
    q=floor_step(dec(mode.target)/positive(z.spot[2]),z.step)
    if q*positive(z.spot[2])<D(".8")*dec(mode.target) or not enough(z,q,mode):
        return None
    return q


def proceeds(a,b,q):
    return cashflow((a.spot[2],a.future[0]),(b.spot[0],b.future[2]),q,a.future[4],0.)


def trial(frames,i,c,q,mode):
    b=frames[i][c]
    j=i+mode.lag
    z=frames[j].get(c)
    result=dict(label=mode.name,asset=c,start=utc(b.t),quoted_edge=b.edge,reviews=list(b.flags),
                decision=i,entry=j,final=j,price_path="SAMPLED_ONLY",holding=False)
    if z is None or not 0<z.t-b.t<=(mode.lag+.50)*MINUTE:
        return dict(result,state="OPEN_CLOCK")
    if z.next!=b.next or z.t+(mode.limit+2)*MINUTE>=z.next:
        return dict(result,state="OPEN_FUNDING_NEAR")
    if mode.recheck and (z.edge<mode.barrier or (z.flags and mode.filter_alerts)):
        return dict(result,state="VANISHED")
    if not enough(z,q,mode):
        return dict(result,state="OPEN_TOO_THIN")
    result.update(holding=True,entry_utc=utc(z.t),initial=z.edge,lag_ms=z.t-b.t)
    close_at=j+mode.limit
    prior=z
    floor_mult=0.
    for k in range(j,close_at+1):
        r=frames[k].get(c)
        if r is None or (k!=j and not 0<r.t-prior.t<=90000):
            return dict(result,state="HOLD_GAP",final=k)
        if r.t>=z.next or r.next!=z.next:
            return dict(result,state="SETTLEMENT_UNCERTAIN",final=k)
        prior=r
        floor_mult=max(floor_mult,float(r.future[4])/float(z.future[0]))
        # Only a sampled stress screen. No ability to observe an intraminute high.
        if 1+.97*4.727-.01<=floor_mult*1.05055:
            return dict(result,state="SAMPLED_FLOOR",final=k)
        if k==close_at:
            if not enough(r,q,mode,True):
                return dict(result,state="EXIT_TOO_THIN",final=k)
            p=proceeds(z,r,q)
            face=float(q*positive(z.future[0]))
            return dict(result,state="MODELED",final=k,exit_utc=utc(r.t),hold_ms=r.t-z.t,
                        observed_peak=floor_mult,reason="LIMIT" if k==j+mode.limit else "TARGET",
                        capital=(p["used"]*1.001+face*(4.727+.00055))/.90,**p)
        if (k>j and k+mode.lag<close_at and enough(r,q,mode,True)
                and proceeds(z,r,q)["net_bp"]>=mode.gain_bp):
            close_at=k+mode.lag
    raise AssertionError("no terminal sample")


def scan(frames,mode):
    groups=[]
    counts=Counter()
    end=len(frames)-mode.limit-mode.lag
    for i,signals in enumerate(frames[:max(0,end)]):
        eligible=[]
        for c,z in signals.items():
            if z.edge<mode.barrier:
                continue
            counts["quoted"]+=1
            if z.t+(mode.limit+mode.lag+2)*MINUTE>=z.next:
                counts["near_settlement"]+=1
                continue
            if mode.filter_alerts and z.flags:
                counts["notice"]+=1
                continue
            q=size(z,mode)
            if not q:
                counts["too_thin"]+=1
                continue
            eligible.append((-z.edge,c,q))
        if eligible:
            _,c,q=min(eligible)
            counts["decision"]+=1
            groups.append(trial(frames,i,c,q,mode))
    ok=[r for r in groups if r["state"]=="MODELED"]
    sequence=[]
    free_after=-1
    ready=True
    for r in groups:
        if r["decision"]<=free_after:
            continue
        free_after=r["final"]
        if r["state"]=="MODELED":
            sequence.append(r)
        elif r["holding"]:
            ready=False
            break
    stats=dict(**vars(mode),counts=dict(counts),states=dict(Counter(r["state"] for r in groups)),
          closed=len(ok),positive=sum(x["net"]>0 for x in ok),
          net_bp=metrics(x["net_bp"] for x in ok),names=sorted(set(x["asset"] for x in groups)),
          sequence_complete=ready,sequence_pairs=len(sequence),
          modeled_sum=sum(r["net"] for r in sequence) if ready and sequence else None,
          max_capital=max((r["capital"] for r in sequence),default=None))
    return stats,groups


def build(out,preview=False):
    items=observations()
    if len(items)!=320 and not preview:
        raise ValueError("need full sample")
    times=[x for x in clock(items) if x]
    if times!=sorted(set(times)):
        raise ValueError("unordered public snapshots")
    quotes,counts=tape(items,read(CAPTURE/"pulse/spec.json.gz"),read(CAPTURE/"reviewed_notices.json"),
                       read(CAPTURE/"notices.json.gz"))
    records=[]
    grid=[]
    for mode in rules():
        x,tests=scan(quotes,mode)
        grid.append(x)
        records.extend(tests)
    details=dict(stats=dict(counts),variants=grid,samples=len(items),observed=len(times),
          limit="Conditional price samples only. No interpolation, fill prediction or 24h annualization.")
    if preview:
        return details
    export_csv(out/"reversion_trials.csv",records,keys=None if records else ["label","asset","state"])
    export_csv(out/"reversion_summary.csv",grid)
    return artifact(out,"reversion",details)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("--preview",action="store_true")
    a=p.parse_args()
    z=build(a.out,a.preview)
    print(z["stats"])
    for x in z["variants"]:
        if x["name"] in ["review","review_low","all","all_low","all_size25","all_later"]:
            print(x["name"],x["counts"],x["states"],x["positive"],x["sequence_pairs"],x["modeled_sum"])
