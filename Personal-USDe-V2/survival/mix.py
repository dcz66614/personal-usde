"""Separate cash ownership. Three independent ledgers, optional ex post impairment."""
from __future__ import annotations
import argparse
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from .common import (CAPTURE, DAY, HOUR, START, END, day, ann, rates, timestamp,
                     accrue, export_csv, artifact, metrics)
from .hourly import Clock, bookkeeper, prepare
from .quarter import market,coin_account,COIN_PAD,SPOT_FEE,FUT_FEE
from .ladder import Schedule, weekly


def date_ms(t):
    v=datetime.fromisoformat(t.replace("Z","+00:00"))
    if v.tzinfo is None:
        raise ValueError("missing timezone")
    return int(round(v.timestamp()*1000))


def daily_dated(markets,trades,amount,slip,start,until):
    """One position at a time. Idle cash in a venue earns zero.
    At each daily close, value an unwind with both fees and the declared slippage.
    """
    deals=[(date_ms(d["entry_time"]),date_ms(d["close_time"]),d) for d in trades]
    if any(not start<=a<b<=until for a,b,d in deals) or any(a[1]>b[0] for a,b in zip(deals,deals[1:])):
        raise ValueError("dated sequence")
    balance=amount
    j=0
    curve=[]
    for t in range(start,until,DAY):
        stop=t+DAY
        while j<len(deals) and deals[j][1]<=stop:
            balance+=deals[j][2]["pnl"]
            j+=1
        estimate=balance
        ident=None
        if j<len(deals) and deals[j][0]<stop:
            d=deals[j][2]
            if abs(d["capital"]-balance)>1.e-6:
                raise ValueError("cash double count")
            ident=d["contract"]
            m=markets[ident]
            k=stop-HOUR
            if k not in m["f"] or k not in m["s"]:
                raise ValueError("missing end of day price")
            fut=m["f"][k][1]*(1+slip)
            spot=m["s"][k][1]*(1-slip)
            entry=d["face"]/(d["coin0"]*(1-SPOT_FEE)/(1+COIN_PAD+FUT_FEE))
            buy=d["cost"]/d["coin0"]
            result=coin_account(d["face"],entry,buy,spot,fut)
            if abs(result["cost"]-d["cost"])>1.e-6:
                raise ValueError("dated cost")
            estimate+=result["pnl"]
        curve.append((estimate,ident))
    if j!=len(deals):
        raise ValueError("undeclared pending trade")
    return curve


def impairment(end_value,base,parts,days):
    cases={}
    for v in ("Bybit","Binance","both"):
        fraction=parts[v] if v in parts else sum(parts.values())
        if not fraction:
            continue
        cases[v]=dict(
            drag_to_parity=(end_value-base)/fraction,
            loss10=ann(end_value-.10*fraction,days),
            loss50=ann(end_value-.50*fraction,days),
            lost_all=ann(end_value-fraction,days))
    return cases


def combine(principal,left,right,coupon,weights,from_date,until,collect=False,outside=True):
    w1,w2=weights
    if w1<0 or w2<0 or w1+w2>1 or not principal>0 or until<=from_date:
        raise ValueError("allocations")
    days=(until-from_date)//DAY
    if len(left)!=days or len(right)!=days:
        raise ValueError("unaligned sleeves")
    total=peak=principal
    dd=0.
    cash=principal*(1-w1-w2)
    local_max=0.
    exposures=[]
    curve=[]
    overlap=0
    ref=principal
    for i,t in enumerate(range(from_date,until,DAY)):
        p,q=left[i],right[i]
        if p["date"]!=day(t) or min(p["nav"],q[0])<0:
            raise ValueError("mismatched day or negative equity")
        ref*=1+coupon[t]/365
        if outside:
            cash*=1+coupon[t]/365
        own_p=p["nav"]
        own_q=q[0]
        total=cash+own_p+own_q
        peak=max(peak,total)
        dd=min(dd,total/peak-1)
        local_max=max(local_max,own_p/total,own_q/total)
        overlap+=int(bool(p["coin"] and q[1]))
        exposures.append((own_p+own_q)/total)
        if collect:
            curve.append(dict(date=day(t),external=cash,bybit=own_p,binance=own_q,
                              inverse=p["coin"],dated=q[1],nav=total,bill=ref,drawdown=total/peak-1))
    value=total/principal
    base=ref/principal
    parts=dict(Bybit=own_p/principal,Binance=own_q/principal)
    output=dict(nav=total,total=value-1,annual=ann(value,days),reference=ann(base,days),difference=total-ref,
                daily_close_drawdown=dd,overlap_days=overlap,maximum_venue=local_max,max_inside=max(exposures),
                outside_gain=cash-principal*(1-w1-w2),end_exposure=parts,
                end_impairment=impairment(value,base,parts,days))
    return output,curve


