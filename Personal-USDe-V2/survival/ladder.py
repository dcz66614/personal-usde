"""Sensitivity of fully collateralized delivery carry to calendar, slippage and settlement basis."""
from dataclasses import dataclass,replace
from collections import defaultdict
import argparse
from pathlib import Path
from .quarter import (CAPTURE, START, END, CORE, HOUR, DAY, MINUTE, COIN_PAD, market, observe,
                      simulate, actual, estimates, rates, coin_account)
from .common import (read, metrics, day, timestamp, utc, accrue, ann, export_csv, artifact)


@dataclass(frozen=True)
class Schedule:
    label:str="weekly"
    core:bool=False
    n:int=1
    weight:float=1.
    hurdle:float=.02
    slip:float=.0005
    idle:bool=True
    settlement_gap:float=0.
    pre_hours:int=0
    delay:int=5
    cash_lag:int=0
    participation:float=.10

    def __post_init__(self):
        if not (0<self.n<=5 and 0<self.weight*self.n<=1 and 0<=self.hurdle<1
                and 0<=self.slip<=.02 and 0<=self.settlement_gap<1
                and self.pre_hours in (0,1,6,24) and self.delay in (0,5,60)
                and self.cash_lag>=0 and 0<self.participation<=.1):
            raise ValueError("invalid schedule")
        if self.pre_hours and self.settlement_gap:
            raise ValueError("preclose has no delivery haircut")


def annual_table(markets):
    bydate=defaultdict(list)
    for m in markets.values():
        bydate[m["first"]].append(m)
    return sorted(bydate.items())


def batch(rows,cash,left,cfg,ref):
    """Fill a maximum number of separate sleeves. No use of next-hour volume or settlement."""
    ranked=[]
    budget=cash*cfg.weight
    for q in rows:
        if not q["available"] or (cfg.core and q["coin"] not in CORE) or q["tenor_days"]<14:
            continue
        if cfg.participation<.1:
            q=dict(q,previous_median_face=q["previous_median_face"]*cfg.participation/.1)
        projected=estimates(q,budget,cfg.slip)
        if projected is None or projected<=ref+cfg.hurdle:
            continue
        ranked.append(dict(q,annualized_screen=projected,quoted_bill=ref))
    return sorted(ranked,key=lambda x:(-x["annualized_screen"],x["coin"]))[:left]


def close_result(m,x,trial,cfg):
    """Deliver, or close both sides at the predeclared hourly open.
    Each ticket gets only one exit. A missing print never triggers a favorable fallback.
    """
    if not trial["executed"]:
        return None
    expiry=x["expiry"]
    if cfg.pre_hours:
        t=expiry-cfg.pre_hours*HOUR
        if t not in m["s"] or t not in m["f"]:
            return None
        fut,_,volume=m["f"][t]
        sale=m["s"][t][0]
        if volume*x["unit"]<trial["face"] or min(fut,sale)<=0:
            return None
        price=fut*(1+cfg.slip)
        spot=sale*(1-cfg.slip)
    else:
        t=expiry+cfg.delay*MINUTE
        price=trial["settle"]
        spot=trial["spot_exit"]*(1-cfg.slip)*(1-cfg.settlement_gap)
    r=coin_account(trial["face"],trial["entry"],trial["buy"],spot,price)
    if abs(r["pnl"]-(r["raw_basis"]+r["pad_pnl"]+r["settle_mismatch"]-r["cost_total"]))>1e-6:
        raise ValueError("dated ledger discrepancy")
    return dict(close_time=t,face=trial["face"],realized_basis=trial["executed_basis"],
                sale=spot,comparison=price,exit_gap=spot/price-1,volume_share=trial["entry_volume_fraction"],
                settlement_source=x["source"] if not cfg.pre_hours else "PAIRED_OPEN_PROXY",**r)


