"""Minute anatomy of two selected historical failures, not a prospective performance test."""
from __future__ import annotations
import argparse
import csv
from dataclasses import dataclass,replace
from math import isfinite
from pathlib import Path
from .common import (CAPTURE,HOUR,DAY,read,atlas,utc,day,metrics,export_csv,artifact)
from .collect_pair_minutes import DAYS,bounds,pages,url,lines,check,dest,MIN
from .collect_gate_archive import address,MONTHS,FIELDS
from .collect_split import decode
from .split import (ROOT,Candle,Policy,read_period,contracts,period_events,event_ledger,select)
from .trim import Trim,assumed_cash,remaining

BASE=CAPTURE/"pairmins"


def ok(c,v):
    bars={}
    for t,u in pages(c,v):
        record=read(dest(BASE,c,v,t))
        if record["meta"]["url"]!=url(c,v,t,u) or check(record,v,t,u):
            raise ValueError("archive mismatch or missing minute")
        for row in lines(record,v):
            k,o,h,l,close,quote,_=decode(v,row)
            o,h,l,close=map(float,(o,h,l,close))
            if not (0<l<=o<=h and l<=close<=h and isfinite(h)):
                raise ValueError("bad minute field")
            volume=float(quote) if v=="swap" else None
            if volume is not None and not 0<=volume<1.e12:
                raise ValueError("bad amount")
            bars[k]=Candle(o,h,l,close,volume)
    return bars


def gate(c):
    result={}
    prior_id=None
    for month in MONTHS[c]:
        x=read(BASE/c/("Gate-"+month+".json.gz"))
        if (x["meta"]["url"]!=address(c,month) or x["fields"]!=list(FIELDS) or
                x["id_discontinuities"] or x["backwards"]):
            raise ValueError("Gate source")
        for row in x["rows"]:
            t=row[0]
            if t%MIN or t in result or row[6]!=row[15]-row[14]+1 or (
                    prior_id is not None and row[14]!=prior_id+1):
                raise ValueError("missing or repeated prints")
            if (not 0<row[3]<=row[1]<=row[2] or not row[3]<=row[4]<=row[2] or
                not 0<=row[7]<=row[8]<MIN or not 0<row[5]<1.e12):
                raise ValueError("invalid historical prints")
            result[t]=row
            prior_id=row[15]
    return result


def reconcile(hourly,minutes,a,b):
    error=[0.]*5
    matched=0
    different=0
    for t in range(a,b+1,HOUR):
        h=hourly[t]
        s=[minutes[k] for k in range(t,t+HOUR,MIN) if k in minutes]
        if not s:
            continue
        reported=[h.o,h.h,h.l,h.c,h.quote]
        values=[s[0].o,max(x.h for x in s),min(x.l for x in s),s[-1].c,
                sum(x.quote or 0. for x in s)]
        gaps=[abs(x-y)/max(1.e-12,abs(y)) if y is not None else 0. for x,y in zip(values,reported)]
        error=[max(e,g) for e,g in zip(error,gaps)]
        different+=max(gaps)>1.e-8
        matched+=1
    return dict(hours=matched,different=different,max_price_diff=max(error[:4]),max_quote_diff=error[4])


def jumps(m,a,b,horizon):
    span=horizon*MIN
    peak=(0.,None)
    low=(2.,None)
    for t in range(a,b-span+1,MIN):
        close=m[t-MIN].c
        k=t+span-MIN
        high=m[k].h/close
        bottom=m[k].l/close
        if high>peak[0]:
            peak=high,t
        if bottom<low[0]:
            low=bottom,t
    return dict(minutes=horizon,high=peak[0]-1,low=low[0]-1,high_start=utc(peak[1]),
                low_start=utc(low[1]),base="previous close to high or low of last minute")


@dataclass(frozen=True)
class Clock:
    name:str
    every:int=1
    lag:int=1
    first:str="paired"
    delay:int=0
    extremes:bool=False
    collateral:str="five"
    flat:bool=False

    def __post_init__(self):
        if (self.first not in ("paired","spot","future","stuck","fixed") or
            not 1<=self.every<=60 or not 0<=self.lag<=1440 or not 0<=self.delay<=1440 or
            self.collateral not in ("one","five")):
            raise ValueError("invalid experiment")

    def rule(self):
        if self.collateral=="one":
            return Trim("one",Policy("one"),1.5,1.7,flatten=self.flat)
        return Trim(flatten=self.flat)


