"""Exploratory switching between outside yield and pre-funded venue buckets.

All round-trip charges are paid up front. No interest on committed balances, no
cross-venue cash use, no emergency funding. Transfer delays are calendar scenarios.
"""
from __future__ import annotations
import argparse
from dataclasses import dataclass,replace
from pathlib import Path
from math import floor
from .common import (START, END, CAPTURE, DAY, HOUR, accrue, ann, artifact,
                     day, timestamp, utc, metrics, export_csv)
from .quarter import (CASH, market, estimates, observe, coin_account, actual)
from .ladder import annual_table, Schedule, close_result
from .hourly import Clock, bookkeeper, prepare


@dataclass(frozen=True)
class Transfer:
    days:int=3
    fixed:float=2.
    variable:float=.0005
    recheck:bool=True

    def __post_init__(self):
        if (not isinstance(self.days,int) or not 0<=self.days<=10 or not 0<=self.fixed<=50.
                or not 0<=self.variable<=.10):
            raise ValueError("invalid transit assumptions")

    def quote(self,amount):
        if amount<=0:
            raise ValueError("invalid principal")
        return self.fixed+self.variable*amount

    def apr_cost(self,cash,cfg,look,prior):
        # Extra rate needed for fees and two non-earning transit legs.
        if look<=0:
            raise ValueError("horizon")
        return (self.quote(cash)/cash*365/(1-cfg.reserve)+2*self.days*(prior+.02))/look


def estimate_account(x,capital,cost,days,slip,ref,arrived=False):
    if capital<=cost or not x["available"] or x["tenor_days"]<14+(0 if arrived else days):
        return None
    budget=capital-cost
    if estimates(x,budget,slip) is None:
        return None
    lot=x["unit"]
    entry=x["signal_future"]*(1-slip)
    mark=x["signal_spot"]
    p=coin_account(lot,entry,mark*(1+slip),mark*(1-slip),mark)
    n=floor(budget*(1-CASH)/p["cost"])
    estimate=(n*p["pnl"]-cost)/capital
    # Lock time extends through return transit. Price is a screen, never the actual fill.
    period=x["tenor_days"]+days*(2 if arrived else 1)+5/1440
    needed=(ref+.02)*period/365.
    return (estimate-needed)*365/period if estimate>needed else None


