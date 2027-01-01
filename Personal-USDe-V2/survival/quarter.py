"""Coin-collateralized quarterly carry, non-rolling receipts and calendar portfolios.

An inverse short locks USD face in the limiting case S_exit = settlement and exact
coin collateral; it is not a guarantee against gaps, ADL, changing tiers or venue loss.
"""
import argparse
from datetime import date
from pathlib import Path
from math import floor
from statistics import mean, median
from .common import (CAPTURE, START, END, HOUR, DAY, timestamp, day, utc, metrics, avg, ratio,
                     rates, accrue, ann, read, artifact, export_csv)
from .collect_quarter import ASSETS

MINUTE=60000
SWITCH=timestamp("2024-11-11")+8*HOUR
FUT_FEE=.0005
SPOT_FEE=.001
COIN_PAD=.003
CASH=.10
CAPITALS=(1000,5000,10000)
CORE=("BTC","ETH")
SHIFTS=(0,5,60)


def audit_expiry(observations,reported,mark_end):
    expiry=int(observations["expiry"])
    if expiry%DAY!=8*HOUR:
        raise ValueError("expiry time")
    minutes=60 if expiry<SWITCH else 30
    bars=observations["index"][-minutes:]
    if [r[0] for r in bars]!=list(range(expiry-minutes*MINUTE,expiry,MINUTE)):
        raise ValueError("incomplete index")
    lo=mean(float(r[3]) for r in bars)
    hi=mean(float(r[2]) for r in bars)
    estimate=mean((float(r[1])+float(r[4]))/2 for r in bars)
    price=float(reported) if reported is not None else float(mark_end)
    if not (price>0 and hi>=lo>0 and float(mark_end)>0):
        raise ValueError("invalid settlement")
    quote={x[0]:float(x[1]) for x in observations["spot"]}
    return dict(minutes=minutes,settlement=price,source="REPORTED" if reported is not None else "MARK_PROXY",
                official_label=utc(expiry-8*HOUR) if reported is not None else None,expiry_utc=utc(expiry),
                approx_index=estimate,mean_low=lo,mean_high=hi,index_conflict=not lo<=price<=hi,
                last_mark=float(mark_end),index_error_bp=10000*(estimate/price-1) if reported else None,
                mark_error_bp=10000*(float(mark_end)/price-1) if reported else None,
                sale={i:quote.get(expiry+i*MINUTE) for i in SHIFTS})


def coin_account(face,entry,spot_buy,spot_sell,settlement,buffer=COIN_PAD,
                 future_fee=FUT_FEE,spot_fee=SPOT_FEE):
    if (min(face,entry,spot_buy,spot_sell,settlement)<=0 or min(buffer,future_fee,spot_fee)<0 or
            max(future_fee,spot_fee)>=1):
        raise ValueError("invalid inverse inputs")
    # Buy the exact net margin plus opening fee and a separately identified directional buffer.
    base=face/entry
    gross=base*(1+buffer+future_fee)/(1-spot_fee)
    paid=gross*spot_buy
    pnl_coin=face*(1/settlement-1/entry)
    settle_cost=face/settlement*future_fee
    returned=base*(1+buffer)+pnl_coin-settle_cost
    proceeds=returned*spot_sell*(1-spot_fee)
    return dict(cost=paid,proceeds=proceeds,pnl=proceeds-paid,coin0=gross,coin_exit=returned,
                raw_basis=face-base*spot_buy,settle_mismatch=face*(spot_sell/settlement-1),
                pad_pnl=base*buffer*(spot_sell-spot_buy),
                cost_total=(gross*spot_fee+base*future_fee)*spot_buy+
                           settle_cost*spot_sell+returned*spot_sell*spot_fee)


