"""Independent second venue, same-market spot and delivery. No historical Deribit mark series."""
from pathlib import Path
from statistics import median
from math import floor
import argparse
from .common import (DAY,START,END,HOUR,CAPTURE,day,utc,read,accrue,rates,ann,metrics,
                     export_csv,artifact)
from .collect_deribit import dates
from .quarter import coin_account

MINUTE=60000


def dataset(quote):
    p=CAPTURE/"deribit"
    allsets={}
    for c,sym,a,e in dates():
        series=[]
        for name in (sym,c+"_"+quote):
            d=read(p/(sym+"_"+name+".json.gz"))
            if d["symbol"]!=name or d["expiry"]!=e or d["start"]!=a or d["contract"]!=sym:
                raise ValueError("incorrect quote key")
            if [r[0] for r in d["rows"]]!=list(range(a,d["stop"],HOUR)):
                raise ValueError("missing hour")
            series.append({r[0]:r for r in d["rows"]})
        prices=read(p/(c+"_all_dates.json.gz"))
        idx=prices["rows"][day(e)]
        minute={r[0]:r for r in d["minute"]}
        if len(minute)!=180 or min(minute)!=e-HOUR or max(minute)!=e+119*MINUTE:
            raise ValueError("minute gap")
        allsets[sym]=dict(symbol=sym,coin=c,quote=quote,start=a,expiry=e,delivery=idx,
                          future=series[0],spot=series[1],minute=minute,unit=10 if c=="BTC" else 1)
    return allsets


def ticket(m,t,budget,slip,fs,ff=.00035,df=.00025,limit=.1):
    """One hour lag. Hourly amount and cost are USD quote values for the selection test.
    Neither entry prices nor final settlement are used in the screening routine.
    """
    f,s=m["future"],m["spot"]
    n=(m["expiry"]-t)/DAY
    past=[t-i*HOUR for i in range(2,8)]
    if n<14 or not all(x in f and x in s for x in past):
        return None
    first=past[0]
    if min(f[first][6],s[first][6])<=0:
        return None
    inside=[min(f[j][6],s[j][6]) for j in past]
    if sum(v>0 for v in inside)<4 or median(inside)*limit<budget*.9:
        return None
    cash=s[first][4]
    price=f[first][4]
    if min(cash,price)<=0 or abs(price/cash-1)>.20:
        return None
    unit=m["unit"]
    r=receipt(unit,price*(1-slip),cash*(1+slip),cash*(1-slip),cash,fs,ff,df)
    amount=floor(budget*.9/r["cost"])*unit
    if amount<=0:
        return None
    return dict(symbol=m["symbol"],date=t,prior_end=first+HOUR,prior_f=price,prior_s=cash,
                prior_volume=median(inside),expected_face=amount,
                signal_apr=r["pnl"]/r["cost"]*365/n,raw_basis=price/cash-1,
                entry_slip=slip,fs=fs,ff=ff,df=df)


def receipt(face,future,spot_in,sale,delivery,fs,ff,df):
    # Reprice just the final delivery fee. Opening risk and closing risk face different rates.
    q=coin_account(face,future,spot_in,sale,delivery,.003,ff,fs)
    change=face/delivery*(ff-df)*sale*(1-fs)
    return dict(cost=q["cost"],proceeds=q["proceeds"]+change,pnl=q["pnl"]+change)


def fill(m,trial,cash,how):
    t=trial["date"]
    e=m["expiry"]
    f,s=m["future"][t],m["spot"][t]
    fs,ff,df,slip=[trial[k] for k in ("fs","ff","df","entry_slip")]
    future=f[1]*(1-slip)
    buy=s[1]*(1+slip)
    face=trial["expected_face"]
    # Never expand exposure after seeing a more convenient opening price.
    if min(f[6],s[6])<face:
        return dict(state="NO_OBSERVED_ENTRY_SIZE")
    if how=="hour":
        u=e+HOUR
        bar=m["spot"][u]
    elif how=="five":
        u=e+5*MINUTE
        bar=m["minute"][u]
    elif how=="after_volume":
        u=next((x for x in range(e+5*MINUTE,e+100*MINUTE,MINUTE)
                if m["minute"][x-MINUTE][6]>=face*10),None)
        if not u:
            return dict(state="NO_EXIT_SIGNAL")
        bar=m["minute"][u]
    else:
        raise ValueError("exit clock")
    if bar[6]<face:
        return dict(state="NO_OBSERVED_EXIT_SIZE",volume=bar[6],at=utc(u))
    sale=bar[1]*(1-slip)
    r=receipt(face,future,buy,sale,m["delivery"],fs,ff,df)
    if r["cost"]>cash:
        return dict(state="CASH_OVERFLOW")
    return dict(state="COMPLETE",until=u,face=face,buy=buy,entry=future,sale=sale,
                basis=future/buy-1,delivery=m["delivery"],gap=sale/m["delivery"]-1,
                share=face/min(f[6],s[6],bar[6]),**r)


