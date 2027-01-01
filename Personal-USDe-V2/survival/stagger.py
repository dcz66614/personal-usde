"""Two separate confirmation clocks. No use of margin before spot has arrived."""
from __future__ import annotations
from dataclasses import dataclass, replace
from math import floor
from collections import Counter
from .slates import (Rule, selections, load_group, actual_events, opening, checks,
                     utc, timestamp, DAY, day, RESOLUTION, LAG, file, CAPTURE,
                     series, read, walk, receipts, premium, artifact, export_csv)


@dataclass(frozen=True)
class Treatment:
    delay:int=1
    block:bool=False
    fee_spot:float=.001
    fee_future:float=.00055
    pad:float=.03

    def __post_init__(self):
        if (not 0<=self.delay<=20 or self.fee_spot!=.001 or self.fee_future!=.00055 or self.pad!=.03):
            raise ValueError("delay or costs")


def spot_sides(root,c,begin,end):
    points=[]
    for dt in range(timestamp(begin),timestamp(end)+DAY,DAY):
        p=file(root,dict(asset=c,day=day(dt),kind="book_spot"))
        v=read(p)
        for j,book in enumerate(v["rows"]):
            t=dt+LAG+RESOLUTION*j
            if book[0]!="OK":
                points.append((t,None,None))
                continue
            age=(t-min(book[1],book[2] or book[1]))/1000
            points.append((t,age,dict(b=book[4],a=book[5])))
    return points


def buy(pair,r,leg):
    s,f=pair
    p=walk(f["b"],r.face,True)
    if p is None:
        return None
    take=r.face*(1+leg.pad+leg.fee_future)/(p*(1-r.slip))
    debit=take/(1-leg.fee_spot)
    ask=walk(s["a"],debit)
    if ask is None:
        return None
    return dict(coin_qty=take,spot_entry=ask,buy_cost=debit*ask*(1+r.slip))


def cover(pair,paid,r,leg):
    if not pair or leg.block:
        return None
    s,f=pair
    # Ask for no more than the integer amount truly funded at the new inverse bid.
    v=walk(f["b"],r.face,True)
    if not v:
        return None
    q=min(int(r.face),floor(paid["coin_qty"]*v*(1-r.slip)/(1+leg.pad+leg.fee_future)+1e-9))
    if q<5:
        return None
    bid=walk(f["b"],q,True)
    short=bid*(1-r.slip)
    ask=walk(s["a"],q*(1+leg.pad+leg.fee_future)/(bid*(1-leg.fee_spot)))
    if ask is None:
        return None
    if min(premium(ask,bid),premium(paid["spot_entry"],bid))+1e-7<r.threshold:
        return None
    free=paid["coin_qty"]/q-(1+leg.fee_future)/short
    if free*short+1e-9<leg.pad:
        raise ValueError("borrowed collateral")
    return dict(q=q,short=short,extra_per_face=free,entry_premium=premium(ask,bid),
                actual_buffer=free*short)


def proceeds(s,native,rule,leg):
    if not s or native<=0:
        return None
    p=walk(s["b"],native)
    if p is None:
        return None
    return native*p*(1-rule.slip)*(1-leg.fee_spot)


def near_quote(pair,h,credit,r,leg):
    if not pair:
        return None
    back=walk(pair[1]["a"],h["q"],True)
    if back is None:
        return None
    back*=1+r.slip
    released=h["q"]*((1-leg.fee_future)/back+h["extra_per_face"]+credit)
    dollars=proceeds(pair[0],released,r,leg)
    if dollars is None:
        return None
    return dict(back=back,released=released,now_net=dollars-h["buy_cost"])


def active(grid,j,age):
    if not 0<=j<len(grid):
        return None
    _,old,books=grid[j]
    return books if books is not None and old is not None and old<=age else None