def market(symbol):
    root=CAPTURE/"quarters"
    ts=read(root/(symbol+"-trade.json.gz"))
    marks=read(root/(symbol+"-mark.json.gz"))
    data=read(CAPTURE/"settle"/(symbol+".json.gz"))
    c=ts["coin"]
    expiry=data["expiry"]
    if expiry!=ts["end"] or marks["end"]!=expiry or data["symbol"]!=symbol:
        raise ValueError("contract key error")
    reported=read(root/(c+"-settle.json.gz"))["rows"].get(str(expiry-8*HOUR))
    mm={x[0]:tuple(map(float,x[1:5])) for x in marks["rows"]}
    report=audit_expiry(data,reported,mm[expiry-HOUR][3])
    f={x[0]:(float(x[1]),float(x[4]),float(x[5])) for x in ts["rows"]}
    s={x[0]:(float(x[1]),float(x[4])) for x in read(root/(c+"-spot.json.gz"))["rows"]}
    quarter=date.fromisoformat(day(expiry)).month//3
    year=int(day(expiry)[:4])
    first=timestamp(date(year,3*quarter-2,1))
    return dict(c=c,symbol=symbol,f=f,m=mm,s=s,report=report,expiry=expiry,
                first=first,year=year,quarter=quarter,unit=100 if c=="BTC" else 10)


def observe(m,days_before=None,offset=0):
    """A fixed decision is made one full hour before entry. No future eligibility filter."""
    if offset<0 or offset and days_before is not None:
        raise ValueError("incompatible offset")
    start=m["first"]+8*HOUR+offset*DAY if days_before is None else m["expiry"]-days_before*DAY
    if start>=m["expiry"]:
        raise ValueError("after maturity")
    known=start-2*HOUR
    f,s,mark=m["f"],m["s"],m["m"]
    meta=dict(contract=m["symbol"],coin=m["c"],year=m["year"],quarter=m["quarter"],unit=m["unit"],
              entry_time=start,exit_time=m["expiry"]+5*MINUTE,expiry=m["expiry"],
              tenor_days=(m["expiry"]-start)/DAY,source=m["report"]["source"])
    before=[known-i*HOUR for i in range(6)]
    if (any(i not in f or i not in s or i not in mark for i in before) or
            min(f[known][1],s[known][1],mark[known][3])<=0):
        return dict(**meta,available=False,reason="NO_SIGNAL")
    return dict(**meta,available=True,signal_close=utc(start-HOUR),signal_future=f[known][1],
                signal_spot=s[known][1],signal_mark=mark[known][3],
                signal_basis=f[known][1]/s[known][1]-1,
                previous_median_face=median(f[i][2] for i in before)*m["unit"],
                previous_active=sum(f[i][2]>0 for i in before))


def actual(m,obs,capital,slip=.0005,delay=5,buffer=COIN_PAD):
    if not obs["available"] or capital<=0 or slip<0 or slip>=1:
        raise ValueError("invalid or missing entry")
    t,e=obs["entry_time"],m["expiry"]
    if t not in m["s"] or t not in m["f"]:
        return dict(executed=False,reason="ENTRY_GAP")
    f,unused,volume=m["f"][t]
    spot=m["s"][t][0]
    if min(f,spot,volume)<=0:
        return dict(executed=False,reason="NO_PRINT")
    entry=f*(1-slip)
    buy=spot*(1+slip)
    lot=m["unit"]
    available=capital*(1-CASH)
    cost_per_lot=lot/entry*buy*(1+buffer+FUT_FEE)/(1-SPOT_FEE)
    count=floor(available/cost_per_lot)
    if count<1 or count>volume:
        return dict(executed=False,reason="LOT_OR_VOLUME")
    face=count*lot
    ds=m["report"]
    spot_exit=ds["sale"].get(delay)
    if spot_exit is None or spot_exit<=0:
        raise ValueError("missing exit, cannot assume no loss")
    r=coin_account(face,entry,buy,spot_exit*(1-slip),ds["settlement"],buffer)
    if r["cost"]>available+1e-7:
        raise AssertionError("capital used twice")
    # The floor is never derived from a known close alone. Every intervening high/low is checked.
    times=range(t,e,HOUR)
    if any(j not in m["m"] or j not in m["s"] for j in times):
        raise ValueError("missing hourly risk observation")
    peak=max(m["m"][j][1] for j in times)/entry
    trough=min(m["m"][j][2] for j in times)/entry
    if trough<=0:
        raise ValueError("bad mark")
    min_cov=min(1+buffer*trough,1+buffer*peak)-2*.05-.015
    # A marked liquidation-equivalent wealth proxy at paired closes, without predicted fills.
    wealth=[(face/m["m"][j][3]+face/entry*buffer)*m["s"][j][1] for j in times]
    return dict(executed=True,reason="OHLC_PROXY",entry=entry,buy=buy,face=face,
                executed_basis=entry/buy-1,settle=ds["settlement"],spot_exit=spot_exit,
                min_mark_factor=trough,max_mark_factor=peak,min_generic_spare=min_cov,
                entry_volume_fraction=count/volume,estimated_min_pnl=min(wealth)-r["cost"],
                net=r["pnl"]/capital,held_days=(e+delay*MINUTE-t)/DAY,**r)