def weekly(markets,quotes,cfg,principal=5000.,start=START,until=END):
    """Check each week. One allocation event per quarter; no credit line, no restaking a hedge."""
    balance=peak=principal
    cursor=start
    interest=draw=0.
    completed=[]
    decisions=0
    fail=None
    slots=0
    for first,sub in annual_table(markets):
        if first<start or sub[0]["expiry"]>=until:
            continue
        if len(set(m["expiry"] for m in sub))!=1:
            raise ValueError("different expiries")
        slots+=1
        active=[]
        for offset in range(0,76,7):
            entry=first+8*HOUR+offset*DAY
            if entry+14*DAY>sub[0]["expiry"]:
                break
            if entry<cursor+cfg.cash_lag*DAY:
                if not cfg.cash_lag:
                    raise ValueError("overlap")
                # Previous proceeds or the required pre-funded window are not ready yet.
                continue
            decisions+=1
            current=balance*(1+accrue(quotes,cursor,entry-cfg.cash_lag*DAY)) if cfg.idle else balance
            candidates=[observe(m,offset=offset) for m in sub]
            active=batch(candidates,current,cfg.n,cfg,quotes[entry//DAY*DAY])
            if active:
                break
        if not active:
            continue
        # Reserve cash-transfer days for the WHOLE book as a conservative opportunity cost.
        transfer=max(cursor,entry-cfg.cash_lag*DAY)
        previous=balance
        gain=balance*accrue(quotes,cursor,transfer) if cfg.idle else 0.
        balance+=gain
        interest+=gain
        deals=[]
        for x in active:
            m=markets[x["contract"]]
            ticket=actual(m,x,balance*cfg.weight,cfg.slip,cfg.delay)
            realized=close_result(m,x,ticket,cfg)
            if not realized:
                fail=dict(contract=x["contract"],entry=utc(entry),
                          reason=ticket["reason"] if not ticket["executed"] else "EXIT_NOT_VERIFIED")
                break
            deals.append(dict(label=cfg.label,contract=x["contract"],entry_time=utc(entry),
                        signal_time=x["signal_close"],tenor=x["tenor_days"],calendar_day=offset,
                        before_interest=previous,capital=balance,quoted=x["quoted_bill"],
                        estimated_ann=x["annualized_screen"],**realized))
        if fail:
            break
        closed=deals[0]["close_time"]
        if any(x["close_time"]!=closed for x in deals) or closed>until:
            raise ValueError("invalid clock")
        spent=sum(v["cost"] for v in deals)
        if spent>balance*.9+.00001:
            raise ValueError("capital reuse")
        # Buffer for posted legs earns nothing, even when the outside allocation earns bills.
        deposit=balance*cfg.weight*len(deals)
        outside=max(balance-deposit,0.)
        earning=outside*accrue(quotes,entry,closed) if cfg.idle else 0.
        interest+=earning
        balance+=sum(v["pnl"] for v in deals)+earning
        peak=max(peak,balance)
        draw=min(draw,balance/peak-1)
        for v in deals:
            v["close_time"]=utc(v["close_time"])
        completed.extend(deals)
        cursor=min(until,closed+cfg.cash_lag*DAY)
    bill=accrue(quotes,start,until)
    days=(until-start)/DAY
    if not fail:
        final=balance*accrue(quotes,cursor,until) if cfg.idle else 0.
        interest+=final
        balance+=final
        if abs(balance-principal-interest-sum(v["pnl"] for v in completed))>1e-6:
            raise ValueError("cash imbalance")
    return dict(label=cfg.label,amount=principal,start=day(start),until=day(until),
                status="CENSORED" if fail else "COMPLETE",failure=fail,
                slots=slots,checks=decisions,trades=len(completed),
                dates=len(set(x["entry_time"] for x in completed)),
                proxy=sum(x["settlement_source"]=="MARK_PROXY" for x in completed),
                fraction_over10=sum(x["volume_share"]>.1 for x in completed),
                losses=sum(x["pnl"]<0 for x in completed),
                cagr=ann(balance/principal,days) if not fail else None,
                interest=interest if not fail else None,net_return=balance/principal-1 if not fail else None,
                trade_pnl=sum(x["pnl"] for x in completed) if not fail else None,
                benchmark=ann(1+bill,days),draw_at_rolls=draw if not fail else None,
                symbols=[x["contract"] for x in completed]),completed


def scenarios():
    core=Schedule("core",core=True)
    a=Schedule()
    spread=Schedule("three_sleeves",n=3,weight=.20)
    for r in [a,core,spread]:
        yield r
        for suffix,kw in [
                ("cash_zero",dict(idle=False)),("liquidity_1pct",dict(participation=.01)),
                ("delay0",dict(delay=0)),("delay60",dict(delay=60)),
                ("slip20",dict(slip=.002)),("gap50",dict(settlement_gap=.005)),
                ("gap200",dict(settlement_gap=.02)),("gap1000",dict(settlement_gap=.1)),
                ("pre1",dict(pre_hours=1)),("pre6",dict(pre_hours=6)),("pre24",dict(pre_hours=24)),
                ("transfer_3d",dict(cash_lag=3)),("hurdle0",dict(hurdle=0.)),("hurdle5",dict(hurdle=.05))]:
            yield replace(r,label=r.label+"_"+suffix,**kw)


def calendar(markets,quotes):
    allrows=[]
    summary=[]
    for name in ("BTC","half","core_hurdle","all_hurdle"):
        values=[]
        for offset in range(28):
            s,_=simulate(markets,quotes,START,END,name,offset=offset)
            s["uncertain"]=s["selected"]-s["fills"]
            allrows.append(s)
            if not s["uncertain"]:
                values.append(s)
        a=[r["cagr"] for r in values]
        x=dict(strategy=name,calendar_count=28,censored=28-len(values),weeks=metrics(a),
               beats_bill=sum(r["cagr"]>r["bill_cagr"] for r in values),
               thirteen=sum(r["cagr"]>=.13 for r in values),over10=sum(r["over_10pct_hour"]>0 for r in values))
        # Four independently compounded sleeves with no capital sharing. Check concentration separately.
        tranches=[]
        for offset in (0,7,14,21):
            r,_=simulate(markets,quotes,START,END,name,capital=1250.,offset=offset)
            tranches.append(r)
        x.update(staggered=ann(1+sum(rr["return_total"] for rr in tranches)/4,(END-START)/DAY)
                 if all(r["fills"]==r["selected"] for r in tranches) else None,
                 fills=sum(rr["fills"] for rr in tranches),staggered_coins=[rr["symbols"] for rr in tranches])
        summary.append(x)
    return summary,allrows


def build(out):
    markets={p.name.split(".")[0]:market(p.name.split(".")[0])
             for p in sorted((CAPTURE/"settle").glob("*.json.gz"))}
    ref=rates()
    stats,raw=calendar(markets,ref)
    experiment=[]
    logs=[]
    blocks=[(START,timestamp("2025-01-01")),(timestamp("2025-01-01"),timestamp("2026-01-01")),
            (timestamp("2026-01-01"),END),(timestamp("2025-01-01"),END),
            (START,timestamp("2026-07-01"))]
    yearly=[]
    for cfg in scenarios():
        r,deals=weekly(markets,ref,cfg)
        experiment.append(r)
        logs+=deals
        if cfg.label in {"core","weekly","three_sleeves"}:
            for start,end in blocks:
                yearly.append(weekly(markets,ref,cfg,start=start,until=end)[0])
            for capital in (200,1000,10000,50000):
                experiment.append(weekly(markets,ref,cfg,principal=capital)[0])
    export_csv(out/"ladder_offsets.csv",raw)
    export_csv(out/"ladder_policies.csv",experiment)
    export_csv(out/"ladder_ledger.csv",logs)
    export_csv(out/"ladder_periods.csv",yearly)
    return artifact(out,"ladder",dict(offsets=stats,weekly=experiment,windows=yearly))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    res=build(cli.parse_args().out)
    for x in res["offsets"]:
        print(x["strategy"],x["censored"],[round(100*x["weeks"][k],3)
              for k in ("low","median","high")],x["beats_bill"],x["staggered"])
    for r in res["weekly"]:
        if r["amount"]==5000 and (r["label"].startswith("weekly") or r["label"] in ("core","three_sleeves")):
            print(r["label"],r["dates"],r["trades"],round(r["cagr"]*100,3)
                  if r["cagr"] is not None else r["failure"])
