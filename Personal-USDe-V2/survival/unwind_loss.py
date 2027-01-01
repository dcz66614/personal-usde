"""T52. Conditional loss accounting once the short is gone. No liquidation or fill inference."""
from __future__ import annotations
from collections import Counter
from math import isfinite
from pathlib import Path
import argparse
from .common import CAPTURE,read,export_csv,artifact,metrics,utc
from .needle import cohort,inspect,tradable,capacity,first,MIN

MARGINS=(1.,1.55,4.73)
LAGS=(0,1,5,15,60,240)
INVEST=.9
FACE=100.
SPOT=.001
FUT=.0005
SLIP=.005


def ceiling(capital,loss_fraction,margin,s_over_f=1.,guard=0.):
    """Bound gross loss from complete unavailability of deposited funds, no outside recourse."""
    if (not all(isfinite(x) and x>0 for x in (capital,margin,s_over_f)) or
        not 0<loss_fraction<=1 or not isfinite(guard) or guard<0):
        raise ValueError("budget")
    per_face=margin+s_over_f*(1+SPOT)+FUT+guard
    return capital*loss_fraction/per_face


def budgets():
    rows=[]
    for total in (200.,1000.,5000.,10000.):
        for frac in (.01,.02,.05,.10,.9):
            for p in MARGINS:
                for guard in (0.,.02):
                    size=ceiling(total,frac,p,1.,guard)
                    rows.append(dict(total=total,fraction=frac,loss_dollars=total*frac,margin=p,
                         reserve_per_face=guard,max_face=size,carry13_dollars=.13*size,
                         carry13_contribution=.13*size/total,can_fit_100=size>=100,
                         three_similar_shocks=1-(1-frac)**3))
    return rows


def dollars(s0,f0,p,sale,cover=None):
    if any(not isfinite(x) or x<=0 for x in (s0,f0,p,sale)):
        raise ValueError("amount")
    if cover is not None and (not isfinite(cover) or cover<=0):
        raise ValueError("buyback")
    initial=s0*(1+SPOT)+f0*(p+FUT)
    sold=sale*(1-SLIP)*(1-SPOT)
    # Case A: isolated short collateral entirely lost, no other debit or repaid funds.
    # Case B: paired cashflows after externally assumed survival. Negative residual not clipped.
    residual=0. if cover is None else p*f0+.99*f0-cover*(1+SLIP)*(1+FUT)
    return INVEST*((sold+residual)/initial-1)


def print_ok(bar):
    return bool(bar and bar.volume>0 and bar.count>0)


def exit_sample(b,when,entry_spot,entry_future,margin,delay):
    """Opportunity proxies start the minute AFTER the stress crossing, never inside it."""
    q=FACE/entry_future
    k=when+1
    j=k+delay
    s0=b["spot"].get(k)
    sx=b["spot"].get(j)
    f=b["swap"].get(k)
    if j>=1440:
        return dict(status="END_OF_DAY")
    if not print_ok(s0) or not print_ok(sx):
        return dict(status="NO_SPOT_PRINT")
    r=dollars(entry_spot,entry_future,margin,sx.o)
    base=dollars(entry_spot,entry_future,margin,s0.o)
    amount=q*sx.o
    cover=f.o if print_ok(f) else None
    both=dollars(entry_spot,entry_future,margin,sx.o,cover) if cover else None
    paired=dollars(entry_spot,entry_future,margin,s0.o,cover) if cover else None
    return dict(status="PRICES_ONLY",start_price=s0.o,spot_exit=sx.o,spot_multiple=sx.o/entry_spot,
                paired_exitable_prices=bool(cover),buyback_price=cover,
                isolated_same=base,isolated_later=r,delay_impact=r-base,
                cash_same=paired,cash_later=both,spot_consideration=amount,
                minute_turnover=sx.volume,entry_minute_turnover=s0.volume,swap_turnover=f.volume if f else None,
                volume_check=sx.volume*.001>=amount and s0.volume*.001>=q*s0.o,
                dual_volume_check=bool(cover and f.volume*.001>=q*cover and sx.volume*.001>=amount
                                       and s0.volume*.001>=q*s0.o))


