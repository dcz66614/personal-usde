"""Stress a purchased call against the actual settlement unit and the mark-only failure mode."""
from __future__ import annotations
import argparse
from pathlib import Path
from math import ceil
from .common import CAPTURE,DAY,read,utc,num,price,metrics,artifact,export_csv
from .alternatives import bill_apr

# Select in a single snapshot. No strike substitution outside +/- 5 percentage points.
MULTIPLES=(1.10,1.25,1.50,2.)
TIMES=(14.,30.)
FACES=(100,500,2000,5000)


def net_call(average,closing,strike,delivery_fee):
    if not (min(average,closing)>=0 and strike>0 and 0<=delivery_fee<.01):
        raise ValueError("bad option inputs")
    intrinsic=max(average-strike,0.)
    return intrinsic-min(.125*intrinsic,delivery_fee*closing)


def needed(mark,verified_credit=0.,mm=.05,erosion=.01):
    if not mark>0 or not verified_credit>=0 or not 0<=mm<.5 or not 0<=erosion<1:
        raise ValueError("bad shock")
    return max(0.,mark*(1+2*mm+.015)-1+erosion-verified_credit)/.97


def marginal(q,bill):
    """Everything here is per current index dollar. No short or spot fill is assumed."""
    index=q["index"]
    ratio=q["strike"]/index
    ask=q["ask"]
    paid=(ask+min(index*.0003,.07*ask))/index
    d=q["days"]
    return dict(premium_fraction=paid,
             carry13=.13*d/365.,bill=bill*d/365.,
             insurance_net_if_13=.13*d/365.-paid,
             excess_if_13=(.13-bill)*d/365.-paid,
             annual_simple_cost=paid*365./d,
             moneyness=ratio)


def chain(b,bill):
    spec={i["symbol"]:i for i in b["spec"]}
    c=b["coin"]
    for row in b["options"]:
        sym=row["symbol"]
        rules=spec.get(sym)
        if (not rules or rules["baseCoin"]!=c or rules["status"]!="Trading"
            or rules["optionsType"]!="Call" or rules["quoteCoin"]!="USDT" or rules["settleCoin"]!="USDT"):
            continue
        k=price(sym.split("-")[2])
        idx=price(row.get("indexPrice"))
        ask=price(row.get("ask1Price"))
        depth=price(row.get("ask1Size"))
        days=(int(rules["deliveryTime"])-b["options_ms"])/DAY
        if not all((idx,k,ask,depth)) or not 7.<=days<=45.:
            continue
        lot=rules["lotSizeFilter"]
        q=dict(coin=c,contract=sym,quote_utc=utc(b["options_ms"]),index=idx,strike=k,days=days,
               delta_reported=num(row.get("delta")),ask=ask,available=depth,step=float(lot["qtyStep"]),
               minimum=float(lot["minOrderQty"]),maximum=float(lot["maxOrderQty"]),
               delivery_rate=.00015 if c in ("BTC","ETH") else .0002)
        if not 0<q["step"]<=q["minimum"]<=q["maximum"]:
            raise ValueError("invalid step")
        yield dict(**q,**marginal(q,bill))


def select(rows,wanted,multiple):
    near=[q for q in rows if abs(q["days"]-wanted)<=7 and abs(q["moneyness"]-multiple)<=.05+1e-12]
    # First match time and strike, then check size. No search for the cheapest side.
    return min(near,key=lambda q:(abs(q["days"]-wanted),abs(q["moneyness"]-multiple),q["contract"]),default=None)


def size(q,face):
    if not face>0:
        raise ValueError("face")
    raw=face/q["index"]
    # Assume a fully covered short, even when rounding up buys incremental long exposure.
    qty=max(q["minimum"],ceil(raw/q["step"]-1.e-11)*q["step"])
    visible=qty<=min(q["available"],q["maximum"])+1.e-11
    cost=q["premium_fraction"]*qty/raw
    v=dict(size=qty,coverage=qty/raw,visible=visible,oversized=qty/raw>1.1+1.e-12,
           premium_usd=cost*face,insurance_paid=cost,carry_if_13=q["carry13"])
    acceptable=visible and not v["oversized"]
    return dict(**v,eligible=acceptable,remaining_if_13=q["carry13"]-cost if acceptable else None,
                excess=q["carry13"]-q["bill"]-cost if acceptable else None)


