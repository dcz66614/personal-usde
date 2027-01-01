"""Unlevered-in-coin perpetual comparisons and income cash management.
Exploratory controls: fees, elapsed calendars, alert exits, conditional use of income.
"""
from dataclasses import replace
from pathlib import Path
import argparse
from .common import (CAPTURE,START,END,DAY,read,rates,day,metrics,ann,accrue,export_csv,artifact)
from .rotation import run,Scenario,Policy,POLICY,load,signals,N
from .collect_history import products


STUDIES=[POLICY[k] for k in ("BTC","ETH","rate1","rate7","rate28","safe28","major28")]+[
        Policy("reserve7","carry_only",7),Policy("reserve28","carry_only",28),
        Policy("resMajor28","carry_only",28,"major"),Policy("resSmall28","carry_only",28,"small")]


def variants(c):
    yield "base",c
    yield "zero_idle",replace(c,idle=False)
    yield "sweep",replace(c,sweep=True)
    yield "use_receipts",replace(c,settled_credit=True)
    yield "sweep_use_receipts",replace(c,sweep=True,settled_credit=True)
    yield "assume_no_slip",replace(c,slip=0.)
    yield "assume_no_cost",replace(c,slip=0.,fee_spot=0.,fee_future=0.)
    yield "slip20",replace(c,slip=.002)
    yield "pad0",replace(c,pad=0.)
    yield "pad1pct",replace(c,pad=.01)
    yield "pad2pct",replace(c,pad=.02)
    yield "max20pct",replace(c,reserve=.80)
    for value in (200,1000,10000,50000):
        yield f"capital_{value}",replace(c,capital=value)


def delayed(markets,daily,quotes,cfg,rule,focus,offset):
    before=1+accrue(quotes,START,START+offset*DAY) if cfg.idle else 1.
    trial=replace(cfg,capital=cfg.capital*before)
    x,_,_=run(markets,daily,quotes,trial,rule,focus,first=offset)
    total=(1+x["net_return"])*before if x["net_return"] is not None else None
    return dict(rule=rule.label,venue=cfg.venue,offset=offset,status=x["status"],trades=x["trades"],
                cagr=ann(total,N) if total is not None else None,drawdown=x["drawdown"],held=x["days_held"])


def evaluate(out,venue):
    cfg=Scenario(venue=venue,kind="inverse",fee_future=.00055 if venue=="Bybit" else .0005)
    quotes=rates()
    focus=set(products(read(CAPTURE/"pulse"/"spec.json.gz"))[0])
    market,details=load(venue,"inverse")
    daily=signals(market)
    reference=ann(1+accrue(quotes,START,END),N)
    trials=[]
    ledgers=[]
    aligned=[]
    info=[]
    windows=[]
    for p in STUDIES:
        for label,config in variants(cfg):
            x,deals,curve=run(market,daily,quotes,config,p,focus)
            trials.append(dict(setting=label,**x))
            if label in ("base","sweep","use_receipts","sweep_use_receipts"):
                ledgers.extend(dict(setting=label,rule=p.label,path=x["status"],**v) for v in deals)
        for i,j in ((0,366),(366,731),(731,N),(366,N)):
            x,deals,_=run(market,daily,quotes,cfg,p,focus,i,j)
            windows.append(x)
        if p.signal in ("passive","cash") or p.interval==1:
            continue
        alternatives=[delayed(market,daily,quotes,cfg,p,focus,i) for i in range(p.interval)]
        ok=[v["cagr"] for v in alternatives if v["cagr"] is not None]
        aligned+=alternatives
        info.append(dict(policy=p.label,period=p.interval,complete=len(ok),beats=sum(a>reference for a in ok),
                        target=sum(a>=.13 for a in ok),annual=metrics(ok)))
    # Four independent sleeves, no double counting of cash or sharing margin with failures.
    splits=[]
    for policy in (POLICY["rate28"],POLICY["safe28"],Policy("reserve28","carry_only",28)):
        for capital in (1000,5000,10000):
            for idle in (True,False):
                c=replace(cfg,capital=capital*.25,idle=idle)
                sleeves=[delayed(market,daily,quotes,c,policy,focus,k) for k in (0,7,14,21)]
                ok=all(v["status"]=="COMPLETE" for v in sleeves)
                total=sum((1+q["cagr"])**(N/365) for q in sleeves)*.25 if ok else None
                splits.append(dict(policy=policy.label,capital=capital,idle=idle,
                                   trades=sum(s["trades"] for s in sleeves),complete=ok,
                                   cagr=ann(total,N) if ok else None))
    stem=venue.lower()+"_cashflow"
    export_csv(out/(stem+"_scenarios.csv"),trials)
    export_csv(out/(stem+"_trades.csv"),ledgers)
    export_csv(out/(stem+"_offsets.csv"),aligned)
    export_csv(out/(stem+"_years.csv"),windows)
    return artifact(out,stem,dict(venue=venue,assets=len(market),reference=reference,trials=trials,years=windows,
                                  offsets=info,sleeves=splits))


def build(out):
    return {venue:evaluate(out,venue) for venue in ("Bybit","Binance")}


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("--venue",choices=("Bybit","Binance"),default="Bybit")
    args=p.parse_args()
    a=evaluate(args.out,args.venue)
    for p in STUDIES:
        t=[r for r in a["trials"] if r["policy"]==p.label]
        print(p.label,t[0]["trades"],[round(100*r["cagr"],3) if r["cagr"] is not None else r["status"] for r in t[:5]])
    for r in a["offsets"]:
        print(r["policy"],r["beats"],r["complete"],
              [round(100*r["annual"][k],2) if r["annual"][k] is not None else None for k in ("low","median","high")])
