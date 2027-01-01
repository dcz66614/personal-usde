"""Realized sUSDe conversion, separate protocol and secondary-market evidence.
Primary observations use the ERC-4626 conversion ratio, not an APY backcast.
"""
from collections import Counter, defaultdict
from datetime import date, timedelta
from bisect import bisect_right
from math import sqrt
from pathlib import Path
import argparse
import random

from .common import (CAPTURE, START, END, HOUR, DAY, metrics, avg, corr, ratio, day, timestamp, ann,
                     rates, accrue, artifact, export_csv, read, num, price, quantile)
from .collect_rates import EVENTS
from .collect_history import products

FIRST=timestamp("2024-03-01")  # first full calendar month after the public yield series starts
HALF=timestamp("2026-07-01")


def data(folder,series):
    return read(CAPTURE/folder/(series+".json.gz"))["rows"]


def chain():
    anchors={}
    for p in sorted((CAPTURE/"chain").glob("*.json.gz")):
        x=read(p)
        t=timestamp(x["date"])
        if abs(x["timestamp"]*1000-t)>90000 or t in anchors or int(x["rate"])<=0:
            raise ValueError("ambiguous date or invalid conversion ratio")
        anchors[t]=dict(rate=int(x["rate"])/1e18,block=x["block"],ts=x["timestamp"])
    return anchors


def distribution(anchors):
    items=defaultdict(dict)
    for p in sorted((CAPTURE/"capital").glob("*.json.gz")):
        x=read(p)
        t=timestamp(x["date"])
        k=x["key"]
        if t in anchors and x["block"]!=anchors[t]["block"]:
            raise ValueError("mismatched supply anchor")
        if abs(x["timestamp"]*1000-t)>90000:
            raise ValueError("date mismatch")
        items[t][k]=int(x["raw"]) if k=="cooldown" else int(x["raw"])/1e18
    for t,d in items.items():
        if d.get("assets") and d.get("shares") and t in anchors:
            d["relative_error"]=d["assets"]/d["shares"]/anchors[t]["rate"]-1
            d["staked_local"]=ratio(d["assets"],d.get("usde"))
    return items


def fund_series(c,kind="linear",venue="Bybit"):
    if venue=="Bybit":
        folder="core" if (CAPTURE/"core"/f"{c}-{kind}-fund.json.gz").exists() else "wide"
        rows=data(folder,f"{c}-{kind}-fund")
    elif venue=="Binance":
        rows=data("binance/fund",c+"USDT")
    elif venue in ("hl","dy"):
        rows=data("dex",venue+"-"+c)
    else:
        raise ValueError("venue")
    return [(int(t),float(r)) for t,r,*_ in rows]


