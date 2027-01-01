"""Cross-venue historical stress. A shared ticker is a lead, not proof of deliverability."""
from __future__ import annotations
from collections import defaultdict,Counter
from dataclasses import dataclass, replace
from math import floor
from pathlib import Path
import argparse
from .collect_split import freeze, decode, path, pages, requests
from .international import complete
from .common import (CAPTURE, HOUR, DAY, num, price, read, atlas, day, timestamp, utc,
                     export_csv, artifact, rates, accrue, metrics)

ROOT=CAPTURE/"cross26"
TARGET=500.
LIQUIDITY=.001


@dataclass(frozen=True)
class Candle:
    o:float
    h:float
    l:float
    c:float
    quote:float|None


@dataclass(frozen=True)
class Policy:
    name:str
    collateral:float=1.
    jump:float=0.
    guard:bool=False
    slip:float=.00075
    spot_fee:float=.0015
    future_fee:float=.0006
    buffer_debit:float=.01
    reserve:float=.10
    spot_tolerance:float=.015
    lag:int=1

    def __post_init__(self):
        if not (0<self.collateral<25 and 0<=self.jump<=20 and 0<=self.reserve<1 and 0<=self.lag<=24 and
                all(0<=x<.5 for x in (self.slip,self.spot_fee,self.future_fee,self.buffer_debit))):
            raise ValueError("risk assumptions")

    def posted(self,mm):
        return self.collateral if not self.jump else (
            self.jump*(1+2*mm+.015)-1+self.buffer_debit)/.97


def policies():
    base=Policy("one")
    five=Policy("five",jump=5.)
    return [base,replace(base,name="one_guard",guard=True),
            Policy("two",collateral=2.),Policy("three",jump=3.),five,
            replace(five,name="five_guard",guard=True),replace(five,name="five_fast",guard=True,lag=0),
            replace(five,name="five_wait",guard=True,lag=6),
            replace(five,name="five_expensive",slip=.0025,spot_fee=.003),
            replace(five,name="five_ideal",slip=0.,spot_fee=0.,future_fee=0.),
            Policy("ten",jump=10.)]


def read_period(root,item,venue):
    c=item["coin"]
    result={}
    for t,u in pages(item,venue):
        data=read(path(root,venue,c,t))
        if data["meta"]["url"]!=requests(venue,c,t,u):
            raise ValueError("unexpected series origin")
        for row in data["rows"]["data"] if isinstance(data["rows"],dict) else data["rows"]:
            k,o,h,l,x,v,flag=decode(venue,row)
            if not t<=k<u or k%HOUR or k in result:
                raise ValueError("inconsistent clock")
            quote=num(v)
            if not flag or min((price(a) or 0 for a in [o,h,l,x]))<=0:
                continue
            if venue!="mark" and (quote is None or quote<0):
                continue
            o,h,l,x=map(float,(o,h,l,x))
            if not l<=min(o,x)<=max(o,x)<=h:
                continue
            result[k]=Candle(o,h,l,x,quote)
    return result