def treasury_leg(markets,quotes,amount,travel=Transfer(),start=START,end=END,
                 external=True,slip=.0005,gap=0.):
    cursor=start
    ledger=[]
    count=0
    held=0.
    cash=amount
    fees=profit=earned=0.
    cfg=Schedule("travel",slip=slip,settlement_gap=gap,idle=False)
    for first,items in annual_table(markets):
        if first<start or items[0]["expiry"]>=end:
            continue
        for offset in range(0,76,7):
            t=first+8*HOUR+offset*DAY
            ready=t+travel.days*DAY
            if ready+14*DAY>items[0]["expiry"]:
                break
            if cursor>t:
                continue
            due=cash*accrue(quotes,cursor,t) if external else 0.
            total=cash+due
            cost=travel.quote(total)
            candidates=[]
            for m in items:
                q=observe(m,offset=offset)
                rank=estimate_account(q,total,cost,travel.days,slip,quotes[t//DAY*DAY])
                if rank is not None:
                    candidates.append((rank,q["contract"]))
            if not candidates:
                continue
            rank,sym=sorted(candidates,key=lambda r:(-r[0],r[1]))[0]
            earned+=due
            cash=total-cost
            fees+=cost
            m=markets[sym]
            obs=observe(m,offset=offset+travel.days)
            # On cancellation the round-trip cost and all transit time are still charged.
            now=estimate_account(obs,total,cost,travel.days,slip,quotes[ready//DAY*DAY],arrived=True)
            deal=dict(signal=utc(t),planned=utc(ready),selected=sym,cost=cost,
                      before=total,selection=rank,confirmed=now,filled=False,pnl=0.)
            if travel.recheck and now is None:
                cursor=ready+travel.days*DAY
            else:
                if not obs["available"]:
                    return dict(status="CENSORED_AT_ARRIVAL",failure=deal),ledger
                fill=actual(m,obs,cash,slip,delay=5)
                result=close_result(m,obs,fill,cfg)
                if not result:
                    return dict(status="UNVERIFIED_FILL",failure=deal),ledger
                profit+=result["pnl"]
                count+=1
                cash+=result["pnl"]
                cursor=result["close_time"]+travel.days*DAY
                deal.update(filled=True,pnl=result["pnl"],face=result["face"],
                         source=result["settlement_source"],close_time=utc(result["close_time"]))
            held+=min(cursor,end)-t
            ledger.append(dict(**deal,returned=utc(cursor)))
            if deal["filled"]:
                break
    if external and cursor<end:
        final=cash*accrue(quotes,cursor,end)
        cash+=final
        earned+=final
    if abs(cash-amount+fees-profit-earned)>1.e-6:
        raise ValueError("dated balance")
    return dict(status="COMPLETE",trades=count,transfer_cost=fees,locked_hours=held/HOUR,
                terminal_value="VALUED_ON_RETURN" if cursor>end else "OUTSIDE",
                total_return=cash/amount-1,interest=earned,closed_pnl=profit),ledger


def run(data,markets,case="three",travel=Transfer(),principal=5000.,start=START,end=END,
        external=True,slip=.0005,gap=0.,days=84,wait=1,offset=0):
    bars,signals,prices,quotes,params=data
    model=replace(params,capital=principal*.2,idle=external,slip=slip)
    clock=Clock(inside_cash=False,wait=wait,forecast_days=days,spread_check=True)
    first,last=(start-START)//DAY,(end-START)//DAY
    a,_,_=bookkeeper(bars,signals,prices,quotes,model,clock,first=first,end=last,offset=offset,travel=travel)
    b,records=treasury_leg(markets,quotes,principal*.2,travel,start,end,external,slip,gap)
    status=a["status"] if a["status"]!="COMPLETE" else b["status"]
    label=dict(case=case,principal=principal,from_utc=day(start),until=day(end),lag=travel.days,
               fixed=travel.fixed,variable=travel.variable,horizon=days,perp_offset=offset,status=status)
    if status!="COMPLETE":
        return dict(**label,error=a.get("issue") or b.get("failure")),[]
    interest=principal*.6*accrue(quotes,start,end) if external else 0.
    bill=accrue(quotes,start,end)
    outside=interest+a["interest"]+b["interest"]
    gains=a["closed_pnl"]+b["closed_pnl"]
    costs=a["transfer_cost"]+b["transfer_cost"]
    total=principal+outside+gains-costs
    if abs(principal*(1+.2*a["total_return"]+.2*b["total_return"])+interest-total)>1.e-6:
        raise ValueError("cross-venue discrepancy")
    tx=[dict(bucket="Bybit",**x) for x in a["transit"]]+[dict(bucket="Binance",**x) for x in records]
    if any(x["returned"] is None for x in tx):
        raise ValueError("missing return")
    if abs(sum(x["cost"] for x in tx)-costs)>1.e-6:
        raise ValueError("charge count")
    n=last-first
    result=dict(**label,nav=total,annual=ann(total/principal,n),reference=ann(1+bill,n),
               difference=total-principal*(1+bill),interest=outside,transfer_cost=costs,
               perp=a["closed_pnl"],dated=b["closed_pnl"],perp_trades=a["trades"],dated_trades=b["trades"],
               cancelled=sum(not x["filled"] for x in tx),transfers=len(tx),perp_guards=a["guard_count"],
               locked_bybit_days=a["locked_hours"]/24,locked_binance_days=b["locked_hours"]/24,
               pending_end=[s for s,r in zip(("Bybit","Binance"),(a,b)) if r["terminal_value"]!="OUTSIDE"])
    return result,[dict(**label,**r) for r in tx]


def build(out):
    data=prepare("Bybit")
    markets={p.name.split(".")[0]:market(p.name.split(".")[0])
             for p in sorted((CAPTURE/"settle").glob("*.json.gz"))}
    early=timestamp("2025-01-01")
    recent=timestamp("2026-01-01")
    suite=[("three",{}),("no_yield",dict(external=False)),("seven",dict(travel=Transfer(7))),
           ("one",dict(travel=Transfer(1))),("immediate",dict(travel=Transfer(0))),
           ("no_fee",dict(travel=Transfer(3,0.,0.))),("expensive",dict(travel=Transfer(3,10.,.002))),
           ("no_recheck",dict(travel=Transfer(recheck=False))),("slip20",dict(slip=.002)),
           ("gap200",dict(gap=.02)),("twenty_eight",dict(days=28)),("exit24h",dict(wait=24))]
    for amount in (200.,1000.,10000.,50000.):
        suite.append(("size_"+str(int(amount)),dict(principal=amount)))
    results=[]
    ledger=[]
    for name,kw in suite:
        for a,b in ((START,END),(START,early),(early,recent),(recent,END),(early,END)):
            if (a,b)!=(START,END) and name not in ("three","seven","slip20","twenty_eight"):
                continue
            r,log=run(data,markets,case=name,start=a,end=b,**kw)
            results.append(r)
            ledger.extend(log)
    shifts=[run(data,markets,case="perp_offset",offset=i)[0] for i in range(28)]
    export_csv(out/"transit_ledger.csv",ledger)
    export_csv(out/"transit_summary.csv",results+shifts)
    return artifact(out,"transit",dict(results=results,perp_offset=metrics(x.get("annual") for x in shifts),
               note="Non-trading timing scenarios. Funding and settlement may fail. End values include pending cash."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    z=build(p.parse_args().out)
    for row in z["results"]:
        print(row["from_utc"],row["until"],row["case"],row["status"],
              round(row["annual"]*100,3) if "annual" in row else row.get("error"))