def pressure(q):
    k=q["moneyness"]
    fee=q["delivery_rate"]
    cost=q["premium_fraction"]
    # Illustrations use one unit, a normalized current index of 1 and a 30-minute average.
    for name,x,y,z in [("joint_2x",2.,2.,2.),("joint_5x",5.,5.,5.),("mark_only",5.,1.05,1.05),
                ("one_minute_at_5x",5.,(29.+5.)/30.,5.),("fully_reversed",1.,1.,1.)]:
        payout=net_call(y,z,k,fee)
        same_now=max(z-k,0.)
        yield dict(coin=q["coin"],contract=q["contract"],event=name,short_mark=x,
            call_settlement_mean=y,index_at_close=z,strike_ratio=k,paid=cost,
            call_terminal_after_fees=payout,call_pnl=payout-cost,
            before_delivery_assured_credit=0.,posted_required=needed(x),
            hypothetical_credit=.9*same_now,posted_if_90pct_now=needed(x,.9*same_now),
            residual_if_short_closed_at_x_then_paid=1.-x+payout-cost)


def build(out):
    bill=bill_apr()
    all_quotes=[]
    links=[]
    trials=[]
    shocks=[]
    visited=set()
    for p in sorted((CAPTURE/"protection").glob("*.json.gz")):
        block=read(p)
        c=block["coin"]
        rows=list(chain(block,bill))
        all_quotes.extend(rows)
        for days in TIMES:
            for mult in MULTIPLES:
                r=select(rows,days,mult)
                origin=dict(coin=c,wanted_days=days,wanted_multiple=mult)
                if not r:
                    links.append(dict(**origin,status="NOT_QUOTED"))
                    continue
                links.append(dict(**origin,status="MATCH",**{k:v for k,v in r.items() if k!="coin"}))
                if r["contract"] not in visited:
                    visited.add(r["contract"])
                    shocks.extend(pressure(r))
                for face in FACES:
                    trials.append(dict(**origin,contract=r["contract"],face=face,**size(r,face)))
    grouped=[]
    for d in TIMES:
        for mult in MULTIPLES:
            sel=[z for z in links if z["wanted_days"]==d and z["wanted_multiple"]==mult and z["status"]=="MATCH"]
            for f in FACES:
                chosen=[x for x in trials if x["wanted_multiple"]==mult and x["wanted_days"]==d and x["face"]==f]
                ok=[r for r in chosen if r["eligible"]]
                grouped.append(dict(days=d,multiple=mult,face=f,matched=len(sel),visible=sum(r["visible"] for r in chosen),
                        eligible=len(ok),insurance=metrics(r["insurance_paid"] for r in ok),
                        median_cost_before_lots=metrics(r["premium_fraction"] for r in sel)["median"],
                        beats_zero=sum(r["remaining_if_13"]>0 for r in ok),
                        beats_bill=sum(r["excess"]>0 for r in ok)))
    export_csv(out/"call_quotes.csv",all_quotes)
    export_csv(out/"call_matched.csv",links)
    export_csv(out/"call_size.csv",trials)
    export_csv(out/"call_shock.csv",shocks)
    return artifact(out,"call_cover",dict(observed=len(all_quotes),targets=len(links),distinct=len(visited),
        summary=grouped,choices=links,bill=bill,
        warning="Point-in-time long call costs only. Zero immediate margin credit. No profit or portfolio margin promise."))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    result=build(cli.parse_args().out)
    for g in result["summary"]:
        if g["face"]==500:
            print(g["days"],g["multiple"],g["matched"],g["eligible"],g["insurance"]["median"],g["beats_bill"])