def event(h,b,p):
    s=b["spot"][-1].c
    f=b["swap"][-1].c
    barrier=(1+.97*p-.01)/1.065
    k=first(b["mark"],f,barrier)
    identity=dict(symbol=h["symbol"],day=h["event"],margin=p)
    tag=dict(**identity,spot_prior=s,future_prior=f,basis_prior=f/s-1,
             trigger_factor=barrier,trigger=f*barrier,when=k)
    if k is None:
        return dict(tag,crossed=False),[]
    start=h["at"]
    tag.update(crossed=True,utc=utc(start+k*MIN),hit_mark_high=b["mark"][k].h)
    out=[]
    for lag in LAGS:
        row=exit_sample(b,k,s,f,p,lag)
        out.append(dict(**identity,lag=lag,trigger_time=tag["utc"],
            spot_time=utc(start+(k+1+lag)*MIN) if k+1+lag<1440 else None,**row))
    base=out[0]
    if k+60<1440 and base["status"]=="PRICES_ONLY":
        bars=[b["spot"].get(i) for i in range(k+1,k+61)]
        if all(print_ok(o) for o in bars):
            low=min(o.l for o in bars)
            tail=dollars(s,f,p,low)
            tag.update(later_hour_low=low,low_scenario=tail,
                       low_impact=tail-base["isolated_same"],draw_from_start=low/base["start_price"]-1)
    return tag,out


def summary(events,exits):
    totals=[]
    lagged=[]
    for p in MARGINS:
        test=[r for r in events if r["margin"]==p]
        a=[r for r in test if r["crossed"]]
        lows=[r for r in a if r.get("low_impact") is not None]
        totals.append(dict(margin=p,eligible=len(test),hit=len(a),
            symbols=len({r["symbol"] for r in a}),low_impact=metrics(x["low_impact"] for x in lows),
            low_net=metrics(x["low_scenario"] for x in lows),
            low_loss20=sum(r["low_scenario"]<=-.20 for r in lows),
            spot_low=metrics(x["draw_from_start"] for x in lows),
            worst_hour=min(lows,key=lambda x:x["low_impact"],default=None)))
        for j in LAGS:
            rows=[r for r in exits if r["margin"]==p and r["lag"]==j]
            if len(rows)!=len(a):
                raise ValueError("missing observations")
            known=[r for r in rows if r["status"]=="PRICES_ONLY"]
            sized=[r for r in known if r["volume_check"]]
            strong=[r for r in known if r["dual_volume_check"]]
            for scope,sub in (("print",known),("spot_volume",sized),("both_volume",strong)):
                worst=min(sub,key=lambda x:x["delay_impact"],default={})
                lagged.append(dict(margin=p,lag=j,scope=scope,hit=len(rows),matched=len(sub),
                    counts=dict(Counter(r["status"] for r in rows)),symbols=len({r["symbol"] for r in sub}),
                    worse=sum(r["delay_impact"]<0 for r in sub),
                    worse10=sum(r["delay_impact"]<=-.10 for r in sub),
                    loss20=sum(r["isolated_later"]<=-.20 for r in sub),
                    own_worst=worst.get("symbol"),own_day=worst.get("day"),
                    **{k:metrics(r[k] for r in sub) for k in
                          ("isolated_same","isolated_later","delay_impact","cash_same","cash_later")}))
    return totals,lagged

def build(out):
    rows=cohort()
    path=CAPTURE/"needle"
    if read(path/"cases.json.gz")!=rows:
        raise ValueError("census")
    selection=[]
    events=[]
    exits=[]
    for event_day in rows[::2]:
        if event_day["group"]!="hit":
            raise ValueError("target scope")
        d,_,b=inspect(path,event_day)
        ok=d["accepted"]
        prints=tradable(b,-1)
        cap=capacity(b,0)
        status=("INCOMPLETE_MARK" if not ok else "NO_PREVIOUS_PAIR" if not prints
            else "NO_PRIOR_CAPACITY" if cap is None else "TOO_SMALL" if cap<FACE else "SCREENED")
        selection.append(dict(symbol=d["symbol"],day=d["session"],accepted=ok,
                    previous_prints=prints,capacity=cap,status=status))
        if status!="SCREENED":
            continue
        for p in MARGINS:
            obs,legs=event(event_day,b,p)
            events.append(obs)
            exits.extend(legs)
    total,table=summary(events,exits)
    for suffix,x in (("days",selection),("hits",events),("delays",exits),("table",table),("limits",budgets())):
        export_csv(out/("unwind_loss_"+suffix+".csv"),x)
    return artifact(out,"unwind_loss",dict(selection=dict(Counter(r["status"] for r in selection)),
        totals=total,table=table,assumptions=dict(face=FACE,future_fee=FUT,spot_fee=SPOT,exit_slip=SLIP,
        holding_credit=0.,fraction_of_wealth=INVEST),note="Extreme days selected with hindsight. Printed prices only. "
        "Short collateral scenario assumes no recourse. Counterfactual repurchase includes a one-percent "
        "debit per face. No forced-sale price, personal account or fill evidence."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    z=build(p.parse_args().out)
    print(z["selection"],[(x["margin"],x["hit"]) for x in z["totals"]])
