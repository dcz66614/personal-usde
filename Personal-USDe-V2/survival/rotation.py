"""Auditable one-bucket simulations. Funding first at the UTC open.
A non-complete path receives no comparable return. No debt or reserve reuse.
"""
from collections import Counter
from dataclasses import dataclass, replace
from math import floor, isfinite
from functools import lru_cache
from statistics import median
from pathlib import Path
import argparse
from .common import (CAPTURE, START, END, DAY, timestamp, metrics, export_csv, artifact,
                     read, day, rates, accrue, ratio, ann, avg)
from .panel import (N, MAJORS, load, groups, signals, Point, Bar)
from .collect_history import products


@dataclass(frozen=True,slots=True)
class Scenario:
    venue:str="Bybit"
    kind:str="linear"
    capital:float=5000.
    margin:float=1.55
    pad:float=.003
    fee_spot:float=.001
    fee_future:float=.00055
    slip:float=.0005
    reserve:float=.10
    participation:float=.001
    mm:float=.05
    close:float=.015
    stable:float=.97
    k:float=2.
    idle:bool=True
    proxy:str="base"
    soft_exit:bool=True
    settled_credit:bool=False
    sweep:bool=False

    def __post_init__(self):
        if self.kind not in ("linear","inverse") or self.proxy not in ("base","low","high"):
            raise ValueError("instrument or funding proxy")
        if not (0<self.capital<=1e10 and .01<=self.margin<=100 and 0<=self.pad<=.25 and 0<=self.reserve<1
                and 0<self.participation<=1 and 0<self.stable<=1 and 1<=self.k<10
                and all(0<=x<.5 for x in [self.fee_spot,self.fee_future,self.slip,self.mm,self.close])):
            raise ValueError("scenario bounds")

    @property
    def inverse(self):
        return self.kind=="inverse"

    @property
    def occupied(self):
        return (1+self.pad if self.inverse else 1+self.margin)+self.fee_spot+self.fee_future

    @property
    def trip(self):
        return 2*(self.fee_spot+self.fee_future+2*self.slip)


@dataclass(frozen=True,slots=True)
class Policy:
    label:str
    signal:str
    interval:int=7
    group:str="all"
    edge:float=.0008

    def __post_init__(self):
        if self.signal not in ("passive","cash","rate","basis","combined","protected","carry_only"):
            raise ValueError("unknown policy")
        if self.interval not in (1,7,28) or self.group not in ("all","core","major","small"):
            raise ValueError("unknown scope")


POLICIES=[
    Policy("cash","cash"),Policy("BTC","passive"),Policy("ETH","passive"),
    Policy("rate1","rate",1),Policy("rate7","rate",7),Policy("rate28","rate",28),
    Policy("basis1","basis",1),Policy("basis7","basis",7),
    Policy("mix7","combined",7),Policy("safe1","protected",1),
    Policy("safe7","protected",7),Policy("safe28","protected",28),
    Policy("major28","protected",28,"major"),Policy("core28","protected",28,"core"),
    Policy("small28","protected",28,"small")]
POLICY={p.label:p for p in POLICIES}


def inclusion(symbol,group,focus):
    return (group=="all" or group=="major" and symbol in MAJORS or
            group=="core" and symbol in focus or group=="small" and symbol not in MAJORS)


def score(p,how,horizon):
    if how=="rate":
        return p.short*horizon
    if how=="basis":
        return p.basis
    if how in ("protected","combined"):
        carry=min(.0008,p.short,p.long)
        return carry*horizon+.5*max(-.02,min(.02,p.residual))
    raise ValueError("unknown score")

