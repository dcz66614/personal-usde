"""Conditional, pre-funded debits for an inverse hedge. No market orders or private data."""
from __future__ import annotations
import argparse
from dataclasses import replace
from pathlib import Path
from .common import artifact, export_csv, metrics, START, HOUR, utc, ann
from .hourly import Clock, prepare, bookkeeper, DAYS


def debit_needed(rate, low, count=1):
    """Native amount per face times reference mark, for count adverse settlements."""
    if not 0<=rate<=1 or not 0<low<=1 or not isinstance(count,int) or not 1<=count<=100:
        raise ValueError("unbounded debit assumption")
    return count*rate/low


def after_payment(spare,mark,cost=0.,mm=.05,coverage=2.,exit_cost=.015):
    """Residual slope and finite upper buffer relative to the reference mark, not a liquidation quote."""
    if not (0<mark and 0<=cost and -1e12<spare<1e12 and
            0<=mm<=.5 and 1<=coverage<=10 and 0<=exit_cost<=1):
        raise ValueError("invalid funding guard")
    residual=spare*mark-cost
    room=1-mm*coverage-exit_cost
    if room<=0:
        raise ValueError("no structural buffer")
    return residual,(-room/residual if residual<0 else None)


def audit_trade(deal,prices,cfg,cost):
    """Independent re-addition including the last funding if exiting at the hour's open."""
    paid=received=0.
    negative=expired=at_risk=under20=thin=total=0
    worst_loss=None
    worst_rate=0.
    crossed_at=None
    min_excess=min_future=min_root=None
    start=deal["start_hour"]
    end=deal["end_hour"]
    ep=deal["entry_perp"]
    notional=deal["face"]
    for t in range(start,end+int(deal["reason"]!="period_end")):
        bar=prices[t]
        if t>start:
            worst_rate=min(worst_rate,bar.rate or 0.)
            paid-=min(0.,bar.coin_payment)
            received+=max(0.,bar.coin_payment)
        if t==end:
            break
        total+=1
        spare=cfg.pad/ep-paid
        low=bar.ml if spare>=0 else bar.mh
        observed=spare*low
        future,upper=after_payment(spare,low,cost,cfg.mm,cfg.k,cfg.close)
        negative+=int(spare<0)
        expired+=int(future<0)
        thin+=int(future<=0)
        if min_excess is None or observed<min_excess:
            min_excess=observed
            min_future=future
            worst_loss=utc(START+t*HOUR)
        if upper is not None:
            min_root=upper if min_root is None else min(min_root,upper)
            under20+=int(upper<=20)
        # Count instant depletion of structural slope after one *actual* negative receipt.
        if t>start and bar.coin_payment<0 and spare<0<=spare-bar.coin_payment:
            at_risk+=1
            crossed_at=utc(START+t*HOUR)
    if total<=0:
        raise ValueError("empty position")
    independent=(received-paid)*deal["exit_spot"]*notional
    if abs(independent-deal["funding"])>max(1e-6,notional*1e-10):
        raise ValueError("unreconciled settlement")
    return dict(hours_checked=total,worst_rate=worst_rate,crossed_at=crossed_at,depleted=negative,crossed_by_debit=at_risk,short_of_reserve=thin,
                hypothetical_negative=expired,hypothetical_under20=under20,
                lowest_balance=min_excess,lowest_stressed_balance=min_future,worst_time=worst_loss,
                closest_stressed_root=min_root,paid_fraction=paid*ep,received_fraction=received*ep)


def analyze(prepared,holdback,required,primary=True,offset=0,first=0,end=DAYS,lag=1,slip=.0005,
            amount=5000.,reserve=.10,idle=True,inspect=True):
    market,daily,raw,quotes,original=prepared
    c=replace(original,pad=holdback,slip=slip,capital=amount,reserve=reserve)
    clock=Clock(prepaid=required if primary else 0.,wait=lag,inside_cash=idle)
    base,orders,_=bookkeeper(market,daily,raw,quotes,c,clock,offset=offset,first=first,end=end)
    tested=[]
    if inspect:
        for x in orders:
            y=audit_trade(x,raw[x["coin"]],c,required)
            tested.append(dict(**x,**y))
        if base["status"]=="COMPLETE" and (base["depleted_hours"]!=sum(r["depleted"] for r in tested)
             or base["held_hours"]!=sum(r["hours_checked"] for r in tested)):
            raise ValueError("hourly count mismatch")
    net_pad=sum(r["pad"] for r in orders)
    net_final=amount+base["interest"]+base["closed_pnl"]
    flat=(net_final-net_pad)/amount
    ok=base["status"]=="COMPLETE"
    summary=dict(venue=c.venue,first=base["first"],last=base["last"],strategy="advance" if primary else "react",
         capital=amount,holdback=holdback,required=required,lag=lag,offset=offset,slip=slip,reserve=reserve,
         idle=idle,status=base["status"],issue=base["issue"],deals=len(orders),held=base["held_hours"],floor=base["minimum_buffer"],
         guards=base["guard_count"],blocked=base["account"].get("reserve_block",0),
         annual=base["annual"],benchmark=base["benchmark"],drawdown=base["drawdown"],
         interest=base["interest"],fee=sum(r["fees"] for r in orders),funding=sum(r["funding"] for r in orders),
         basis=sum(r["basis"] for r in orders),pad=net_pad,closed=base["closed_pnl"],
         ex_pad_at_end=ann(flat,end-first) if ok and flat>0 else None,thin_exit=base["account"].get("thin_exit",0),
         below_principal=base["depleted_hours"],roll_filled=base["trades"])
    if inspect:
        for k in ("crossed_by_debit","short_of_reserve","hypothetical_negative","hypothetical_under20"):
            summary[k]=sum(r[k] for r in tested)
        for k in ("lowest_balance","lowest_stressed_balance","closest_stressed_root"):
            summary[k]=min((r[k] for r in tested if r[k] is not None),default=None)
    return summary,tested


