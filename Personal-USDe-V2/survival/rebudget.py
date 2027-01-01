"""Fixed invitations and liquidation-protected coin sizing, conditional on dated depth."""
from __future__ import annotations
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
import csv
from .common import START, HOUR, END, DAY, CAPTURE, read, utc, rates, day, timestamp, artifact, export_csv
from .hourly import series
from .panel import point,load_asset
from .sync import price,quote,fresh,point as slate
from .collect_sync import DELAYS,path,ms

BEGIN=timestamp("2026-01-01")


@dataclass(frozen=True)
class Budget:
    cap:int=5000
    share:float=.9
    capital:float=5000.
    idle:bool=True
    forecast:int=0
    slip:float=.0005
    delay:int=3000

    def __post_init__(self):
        if (not 5<=self.cap<=5000 or not 0<self.share<=.9 or self.forecast not in (0,28,84)
            or not 200<=self.capital<=10000 or not 0<=self.slip<=.005 or self.delay not in DELAYS):
            raise ValueError("unregistered budget")


def factor(table,start,end):
    if start>end:
        raise ValueError("negative accrual")
    y=1.
    while start<end:
        d=start//DAY*DAY
        t=min(end,d+DAY)
        y*=(1+table[d]/365)**((t-start)/DAY)
        start=t
    return y


def invitations(out):
    with (out/"corebook_positions.csv").open(encoding="utf-8-sig") as f:
        rows=[x for x in csv.DictReader(f) if x["year"]=="2026"]
    if len(rows)!=7:
        raise ValueError("the published invitations changed")
    cases=[]
    @lru_cache(maxsize=6)
    def learn(c):
        return load_asset(c,"Bybit","inverse")[0],series(c,"Bybit")
    for r in rows:
        c=r["coin"]
        a,b=ms(r["start"]),ms(r["end"])
        d=(a-START)//DAY
        bars,tape=learn(c)
        signal=point(c,bars[d-29:d-1])
        if not signal:
            raise ValueError("frozen signal missing")
        forecast=min(signal.short,signal.long,.0008)
        grid={}
        for t in (a,b):
            item=dict(asset=c,day=day(t))
            data=[read(path(CAPTURE/"corebook",item,k)) for k in ("book_spot","book_inverse")]
            for lag in DELAYS:
                books=[slate(obj,t+lag) for obj in data]
                grid[t+lag]=books if fresh(quote(*books),5) else None
        h=(a-START)//HOUR
        j=(b-START)//HOUR
        if not all(tape[h:j+1]):
            raise ValueError("mark interval")
        credit=sum(x.coin_payment for x in tape[h+1:j+1])
        old=float(r["funding"])/float(r["exit_spot"])/float(r["face"])
        if abs(credit-old)>1e-9*max(1.,abs(old)):
            raise ValueError("settlement arithmetic")
        cases.append(dict(coin=c,start=a,end=b,grid=grid,rate=forecast,prior_mark=tape[h-1].mc,
                   hours=tape[h:j+1],max_face=int(float(r["face"])),credit=credit))
    return cases


def gate(entry,cash,original,pct,rule,rate,prior,horizon):
    # Uses the same book for an immediate unwind, not a hypothetical future bid.
    # No look-ahead at exit size, cost or funding.
    max_q=min(original,rule.cap)
    left,right=5,max_q
    best=None
    while left<=right:
        q=(left+right)//2
        z=price([entry,entry],q,0.,rule.slip)
        if z["result"]!="PRICED" or z["cost"]>cash*pct:
            right=q-1
        else:
            best=(q,z)
            left=q+1
    if not best:
        return None,"SIZE",None
    q,z=best
    n=min(rule.forecast,horizon)
    carry=max(0.,rate)*q*n
    cost=max(0.,-z["net"])
    minimum=z["cost"]*(prior+.02)*n/365+cost+.0008*q
    score=carry-minimum
    if rule.forecast and (not n or score<=0):
        return None,"NOT_PAID",score
    return best,"SELECTED",score