def choose(rule,universe,holding,cfg,prior,remaining,focus):
    """New quote must pay for both its entry and eventual exit. Do not tax incumbents twice."""
    if rule.signal=="carry_only":
        return reserve_choice(rule,universe,holding,cfg,prior,remaining,focus)
    if rule.signal=="cash":
        return None
    if rule.signal=="passive":
        return rule.label if rule.label in universe else None
    horizon=min(remaining,rule.interval)
    strict=rule.signal=="protected"
    hurdle=(prior if cfg.idle else 0.)*cfg.occupied*horizon/365
    best=None
    best_score=0.
    current=None
    for c,p in universe.items():
        if not inclusion(c,rule.group,focus):
            continue
        if strict and (p.alert or p.dislocation or p.basis<=0):
            continue
        a=score(p,rule.signal,horizon)
        if c==holding:
            current=a
        if a>best_score or (a==best_score and best is not None and c<best):
            best_score=a
            best=c
    if not strict:
        return best
    if current is not None and current>hurdle and (best==holding or best_score-current<=cfg.trip+rule.edge):
        return holding
    if best_score<=hurdle+cfg.trip+rule.edge:
        return None
    return best


@dataclass(slots=True)
class Position:
    coin:str
    start:int
    qty:float   # base for linear, USD face for inverse
    spot:float
    future:float
    cost:float
    open_fee:float
    collateral:float
    income:float=0.
    withheld:float=0.  # cumulative negative margin cash only
    min_spare:float=1e9
    max_mult:float=0.
    daily_proxy_count:int=0
    swept_gross:float=0.
    swept_fees:float=0.
    sweeps:int=0

    @property
    def usd(self):
        return self.qty*self.future if self.collateral>0 else self.qty


@lru_cache(maxsize=32)
def coin_lot(c,venue):
    """Current unit check. Does not establish historical permissions or past lot schedules."""
    if venue=="Bybit":
        return 1,5
    if venue!="Binance":
        raise ValueError("unknown inverse venue")
    from .collect_cm import universe as coin_markets
    spec=coin_markets()[c]
    unit=int(spec["contractSize"])
    lot=next(q for q in spec["filters"] if q["filterType"]=="LOT_SIZE")
    step=unit*int(lot["stepSize"])
    minimum=unit*int(lot["minQty"])
    if step<1 or minimum<1:
        raise ValueError("face granularity")
    return step,minimum


def enter(c,i,b,x,wealth,cfg):
    """Fill proxy at bar open after the funding boundary. Never use the current day's volume."""
    if not b or not (b.so>0 and b.fo>0):
        return None
    spot=b.so*(1+cfg.slip)
    future=b.fo*(1-cfg.slip)
    money=wealth*(1-cfg.reserve)
    cap=cfg.participation*x.volume
    if cfg.inverse:
        # Use the actual USD size of one contract in the current catalog as a proxy.
        unit=spot/future*(1+cfg.pad+cfg.fee_future)/(1-cfg.fee_spot)
        step,minimum=coin_lot(c,cfg.venue)
        q=step*floor(min(money/unit,cap)/step)
        if q<minimum:
            return None
        used=unit*q
        fee=used-q/future*(1+cfg.pad)*spot
        collateral=0.
    else:
        # Historical precision changes are unavailable. Fractional matched quantities are a relaxation.
        unit=spot*(1+cfg.fee_spot)+future*(cfg.margin+cfg.fee_future)
        q=min(money/unit,cap/future)
        if q*min(future,spot)<10:
            return None
        used=unit*q
        fee=q*(spot*cfg.fee_spot+future*cfg.fee_future)
        collateral=q*future*cfg.margin
    if not 0<used<=money+.000001:
        raise ValueError("overbudget")
    return Position(c,i,q,spot,future,used,fee,collateral)


def boundary(pos,b):
    pos.income+=pos.qty*b.boundary
    pos.withheld+=pos.qty*min(0.,b.boundary)