def run(grid,spot,bars,events,r,leg):
    """Every leg moves the clock. No reuse, retroactive target or missing-leg credit."""
    if len(grid)!=len(spot) or any(x[0]!=y[0] for x,y in zip(grid,spot)):
        raise ValueError("quote clocks disagree")
    status="COMPLETE"
    unknown=None
    hist=[]
    stats=Counter()
    hits=0
    j=0
    while j+r.limit+r.wait*2+leg.delay*2<len(grid):
        pair=active(grid,j,r.age)
        edge=opening(pair,r) if pair else None
        hits=hits+1 if edge is not None and edge+1e-7>=r.threshold else 0
        if hits<r.confirm:
            j+=1
            continue
        hits=0
        stats["nominated"]+=1
        j+=r.wait
        pair=active(grid,j,r.age)
        edge=opening(pair,r) if pair else None
        paid=buy(pair,r,leg) if edge is not None and edge+1e-7>=r.threshold else None
        if not paid:
            stats["vanished"]+=1
            j+=1
            continue
        stats["cash_spent"]+=1
        entry=grid[j][0]
        j+=leg.delay
        t=grid[j][0]
        candidate=cover(active(grid,j,r.age),paid,r,leg)
        if not candidate:
            # Reversal when the original opportunity or collateral credit failed.
            dollars=proceeds(active(spot,j,r.age),paid["coin_qty"],r,leg)
            if dollars is None:
                status,unknown="UNHEDGED_SPOT",utc(t)
                break
            hist.append(dict(start=utc(entry),covered=None,done=utc(t),reason="abort",
                             q=0,net=dollars-paid["buy_cost"],**paid))
            if leg.block:
                stats["halted"]=1
                break
            j+=1
            continue
        stats["hedged"]+=1
        h={**paid,**candidate}
        opening_qty=paid["coin_qty"]/(1-leg.fee_spot)
        parallel_ask=walk(active(grid,j,r.age)[0]["a"],opening_qty)
        h["first_gap_effect"]=None if parallel_ask is None else (
            opening_qty*parallel_ask*(1+r.slip)-paid["buy_cost"])
        start_cover=j
        requested=reason=first_net=None
        blind=0
        while True:
            j+=1
            if j>=len(grid):
                status,unknown="HEDGE_AT_END",utc(t)
                break
            here=grid[j][0]
            credit=receipts(events,t,here)
            if not credit:
                status,unknown="UNVERIFIED_FUNDING",utc(here)
                break
            income,debits,n=credit
            mark=near_quote(active(grid,j,r.age),h,income,r,leg)
            if requested is None:
                blind=0 if mark else blind+1
                if blind>=4:
                    reason="blind"
                elif mark and mark["now_net"]/h["q"]*1e4>=r.target:
                    reason="target"
                elif j-start_cover>=r.limit:
                    reason="timeout"
                if reason:
                    first_net=mark["now_net"] if mark else None
                    requested=j+r.wait
                continue
            if j<requested:
                continue
            if not mark:
                status,unknown="PAIR_EXIT_UNVERIFIED",utc(here)
                break
            stress=checks(bars,t,here,h["short"],debits+h["extra_per_face"]-leg.pad/h["short"])
            if stress["envelope"] in ("MODEL_FLOOR","UNKNOWN"):
                status,unknown="UNVERIFIED_MARGIN",utc(here)
                break
            j+=leg.delay
            sold=proceeds(active(spot,j,r.age),mark["released"],r,leg)
            if sold is None:
                status,unknown="COIN_NOT_SOLD",utc(here)
                break
            hist.append(dict(start=utc(entry),covered=utc(t),bought_back=utc(here),
                       done=utc(grid[j][0]),reason=reason,net=sold-h["buy_cost"],at_signal=first_net,
                       second_leg_effect=sold-h["buy_cost"]-mark["now_net"],settlements=n,
                       **h,**stress))
            j+=1
            break
        if status!="COMPLETE":
            break
    total=sum(x["net"] for x in hist)
    return dict(status=status,unknown=unknown,halted=stats["halted"],cash_bought=stats["cash_spent"],hedges=stats["hedged"],
                aborted=sum(x["q"]==0 for x in hist),truncated=sum(0<x["q"]<r.face for x in hist),
                aborted_net=sum(x["net"] for x in hist if x["q"]==0),
                on_entry=sum(x["first_gap_effect"] for x in hist if x.get("first_gap_effect") is not None),
                blind_entry=sum(x.get("first_gap_effect") is None and x["q"]>0 for x in hist),
                on_exit=sum(x.get("second_leg_effect",0.) for x in hist),
                finished=len(hist),wins=sum(x["net"]>0 for x in hist),closed_pnl=total,
                qualified=total if status=="COMPLETE" else None),hist

def treatments():
    for face in (25.,100.,1000.):
        r=Rule(face=face)
        for lag in (0,1,4,20):
            yield "delay",r,Treatment(lag)
        for lag in (1,4):
            yield "denied",r,Treatment(lag,True)
        yield "narrow",replace(r,narrow=True),Treatment(1)
        yield "high",replace(r,threshold=100.),Treatment(1)


def evaluate(root,g,c,begin,end):
    labels=dict(group=g,coin=c,begin=begin,end=end)
    _,grid,issue=load_group(root,c,begin,end)
    if grid is not None:
        s=spot_sides(root,c,begin,end)
        bars=series(c,"Bybit")
        events=[(t,n) for t,n in actual_events(c,bars) if timestamp(begin)<=t<timestamp(end)+DAY]
    rows,ledger=[],[]
    for mode,r,leg in treatments():
        k=dict(**labels,mode=mode,face=r.face,lag=leg.delay*RESOLUTION/1e3)
        if grid is None:
            rows.append(dict(**k,status="ARCHIVE_UNAVAILABLE",issue=issue))
        else:
            a,b=run(grid,s,bars,events,r,leg)
            rows.append(dict(**k,**a))
            ledger.extend(dict(**k,**x) for x in b)
    return rows,ledger


def summarize(rows):
    groups={}
    for row in rows:
        groups.setdefault(tuple(row[k] for k in ("group","mode","face","lag")),[]).append(row)
    result=[]
    for (g,mode,f,lag),members in groups.items():
        def count(k):
            return sum(x.get(k,0) for x in members)
        good=[x for x in members if x["status"]=="COMPLETE"]
        result.append(dict(group=g,mode=mode,face=f,lag=lag,total=len(members),complete=len(good),
                           states=dict(Counter(x["status"] for x in members)),
                           buys=count("cash_bought"),hedges=count("hedges"),aborts=count("aborted"),
                           smaller=count("truncated"),closed=count("finished"),wins=count("wins"),
                           pnl=count("closed_pnl"),aborted_net=count("aborted_net"),halted=count("halted"),
                           first_gap=count("on_entry"),missing_first=count("blind_entry"),
                           last_gap=count("on_exit"),comparable=sum(x["qualified"] for x in good)
                           if len(members)==len(good) else None))
    return result


def build(out):
    audit,history=[],[]
    for args in selections():
        x,y=evaluate(CAPTURE/"slates",*args)
        audit.extend(x)
        history.extend(y)
    totals=summarize(audit)
    export_csv(out/"stagger_paths.csv",audit)
    export_csv(out/"stagger_ledger.csv",history,keys=None if history else ["group","coin"])
    export_csv(out/"stagger_summary.csv",totals)
    return artifact(out,"stagger",dict(cases=totals,note="Paid spot first. No partial trade counts as zero profit."))


if __name__=="__main__":
    from pathlib import Path
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    build(p.parse_args().out)