def envelope(case,short):
    over=.03/short
    level=1e9
    income=0.
    for i,h in enumerate(case["hours"]):
        if i:
            income+=min(0.,h.coin_payment)
        spare=over+income
        worst=spare*h.mo if i==len(case["hours"])-1 else spare*(h.mh if spare<0 else h.ml)
        level=min(level,worst)
    return level


def simulate(cases,table,rule):
    total=rule.capital
    interest=0.
    cursor=BEGIN
    choices=Counter()
    records=[]
    status="COMPLETE"
    def idle(balance,end):
        nonlocal cursor,interest
        gain=balance*(factor(table,cursor,end)-1.) if rule.idle else 0.
        cursor=end
        interest+=gain
        return balance+gain
    for item in cases:
        a,b=item["start"]+rule.delay,item["end"]+rule.delay
        total=idle(total,a)
        entry=item["grid"][a]
        if not entry:
            choices["entry_unknown"]+=1
            continue
        prior=table[a//DAY*DAY]
        selected,why,score=gate(entry,total,item["max_face"],rule.share,rule,item["rate"],prior,
                                (END-item["start"]//DAY*DAY)//DAY)
        if not selected:
            choices[why]+=1
            continue
        q,z=selected
        if min(item["prior_mark"],item["hours"][0].mo)*.03/z["future_short"]<=.02:
            choices["reserve"]+=1
            continue
        floor=envelope(item,z["future_short"])
        if floor+1<=.05055:
            status="MODEL_FLOOR"
            break
        exit_book=item["grid"][b]
        if not exit_book:
            status="UNKNOWN_EXIT"
            break
        actual=price([entry,exit_book],q,item["credit"],rule.slip)
        if actual["result"]!="PRICED":
            status="THIN_EXIT"
            break
        if abs(actual["cost"]-z["cost"])>1e-7:
            raise ValueError("cost changed with exit")
        amount=z["cost"]
        later=idle(total-amount,b)
        total=later+amount+actual["net"]
        bill=amount*(factor(table,a,b)-1)
        records.append(dict(coin=item["coin"],entered=utc(a),closed=utc(b),q=q,locked=amount,
                            bill=bill,net=actual["net"],excess=actual["net"]-bill,
                            closed_balance=total,entry_test=score,spare=floor,
                            below_extra=floor<.02,instant_cost=-z["net"]))
    finished=status=="COMPLETE"
    net=sum(r["net"] for r in records)
    bench=rule.capital*factor(table,BEGIN,END)
    total=idle(total,END) if finished else None
    if finished and abs(total-rule.capital-interest-net)>1e-6:
        raise ValueError("cash reconciliation")
    return dict(**vars(rule),state=status,unselected=dict(choices),trades=len(records),cash_only=bench,
           short_reserve=sum(r["below_extra"] for r in records),interest=interest,net_closed=net,
           bill_on_used=sum(r["bill"] for r in records),ending=total,
           conditional_return=total/rule.capital-1 if finished else None,
           excess=total-bench if finished else None),records


def build(out):
    cases=invitations(out)
    q=rates()
    rows,ledger=[],[]
    for amount in (200,1000,5000,10000):
        for share in (.2,.9):
            for cap in (25,100,200,500,1000,2000,5000):
                for idle in (True,False):
                    for horizon in (0,28,84):
                        for lag in (DELAYS if amount==5000 and cap in (100,5000) and idle else (3000,)):
                            for slip in ((0.,.0005,.002) if amount==5000 and lag==3000 and idle and cap in (100,5000) else (.0005,)):
                                rule=Budget(cap,share,amount,idle,horizon,slip,lag)
                                row,trades=simulate(cases,q,rule)
                                rows.append(row)
                                ledger.extend(dict(**vars(rule),**r) for r in trades)
    export_csv(out/"rebudget_cases.csv",rows)
    export_csv(out/"rebudget_positions.csv",ledger)
    return artifact(out,"rebudget",dict(rows=rows,
      note="Seven fixed invitations only. This scenario does not reselect dates after seeing changed costs or margin."))


if __name__=="__main__":
    from pathlib import Path
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    build(p.parse_args().out)