def coverage(pos,b,cfg,open_only=False):
    """Report minimum normalized surplus. Ignore undistributed positive receipts for margin.
    A single day's largest mark may follow its most expensive debit. No transfer or stop fill.
    """
    high=b.mo if open_only else b.mh
    low=b.mo if open_only else b.ml
    if not 0<low<=high:
        raise ValueError("bad mark")
    prior_credit=pos.income if cfg.settled_credit else pos.withheld
    debit=prior_credit+(0. if open_only else pos.qty*b.negative)
    pos.max_mult=max(pos.max_mult,high/pos.future)
    if cfg.inverse:
        exposure=cfg.pad/pos.future+debit/pos.qty
        min_equity=1+exposure*(high if exposure<0 else low)
        floor_gap=min_equity-cfg.mm-cfg.fee_future
        spare=min_equity-cfg.k*cfg.mm-cfg.close
        low_reserve=exposure<0
    else:
        floor_gap=(pos.collateral+debit+pos.qty*(pos.future-high))/(pos.qty*high)-cfg.mm-cfg.fee_future
        spare=(pos.collateral*cfg.stable+debit+pos.qty*(pos.future-high))/(pos.qty*high)-cfg.mm*cfg.k-cfg.close
        low_reserve=False
    pos.min_spare=min(pos.min_spare,spare)
    return floor_gap,spare,low_reserve


def hold(pos,b,cfg):
    value={"base":b.inside,"low":b.lower,"high":b.upper}[cfg.proxy]
    pos.income+=pos.qty*value
    pos.withheld+=pos.qty*b.negative
    pos.daily_proxy_count+=b.proxied


def sweep(pos,i,bar,cfg):
    """Only hypothetical positive, settled coin receipts are sold.
    Locked hedge and buffer stay intact. The cash is segregated, earns no interest
    and is not used to rescue the position, resize it or fund the next sleeve.
    """
    if (cfg.inverse and cfg.sweep and i>pos.start and (i-pos.start)%7==0 and pos.income>0):
        gross=pos.income*bar.so*(1-cfg.slip)
        if gross>=5.:
            pos.swept_gross+=gross
            pos.swept_fees+=gross*cfg.fee_spot
            pos.sweeps+=1
            pos.income=0.


def reserve_choice(rule,universe,holding,cfg,prior,remaining,focus):
    """No P&L credit for a future narrowing of the spread. Charge a discount on entry.
    Require at least the prior bill yield plus 2 percentage points, even if cash idles.
    Ignore the positive part of today's quoted premium. No daily fee extrapolation.
    """
    horizon=min(84,remaining)
    cut=(prior+.02)*cfg.occupied*horizon/365
    pick=None
    best=0.
    incumbent=None
    for c,p in universe.items():
        if (not inclusion(c,rule.group,focus) or p.alert or p.dislocation or p.basis<-.003):
            continue
        forecast=min(p.short,p.long,.0008)*horizon
        if c==holding:
            incumbent=forecast
        expected=forecast+min(0.,p.basis)
        if expected>best or (expected==best and pick is not None and c<pick):
            pick,best=c,expected
    if incumbent is not None and incumbent>cut and (pick==holding or best-incumbent<=cfg.trip+rule.edge):
        return holding
    if best>cut+cfg.trip+rule.edge:
        return pick
    return None