def estimates(x,capital,slip=.0005):
    """Score known at the decision clock, independent of actual fills and settlement."""
    if not x["available"]:
        return None
    entry=x["signal_future"]*(1-slip)
    buy=x["signal_spot"]*(1+slip)
    lot=x["unit"]
    fair=x["signal_spot"]
    r=coin_account(lot,entry,buy,fair*(1-slip),fair)
    n=floor(capital*(1-CASH)/r["cost"])
    if n<=0 or x["previous_active"]<4 or n*lot>x["previous_median_face"]*.10:
        return None
    if abs(x["signal_future"]/x["signal_mark"]-1)>.005 or abs(x["signal_basis"])>.2:
        return None
    return r["pnl"]/r["cost"]*365/x["tenor_days"]

def plan(policy,candidates,capital,slip,quoted):
    if policy=="cash":
        return []
    if policy in CORE:
        return [x for x in candidates if x["coin"]==policy and x["available"]]
    if policy=="half":
        return [x for x in candidates if x["coin"] in CORE and x["available"]]
    if policy not in ("core_max","all_max","all_hurdle","core_hurdle"):
        raise ValueError("unknown policy")
    scores=[]
    for x in candidates:
        if policy.startswith("core") and x["coin"] not in CORE:
            continue
        s=estimates(x,capital,slip)
        if s is None:
            continue
        if policy.endswith("hurdle") and s<=quoted+.02:
            continue
        scores.append((s,x["coin"],x))
    return [max(scores)[2]] if scores else []