def experiments():
    controls=[Clock("fixed",first="fixed"),Clock("hour",60,60),Clock("fast"),
              Clock("flat",flat=True),Clock("fixed1",first="fixed",collateral="one"),
              Clock("fast1",collateral="one"),Clock("hour1",60,60,collateral="one"),
              Clock("first_spot_only",first="stuck"),Clock("first_spot_only_1",first="stuck",collateral="one")]
    for period in [5,15,60]:
        if period!=60:
            controls.append(Clock("bar"+str(period),period,period))
        controls.append(Clock("min_lag"+str(period),1,period))
        controls.append(Clock("early"+str(period),period,1))
    for wait in [360,1440]:
        controls.append(Clock("min_lag"+str(wait),1,wait))
    for k in ["five","one"]:
        for d in (1,5,15,60,360,1440):
            controls.append(Clock(k+"_close_short_"+str(d),first="future",delay=d,
                                  extremes=True,collateral=k,flat=True))
        for side in ["spot","future"]:
            for d in (1,5,15,60,360,1440):
                controls.append(Clock(k+"_"+side+"_"+str(d),first=side,delay=d,extremes=True,collateral=k))
    return controls


def lots(q,s,price,inst):
    u=float(inst["ctVal"])*float(inst["ctMult"])
    contracts=q/u
    step=contracts/float(inst["lotSz"])
    spot=q*10**int(s["amount_precision"])
    return (abs(round(step)-step)<1e-7 and abs(round(spot)-spot)<1e-7 and
            float(inst["minSz"])<=contracts<=float(inst["maxMktSz"]) and
            float(s["min_quote_amount"])<=q*price<=float(s["max_quote_amount"]) and
            q>=float(s["min_base_amount"]))