def leave(pos,spot,future,cfg):
    s=spot*(1-cfg.slip)
    f=future*(1+cfg.slip)
    if min(s,f)<=0:
        raise ValueError("invalid exit")
    q=pos.qty
    if cfg.inverse:
        start=q/pos.future
        gross=q/f+cfg.pad*start+pos.income
        native=gross-q/f*cfg.fee_future
        if native<=0:
            raise ValueError("insolvent exit")
        proceeds=native*s*(1-cfg.fee_spot)+pos.swept_gross-pos.swept_fees
        funding=pos.income*s+pos.swept_gross
        pad=cfg.pad*start*(s-pos.spot)
        basis=q*(s/f-pos.spot/pos.future)
        fee=pos.open_fee+q/f*cfg.fee_future*s+native*s*cfg.fee_spot+pos.swept_fees
    else:
        exit_fee=q*(s*cfg.fee_spot+f*cfg.fee_future)
        proceeds=pos.collateral+q*(s+pos.future-f)+pos.income-exit_fee
        funding=pos.income
        pad=0.
        basis=q*((pos.future-pos.spot)-(f-s))
        fee=pos.open_fee+exit_fee
    pnl=proceeds-pos.cost
    if not isfinite(pnl) or abs(pnl-(basis+funding+pad-fee))>max(1e-6,1e-10*pos.cost):
        raise ValueError("non-reconciling funding, basis and fees")
    return dict(proceeds=proceeds,pnl=pnl,basis=basis,funding=funding,pad=pad,fees=fee,
                exit_spot=s,exit_perp=f,entry_spot=pos.spot,entry_perp=pos.future)


def ledger(pos,at,reason,s,f,cfg):
    r=leave(pos,s,f,cfg)
    return dict(coin=pos.coin,start=day(START+pos.start*DAY),end=day(START+at*DAY),
                hold_days=at-pos.start,used=pos.cost,face=pos.usd,qty=pos.qty,exit_reason=reason,
                min_buffer=pos.min_spare,max_mark=pos.max_mult,sweeps=pos.sweeps,swept_gross=pos.swept_gross,
                proxy_events=pos.daily_proxy_count,**r)

def floor_record(pos,t,mark,when,gap,cfg):
    # Instrument quantities are USD face for inverse, units of underlying for linear.
    # Prior debit already includes today's boundary but not later intraday charges.
    return dict(date=day(t),coin=pos.coin,mark=mark,pos_open=pos.future,at=when,gap=gap,
                since=day(START+pos.start*DAY),spot_open=pos.spot,qty=pos.qty,
                carried_debit=pos.withheld/pos.qty,credited_per_qty=pos.income/pos.qty,
                collateral_per_qty=pos.collateral/pos.qty,mm=cfg.mm,close_fee=cfg.fee_future)