def daily_fund(rows,min_count=None):
    result=defaultdict(list)
    for t,r in rows:
        if not START<=t<END:
            raise ValueError("funding time")
        result[t//DAY*DAY].append((t,r))
    out={}
    for t,a in result.items():
        a.sort()
        if min_count==24 and (len(a)!=24 or len({ts//HOUR for ts,_ in a})!=24):
            continue
        # 1h/2h/4h/8h schedules allowed; no filling pre-listing gaps with zero.
        if len(a)<(min_count or 3) or a[0][0]-t>=8*HOUR or t+DAY-a[-1][0]>8*HOUR+MINUTE:
            continue
        if any(not 0<b[0]-p[0]<=8*HOUR+MINUTE for p,b in zip(a,a[1:])):
            continue
        out[t]=sum(x[1] for x in a)
    return out


MINUTE=60000


def context():
    a=chain()
    supply={int(x["date"])*1000:float(x["circulating"]["peggedUSD"]) for x in data("macro","supply")}
    peg={int(x["date"])*1000:float(x["totalCirculatingUSD"]["peggedUSD"])/float(x["totalCirculating"]["peggedUSD"])
         for x in data("macro","peg") if x["totalCirculating"]["peggedUSD"]}
    apy={timestamp(r["timestamp"][:10]):r for r in data("macro","apy")}
    btc={r[0]:float(r[1]) for r in data("core","BTC-spot-trade")}
    btc[END]=float(data("core","BTC-spot-trade")[-1][4])
    funds={}
    for c in ("BTC","ETH","SOL"):
        for venue in ("Bybit","Binance","hl","dy"):
            if venue in ("hl","dy") and not (CAPTURE/"dex"/f"{venue}-{c}.json.gz").exists():
                continue
            funds[venue+"_"+c]=daily_fund(fund_series(c,venue=venue),24 if venue in ("hl","dy") else None)
        funds["inverse_"+c]=daily_fund(fund_series(c,"inverse"))
    return dict(a=a,supply=supply,peg=peg,apy=apy,prices=btc,rates=rates(),rates_alt=rates("gs3m"),
                funds=funds,dist=distribution(a))


def full_mean(d,t,u,minimum=1.):
    vals=[d.get(k) for k in range(t,u,DAY)]
    v=[x for x in vals if x is not None]
    return avg(v) if len(v)>=minimum*len(vals) else None


def window(ctx,t,u):
    if not t<u or not (t in ctx["a"] and u in ctx["a"]):
        raise ValueError("incomplete endpoints")
    actual_days=(ctx["a"][u]["ts"]-ctx["a"][t]["ts"])/86400
    days=(u-t)/DAY
    convert=ctx["a"][u]["rate"]/ctx["a"][t]["rate"]
    bill=accrue(ctx["rates"],t,u)
    alternate=accrue(ctx["rates_alt"],t,u)
    coin_move=ctx["prices"][u]/ctx["prices"][t]-1
    quote=[ctx["apy"][j]["apy"]/100 for j in range(t,u,DAY) if j in ctx["apy"]]
    circ=ctx["supply"]
    total_return=convert*ctx["peg"][u]/ctx["peg"][t]-1 if t in ctx["peg"] and u in ctx["peg"] else None
    capital=ctx["dist"].get(t,{})
    tvl=ctx["apy"].get(t-DAY,{}).get("tvlUsd")
    staking=ratio(capital.get("assets"),circ[t]) if capital.get("assets") else None
    r=dict(start=day(t),end_exclusive=day(u),days=days,btc=coin_move,coin_return=convert-1,
           holder_apy=ann(convert,actual_days),bill=bill,bill_apy=ann(1+bill,days),
           alt=alternate,excess=convert-1-bill,
           annualized_excess=ann(convert,actual_days)-ann(1+bill,days),
           market_proxy=total_return,mean_display=avg(quote),quote_days=len(quote),
           supply_initial=circ[t],supply_end=circ[u],supply_change=circ[u]/circ[t]-1,
           staked_share=staking,staked_eth=capital.get("staked_local"),
           tvl_proxy=tvl/circ[t] if tvl else None,staked_effective_share_of_backing=staking*(convert-1) if staking else None,
           prior_tbill_apr=ctx["rates"][t])
    for key,rates0 in ctx["funds"].items():
        m=full_mean(rates0,t,u,minimum=.975)
        r[key]=365*m if m is not None else None
    r["large_carry"]=avg([r["Bybit_BTC"],r["Bybit_ETH"]])
    return r


def classify(x,threshold):
    return "up" if x>=threshold else "down" if x<=-threshold else "flat"


def regime(rows,cut):
    groups=[]
    for label in ["up","flat","down","all"]:
        months=[x for x in rows if label=="all" or classify(x["btc"],cut)==label]
        years=sum(x["days"] for x in months)/365
        grow=tre=1.
        for x in months:
            grow*=1+x["coin_return"]
            tre*=1+x["bill"]
        groups.append(dict(label=label,cut=cut,n=len(months),
            geometric=grow**(1/years)-1 if years else None,treasury=tre**(1/years)-1 if years else None,
            med_excess=quantile(x["annualized_excess"] for x in months),
            behind=sum(x["excess"]<0 for x in months),behind_alt=sum(x["coin_return"]<x["alt"] for x in months),
            above13=sum(x["holder_apy"]>=.13 for x in months),
            large_funding=avg(x["large_carry"] for x in months),
            quoted=avg(x["mean_display"] for x in months),names=[x["start"][:7] for x in months]))
    return groups

def impact(ctx,t,days):
    before,after=window(ctx,t-days*DAY,t),window(ctx,t,t+days*DAY)
    a,b=ctx["funds"]["Bybit_BTC"],ctx["funds"]["Binance_BTC"]
    def change(z):
        lo,hi=full_mean(z,t-days*DAY,t),full_mean(z,t,t+days*DAY)
        return (hi-lo)*365 if lo is not None and hi is not None else None
    # Placebo dates use non-overlapping windows relative to the real event,
    # and overlap each other. The percentile is descriptive, not a p-value.
    def funding_change(j):
        d=days*DAY
        x=full_mean(a,j-d,j,.975)
        y=full_mean(a,j,j+d,.975)
        return (y-x)*365 if x is not None and y is not None else None
    dates=[j for j in range(FIRST+days*DAY,END-days*DAY+1,7*DAY)
           if all(abs(j-timestamp(d))>2*days*DAY for d in EVENTS)]
    sample=[funding_change(j) for j in dates]
    sample=[x for x in sample if x is not None]
    v=change(a)
    z=change(b)
    return dict(event=day(t),days=days,pre=before,post=after,
                incremental_btc_bybit_minus_binance=v-z if v is not None and z is not None else None,
                bybit_delta=v,binance_delta=z,other_weeks=len(sample),
                other_as_weak=sum(x<=v for x in sample) if v is not None else None,
                other_distribution=metrics(sample))


def block_sensitivity(rows):
    """Circular 3-month blocks reflect clustering. No independent-trial significance claim."""
    rng=random.Random(8719)
    cols=defaultdict(list)
    for _ in range(1500):
        ids=[rng.randrange(len(rows)) for _ in range((len(rows)+2)//3)]
        sample=[rows[(i+j)%len(rows)] for i in ids for j in range(3)][:len(rows)]
        groups={label:[r for r in sample if classify(r["btc"],.10)==label] for label in ("up","down")}
        for k in ("holder_apy","annualized_excess","large_carry"):
            if groups["up"] and groups["down"]:
                cols[k].append(avg(x[k] for x in groups["up"])-avg(x[k] for x in groups["down"]))
    return {k:metrics(v) for k,v in cols.items()}


def capacity(rows):
    # Remove each year's mean independently. No econometric identification or live ranking.
    def relation(a,b):
        usable=[x for x in rows if x.get(a) is not None and x.get(b) is not None]
        def demean(k):
            means={y:avg(x[k] for x in usable if x["start"].startswith(y)) for y in ["2024","2025","2026"]}
            return [x[k]-means[x["start"][:4]] for x in usable]
        return dict(x=a,y=b,n=len(usable),raw=corr([x[a] for x in usable],[x[b] for x in usable]),
                    within_year=corr(demean(a),demean(b)))
    return [relation(u,v) for u,v in [("btc","large_carry"),("btc","holder_apy"),
            ("large_carry","holder_apy"),("supply_initial","large_carry"),("supply_initial","holder_apy"),
            ("supply_change","holder_apy"),("staked_share","holder_apy"),("staked_share","large_carry")]]


def run(ctx):
    anchors=ctx["a"]
    grid=sorted(t for t in anchors if t>=FIRST and day(t)[-2:]=="01")
    if any(b-a>31*DAY for a,b in zip(grid,grid[1:])) or END not in anchors:
        raise ValueError("months missing")
    months=[window(ctx,t,u) for t,u in zip(grid,grid[1:])]
    blocks=[(FIRST,timestamp("2025-01-01")),(timestamp("2025-01-01"),timestamp("2026-01-01")),
            (timestamp("2026-01-01"),END),(FIRST,END),(grid[-1],END)]
    eras=[window(ctx,t,u) for t,u in blocks]
    events=[impact(ctx,timestamp(d),n) for d in EVENTS for n in (1,7,30)]
    stats=[r for s in (.05,.10,.15) for r in regime(months,s)]
    trailing=[]
    for span in (3,6,12):
        blocks0=[window(ctx,t,u) for t,u in zip(grid,grid[span:])]
        trailing.append(dict(months=span,windows=len(blocks0),below=sum(x["excess"]<0 for x in blocks0),
                            best=max(blocks0,key=lambda x:x["annualized_excess"]),
                            worst=min(blocks0,key=lambda x:x["annualized_excess"])))
    bad=[x["start"] for x in months if x["excess"]<0]
    return dict(eras=eras,regimes=stats,bad=bad,months=months,rolling=trailing,
                associations=capacity(months),resampled=block_sensitivity(months),events=events,
                latest=data("macro","protocol"))


def build(out):
    ctx=context()
    d=run(ctx)
    supply=ctx["supply"]
    details=[]
    for t in sorted(set(ctx["a"])|set(ctx["dist"])):
        dct=ctx["dist"].get(t,{})
        row=ctx["a"].get(t,{})
        details.append(dict(date=day(t),usde_circulating=supply.get(t),**row,**dct))
    d["cooldown"]={x["date"]:x["cooldown"] for x in details if "cooldown" in x}
    d["share_checks"]=metrics(abs(x["relative_error"]) for x in details if "relative_error" in x)
    export_csv(out/"share_evidence.csv",details)
    export_csv(out/"regimes.csv",d["regimes"])
    export_csv(out/"realized_months.csv",d["months"])
    export_csv(out/"realized_periods.csv",d["eras"])
    export_csv(out/"shock_windows.csv",[dict(shock=x["event"],side=k,**x[k]) for x in d["events"] for k in ("pre","post")])
    return artifact(out,"macro",d)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    d=build(p.parse_args().out)
    print([(r["start"],r["end_exclusive"],round(100*r["coin_return"],3),round(100*r["bill"],3)) for r in d["eras"]])
    print("behind",d["bad"])
