"""Event windows distinguish conversion value, execution price, and mark-trigger risk."""
from collections import defaultdict
from pathlib import Path
import argparse
from .common import (CAPTURE, START, END, HOUR, DAY, day, utc, metrics, avg, artifact, ratio,
                     timestamp, export_csv, read)
from .collect_stress import WINDOWS, ms

MINUTE=60000


def series(key,v,c,kind):
    p=CAPTURE/"stress"/f"{key}-{v}-{c}-{kind}.json.gz"
    if not p.exists():
        return {}
    data=read(p)
    return {r[0]:tuple(map(float,r[1:])) for r in data["rows"] if min(float(x) for x in r[1:5])>0}


def recovery(rows,low_time,threshold,count=5):
    consecutive=0
    for t in range(low_time,max(rows)+1,MINUTE):
        consecutive=consecutive+1 if t in rows and rows[t][3]>=threshold else 0
        if consecutive==count:
            return (t+MINUTE-low_time)//MINUTE
    return None


def local_price(key,venue):
    ref,h1,h2,_=WINDOWS[key]
    event=ms(ref)
    rows=series(key,venue,"USDE","spot")
    control=series(key,venue,"USDC","spot")
    if not rows:
        return dict(event=key,venue=venue,n=0,missing="NO_MARKET_OR_HISTORY")
    low=min(rows,key=lambda t:rows[t][2])
    paired=sorted(set(rows)&set(control))
    worst=min(paired,key=lambda t:rows[t][3]/control[t][3]) if paired else None
    qty=sum(x[4] for x in rows.values())
    activity=sum(x[4] for x in rows.values() if x[3]<.99)
    return dict(event=key,venue=venue,reference=utc(event),n=len(rows),expected=(h1+h2)*60,
        low=rows[low][2],low_time=utc(low),minutes_vs_reference=(low-event)//MINUTE,
        low_close=min(x[3] for x in rows.values()),min_usdc=min((x[2] for x in control.values()),default=None),
        worst_usdc_relative=rows[worst][3]/control[worst][3]-1 if worst else None,
        worst_close_time=utc(worst) if worst else None,low_turnover=rows[low][4],
        turnover_all=qty,turnover_in_close_discount_minutes=activity,
        below_99=sum(x[3]<.99 for x in rows.values()),below_995=sum(x[3]<.995 for x in rows.values()),
        minutes_to_995=recovery(rows,low,.995),minutes_to_999=recovery(rows,low,.999),
        final_close=rows[max(rows)][3])


def jumps(m,horizon,executable=None):
    """Rolling peak versus the last *completed* pre-window close. Not an ideal long/short fill."""
    if not m:
        return None
    all_times=sorted(m)
    candidates=[]
    for t in all_times:
        a=t-horizon*MINUTE
        ref=executable if executable is not None else m
        if a not in ref or any(t-i*MINUTE not in m for i in range(horizon)):
            continue
        candidates.append((m[t][1]/ref[a][3]-1,t,a))
    if not candidates:
        return None
    z,t,a=max(candidates)
    return dict(move=z,from_close_at=utc(a+MINUTE),through_high_at=utc(t),
                prior_close=(executable if executable is not None else m)[a][3],high=m[t][1])


def stress_pair(key,v,c):
    m=series(key,v,c,"mark")
    f=series(key,v,c,"trade")
    s=series(key,v,c,"spot")
    both=sorted(set(m)&set(f)&set(s))
    results=[]
    for h in (1,5,15,60):
        a=jumps(m,h)
        b=jumps(f,h)
        e=jumps(m,h,f)
        if not a:
            continue
        when=ms(a["through_high_at"])
        t=ms(a["from_close_at"])-MINUTE
        sm=s[when][3]/s[t][3]-1 if t in s and when in s else None
        matched=when in both and t in both and all(t+i*MINUTE in s for i in range(1,h+1))
        ret=dict(event=key,venue=v,coin=c,minutes=h,paired_endpoints=matched,
                 mark_rows=len(m),last_rows=len(f),spot_rows=len(s),concurrent=len(both),**a,
                 spot_close_change=sm,trade_jump=b["move"] if b else None,
                 extreme_mark_vs_trade_close=e["move"] if e else None,
                 stress_required=(a["move"]+1)*(1+.03*2+.015)-1+.01)
        ret["stress_required"]=max(0,ret["stress_required"]/.97)
        results.append(ret)
    return results


def time_series(key,v,c):
    rows=series(key,v,c,"spot")
    if not rows:
        return []
    return [dict(event=key,venue=v,coin=c,minute=utc(t),o=x[0],high=x[1],low=x[2],close=x[3],turnover=x[4])
            for t,x in sorted(rows.items())]


def control_days(key,venue):
    ref,_,_,_=WINDOWS[key]
    t=ms(ref)//HOUR*HOUR
    prices=series("full",venue,"USDE","spot")
    control=series("full",venue,"USDC","spot")
    def window(ts):
        ref=list(range(ts-3*HOUR,ts+6*HOUR,HOUR))
        if not all(t in prices and t in control for t in ref):
            return None
        return min(prices[t][2] for t in ref)
    value=window(t)
    if value is None:
        return None
    pool=[window(t+i*DAY) for i in range(-90,91) if i!=0]
    others=[v for v in pool if v is not None]
    return dict(event=key,venue=venue,value=value,valid=len(others),
        rank_including_event=1+sum(x<=value for x in others),as_low=sum(x<=value for x in others),
        lower_tail=metrics(others)["p05"],typical=metrics(others)["median"])


def build(out):
    pegs=[]
    minute=[]
    shock=[]
    control=[]
    paths={}
    for key,(_,_,_,venues) in WINDOWS.items():
        for venue,names in venues.items():
            for c in names:
                if c=="USDE":
                    pegs.append(local_price(key,venue))
                    y=control_days(key,venue)
                    if y:
                        control.append(y)
                    points=time_series(key,venue,c)
                    minute.extend(points)
                    paths[key+"_"+venue]=[[row["minute"][11:16],row["low"],row["close"]] for row in points]
                elif c=="USDC":
                    minute.extend(time_series(key,venue,c))
                else:
                    shock.extend(stress_pair(key,venue,c))
    export_csv(out/"events_peg.csv",pegs)
    export_csv(out/"events_minutes.csv",minute)
    export_csv(out/"events_shocks.csv",shock)
    eligible=[x for x in shock if x["paired_endpoints"]]
    return artifact(out,"events",dict(pegs=pegs,control=control,
        largest_five=sorted((q for q in eligible if q["minutes"]==5),key=lambda x:-x["move"])[:10],
        largest_one=sorted((q for q in eligible if q["minutes"]==1),key=lambda x:-x["move"])[:8],
        unpaired=sorted((q for q in shock if not q["paired_endpoints"] and q["minutes"]==60),key=lambda x:-x["move"])[:8],
        paths=paths))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    x=build(cli.parse_args().out)
    for p in x["pegs"]:
        print(p["venue"],p["event"],p.get("low"),p.get("minutes_to_995"),p.get("below_99"))
    print([(y["event"],y["venue"],y["valid"],y["as_low"]) for y in x["control"]])
