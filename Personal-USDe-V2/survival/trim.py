"""Historical cash-and-carry reductions under isolated margin and two cash ledgers."""
from __future__ import annotations
import argparse
from dataclasses import dataclass,replace
from pathlib import Path
from math import floor
from collections import Counter
import csv
from .common import (HOUR,read,atlas,metrics,utc,timestamp,rates,accrue,export_csv,artifact)
from .split import ROOT,Policy,prior,select,read_period,event_ledger,period_events,contracts


@dataclass(frozen=True)
class Trim:
    name:str="partial"
    budget:Policy=Policy("five",jump=5.)
    trigger:float=2.
    reset:float=2.5
    wait:int=1
    flatten:bool=False

    def __post_init__(self):
        if not 0<=self.wait<=24 or not 1.<self.trigger<=self.reset<=8.:
            raise ValueError("invalid delay or threshold")


def rules():
    v=Trim()
    basic=Trim("one_partial",Policy("one"),1.5,1.7)
    return (v,replace(v,name="flat",flatten=True),replace(v,name="wait6",wait=6),
            replace(v,name="wait24",wait=24),replace(v,name="earlier",trigger=3.,reset=3.5),
            replace(v,name="later",trigger=1.5,reset=1.8),
            replace(v,name="stress",budget=replace(v.budget,slip=.005)),
            basic,replace(basic,name="one_flat",flatten=True),replace(basic,name="one_wait6",wait=6))


def remaining(cash,q,entry,mark,known_close,mm,step,minimum,rule):
    """Known at an hourly close only. Budget for buying back all shorts on this exchange alone."""
    if min(q,entry,mark,known_close,mm,step,minimum)<=0 or not 0<=mm<=.5:
        raise ValueError("invalid contract input")
    upper=mark*(1+2*mm+.015)
    if cash+q*(entry-rule.trigger*upper)>0:
        return None
    if rule.flatten:
        return 0.
    cost=known_close*(1.+rule.budget.slip)*(1.+rule.budget.future_fee)
    # At today's proxy, cash' = cash + (q-r)*(entry-cost).
    # Requiring cash' + r*(entry-reset*upper)>0 gives the bound below.
    denom=rule.reset*upper-cost
    free_if_flat=cash+q*(entry-cost)
    if denom<=0. or free_if_flat<=0.:
        return 0.
    units=min(floor(free_if_flat/denom/step-1e-9),floor((q-minimum)/step+1e-8))
    return 0. if units*step<minimum-1e-10*step else units*step


def assumed_cash(posted,original,realized,closed_fee,loss,policy):
    # No unexplained cash transfer and no credit for uncollected positive funding.
    return (.97*posted*original-policy.buffer_debit*original+loss-closed_fee+
            min(realized,0.)+.97*max(realized,0.))