def simulate(markets,quotes,start,end,policy,capital=5000,slip=.0005,delay=5,idle=True,
             buffer=COIN_PAD,days_before=None,offset=0):
    observations=[observe(m,days_before,offset) for m in markets.values() if start<=m["first"] and m["expiry"]<end]
    slots=sorted(set(x["entry_time"] for x in observations))
    records=[]
    cash=capital
    last=start
    deposit_interest=0.
    for slot in slots:
        if not start<=slot<end or last>slot:
            raise ValueError("calendar overlap")
        income=cash*accrue(quotes,last,slot) if idle else 0.
        cash+=income
        deposit_interest+=income
        choices=[x for x in observations if x["entry_time"]==slot]
        selected=plan(policy,choices,cash,slip,quotes[slot//DAY*DAY])
        spent=pnl=0.
        close=choices[0]["expiry"]+delay*MINUTE
        if any(x["expiry"]+delay*MINUTE!=close for x in choices):
            raise ValueError("different expiry dates")
        allocation=cash/(2 if policy=="half" else 1)
        for x in selected:
            result=actual(markets[x["contract"]],x,allocation,slip,delay,buffer)
            records.append(dict(policy=policy,allocation=allocation,capital_before=cash,**x,**result))
            if result["executed"]:
                spent+=result["cost"]
                pnl+=result["pnl"]
        income=(cash-spent)*accrue(quotes,slot,close) if idle else 0.
        if spent>cash+1e-7:
            raise AssertionError("overbudget")
        cash+=income+pnl
        deposit_interest+=income
        last=close
    income=cash*accrue(quotes,last,end) if idle else 0.
    cash+=income
    deposit_interest+=income
    real=[x for x in records if x["executed"]]
    if abs(cash-capital-deposit_interest-sum(x["pnl"] for x in real))>1e-6:
        raise AssertionError("non-reconciling cash ledger")
    bill=accrue(quotes,start,end)
    days=(end-start)/DAY
    r=dict(policy=policy,start=day(start),end_exclusive=day(end),capital=capital,slip=slip,delay=delay,
           idle=idle,buffer=buffer,days_before=days_before,offset=offset,slots=len(slots),selected=len(records),fills=len(real),
           using_proxy=sum(x["source"]!="REPORTED" for x in real),
           over_10pct_hour=sum(x["entry_volume_fraction"]>.10 for x in real),
           bills_dollars=deposit_interest,net_dollars=cash-capital,return_total=cash/capital-1,
           benchmark=bill,cagr=ann(cash/capital,days),bill_cagr=ann(1+bill,days),
           differential=(cash/capital-1)-bill,underwater=sum(x["pnl"]<0 for x in real),
           max_hourly_mark=max((x["max_mark_factor"] for x in real),default=None),
           worst_marked_vs_cost=min((x["estimated_min_pnl"]/x["capital_before"] for x in real),default=None),
           min_buffer=min((x["min_generic_spare"] for x in real),default=None),
           symbols=[x["contract"] for x in real])
    return r,records


def build(out):
    markets={}
    skipped=[]
    for p in sorted((CAPTURE/"settle").glob("*.json.gz")):
        sym=p.name.split(".")[0]
        if not all((CAPTURE/"quarters"/f"{sym}-{k}.json.gz").exists() for k in ("trade","mark")):
            skipped.append(sym)
            continue
        markets[sym]=market(sym)
    if not markets:
        raise ValueError("no quarterly evidence")
    quotes=rates()
    delivery=[dict(contract=s,**m["report"]) for s,m in markets.items()]
    direct=[x for x in delivery if x["source"]=="REPORTED"]
    export_csv(out/"quarter_settlements.csv",delivery)
    individual=[]
    for m in markets.values():
        for days in [None,30,7]:
            x=observe(m,days)
            y=actual(m,x,5000) if x["available"] else dict(executed=False,reason=x["reason"])
            individual.append({**x,**y})
    export_csv(out/"quarter_contracts.csv",individual)
    policies=["cash","BTC","ETH","half","core_max","all_max","core_hurdle","all_hurdle"]
    blocks=[(START,timestamp("2026-07-01")),(START,END),
            (START,timestamp("2025-01-01")),(timestamp("2025-01-01"),timestamp("2026-01-01")),
            (timestamp("2026-01-01"),END)]
    base=[]
    logs=[]
    for k in policies:
        for a,b in blocks:
            r,entries=simulate(markets,quotes,a,b,k)
            base.append(r)
            if a==START and b==END:
                logs.extend(entries)
    export_csv(out/"quarter_portfolios.csv",base)
    export_csv(out/"quarter_ledger.csv",logs)
    sensitivity=[]
    for k in ("BTC","ETH","half","all_max","all_hurdle"):
        for variant in ([dict(capital=c) for c in CAPITALS]+[dict(slip=x) for x in (0,.001,.003)]
                        +[dict(delay=x) for x in (0,60)]+[dict(idle=False),dict(buffer=.02)]
                        +[dict(days_before=x) for x in (30,7)]):
            sensitivity.append(simulate(markets,quotes,START,END,k,**variant)[0])
    export_csv(out/"quarter_sensitivity.csv",sensitivity)
    return artifact(out,"quarter",dict(direct=len(direct),proxy=len(delivery)-len(direct),
        unavailable=skipped,conflicts=[x["contract"] for x in direct if x["index_conflict"]],
        mark_errors=metrics([abs(x["mark_error_bp"]) for x in direct]),
        index_errors=metrics([abs(x["index_error_bp"]) for x in direct]),
        portfolios=base,sensitivity=sensitivity))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    x=build(p.parse_args().out)
    print(x["direct"],x["proxy"],x["conflicts"],x["unavailable"])
    for row in x["portfolios"]:
        if row["start"]=="2024-01-01" and row["end_exclusive"]=="2026-12-27":
            print(row["policy"],row["fills"],round(row["cagr"]*100,3),round(row["bill_cagr"]*100,3))