def simulate(markets,quote,clock,annual,principal=5000.,spot_fee=.001,slip=.0005,
             idle=True,entry_fee=.00035,delivery_fee=.00025,limit=.1,weekly=True,hurdle=.02):
    capital=principal
    cursor=START
    ledger=[]
    interest=0.
    fail=None
    for start in sorted({v["start"] for v in markets.values()}):
        t0=start+8*HOUR
        available=[]
        for t in (range(t0,t0+76*DAY,7*DAY) if weekly else [t0]):
            if t<cursor:
                raise ValueError("overlap")
            add=capital*accrue(annual,cursor,t) if idle else 0.
            for m in markets.values():
                if m["start"]!=start:
                    continue
                q=ticket(m,t,capital+add,slip,spot_fee,entry_fee,delivery_fee,limit)
                if q and q["signal_apr"]>annual[t//DAY*DAY]+hurdle:
                    available.append(q)
            if available:
                break
        if not available:
            continue
        x=max(available,key=lambda v:(v["signal_apr"],v["symbol"]))
        capital+=add
        interest+=add
        event=fill(markets[x["symbol"]],x,capital,clock)
        ledger.append(dict(quote=quote,clock=clock,capital=capital,**x,**event))
        if event["state"]!="COMPLETE":
            fail=dict(symbol=x["symbol"],entry=utc(x["date"]),state=event["state"])
            break
        capital+=event["pnl"]
        cursor=event["until"]
    if not fail and idle:
        x=capital*accrue(annual,cursor,END)
        capital+=x
        interest+=x
    if not fail and abs(capital-principal-interest-sum(v["pnl"] for v in ledger))>1e-6:
        raise ValueError("Deribit balance mismatch")
    return dict(quote=quote,clock=clock,amount=principal,spot_fee=spot_fee,slip=slip,
                entry_fee=entry_fee,delivery_fee=delivery_fee,idle=idle,
                weekly=weekly,min_premium=hurdle,limit=limit,
                state=fail["state"] if fail else "COMPLETE",failure=fail,
                reached=len(ledger),closed=sum(x["state"]=="COMPLETE" for x in ledger),
                symbols=[v["symbol"] for v in ledger],
                cagr=ann(capital/principal,(END-START)/DAY) if not fail else None,
                income=interest if not fail else None,net=capital-principal if not fail else None,
                over10=sum(z.get("share",0)>.10 for z in ledger)),ledger


def build(out):
    ref=rates()
    trials=[]
    logs=[]
    liquidity=[]
    for quote in ("USDC","USDT"):
        market=dataset(quote)
        for m in market.values():
            q=m["expiry"]
            liquidity.append(dict(contract=m["symbol"],quote=quote,delivery=m["delivery"],
                    spot5=m["minute"][q+5*MINUTE][6],spot_hour=m["spot"][q+HOUR][6],
                    gap5=m["minute"][q+5*MINUTE][1]/m["delivery"]-1,
                    gap_hour=m["spot"][q+HOUR][1]/m["delivery"]-1))
        for how in ("hour","five","after_volume"):
            for label,change in (("base",{}),("weekly_off",dict(weekly=False)),
                ("zero_idle",dict(idle=False)),("slip20",dict(slip=.002)),("lower_spot_fee",dict(spot_fee=.0005)),
                ("matched_fees",dict(entry_fee=.0005,delivery_fee=.0005)),("limit_1pct",dict(limit=.01)),
                ("small",dict(principal=1000)),("large",dict(principal=10000))):
                x,ledger=simulate(market,quote,how,ref,**change)
                logs.extend(dict(variant=label,**r) for r in ledger)
                trials.append(dict(variant=label,**x))
    export_csv(out/"deribit_trades.csv",logs)
    export_csv(out/"deribit_controls.csv",trials)
    export_csv(out/"deribit_maturity_spot.csv",liquidity)
    stats=[]
    for quote in ("USDC","USDT"):
        a=[r for r in liquidity if r["quote"]==quote]
        stats.append(dict(currency=quote,n=len(a),minute5=sum(r["spot5"]>=5000 for r in a),
                   hour=sum(r["spot_hour"]>=5000 for r in a),sufficient_10pct=sum(r["spot_hour"]>=50000 for r in a),
                   deviations=metrics(abs(r["gap_hour"]) for r in a)))
    return artifact(out,"deribit",dict(trials=trials,liquidity=stats,mark_history=False))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    report=build(cli.parse_args().out)
    for r in report["trials"]:
        if r["variant"]=="base" or r["clock"]=="hour" and r["quote"]=="USDC":
            print(r["quote"],r["clock"],r["variant"],r["closed"],r["over10"],r["cagr"] or r["failure"])
