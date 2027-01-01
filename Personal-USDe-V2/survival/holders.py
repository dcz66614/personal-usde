"""sUSDe windows at secondary prices, actual unstake lags and explicit all-in cost scenarios."""
from collections import Counter
from pathlib import Path
import argparse
from .common import CAPTURE, DAY, read, day, timestamp, accrue, metrics, export_csv, artifact, ann
from .macro import context, FIRST


def durations(ctx):
    table={t:d["cooldown"] for t,d in ctx["dist"].items() if "cooldown" in d}
    for p in sorted((CAPTURE/"duration").glob("*-cooldown.json.gz")):
        x=read(p)
        t=timestamp(x["date"])
        if x["key"]!="cooldown" or x["block"]!=ctx["a"][t]["block"] or int(x["raw"])>90*86400:
            raise ValueError("duration mismatch")
        if t in table and table[t]!=int(x["raw"]):
            raise ValueError("conflicting duration")
        table[t]=int(x["raw"])
    return table


def price_map(symbol):
    rows=read(CAPTURE/"wide"/(symbol+"-spot-trade.json.gz"))["rows"]
    out={}
    for t,o,h,l,c,v in rows:
        if t in out or t%DAY or not (0<float(l)<=float(o)<=float(h)):
            raise ValueError("duplicated date or invalid open price")
        if float(v)>0:
            out[t]=float(o)
    return out


def nav(coin_growth,entry,exit_,benchmark,capital,friction,fixed):
    """USDT per USDe or other declared units. Half the chain budget reserved on each leg.
    Pay a proportional fee on each side, independent of the incumbent bill position.
    """
    if (not capital>fixed>=0 or not 0<=friction<1 or min(coin_growth,entry,exit_,benchmark)<=0):
        raise ValueError("invalid cash inputs")
    raw=coin_growth*exit_/entry
    net=(capital-fixed/2)*(1-friction)**2*raw-fixed/2
    return dict(marked=raw-1,net=net/capital-1,delta=net/capital-benchmark,
                max_all_cost_bp=(raw-benchmark)*10000,
                max_fixed_after_fees=capital*(raw*(1-friction)**2-benchmark)/
                                     (.5*raw*(1-friction)**2+.5),
                exit_break_even=entry*(benchmark*capital+fixed/2)/
                                ((capital-fixed/2)*coin_growth*(1-friction)**2))


COSTS=[("at_par",5000.,0.,0.),("no_cost",5000.,0.,0.),
       ("low_cost",5000.,.0003,1.),("cash_200",200.,.0013,5.),
       ("cash_1000",1000.,.0013,5.),("cash_5000",5000.,.0013,5.),
       ("cash_10000",10000.,.0013,5.),("stress",5000.,.0025,20.)]


def calc(ctx,duration,use_delay=True):
    assets=price_map("USDE")
    usd=price_map("USDC")
    usd_proxy={t:v/usd[t] for t,v in assets.items() if t in usd}
    grid=[t for t in sorted(ctx["a"]) if t>=FIRST and day(t).endswith("-01")]
    bn={int(r[0]):float(r[1]) for r in read(CAPTURE/"confirm/usde_daily.json.gz")["rows"]
        if float(r[5])>0 and float(r[1])>0}
    views={"usdt_open":assets,"usdc_cross":usd_proxy,"aggregate_proxy":ctx["peg"],"binance_usdt":bn}
    series=[]
    samples=[]
    for t in sorted(ctx["peg"].keys() & assets.keys() & usd.keys()):
        comp=usd_proxy[t]
        samples.append(dict(date=day(t),aggregate=ctx["peg"][t],bybit_usdt=assets[t],
                            usdc_usdt=usd[t],usde_usdc=comp,binance_usdt=bn.get(t),basis_bp=(ctx["peg"][t]/comp-1)*10000))
    for h in (1,3,6,12):
        for t,u in zip(grid,grid[h:]):
            if use_delay and u not in duration:
                raise ValueError("no observation for redemption date "+day(u))
            wait=duration[u] if use_delay else 0
            if wait%86400 or wait<0:
                raise ValueError("daily secondary quotes require whole observed cooldown days")
            settle=u+wait*1000
            coin_growth=ctx["a"][u]["rate"]/ctx["a"][t]["rate"]
            benchmark=1+accrue(ctx["rates"],t,settle)
            for market,px in views.items():
                if not (t in px and settle in px):
                    continue
                for label,capital,cost,fixed in COSTS:
                    if label=="at_par" and market!="usdt_open":
                        continue
                    if market!="usdt_open" and label not in ("no_cost","cash_5000"):
                        continue
                    entry=1. if label=="at_par" else px[t]
                    exit_=1. if label=="at_par" else px[settle]
                    v=nav(coin_growth,entry,exit_,benchmark,capital,cost,fixed)
                    series.append(dict(months=h,market=market,delayed=use_delay,start=day(t),unstake=day(u),
                       end=day(settle),wait=wait//86400,scenario=label,capital=capital,one_side=cost,
                       fixed=fixed,entry=entry,exit_quote=exit_,coin_return=coin_growth-1,
                       benchmark=benchmark-1,days=(settle-t)/DAY,**v))
    return series,samples


def report(series):
    out=[]
    for h,market,delay,label in sorted({(r["months"],r["market"],r["delayed"],r["scenario"]) for r in series}):
        group=[r for r in series if (r["months"],r["market"],r["delayed"],r["scenario"])==(h,market,delay,label)]
        for year in ("all","2024","2025","2026"):
            rows=[r for r in group if year=="all" or r["start"].startswith(year)]
            if not rows:
                continue
            out.append(dict(months=h,market=market,lag=delay,scenario=label,starts=year,n=len(rows),
                        behind=sum(r["delta"]<0 for r in rows),worst=min(rows,key=lambda r:r["delta"])["start"],
                        excess=metrics(r["delta"] for r in rows),net=metrics(r["net"] for r in rows),
                        raw_room_bp=metrics(r["max_all_cost_bp"] for r in rows)))
    return out


def build(out,partial=False):
    ctx=context()
    table=durations(ctx)
    series,samples=calc(ctx,table,False)
    if not partial:
        other,_=calc(ctx,table,True)
        series+=other
    rows=report(series)
    value=dict(summary=rows,has_duration=not partial,days_in_common=len(samples),
               discrepancy_bp=metrics(abs(r["basis_bp"]) for r in samples),
               worst=sorted(samples,key=lambda r:-abs(r["basis_bp"]))[:10],
               months=[r for r in series if r["months"]==1 and r["market"]=="usdt_open"
                       and r["scenario"]=="cash_5000" and r["delayed"]!=partial],
               observed_cooldown={day(t):v//86400 for t,v in sorted(table.items())})
    export_csv(out/"holder_cost_windows.csv",series)
    export_csv(out/"secondary_crosscheck.csv",samples)
    return artifact(out,"holders",value)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("--preview",action="store_true")
    a=p.parse_args()
    x=build(a.out,a.preview)
    print(x["days_in_common"],x["worst"][0])
    for row in x["summary"]:
        if row["months"] in (1,3,6,12) and row["starts"]=="all" and row["lag"]!=a.preview and (
            row["market"]=="usdt_open" or row["scenario"]=="no_cost"):
            print(row["months"],row["market"],row["scenario"],row["behind"],"/",row["n"],
                  "median bp",round(row["excess"]["median"]*10000,2))
