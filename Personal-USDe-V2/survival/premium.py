"""Single-slot hourly premium with explicit patience, capacity, and solvency checks.

No intrabar peak fills. At open h a decision may use closes no later than h-1-wait.
A second check may cancel the nominated pair but may not switch the target.
"""
from __future__ import annotations
from collections import Counter
from dataclasses import dataclass, replace
from types import SimpleNamespace
from .common import utc, DAY, HOUR, START, END, timestamp, ann, metrics, rates, accrue, export_csv, artifact
from .hourly import (Clock, HOURS, available_six, possible, series, guard, proxy)
from .rotation import Scenario, enter, leave, load


@dataclass(frozen=True)
class Rule:
    threshold:int=65
    wait:int=1
    recheck:bool=True
    acceptable_funding:bool=False
    alignment:bool=False
    slot:float=.20
    timeout:int=24
    early:float=.02

    def __post_init__(self):
        if not (0<self.threshold<=1000 and 0<=self.wait<=6 and 0<self.slot<=.5
                and 1<=self.timeout<=72 and 0<=self.early<=.03):
            raise ValueError("premium rule")


def premium(s,f):
    return (f/s-1)*1e4


def catalogue(tapes):
    """Indexes only closes >= 30 bp. This is the lowest registered test threshold."""
    signals={}
    for coin,rows in sorted(tapes.items()):
        for j,x in enumerate(rows):
            if not x:
                continue
            bp=premium(x.sc,x.fc)
            if bp+1e-8<30:
                continue
            amount=available_six(rows,j+1)
            if not amount or amount<10_000:
                continue
            past=rows[j-23:j+1] if j>=23 else []
            funds=[z.rate for z in past if z and z.rate is not None]
            confirmed=len(funds)>=3 and all(past) and sum(funds)>=0
            aligned=abs(premium(x.sc,x.mc))<=100 and abs(premium(x.mc,x.fc))<=100
            signals.setdefault(j,[]).append((bp,coin,amount,confirmed,aligned))
    for hits in signals.values():
        hits.sort(key=lambda z:(-z[0],z[1]))
    return signals


def pick(signals,h,rule):
    j=h-1-rule.wait
    if rule.threshold<30:
        raise ValueError("not indexed")
    for bp,coin,amount,paid,aligned in signals.get(j,()):
        if bp+1e-8<rule.threshold:
            break
        if (not rule.acceptable_funding or paid) and (not rule.alignment or aligned):
            return (j,bp,coin,amount)
    return None


def stamp(h):
    return utc(START+h*HOUR)