def simulate(c,a,b,s,f,m,events,inst,levels,spot_rules,clock):
    rule=clock.rule()
    p=rule.budget
    entry=f[a].o*(1.-p.slip)
    buy=s[a][1]*(1.+p.slip)
    size=contracts(inst,levels,entry,100.)
    if not size or not lots(size["qty"],spot_rules,buy,inst) or f[a].quote<=0:
        raise ValueError("initial trade not observable")
    q0=q=coins=size["qty"]
    mm=size["mm"]
    posted=p.posted(mm)
    original=q0*entry
    face_gate=q0*buy
    spot_cost=face_gate*(1+p.spot_fee)
    open_fee=original*p.future_fee
    capital=(posted*original+spot_cost+open_fee)/(1.-p.reserve)
    charge=1+mm+max(p.future_fee,.0006)
    unit=float(inst["ctVal"])*float(inst["ctMult"])
    step=unit*float(inst["lotSz"])
    minimum=unit*float(inst["minSz"])
    first=None
    pending=None
    actions=[]
    realized=received=loss=closed_fee=proceeds=spot_fee=0.
    worst=1.e30
    exposed=0
    top_unhedged=0.
    lowest_unpaired=None
    unpriced_minutes=0
    reserve=0.
    def finish(state):
        return dict(coin=c,variant=clock.name,budget=clock.collateral,first_leg=clock.first,
                    resolution=clock.every,wait=clock.lag,offset=clock.delay,adverse=clock.extremes,
                    qty=q0,capital=capital,posted=posted,entry=entry,buy=buy,state=state,end=utc(t),
                    last_room=reserve,low_room=worst,left_short=q/q0,left_spot=coins/q0,
                    first=utc(first) if first else None,actions=len(actions),unhedged_min=exposed,
                    max_unhedged_face=top_unhedged,unpaired_spot_low_delta=lowest_unpaired,
                    missing_spot_when_long=unpriced_minutes,negative_paid=-loss,
                    open_spot_ms=s[a][7],open_part=face_gate/s[a][5]),actions

    def cash():
        return assumed_cash(posted,original,realized,closed_fee,loss,p)

    def margin(mark):
        return (cash()+q*(entry-mark*charge))/original

    for t in range(a,b+1,MIN):
        z=m[t]
        if t>a and t in events:
            fee=q*events[t]*z.o
            received+=fee
            loss+=min(fee,0.)
        reserve=margin(z.o)
        worst=min(worst,reserve)
        if q>0 and reserve<=0:
            return finish("FLOOR_OPEN")
        if t==b:
            if pending and (pending["spot_done"] or pending["future_done"]):
                return finish("UNPAIRED_END")
            pending=dict(signal=None,spot_at=b,future_at=b,spot_done=False,future_done=False,qty=q,end=True)
        if pending:
            r=pending
            amount=r["qty"]
            # Stress both extremes separately. Check the mark high before a delayed intraminute cover.
            if not r["future_done"] and t>=r["future_at"] and f[t].quote>0.:
                if clock.extremes and not r["end"]:
                    reserve=margin(z.h)
                    worst=min(worst,reserve)
                    if reserve<=0:
                        return finish("FLOOR_DURING_COVER")
                    price=f[t].h
                else:
                    price=f[t].o
                close=price*(1.+p.slip)
                realized+=amount*(entry-close)
                closed_fee+=amount*close*p.future_fee
                q-=amount
                if abs(q)<1.e-9:
                    q=0.
                r.update(future_done=True,cover_time=utc(t),cover=close,
                         future_fraction=amount*close/f[t].quote)
                reserve=margin(z.o)
                worst=min(worst,reserve)
                if reserve<=0:
                    return finish("FLOOR_FILL")
            if not r["spot_done"] and t>=r["spot_at"] and t in s:
                sale=s[t][3 if clock.extremes and not r["end"] else 1]*(1-p.slip)
                if not lots(amount,spot_rules,sale,inst):
                    return finish("LOT_BLOCK")
                proceeds+=amount*sale*(1-p.spot_fee)
                spot_fee+=amount*sale*p.spot_fee
                coins-=amount
                if abs(coins)<1.e-9:
                    coins=0.
                r.update(spot_done=True,sale_time=utc(t),sale=sale,gate_fraction=amount*sale/s[t][5],
                         first_ms=s[t][7],sell_flow_5s=s[t][10],sell_flow_30s=s[t][11],
                         sell_part_30s=amount*sale/s[t][11] if s[t][11] else None)
            if r["spot_done"] and r["future_done"]:
                if abs(coins-q)>1.e-8:
                    raise ValueError("position mismatch")
                actions.append(dict(coin=c,variant=clock.name,signal=r["signal"],qty=amount,
                          fraction=amount/q0,kept=q/q0,sale_time=r["sale_time"],cover_time=r["cover_time"],
                          sale=r["sale"],cover=r["cover"],spot_first_ms=r["first_ms"],
                          spot_fraction=r["gate_fraction"],future_fraction=r["future_fraction"],
                          sell_part_30s=r["sell_part_30s"],sell_flow_5s=r["sell_flow_5s"],
                          sell_flow_30s=r["sell_flow_30s"]))
                pending=None
                if not q:
                    break
            if t==b:
                return finish("EXIT_UNKNOWN")
        if abs(coins-q)>1.e-8:
            exposed+=1
            if coins>q:
                if t not in s:
                    unpriced_minutes+=1
                else:
                    val=(coins-q)*(s[t][3]*(1-p.slip)*(1-p.spot_fee)-pending["cover"]*(1+p.future_fee))/capital
                    lowest_unpaired=val if lowest_unpaired is None else min(lowest_unpaired,val)
            top_unhedged=max(top_unhedged,abs(coins-q)*z.h)
        reserve=margin(z.h)
        worst=min(worst,reserve)
        if q>0 and reserve<=0:
            return finish("FLOOR_WITHIN_MINUTE")
        if pending is None and (t+MIN-a)%(MIN*clock.every)==0:
            target=remaining(cash(),q,entry,z.c,f[t].c,mm,step,minimum,rule)
            if target is not None:
                if first is None:
                    first=t+MIN
                if clock.first=="fixed":
                    continue
                due=t+(1+clock.lag)*MIN
                s_time=due+(clock.delay*MIN if clock.first=="future" else 0)
                f_time=due+(clock.delay*MIN if clock.first=="spot" else 0)
                if clock.first=="stuck":
                    f_time=b+MIN
                pending=dict(signal=utc(t+MIN),spot_at=s_time,future_at=f_time,
                             qty=q-target,spot_done=False,future_done=False,end=False)
    if q or coins or abs(sum(x["qty"] for x in actions)-q0)>1.e-7:
        raise ValueError("still open")
    fees=spot_cost-face_gate+open_fee+closed_fee+spot_fee
    basis=sum(r["qty"]*(entry-buy+r["sale"]-r["cover"]) for r in actions)
    pnl=proceeds-spot_cost-open_fee+realized-closed_fee+received
    if abs(pnl-(basis+received-fees))>1.e-6:
        raise ValueError("wallet imbalance")
    record,_=finish("END" if t==b else "EARLY")
    return dict(record,window=pnl/capital,profit=pnl,basis=basis,fees=fees,received=received,
                top_spot_part=max(x["spot_fraction"] for x in actions),
                top_swap_part=max(x["future_fraction"] for x in actions),
                sparse30=sum(x["sell_part_30s"] is None or x["sell_part_30s"]>.1 for x in actions)),actions