def event_ledger(plan):
    events=defaultdict(list)
    names={r["coin"]+"-USDT-SWAP" for r in plan}
    start=min(timestamp(x["start"]) for x in plan)
    stop=max(timestamp(x["end"]) for x in plan)
    for t in range(start,stop+DAY,DAY):
        for k,s,r in read(CAPTURE/"okarchive/days"/(day(t)+".json.gz"))["rows"]:
            if s in names and start<=k<stop:
                events[s,k//DAY*DAY].append((k,r))
    return events


def period_events(events,item):
    t,u=timestamp(item["start"]),timestamp(item["end"])
    symbol=item["coin"]+"-USDT-SWAP"
    result={}
    for k in range(t,u,DAY):
        rows=events.get((symbol,k),[])
        if complete(rows,k) is None:
            return None
        for stamp,x in rows:
            when=stamp//HOUR*HOUR
            if when in result:
                raise ValueError("duplicate settlement")
            result[when]=float(x)
    if item["following"] is None or abs(sum(result.values())*365/28-item["following"])>1.e-8:
        raise ValueError("receipt total differs")
    return result


def prior(s,start):
    bars=[s.get(start-i*HOUR) for i in range(1,7)]
    if not all(bars) or sum(q.quote>0. for q in bars)<4:
        return None
    return sum(x.quote for x in bars),bars[0].c


def select(spot,swap,mark,t,desired,part=LIQUIDITY,tolerance=.015):
    p=prior(swap,t)
    m=mark.get(t-HOUR)
    if not m or not p or p[0]*part<desired:
        return dict(block="PERP_ACTIVITY")
    if abs(p[1]/m.c-1)>tolerance:
        return dict(block="PRIOR_MARK")
    volumes={}
    matched={}
    for venue,series in spot.items():
        item=prior(series,t)
        if not item or item[0]*part<desired:
            continue
        volumes[venue]=item[0]
        if abs(p[1]/item[1]-1)<=tolerance:
            matched[venue]=item
    if not matched:
        return dict(block="PRICE_IDENTITY" if volumes else "SPOT_ACTIVITY")
    winner=min(matched,key=lambda k:(-matched[k][0],k))
    v,px=matched[winner]
    return dict(block=None,venue=winner,alternatives=len(matched),prev_basis=p[1]/px-1,
                prior_volume=v,prev_perp_volume=p[0],prior_price=p[1])


def contracts(inst,schedules,future,target):
    val=float(inst["ctVal"])*float(inst["ctMult"])
    step=float(inst["lotSz"])
    if min(val,step,future,target)<=0:
        raise ValueError("bad precision")
    units=step*floor(target/(future*val*step))
    if units<float(inst["minSz"]):
        return None
    candidates=[x for x in schedules if float(x["minSz"])<=units<=float(x["maxSz"])]
    if not candidates:
        return None
    rate=max(float(x["mmr"]) for x in candidates)
    return dict(qty=val*units,contracts=units,current_mmr=rate,mm=max(.05,rate))


def buffer(paid,loss,price_multiple,mm,rule):
    # Equity per entry dollar. Negative funding is cumulative, no positive receipts offset it.
    equity=.97*paid+1-price_multiple-rule.buffer_debit+loss
    return (equity-(mm+max(.0006,rule.future_fee))*price_multiple,
            equity-(2*mm+.015)*price_multiple)


def trace(marks,rates_map,a,b,entry,margin,mm,rule):
    charged=negative=0.
    n=0
    risk_min=99.
    max_multiple=0.
    first=None
    exit_at=b
    when=None
    final="ENDED"
    for t in range(a,b+HOUR,HOUR):
        bar=marks.get(t)
        if bar is None:
            return dict(state="MARK_GAP",end_ms=t)
        if t>a and t in rates_map:
            f=rates_map[t]*bar.o/entry
            n+=1
            charged+=f
            negative+=min(0.,f)
        terminal=t>=exit_at
        ratio=(bar.o if terminal else bar.h)/entry
        floor_ok,safe=buffer(margin,negative,ratio,mm,rule)
        max_multiple=max(max_multiple,ratio)
        risk_min=min(risk_min,safe)
        if safe<=0 and first is None:
            first=t
            if rule.guard:
                exit_at=min(exit_at,t+(1+rule.lag)*HOUR)
        when=t
        if floor_ok<=0:
            final="FLOOR_BREACH"
            break
        if terminal:
            if exit_at<b:
                final="EARLY_EXIT"
            break
    return dict(state=final,end_ms=when,n=n,funding_per_face=charged,negative_per_face=negative,
                max_mark_multiple=max_multiple,first_warning=utc(first) if first is not None else None,
                min_buffer=risk_min,holding_hours=(when-a)//HOUR)


def simulate(item,pair,s,f,m,events,inst,tiers,rule,ref,face=TARGET):
    a,b=timestamp(item["start"])-HOUR,timestamp(item["end"])-HOUR
    base=dict(case=rule.name,coin=item["coin"],start=item["start"],prior=item["prior"],
              following=item["following"],face_target=face,**pair)
    if pair["block"]:
        return dict(**base,state="SCREEN_OUT")
    spot=s[pair["venue"]]
    if a not in f or a not in spot or min(f[a].quote,spot[a].quote)<=0:
        return dict(**base,state="OPEN_UNVERIFIED")
    if events is None:
        return dict(**base,state="CLOCK_GAP")
    entry=f[a].o*(1-rule.slip)
    buy=spot[a].o*(1+rule.slip)
    size=contracts(inst,tiers,entry,face)
    if not size:
        return dict(**base,state="LOT_OR_TIER")
    mm=size["mm"]
    margin=rule.posted(mm)
    path=trace(m,events,a,b,entry,margin,mm,rule)
    qty=size["qty"]
    notional=entry*qty
    capital=qty*(buy*(1+rule.spot_fee)+entry*(margin+rule.future_fee))/(1-rule.reserve)
    z=dict(**base,entry=entry,buy=buy,posted=margin,face=notional,capital=capital,**size,**path)
    if path["state"] not in ("ENDED","EARLY_EXIT"):
        return z
    v=path["end_ms"]
    if any(t not in f or t not in spot for t in range(a,v+HOUR,HOUR)):
        return dict(z,state="HELD_PRICE_GAP")
    if min(f[v].quote,spot[v].quote)<=0:
        return dict(z,state="EXIT_UNVERIFIED")
    sale=spot[v].o*(1-rule.slip)
    close=f[v].o*(1+rule.slip)
    gross=qty*(entry-buy+sale-close)
    fees=qty*((buy+sale)*rule.spot_fee+(entry+close)*rule.future_fee)
    funding=notional*path["funding_per_face"]
    profit=gross-fees+funding
    available=qty*(sale*(1-rule.spot_fee)+entry*(1+margin)-close*(1+rule.future_fee))+funding
    if abs((available-capital*(1-rule.reserve))-profit)>1.e-6:
        raise ValueError("split cash is not conserved")
    liquid=prior(spot,v)
    hedge=prior(f,v)
    adv=max(abs(f[t].c/spot[t].c-1) for t in range(a,v,HOUR)) if v>a else None
    return dict(**z,gross_basis=gross,fees=fees,funding=funding,profit=profit,
                simple_return=profit/capital,equivalent365=profit/capital*365/28,
                beat_bill=profit/capital>ref,beat_thirteen=profit/capital>.13*28/365,
                exit_liquid=bool(liquid and hedge and min(liquid[0],hedge[0])*LIQUIDITY>=max(sale,close)*qty),
                paired_hour_fraction=max(buy*qty/spot[a].quote,notional/f[a].quote,
                                         close*qty/f[v].quote,sale*qty/spot[v].quote),
                basis_max_abs_close=adv)


def group(rows):
    qualified=[r for r in rows if not r["block"]]
    ok=[r for r in qualified if r.get("simple_return") is not None]
    return dict(seen=len(rows),selected=len(qualified),verified=len(ok),
                broken=sum(x["state"]=="FLOOR_BREACH" for x in qualified),
                early=sum(x["state"]=="EARLY_EXIT" for x in qualified),
                negative=sum(r["profit"]<0 for r in ok),
                beat_bill=sum(r["beat_bill"] for r in ok),
                over13=sum(r["beat_thirteen"] for r in ok),liquid_exit=sum(r["exit_liquid"] for r in ok),
                over_candle=sum(r["paired_hour_fraction"]>1 for r in ok),
                extreme_legs=sum(r["basis_max_abs_close"]>.10 for r in ok if r["basis_max_abs_close"] is not None),
                simple_365=metrics(r["equivalent365"] for r in ok),
                peak_mark=metrics(r.get("max_mark_multiple") for r in qualified),
                categories=dict(Counter(r["state"] for r in rows)))


def build(out):
    out=Path(out)
    plan=read(ROOT/"selection.json")
    if freeze(out)!=plan:
        raise ValueError("universe changed")
    quotes=rates()
    amounts=(100.,500.,1500.)
    events=event_ledger(plan)
    specs={x["instId"]:x for x in atlas("ok_swapspec")["data"]}
    rows=[]
    inventory=[]
    groupings=defaultdict(list)
    paths=defaultdict(list)
    count=Counter()
    for item in plan:
        c=item["coin"]
        a=timestamp(item["start"])-HOUR
        b=timestamp(item["end"])-HOUR
        funding=period_events(events,item)
        spot={k:read_period(ROOT,item,k) for k in item["spots"]}
        swap=read_period(ROOT,item,"swap")
        mark=read_period(ROOT,item,"mark")
        inst=specs[c+"-USDT-SWAP"]
        if inst["ctValCcy"]!=c:
            raise ValueError("unit discrepancy")
        tiers=read(ROOT/"risk"/(c+".json.gz"))["rows"]["data"]
        if not all(x["instFamily"]==c+"-USDT" for x in tiers):
            raise ValueError("tier alignment")
        for venue,data in (dict(swap=swap,mark=mark,**spot)).items():
            count[venue]+=len(data)
            inventory.append(dict(coin=c,start=item["start"],market=venue,expected=679,valid=len(data)))
        for face in amounts:
            selected=select(spot,swap,mark,a,face)
            for rule in policies():
                if face!=TARGET and rule.name not in ("one","five"):
                    continue
                result=simulate(item,selected,spot,swap,mark,funding,inst,tiers,rule,accrue(quotes,a,b),face)
                rows.append(result)
                groupings[rule.name,face].append(result)
                if not result["block"]:
                    paths[rule.name,face,item["start"]].append(result)
    info=[]
    tops=[]
    for (label,money),batch in groupings.items():
        winners=[]
        for (k,amount,t),bucket in paths.items():
            if label==k and money==amount:
                winners.append(min(bucket,key=lambda x:(-x["prior"],x["coin"])))
        tops.extend(winners)
        info.append(dict(case=label,amount=money,all=group(batch),rank_first=group(winners)))
    export_csv(out/"split_coverage.csv",inventory)
    export_csv(out/"split_windows.csv",rows)
    export_csv(out/"split_first.csv",tops)
    return artifact(out,"split",dict(bars=dict(count),episodes=len(plan),assets=len({x["coin"] for x in plan}),
            calendar=len({x["start"] for x in plan}),summary=info,
            note="Conditional outcomes only. Remaining gaps, breaches and thin exits cannot be regarded as successful rolls."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    q=build(p.parse_args().out)
    for item in q["summary"]:
        z=item["all"]
        print(item["case"],item["amount"],z["selected"],z["verified"],z["broken"],z["over13"],z["simple_365"]["median"])