def run(raw,daily,events,quotes,cfg,rule,first=0,end=HOURS):
    if not cfg.inverse or not 0<=first<end<=HOURS or cfg.pad<rule.early or first%24 or end%24:
        raise ValueError("bounds, cover or clock")
    begin,finish=START+first*HOUR,START+end*HOUR
    ref=accrue(quotes,begin,finish)
    pos=planned=last_enter=None
    alarm_at=why=None
    funds=Counter()
    records=[]
    state="COMPLETE"
    evidence=None
    cash=peak=cfg.capital
    idle=draw=0.
    held=0
    spare=1e9
    clock=Clock()
    def schedule(t,reason):
        nonlocal alarm_at,why
        if alarm_at is None or t<alarm_at:
            alarm_at,why=t,reason
    for i in range(first,end):
        if i%24==0:
            hourly=(1+quotes[START+(i//24)*DAY]/365)**(1/24)-1 if cfg.idle else 0.
        fresh=True
        x=None
        if pos:
            c=pos.coin
            x=raw[c][i]
            refbar=daily[c][i//24]
            if not x or not refbar or not refbar.funding_ok:
                state,evidence="HELD_DATA_GAP",[stamp(i),c]
                break
            if x.rate is not None:
                payment=pos.qty*x.coin_payment
                pos.income+=payment
                pos.withheld+=min(0.,payment)
                funds["receipts"]+=1
                funds["mark_proxy"]+=int(not x.reported)
            floor,margin,free,_=guard(pos,x,cfg,clock,True)
            spare=min(spare,free*x.mo)
            if floor<=0:
                state,evidence="MODEL_FLOOR_BREACH",[stamp(i),c,"open"]
                break
            if i>=alarm_at:
                if not possible(x):
                    state,evidence="EXIT_UNVERIFIED",[stamp(i),c]
                    break
                closing=leave(pos,x.so,x.fo,cfg)
                depth=available_six(raw[c],i)
                if not depth or pos.qty/depth>cfg.participation:
                    funds["thin_exit"]+=1
                records.append(dict(**last_enter,closed=stamp(i),reason=why,hours=i-pos.start,
                                    exit_bp=premium(x.so,x.fo),**closing))
                cash+=closing["proceeds"]
                pos=alarm_at=why=last_enter=None
                # A second opening at the same time does not have observed, released cash.
                fresh=False
            elif margin<=0 or free*x.mo<=rule.early:
                schedule(i+1,"reserve_open")

        if not pos and fresh and i+rule.timeout<end:
            planned=pick(events,i,rule)
            if planned:
                funds["nominated"]+=1
                j,bp,c,amount=planned
                x=raw[c][i]
                if not x:
                    # No simultaneous quote. Under a recheck there is no order.
                    if not rule.recheck:
                        state,evidence="ENTRY_UNVERIFIED",[stamp(i),c]
                        break
                    funds["opening_unknown"]+=1
                elif rule.recheck and (premium(x.so,x.fo)+1e-8<rule.threshold or
                       (rule.alignment and max(abs(premium(x.so,x.mo)),abs(premium(x.mo,x.fo)))>100)):
                    funds["vanished"]+=1
                else:
                    pos=enter(c,i,x,SimpleNamespace(volume=amount),cash*rule.slot,cfg)
                    if not pos:
                        funds["too_small"]+=1
                    else:
                        refbar=daily[c][i//24]
                        if not possible(x) or not refbar or not refbar.funding_ok:
                            state,evidence="ENTRY_UNVERIFIED",[stamp(i),c]
                            break
                        cash-=pos.cost
                        funds["filled"]+=1
                        last_enter=dict(coin=c,signal_end=stamp(j+1),opened=stamp(i),
                                        signal_bp=bp,open_bp=premium(x.so,x.fo),
                                        face=pos.qty,capital=pos.cost)
                        schedule(i+rule.timeout,"timeout")
                        if cfg.pad*x.mo/pos.future<=rule.early:
                            schedule(i+1,"reserve_open")

        value=0.
        if pos:
            held+=1
            floor,margin,free,_=guard(pos,x,cfg,clock)
            spare=min(spare,free*x.ml if free>=0 else free*x.mh)
            if floor<=0:
                state,evidence="MODEL_FLOOR_BREACH",[stamp(i),pos.coin,"hour"]
                break
            if margin<=0 or free*x.ml<=rule.early:
                # The low is known only at this bar's close.
                schedule(i+2,"reserve_bar")
            if premium(x.sc,x.fc)<=5:
                schedule(i+1+rule.wait,"converged")
            value=proxy(pos,x,cfg)
        idle+=cash*hourly
        cash+=cash*hourly
        equity=cash+value
        peak=max(peak,equity)
        draw=max(draw,1.-equity/peak)
    okay=state=="COMPLETE"
    days=(end-first)/24
    totals={k:sum(x[k] for x in records) for k in ("pnl","fees","funding","pad","basis")}
    if okay and (pos or abs(cash-cfg.capital-idle-totals["pnl"])>1e-5):
        raise ValueError("unreconciled capital")
    return dict(state=state,issue=evidence,annual=ann(cash/cfg.capital,days) if okay else None,
                excess_usd=(cash-cfg.capital*(1+ref)) if okay else None,
                bill=ann(1+ref,days),exposure=held/(end-first),trades=len(records),
                wins=sum(x["pnl"]>0 for x in records),tally=dict(funds),
                free=None if spare==1e9 else spare,drawdown=draw if okay else None,
                closed_net_on_initial=totals["pnl"]/cfg.capital if okay else None,
                idle=idle,**totals),records


def variants(c,g):
    yield "base",c,g
    yield "instant",c,replace(g,wait=0)
    yield "three_hours",c,replace(g,wait=3)
    yield "blind",c,replace(g,recheck=False)
    yield "strict",c,replace(g,threshold=100)
    yield "loose",c,replace(g,threshold=30)
    yield "aligned",c,replace(g,alignment=True)
    yield "paid",c,replace(g,acceptable_funding=True)
    yield "zero_idle",replace(c,idle=False),g
    yield "small",replace(c,capital=200.),g
    yield "large",replace(c,capital=10000.),g
    yield "more_slip",replace(c,slip=.002),g
    yield "no_friction",replace(c,fee_spot=0.,fee_future=0.,slip=0.),g


def analyse(venue):
    daily,_=load(venue,"inverse")
    raw={coin:series(coin,venue) for coin in sorted(daily)}
    events=catalogue(raw)
    q=rates()
    rows,ledger,summaries=[],[],[]
    cfg=Scenario(venue=venue,kind="inverse",fee_future=.00055 if venue=="Bybit" else .0005,
                 pad=.03,participation=.001,reserve=0.)
    for year in (2024,2026):
        first=(timestamp(f"{year}-01-01")-START)//HOUR
        for scenario,c,g in variants(cfg,Rule()):
            result,records=run(raw,daily,events,q,c,g,first)
            labels=dict(venue=venue,year=year,case=scenario)
            rows.append(dict(**labels,**result))
            ledger.extend(dict(**labels,**x) for x in records)
        # Count matched time stamps separately from the one-slot simulation.
        for threshold in (30,65,100):
            for wait in (0,1,3):
                hits=Counter()
                assets=Counter()
                bp=[]
                for j,items in sorted(events.items()):
                    i=j+1+wait
                    if not first<=i<HOURS:
                        continue
                    for signal,coin,_,_,_ in items:
                        if signal+1e-8<threshold:
                            continue
                        hits["signals"]+=1
                        x=raw[coin][i]
                        if not x:
                            hits["missing"]+=1
                            continue
                        b=premium(x.so,x.fo)
                        bp.append(b)
                        if b+1e-8>=threshold:
                            hits["retained"]+=1
                            assets[coin]+=1
                summaries.append(dict(venue=venue,year=year,threshold=threshold,wait=wait,
                                      observations=hits["signals"],missing=hits["missing"],
                                      retained=hits["retained"],assets=dict(assets),open_bp=metrics(bp)))
    return rows,ledger,summaries


def build(out):
    allrows,alltrades,counts=[],[],[]
    for venue in ("Bybit","Binance"):
        rows,ledger,hits=analyse(venue)
        allrows.extend(rows)
        alltrades.extend(ledger)
        counts.extend(hits)
    export_csv(out/"premium_summary.csv",allrows)
    export_csv(out/"premium_retention.csv",counts)
    export_csv(out/"premium_trades.csv",alltrades,keys=list(alltrades[0]) if alltrades else ["venue","year"])
    return artifact(out,"premium",dict(paths=allrows,signals=counts,
                    note="OHLC open proxies, current catalogue, USD spot proxy; losses or unavailable hours not filled in."))


if __name__=="__main__":
    import argparse
    from pathlib import Path
    parser=argparse.ArgumentParser()
    parser.add_argument("out",type=Path)
    build(parser.parse_args().out)