def run(item,spot,swap,mark,events,inst,levels,qbill,face,rule):
    a,b=timestamp(item["start"])-HOUR,timestamp(item["end"])-HOUR
    venue=select(spot,swap,mark,a,face)
    tag=dict(coin=item["coin"],start=item["start"],target=face,variant=rule.name,
             base=rule.budget.name,selected=not venue["block"],venue=venue.get("venue"))
    def skip(s):
        return dict(tag,state=s),[]
    if venue["block"]:
        return skip("SCREEN_OUT")
    if events is None:
        return skip("CLOCK_GAP")
    s=spot[venue["venue"]]
    if a not in s or a not in swap or min(s[a].quote,swap[a].quote)<=0.:
        return skip("OPEN_GAP")
    p=rule.budget
    entry=swap[a].o*(1-p.slip)
    buy=s[a].o*(1+p.slip)
    size=contracts(inst,levels,entry,face)
    if not size:
        return skip("LOT_OR_TIER")
    q0=q=size["qty"]
    mm=size["mm"]
    posted=p.posted(mm)
    original=q*entry
    unit=float(inst["ctVal"])*float(inst["ctMult"])
    step=unit*float(inst["lotSz"])
    minimum=unit*float(inst["minSz"])
    spot_cost=q*buy*(1+p.spot_fee)
    initial_fee=p.future_fee*original
    capital=(posted*original+spot_cost+initial_fee)/(1-p.reserve)
    tag.update(entry=entry,capital=capital,posted=posted,qty=q0)
    actions=[]
    pending=None
    realized=proceeds=held=received=loss=closed_fee=spot_fee=0.
    least=1.e30
    missed=False
    first_warning=None
    peak=0.
    def end(s,t):
        return dict(tag,state=s,clock=utc(t),first_warning=first_warning,high=peak,low_room=least,
              events=len(actions),thin=any(r["thin"] for r in actions),remaining=q/q0,late=missed,
              short_realized=realized,short_fees=closed_fee,funding=received,
              spot_cash=proceeds,face_held_hours=held),actions
    for t in range(a,b+HOUR,HOUR):
        if t not in mark or t not in s or t not in swap:
            return end("HELD_GAP",t)
        z=mark[t]
        if t>a and t in events:
            pay=q*events[t]*z.o
            received+=pay
            loss+=min(pay,0.)
        cash=assumed_cash(posted,original,realized,closed_fee,loss,p)
        charge=1+mm+max(p.future_fee,.0006)
        peak=max(peak,z.o/entry)
        least=min(least,(cash+q*(entry-z.o*charge))/original)
        if least<=0:
            return end("FLOOR_BEFORE_OPEN_EXIT",t)
        if t==b or pending and pending[0]==t:
            keep=0. if t==b else pending[1]
            source=utc(pending[2]) if t!=b else None
            if min(s[t].quote,swap[t].quote)<=0.:
                return end("EXIT_UNKNOWN",t)
            reduction=q-keep
            if reduction<minimum-1e-8*step or keep<0. or keep>=q:
                raise ValueError("invalid reduction lot")
            sale=s[t].o*(1-p.slip)
            close=swap[t].o*(1+p.slip)
            av=prior(s,t)
            bv=prior(swap,t)
            thin=(not av or not bv or reduction*sale>.001*av[0] or reduction*close>.001*bv[0])
            result=reduction*(entry-close)
            realized+=result
            closed_fee+=reduction*close*p.future_fee
            proceeds+=reduction*sale*(1.-p.spot_fee)
            spot_fee+=reduction*sale*p.spot_fee
            actions.append(dict(coin=item["coin"],start=item["start"],variant=rule.name,target=face,
                        decision_close=source,open_at=utc(t),close=close,sale=sale,thin=thin,
                        fraction_sold=reduction/q0,kept=keep/q0,short_pnl=result,realized=realized,
                        taker_part=max(reduction*sale/s[t].quote,reduction*close/swap[t].quote)))
            q=keep
            pending=None
            cash=assumed_cash(posted,original,realized,closed_fee,loss,p)
            if cash+q*(entry-z.o*charge)<=0:
                return end("FLOOR_AT_FILL",t)
            if not keep:
                break
        held+=q/q0
        peak=max(peak,z.h/entry)
        least=min(least,(cash+q*(entry-z.h*charge))/original)
        if least<=0:
            return end("FLOOR_INTRAHOUR",t)
        if pending is None:
            target=remaining(cash,q,entry,z.c,swap[t].c,mm,step,minimum,rule)
            if target is not None:
                if first_warning is None:
                    first_warning=utc(t+HOUR)
                pending=(t+(rule.wait+1)*HOUR,target,t+HOUR)
        elif cash+q*(entry-z.h*(1+2*mm+.015))<=0:
            missed=True
    if q or abs(sum(x["fraction_sold"] for x in actions)-1)>1e-8:
        raise ValueError("unclosed path")
    fees=initial_fee+closed_fee+spot_cost-q0*buy+spot_fee
    pnl=proceeds-spot_cost+received+realized-closed_fee-initial_fee
    cross=sum(r["fraction_sold"]*q0*(entry-buy+r["sale"]-r["close"]) for r in actions)
    if abs(pnl-(cross+received-fees))>1.e-6:
        raise ValueError("two-wallet imbalance")
    r,_=end("END" if t==b else "EARLY",t)
    return dict(r,profit=pnl,fees=fees,window=pnl/capital,equivalent365=pnl/capital*365/28,
          beat=pnl/capital>qbill,basis=cross,worst_part=max(x["taker_part"] for x in actions)),actions


