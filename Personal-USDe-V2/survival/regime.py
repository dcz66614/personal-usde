"""B21 funding-rule deployment. A matched calendar diagnostic, not a causal model."""
from pathlib import Path
import argparse
from collections import Counter
from .common import (read, CAPTURE, HOUR, DAY, END, timestamp, export_csv,
                     metrics, artifact, day, num)
from .panel import read_rows

PRE=timestamp("2026-10-30")
POST=timestamp("2026-12-02")
WINDOW=25


def interval(rows,period,n=WINDOW):
    selected=[r for r in rows if period<=r[0]<period+n*DAY]
    if not selected:
        return
    stamps=[r[0]-period for r in selected]
    if any(not 0<=t%HOUR<60000 for t in stamps):
        return
    grid=[t//HOUR for t in stamps]
    if grid[0]!=0 or any(not 0<b-a<=8 for a,b in zip(grid,grid[1:]+[n*24])):
        return
    delta={b-a for a,b in zip(grid,grid[1:]+[n*24])}
    if len(delta)==1 and next(iter(delta)) in (1,2,4,8):
        cadence=str(next(iter(delta)))+"h"
    else:
        cadence="variable"
    rates=[num(r[1]) for r in selected]
    if any(x is None or abs(x)>1 for x in rates):
        raise ValueError("invalid funding")
    daily=[0.]*n
    for h,x in zip(grid,rates):
        daily[h//24]+=10000*x
    return dict(cadence=cadence,events=len(rates),net=sum(daily)/n,
                positive=sum(max(0,x)*10000 for x in rates)/n,
                paid=sum(max(0,-x)*10000 for x in rates)/n,
                tail=min(daily),high=max(daily),moved=sum(x<0 for x in daily),
                average_abs_bp=sum(abs(x)*10000 for x in rates)/n)


def windows(rows,lag):
    a=interval(rows,PRE-lag*DAY)
    b=interval(rows,POST-lag*DAY)
    if not a or not b:
        return
    key=a["cadence"] if a["cadence"]==b["cadence"] else "change"
    delta=b["net"]-a["net"]
    return dict(group=key,delta=delta,
               **{"pre_"+k:v for k,v in a.items()},**{"post_"+k:v for k,v in b.items()})


def compare(coin,by,binance,lag):
    x=windows(by,lag)
    if not x:
        return
    y=windows(binance,lag)
    return dict(lag=lag,coin=coin,pre=day(PRE-lag*DAY),post=day(POST-lag*DAY),
                **x,other_group=y["group"] if y else None,
                comparator_pre=y["pre_net"] if y else None,
                comparator_post=y["post_net"] if y else None,
                comparator_delta=y["delta"] if y else None,
                diff_delta=x["delta"]-y["delta"] if y else None)


def stats(group,rows):
    matched=[x for x in rows if x["diff_delta"] is not None]
    exact=[x for x in matched if x["other_group"]==x["group"] and x["group"] in ("1h","2h","4h","8h")]
    return dict(group=group,n=len(rows),matched=len(matched),same_interval=len(exact),
                pre_bp=metrics(x["pre_net"] for x in rows),
                post_bp=metrics(x["post_net"] for x in rows),
                absolute_before=metrics(x["pre_average_abs_bp"] for x in rows),
                absolute_after=metrics(x["post_average_abs_bp"] for x in rows),
                negative_days_pre=metrics(x["pre_moved"] for x in rows),
                negative_days_post=metrics(x["post_moved"] for x in rows),
                net_delta=metrics(x["delta"] for x in rows),
                delta_matched=metrics(x["diff_delta"] for x in matched),
                delta_same=metrics(x["diff_delta"] for x in exact),
                gross_above_13_pre=sum(x["pre_net"]*365>1300 for x in rows),
                gross_above_13_post=sum(x["post_net"]*365>1300 for x in rows))


def build(out):
    if POST+DAY*WINDOW!=END:
        raise ValueError("window alignment")
    coins=sorted(read(CAPTURE/"pulse"/"spec.json.gz")["linear"]["pairs"])
    common=set(read(CAPTURE/"l2b"/"Binance.json.gz")["pairs"])
    rows=[]
    lags=(0,60,120,180,240,300,365)
    for c in coins:
        name=c+"-linear-fund.json.gz"
        r=read_rows(CAPTURE/"core"/name) or read_rows(CAPTURE/"wide"/name)
        q=read_rows(CAPTURE/"binance"/"fund"/(c+"USDT.json.gz")) if c in common else []
        for lag in lags:
            z=compare(c,r,q,lag)
            if z:
                rows.append(z)
    controls=[]
    for lag in lags:
        a=[x for x in rows if x["lag"]==lag]
        groups=sorted({x["group"] for x in a})
        for group in ["all"]+groups:
            subset=[x for x in a if group=="all" or x["group"]==group]
            result=stats(group,subset)
            controls.append(dict(lag=lag,pre=day(PRE-lag*DAY),post=day(POST-lag*DAY),**result))
    export_csv(out/"regime_pairs.csv",rows)
    export_csv(out/"regime_windows.csv",controls)
    return artifact(out,"regime",dict(days=WINDOW,universe=len(coins),
                controls=controls,groups=[x for x in controls if not x["lag"]],
                examples=[x for x in rows if not x["lag"] and x["coin"] in ("BTC","ETH","LTC","INIT","SONIC","ZEREBRO","SOL")]))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    r=build(p.parse_args().out)
    for x in r["groups"]:
        print(x["group"],x["n"],x["same_interval"],x["pre_bp"]["median"],x["post_bp"]["median"],
              x["delta_same"]["median"],x["gross_above_13_pre"],x["gross_above_13_post"])