def run(markets,daily,quotes,cfg,rule,focus,first=0,end=N,include_curve=False,exclusions=None):
    """One reserve and one active hedge. A missing held series censors the FULL strategy path."""
    cash=cfg.capital
    lots=[]
    pos=None
    peak=cfg.capital
    draw=0.
    curve=[]
    state="COMPLETE"
    failed=None
    switch=False
    stop_count=0
    rotations=0
    skips=0
    days_held=0
    interest=0.
    face_days=0.
    worst=1e9
    for i in range(first,end):
        t=START+i*DAY
        # Decisions use only the prior completed signal and previously observable bill quote.
        decision=rule.signal=="passive" or (i-first)%rule.interval==0
        choice=pos.coin if pos else None
        blocked=exclusions[i] if exclusions is not None else ()
        if decision:
            pool=daily[i] if not blocked else {k:v for k,v in daily[i].items() if k not in blocked}
            choice=choose(rule,pool,choice,cfg,quotes[t],end-i,focus)
        if choice in blocked:
            choice=None
        if switch:
            choice=None
        if pos:
            bar=markets[pos.coin][i]
            if not bar or not bar.active or not bar.funding_ok:
                state="OPEN_POSITION_DATA_GAP"
                failed=dict(date=day(t),coin=pos.coin)
                break
            boundary(pos,bar)
            gap,spare,coin_low=coverage(pos,bar,cfg,True)
            worst=min(worst,spare)
            if gap<=0:
                state="MODEL_FLOOR_BREACH"
                failed=floor_record(pos,t,bar.mo,"open",gap,cfg)
                break
            if cfg.soft_exit and (coin_low or spare<=0):
                switch=True
                choice=None
            if choice!=pos.coin:
                reason="notice" if pos.coin in blocked else ("buffer" if switch else ("change" if choice else "cash"))
                deal=ledger(pos,i,reason,bar.so,bar.fo,cfg)
                lots.append(deal)
                cash+=deal["proceeds"]
                rotations+=int(bool(choice))
                stop_count+=int(switch)
                pos=None
            else:
                sweep(pos,i,bar,cfg)
        if not pos and choice:
            bar=markets[choice][i]
            # No second-best substitution after discovering a missing or unusable opening print.
            if not bar or not bar.active or not bar.funding_ok:
                state="ENTRY_UNVERIFIED"
                failed=dict(date=day(t),coin=choice)
                break
            pos=enter(choice,i,bar,daily[i][choice],cash,cfg)
            if pos is None:
                skips+=1
            else:
                cash-=pos.cost
        switch=False
        if pos:
            bar=markets[pos.coin][i]
            gap,spare,coin_low=coverage(pos,bar,cfg)
            worst=min(worst,spare)
            if gap<=0:
                state="MODEL_FLOOR_BREACH"
                failed=floor_record(pos,t,bar.mh,"intraday_envelope",gap,cfg)
                break
            if cfg.soft_exit and (coin_low or spare<=0):
                switch=True
            hold(pos,bar,cfg)
            days_held+=1
            face_days+=pos.usd
        if cash<-1e-6:
            raise AssertionError("negative free balance")
        increase=cash*quotes[t]/365 if cfg.idle else 0.
        interest+=increase
        cash+=increase
        # Flat at the end using the final available close, before a receipt at next midnight.
        if i==end-1 and pos:
            deal=ledger(pos,end,"period_end",bar.sc,bar.fc,cfg)
            lots.append(deal)
            cash+=deal["proceeds"]
            pos=None
        nav=cash+(leave(pos,bar.sc,bar.fc,cfg)["proceeds"] if pos else 0.)
        if not isfinite(nav) or nav<=0:
            state="CAPITAL_LOSS"
            failed=dict(date=day(t),coin=pos.coin if pos else None)
            break
        peak=max(peak,nav)
        draw=min(draw,nav/peak-1)
        if include_curve:
            curve.append((day(t),nav,pos.coin if pos else None,cash))
    completed=state=="COMPLETE"
    if completed and abs(cfg.capital+sum(x["pnl"] for x in lots)+interest-cash)>max(1e-6,cfg.capital*1e-9):
        raise AssertionError("portfolio does not reconcile")
    benchmark=accrue(quotes,START+first*DAY,START+end*DAY)
    days=end-first
    if not days>0:
        raise ValueError("empty period")
    result=dict(venue=cfg.venue,kind=cfg.kind,policy=rule.label,status=state,
             from_date=day(START+first*DAY),until=day(START+end*DAY),capital=cfg.capital,
             margin=0. if cfg.inverse else cfg.margin,pad=cfg.pad if cfg.inverse else None,
             slip=cfg.slip,fee_spot=cfg.fee_spot,fee_perp=cfg.fee_future,
             participation=cfg.participation,reserve=cfg.reserve,mode=cfg.proxy,
             idle=cfg.idle,soft_exit=cfg.soft_exit,settled_credit=cfg.settled_credit,sweep=cfg.sweep,
             sweeps=sum(x["sweeps"] for x in lots),
             completed_legs=len(lots)*4+sum(x["sweeps"] for x in lots),
             trades=len(lots),rotations=rotations,defensive_exits=stop_count,entry_exclusions=skips,
             days_held=days_held,utilization=days_held/days if completed else None,
             average_entry_face=face_days/days/cfg.capital if completed else None,
             net_return=cash/cfg.capital-1 if completed else None,
             cagr=ann(cash/cfg.capital,days) if completed else None,benchmark=benchmark,
             bill_cagr=ann(1+benchmark,days),drawdown=draw if completed else None,
             interest=interest if completed else None,min_spare=worst if worst<1e9 else None,
             failed=failed,profit_trades=sum(x["pnl"]>0 for x in lots),
             proxy_events=sum(x["proxy_events"] for x in lots),distinct=len({x["coin"] for x in lots}))
    for name in ("fees","basis","pad","funding","pnl"):
        result[name+"_dollars"]=sum(x[name] for x in lots) if completed else None
    return result,lots,curve