def analyze(c,item,ledger,base):
    a,b=bounds(c)
    m=ok(c,"mark")
    f=ok(c,"swap")
    s=gate(c)
    x={t:Candle(*row[1:6]) for t,row in s.items()}
    spots={v:read_period(ROOT,item,v) for v in item["spots"]}
    swap=read_period(ROOT,item,"swap")
    mark=read_period(ROOT,item,"mark")
    if select(spots,swap,mark,a,100.).get("venue")!="Gate":
        raise ValueError("unexpected selection")
    info=dict(coin=c,entry=utc(a),end=utc(b),gate=reconcile(spots["Gate"],x,a,b),
              mark=reconcile(mark,m,a,b),swap=reconcile(swap,f,a,b),
              minutes=(b-a)//MIN,gate_no_print=sum(k not in s for k in range(a,b,MIN)),
              deals=sum(r[6] for k,r in s.items() if a<=k<b),swap_empty=sum(f[k].quote<=0 for k in range(a,b,MIN)),
              first_ms=metrics([r[7] for k,r in s.items() if a<=k<b]),
              spikes=[jumps(m,a,b,k) for k in (1,5,15,60,360)])
    if info["gate"]["different"] or info["gate"]["hours"]!=673:
        raise ValueError("spot history inconsistent")
    events=period_events(ledger,item)
    inst=next(x for x in atlas("ok_swapspec")["data"] if x["instId"]==c+"-USDT-SWAP")
    spot_rules=next(x for x in atlas("gt_spotspec") if x["id"]==c+"_USDT")
    levels=read(ROOT/"risk"/(c+".json.gz"))["rows"]["data"]
    rows=[]
    trades=[]
    for clock in experiments():
        r,steps=simulate(c,a,b,s,f,m,events,inst,levels,spot_rules,clock)
        rows.append(r)
        trades.extend(steps)
        if clock.name=="hour":
            ref=base[c,DAYS[c]]
            if "window" in r:
                info["matched_window_delta_bp"]=(r["window"]-float(ref["window"]))*10000.
            else:
                info["matched_window_delta_bp"]=None
    return info,rows,trades


def build(out):
    plan=read(ROOT/"selection.json")
    subset=[item for item in plan if item["start"]==DAYS.get(item["coin"])]
    if len(subset)!=2:
        raise ValueError("incorrect anchors")
    ledger=event_ledger(subset)
    with (out/"trim_cases.csv").open(encoding="utf-8-sig",newline="") as f:
        base={(x["coin"],x["start"]):x for x in csv.DictReader(f)
              if x["variant"]=="partial" and float(x["target"])==100.}
    inputs=[]
    paths=[]
    actions=[]
    for item in subset:
        info,rows,trades=analyze(item["coin"],item,ledger,base)
        inputs.append(info)
        paths.extend(rows)
        actions.extend(trades)
    export_csv(out/"minute_paths.csv",paths)
    export_csv(out/"minute_actions.csv",actions)
    export_csv(out/"minute_spikes.csv",[dict(coin=i["coin"],**x) for i in inputs for x in i["spikes"]])
    return artifact(out,"pair_minutes",dict(inputs=inputs,paths=paths,
           scope="Selected stress cases only. First-print proxies and mark extremes, no liquidation receipts."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    data=build(p.parse_args().out)
    for x in data["paths"]:
        print(x["coin"],x["variant"],x["state"],x["actions"],x.get("window"))