def scenarios():
    yield "old",dict(holdback=.003,primary=False)
    yield "old_more_coin",dict(primary=False)
    yield "focus",{}
    for label,changes in (
        ("wait6",dict(lag=6)),("wait24",dict(lag=24)),("slip20",dict(slip=.002)),
        ("no_idle",dict(idle=False)),("cap20_no_idle",dict(idle=False,reserve=.8)),
        ("capital200",dict(amount=200.)),("capital1k",dict(amount=1000.)),
        ("capital10k",dict(amount=10000.)),("reset2024",dict(end=366)),
        ("reset2025",dict(first=366,end=731)),("reset2026",dict(first=731)),
        ("reset2026_no_idle",dict(first=731,idle=False)),("later",dict(first=366))):
        yield label,changes
    for r,l,n in ((.005,.5,1),(.005,.5,2),(.025,.5,1),(.005,.05,1)):
        for pad in (.003,.012,.02,.03,.06,.12):
            yield "sensitivity",dict(required=debit_needed(r,l,n),holdback=pad)


def build(out):
    summary,details,offsets,aggregates=[],[],[],[]
    exceptions=[]
    for venue in ("Bybit","Binance"):
        prepared=prepare(venue)
        for label,changes in scenarios():
            cfg=dict(holdback=.02,required=debit_needed(.005,.5))
            cfg.update(changes)
            x,rows=analyze(prepared,**cfg)
            summary.append(dict(case=label,**x))
            if label!="sensitivity":
                details.extend(dict(venue=venue,case=label,**row) for row in rows)
        for mode,holdback,required,primary in (("old",.003,.01,False),("focus",.02,.01,True),
                ("two_debits",.03,.02,True),("extreme",.06,.05,True)):
            for anchor in (0,731):
                series=[]
                for d in range(28):
                    x,led=analyze(prepared,holdback,required,primary,offset=d,first=anchor)
                    offsets.append(dict(case=mode,**x))
                    series.append(x)
                    exceptions.extend(dict(venue=venue,case=mode,offset=d,first=x["first"],**p)
                                       for p in led if p["crossed_by_debit"] or p["hypothetical_under20"])
                valid=[x for x in series if x["status"]=="COMPLETE"]
                aggregates.append(dict(venue=venue,case=mode,first=series[0]["first"],complete=len(valid),
                       below=metrics(x["below_principal"] for x in valid),
                       difficult=metrics(x["hypothetical_under20"] for x in valid),
                       gaps=metrics(x["short_of_reserve"] for x in valid),
                       annual=metrics(x["annual"] for x in valid),
                       ex_pad=metrics(x["ex_pad_at_end"] for x in valid),
                       excess=metrics(x["annual"]-x["benchmark"] for x in valid),
                       n_beats=sum(x["annual"]>x["benchmark"] for x in valid),
                       n_above13=sum(x["annual"]>=.13 for x in valid),
                       n_short=sum(x["below_principal"]>0 for x in valid),
                       n_reserve_gap=sum(x["short_of_reserve"]>0 for x in valid),
                       n_no_position=sum(x["deals"]==0 for x in valid)))
        del prepared
    export_csv(out/"prepaid_exceptions.csv",exceptions,keys=None if exceptions else ["venue","case","offset"])
    export_csv(out/"prepaid_cases.csv",summary)
    export_csv(out/"prepaid_positions.csv",details)
    export_csv(out/"prepaid_offsets.csv",offsets)
    return artifact(out,"prepaid",dict(cases=summary,offsets=aggregates,note=
        "Coin reserve is risky spot inventory. Conditional per-mark stress, no bound on debits or price paths. "
        "A missing upper root is neither a liquidation prediction nor protection from divergence, default or ADL."))


if __name__=="__main__":
    app=argparse.ArgumentParser()
    app.add_argument("out",type=Path)
    v=build(app.parse_args().out)
    for x in v["cases"]:
        if x["case"] in ("old","old_more_coin","focus","wait24","no_idle","reset2026"):
            print(x["case"],x["venue"],x["status"],x["deals"],x["annual"],x["below_principal"],
                  x["short_of_reserve"],x["closest_stressed_root"])