def build(out):
    # Compare only where the static reference has the same native amount and known clock.
    with (out/"split_windows.csv").open("r",encoding="utf-8-sig") as f:
        base={(r["coin"],r["start"],float(r["face_target"]),r["case"]):r for r in csv.DictReader(f)}
    plan=read(ROOT/"selection.json")
    costs=rates()
    ledger=event_ledger(plan)
    specs={x["instId"]:x for x in atlas("ok_swapspec")["data"]}
    results=[]
    notes=[]
    for item in plan:
        c=item["coin"]
        if base[c,item["start"],100.,"five"]["block"]:
            continue
        a=timestamp(item["start"])-HOUR
        b=timestamp(item["end"])-HOUR
        qbill=accrue(costs,a,b)
        s={k:read_period(ROOT,item,k) for k in item["spots"]}
        f=read_period(ROOT,item,"swap")
        m=read_period(ROOT,item,"mark")
        events=period_events(ledger,item)
        inst=specs[c+"-USDT-SWAP"]
        levels=read(ROOT/"risk"/(c+".json.gz"))["rows"]["data"]
        for amount in (100.,500.):
            for rule in rules():
                ref=base[c,item["start"],amount,rule.budget.name]
                if ref["block"]:
                    continue
                result,changes=run(item,s,f,m,events,inst,levels,qbill,amount,rule)
                if not result["selected"]:
                    raise ValueError("unmatched window")
                val=float(ref["simple_return"]) if ref["simple_return"] else None
                if (val is not None and len(changes)==1 and result["state"]=="END"
                    and rule.name!="stress" and abs(val-result["window"])>1.e-9):
                    raise ValueError("disagree on untouched path")
                result.update(control=ref["state"],prior=ref["prior"],ref_window=val,
                         delta_bp=(result["window"]-val)*10000 if val is not None and "window" in result else None)
                results.append(result)
                notes.extend(changes)
    scores=[]
    for amount in (100.,500.):
        for rule in rules():
            z=[x for x in results if x["target"]==amount and x["variant"]==rule.name]
            ok=[x for x in z if "profit" in x]
            before=[x for x in z if x["control"]=="FLOOR_BREACH"]
            scores.append(dict(target=amount,variant=rule.name,count=len(z),completed=len(ok),
                states=dict(Counter(x["state"] for x in z)),broken=sum(x["state"].startswith("FLOOR") for x in z),
                initial_broken=len(before),recovered=sum("window" in x for x in before),
                thin=sum(x["thin"] for x in ok),multi=sum(x["events"]>1 for x in ok),
                positive=sum(x["profit"]>0 for x in ok),beats=sum(x["beat"] for x in ok),
                over13=sum(x["equivalent365"]>.13 for x in ok),
                equivalent365=metrics(x["equivalent365"] for x in ok),
                delta_bp=metrics(x["delta_bp"] for x in ok),
                worst_part=max((x["worst_part"] for x in ok),default=None)))
    export_csv(out/"trim_cases.csv",results)
    export_csv(out/"trim_actions.csv",notes)
    export_csv(out/"trim_stats.csv",scores)
    return artifact(out,"trim",dict(summary=scores,
          examples=[x for x in results if x["control"]=="FLOOR_BREACH" and x["base"]=="five"],
          note="Capital remains committed through the same 28-day window. Broken paths carry no invented exit."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    z=build(p.parse_args().out)
    for x in z["summary"]:
        print(x["target"],x["variant"],x["completed"],x["broken"],x["thin"],x["beats"],x["delta_bp"]["mean"])