def test_variants(cfg):
    yield "low_proxy",replace(cfg,proxy="low")
    yield "high_proxy",replace(cfg,proxy="high")
    yield "cash_zero",replace(cfg,idle=False)
    yield "no_slip",replace(cfg,slip=0.)
    yield "stress_slip",replace(cfg,slip=.002)
    yield "fee_free_oracle",replace(cfg,slip=0.,fee_spot=0.,fee_future=0.)
    yield "wide_reserve",replace(cfg,reserve=.30)
    for x in [1000,10000,100000,1000000]:
        yield "capital_"+str(x),replace(cfg,capital=x)
    if cfg.inverse:
        yield "pad_2pct",replace(cfg,pad=.02)
        yield "no_soft_exit",replace(cfg,soft_exit=False)
        yield "credit_settled_cash",replace(cfg,settled_credit=True)
    else:
        for m in (.5,1.,3.15,4.75):
            yield "margin_"+str(m),replace(cfg,margin=m)
    yield "tiny_capacity",replace(cfg,participation=.0001)


def evaluate(out,venue,kind,short=False):
    cfg=Scenario(venue=venue,kind=kind,fee_future=.0005 if venue=="Binance" else .00055)
    quotes=rates()
    focus=set(products(read(CAPTURE/"pulse"/"spec.json.gz"))[0])
    markets,meta=load(venue,kind)
    daily=signals(markets)
    inventory=groups(markets,meta,daily,venue,kind,out)
    logs=[]
    curves=[]
    portfolio=[]
    scenarios=[]
    stem=(venue+"_"+kind).lower()
    intervals=[(0,N),(0,366),(366,731),(731,N),(366,N)]
    for p in POLICIES:
        for first,end in intervals:
            total=first==0 and end==N
            r,deals,curve=run(markets,daily,quotes,cfg,p,focus,first,end,total)
            portfolio.append(r)
            if total:
                logs.extend(dict(policy=p.label,path_status=r["status"],**x) for x in deals)
                curves.extend(dict(date=t,policy=p.label,path_status=r["status"],equity=nav,
                                   coin=c,free=cash) for t,nav,c,cash in curve)
        if p.label in ("BTC","rate1","rate28","basis1","mix7","safe7","safe28","major28") and not short:
            for name,variant in test_variants(cfg):
                r,_,_=run(markets,daily,quotes,variant,p,focus)
                scenarios.append(dict(variant=name,**r))
    export_csv(out/(stem+"_policies.csv"),portfolio)
    export_csv(out/(stem+"_ledger.csv"),logs)
    export_csv(out/(stem+"_nav.csv"),curves)
    if scenarios:
        export_csv(out/(stem+"_sensitivity.csv"),scenarios)
    return artifact(out,stem,dict(inventory=inventory,portfolio=portfolio,sensitivity=scenarios))


def build(out):
    result={}
    for venue,kind in (("Bybit","linear"),("Bybit","inverse"),("Binance","linear"),("Binance","inverse")):
        result[venue+"_"+kind]=evaluate(out,venue,kind)
    return result


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    cli.add_argument("--venue",choices=["Bybit","Binance"],default="Bybit")
    cli.add_argument("--kind",choices=["linear","inverse"],default="linear")
    cli.add_argument("--short",action="store_true")
    a=cli.parse_args()
    results=evaluate(a.out,a.venue,a.kind,a.short)
    for r in results["portfolio"]:
        if r["from_date"]==day(START) and r["until"]==day(END):
            print(r["policy"],r["status"],r["trades"],round(r["cagr"]*100,3) if r["cagr"] is not None else r["failed"])