def evaluate(markets,data,principal=5000.,start=START,until=END,weights=(.2,.2),label="defensive",
             zero=False,gap=0.,slip=.0005,stress=0.,pad=.003,horizon=84,collect=False):
    bars,signals,prices,coupon,params=data
    p,q=weights
    meta=dict(label=label,start=day(start),end_exclusive=day(until),capital=principal,
              external=1-p-q,bybit=p,binance=q,inside_yield=False,external_yield=not zero)
    ta,tb=(start-START)//DAY,(until-START)//DAY
    if p:
        model=replace(params,capital=principal*p,pad=pad,slip=slip)
        clock=Clock(inside_cash=False,shock=stress,veto=stress>0.,forecast_days=horizon)
        s,tickets,left=bookkeeper(bars,signals,prices,coupon,model,clock,first=ta,end=tb,detail=True)
        if s["status"]!="COMPLETE":
            return dict(**meta,status=s["status"]),[]
        if abs(s["interest"])>1.e-8 or abs(left[-1]["nav"]-s["closed_pnl"]-principal*p)>1.e-6:
            raise ValueError("inverse balance")
    else:
        tickets=[]
        left=[dict(nav=0.,coin=None,date=day(t)) for t in range(start,until,DAY)]
    if q:
        cfg=Schedule(label=label,idle=False,settlement_gap=gap,slip=slip)
        result,fills=weekly(markets,coupon,cfg,principal*q,start,until)
        if result["status"]!="COMPLETE":
            return dict(**meta,status=result["status"]),[]
        right=daily_dated(markets,fills,principal*q,slip,start,until)
        if abs(result["interest"])>1.e-8 or abs(right[-1][0]-result["trade_pnl"]-principal*q)>1.e-6:
            raise ValueError("dated balance")
    else:
        fills=[]
        right=[(0.,None)]*(tb-ta)
    combined,curve=combine(principal,left,right,coupon,weights,start,until,collect,not zero)
    a=sum(x["pnl"] for x in tickets)
    b=sum(x["pnl"] for x in fills)
    if abs(combined["nav"]-principal-combined["outside_gain"]-a-b)>1.e-6:
        raise ValueError("cross-sleeve ledger discrepancy")
    return dict(**meta,status="COMPLETE",perp_trades=len(tickets),dated_trades=len(fills),
                perp_gain=a,dated_gain=b,**combined),curve


def build(out):
    markets={p.name.split(".")[0]:market(p.name.split(".")[0])
             for p in sorted((CAPTURE/"settle").glob("*.json.gz"))}
    data=prepare("Bybit")
    cases=[("defensive",{}),("no_external_yield",dict(zero=True)),("expiry_loss_2pct",dict(gap=.02)),
           ("each_leg_20bp",dict(slip=.002)),("costs_and_gap",dict(gap=.02,slip=.002)),
           ("stress_half_250bp",dict(stress=.025)),("stress_pad1pct",dict(stress=.025,pad=.01)),
           ("budget_28d",dict(horizon=28)),("only_perp",dict(weights=(.2,0.))),
           ("only_dated",dict(weights=(0.,.2))),("all_external",dict(weights=(0.,0.)))]
    for amount in (200.,1000.,10000.,50000.):
        cases.append(("size_"+str(int(amount)),dict(principal=amount)))
    outputs=[]
    base=[]
    for label,kw in cases:
        summary,curve=evaluate(markets,data,label=label,collect=label=="defensive",**kw)
        outputs.append(summary)
        if curve:
            base=curve
    if not base:
        raise ValueError("unresolved base allocation")
    cut1=timestamp("2025-01-01")
    cut2=timestamp("2026-01-01")
    for a,b in ((START,cut1),(cut1,cut2),(cut2,END),(cut1,END)):
        for name in ("defensive","only_perp","only_dated"):
            kw=dict(cases)[name]
            outputs.append(evaluate(markets,data,label=name,start=a,until=b,**kw)[0])
    export_csv(out/"mix_curve.csv",base)
    export_csv(out/"mix_summary.csv",outputs)
    return artifact(out,"mix",dict(rows=outputs,
                 note="Benchmark proxy on external cash only. No recycling, transfers or interest on venue balances."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    z=build(p.parse_args().out)
    for x in z["rows"]:
        print(x["start"],x["end_exclusive"],x["label"],x["status"],
              round(100*x["annual"],3) if x.get("annual") is not None else None)
