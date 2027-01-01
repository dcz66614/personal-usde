"""Receipt clocks, retired identifiers, and cross-venue persistence. Never a P&L series."""
from __future__ import annotations
import argparse
from collections import defaultdict, Counter
from pathlib import Path
from math import fsum
from .common import (CAPTURE, START, END, DAY, HOUR, timestamp, read, day, avg, metrics,
                     export_csv, artifact, atlas, rates, num)

CUT=timestamp("2026-12-25")  # exclusive UTC. Final observed OKX archive runs only to 16:00.
OBS=28
BLUE=("BTC","ETH")
LARGE=("Bybit","Binance","OKX","Deribit")
EXTRA=CAPTURE/"international"


def complete(block,base,source="OKX"):
    """All receipts on one regular clock or a single explicitly cancelled event (B17)."""
    if not block:
        return None
    parts=sorted(block,key=lambda p:p[0])
    hours=[]
    values=[]
    for t,r in parts:
        if not base<=t<base+DAY or t%HOUR>=60000:
            return None
        x=num(r)
        if x is None or abs(x)>1:
            return None
        hours.append((t-base)//HOUR)
        values.append(x)
    valid=any(hours==list(range(0,24,step)) for step in (8,4,2,1))
    if source=="Binance" and base==timestamp("2026-06-30") and hours==[0,16]:
        valid=True
    return fsum(values) if valid else None


def ok_archive():
    """Older USD and USDT identifiers are kept separately. No mapping across ticker changes."""
    packets=sorted((CAPTURE/"okarchive/days").glob("*.json.gz"))
    calendar=read(CAPTURE/"okarchive/coverage.json")
    if len(packets)!=calendar["catalogued"] or calendar["unavailable"]:
        raise ValueError("missing archived pages")
    raw=Counter()
    symbols=defaultdict(set)
    delayed=[]
    broken=Counter()
    prior=None
    pending=defaultdict(list)
    daily=defaultdict(dict)
    sizes=Counter()

    def seal(base):
        for symbol,block in pending.items():
            coin,quote,_=symbol.rsplit("-",2)
            rate=complete(block,base)
            if rate is None:
                sizes["excluded_days"]+=1
                continue
            daily[symbol][base]=rate
            sizes["retained_days"]+=1
            sizes["used_receipts"]+=len(block)
        pending.clear()

    for j,path in enumerate(packets):
        page=read(path)
        t0=timestamp(page["utc8"])-8*HOUR
        if t0!=START+j*DAY-8*HOUR or page["utc8"]!=path.name.split(".")[0]:
            raise ValueError("non-contiguous UTC+8 archive")
        for t,s,r in sorted(page["rows"]):
            if not t0<=t<t0+DAY:
                raise ValueError("wrong archive date "+path.name)
            c,b,p=s.rsplit("-",2)
            if p!="SWAP" or not c:
                raise ValueError("unidentified contract")
            raw[b]+=1
            symbols[b].add(s)
            if num(r) is None:
                broken[b]+=1
            if t%HOUR>=60000:
                delayed.append(dict(t=t,symbol=s,offset_ms=t%HOUR))
            if b not in ("USD","USDT") or not START<=t<CUT:
                continue
            base=t//DAY*DAY
            if prior is not None and base!=prior:
                if base<prior:
                    raise ValueError("backward day")
                seal(prior)
            prior=base
            pending[s].append((t,r))
    if pending:
        seal(prior)
    if sum(raw.values())!=calendar["observed"]:
        raise ValueError("archive row count changed")
    stats=dict(pages=len(packets),rows=dict(raw),ids={k:len(v) for k,v in symbols.items()},
               nulls=dict(broken),off_clock=delayed,**dict(sizes),missing=calendar["missing_utc8"])
    return dict(daily),stats


def simple(values,a,b):
    if not a<b or (b-a)%DAY:
        raise ValueError("incomplete calendar window")
    x=[values.get(t) for t in range(a,b,DAY)]
    return None if None in x else fsum(x)*365/len(x)


def blocks(start=START,end=CUT,days=OBS):
    """Use a completed 28d history, 1d embargo and non-overlapping 28d outcomes."""
    w=DAY*days
    for t in range(start+w+DAY,end-w+1,w):
        yield t-w-DAY,t,t+w


def trailing_test(archive,current):
    result=[]
    for symbol,data in sorted(archive.items()):
        c,q,_=symbol.rsplit("-",2)
        for begin,t,end in blocks():
            past=simple(data,begin,t-DAY)
            if past is None:
                continue
            forward=simple(data,t,end)
            result.append(dict(symbol=symbol,quote=q,segment="majors" if c in BLUE else "other",
                  cohort="today" if symbol in current else "not_in_current_list",from_utc=day(begin),
                  start=day(t),exclusive_end=day(end),prior=past,forward=forward,above=past>.13))
    return result


def score(rows,rate=.13):
    passed=[r for r in rows if r["prior"]>rate]
    ready=[r["forward"] for r in passed if r["forward"] is not None]
    return dict(tests=len(rows),high=len(passed),resolved=len(ready),missing=len(passed)-len(ready),
                retained=sum(x>rate for x in ready),negative=sum(x<0 for x in ready),
                toll60=sum(x-.006*365/OBS>rate for x in ready),
                toll100=sum(x-.010*365/OBS>rate for x in ready),
                next_median=metrics(ready)["median"],next_mean=avg(ready),
                missing_contracts=len({r["symbol"] for r in passed if r["forward"] is None}))


def cohort_results(rows):
    groups=defaultdict(list)
    for r in rows:
        for yr in ("all",r["start"][:4]):
            for scope in ("all",r["cohort"]):
                groups[(r["quote"],r["segment"],yr,scope)].append(r)
    return [dict(quote=q,segment=g,year=y,cohort=c,**score(gp))
            for (q,g,y,c),gp in sorted(groups.items())]


def inventory():
    data=atlas("ok_swapspec")["data"]
    ok=[r for r in data if r["ctType"]=="inverse" and r["state"]=="live"]
    if any(r["instId"]!=r["settleCcy"]+"-USD-SWAP" for r in ok):
        raise ValueError("unrecognized OKX inverse")
    by=atlas("by_invspec")["result"]["list"]
    bn=atlas("bn_coinspec")["symbols"]
    bg=read(EXTRA/"bitget_uta.json.gz")["rows"]["data"]
    kc=atlas("kc_swap")["data"]
    mx=atlas("mx_swapspec")["data"]
    gate=read(EXTRA/"gate_btc.json.gz")["rows"]
    out={
        "OKX":sorted(r["settleCcy"] for r in ok),
        "Bybit":sorted(r["baseCoin"] for r in by if r["contractType"]=="InversePerpetual"
                      and r["status"]=="Trading" and r["settleCoin"]==r["baseCoin"]),
        "Binance":sorted(r["baseAsset"] for r in bn if r["contractType"]=="PERPETUAL"
                        and r["contractStatus"]=="TRADING" and r["marginAsset"]==r["baseAsset"]),
        "Bitget":sorted(r["baseCoin"] for r in bg if r["type"]=="perpetual" and r["status"]=="online"
                       and r["category"]=="COIN-FUTURES"),
        "Deribit":[c for c in BLUE if any(r["instrument_name"]==c+"-PERPETUAL" and r["is_active"]
                       for r in atlas("de_spec_"+c)["result"])],
        "KuCoin":sorted(r["baseCurrency"] for r in kc if r["isInverse"] and not r["expireDate"]
                       and r["baseCurrency"]==r["settleCurrency"]),
        "MEXC":sorted(r["baseCoin"] for r in mx if r["baseCoin"]==r["settleCoin"]
                     and r["quoteCoin"]=="USD" and r["futureType"]==1 and r["state"]==0),
        "Kraken":sorted(r["symbol"] for r in atlas("kr_swapspec")["instruments"]
                       if r["symbol"].startswith("PI_") and r["tradeable"]),
        "Gate_BTC_scope_only":[r["name"] for r in gate if r["type"]=="inverse" and not r["in_delisting"]]
    }
    if any(len(set(v))!=len(v) for v in out.values()):
        raise ValueError("ambiguous contract list")
    return out,{r["instId"] for r in data if r["state"]=="live"}


def public_series(venue,c,ok):
    if venue=="OKX":
        return ok[c+"-USD-SWAP"]
    if venue=="Bybit":
        z=read(CAPTURE/"core"/(c+"-inverse-fund.json.gz"))["rows"]
    elif venue=="Binance":
        z=read(CAPTURE/"cm"/(c+"-fund.json.gz"))["rows"]
    elif venue=="Bitget":
        z=[]
        for page in sorted(EXTRA.glob("bitget_"+c+"_*.json.gz")):
            for x in read(page)["rows"]["data"]["resultList"]:
                if x["symbol"]!=c+"USD_CM":
                    raise ValueError("wrong Bitget asset")
                z.append([int(x["fundingRateTimestamp"]),x["fundingRate"]])
    elif venue=="Deribit":
        z=[]
        for page in sorted(EXTRA.glob("der_"+c+"_*.json.gz")):
            for x in read(page)["rows"]["result"]:
                # x is the return over the hour ENDING at this timestamp, not a new 8h receipt.
                z.append([int(x["timestamp"])-HOUR,x["interest_1h"]])
    else:
        raise ValueError("unknown data")
    grouped=defaultdict(list)
    for t,r,*_ in z:
        if START<=t<CUT:
            grouped[t//DAY*DAY].append((t,r))
    out={}
    for t,block in sorted(grouped.items()):
        value=complete(block,t,venue)
        if value is not None and (venue!="Deribit" or len(block)==24):
            out[t]=value
    return out


def venue_test(series,coins=BLUE,venues=LARGE):
    rows=[]
    for c in coins:
        for begin,t,end in blocks():
            prior={v:simple(series[v,c],begin,t-DAY) for v in venues}
            future={v:simple(series[v,c],t,end) for v in venues}
            if None in prior.values():
                continue
            choice=max(venues,key=lambda k:prior[k])
            rows.append(dict(coin=c,start=day(t),exclusive_end=day(end),choice=choice,lag=prior[choice],
                             following=future[choice],equal=avg(future.values()) if None not in future.values() else None,
                             **future))
    result=[]
    for c in coins:
        a=[r for r in rows if c==r["coin"]]
        good=[r for r in a if r["equal"] is not None]
        switches=sum(p["choice"]!=r["choice"] and p["exclusive_end"]==r["start"] for p,r in zip(good,good[1:]))
        gross=avg(r["following"] for r in good)
        base=avg(r["equal"] for r in good)
        n=len(good)
        result.append(dict(coin=c,blocks=n,incomplete=len(a)-n,moves=switches,gross=gross,equal=base,
                           positive_spread=sum(r["following"]>r["equal"] for r in good),
                           after_switch60=gross-.006*switches*365/(n*OBS) if n else None,
                           by_venue={v:avg(r[v] for r in good) for v in venues}))
    return rows,result


def build(out):
    out=Path(out)
    lists,current=inventory()
    ok,stats=ok_archive()
    rows=trailing_test(ok,current)
    cohorts=cohort_results(rows)
    export_csv(out/"okx_persistence.csv",rows)
    export_csv(out/"okx_cohorts.csv",cohorts)
    manifest=[dict(symbol=s,n=len(d),current=s in current,first=day(min(d)),last=day(max(d)),
                   observed_apr=365*avg(d.values())) for s,d in sorted(ok.items())]
    export_csv(out/"okx_identifiers.csv",manifest)
    dates=[("2024",START,timestamp("2025-01-01")),("2025",timestamp("2025-01-01"),timestamp("2026-01-01")),
           ("2026",timestamp("2026-01-01"),CUT),("84d",CUT-84*DAY,CUT)]
    funding={}
    table=[]
    groups=[]
    for venue in (*LARGE,"Bitget"):
        for c in lists[venue]:
            d=public_series(venue,c,ok)
            funding[venue,c]=d
            for label,a,b in dates:
                g=[x for t,x in d.items() if a<=t<b]
                x=simple(d,a,b)
                table.append(dict(venue=venue,coin=c,period=label,from_utc=day(a),exclusive_end=day(b),
                         required=(b-a)//DAY,observed=len(g),gross=x,negative=sum(y<0 for y in g),
                         worst_day=min(g,default=None)))
        for label,a,b in dates:
            valid=[r for r in table if r["venue"]==venue and r["period"]==label and r["gross"] is not None]
            blue={k:next((r["gross"] for r in valid if r["coin"]==k),None) for k in BLUE}
            rest=[r["gross"] for r in valid if r["coin"] not in BLUE]
            groups.append(dict(venue=venue,period=label,complete=len(valid),requested=len(lists[venue]),
                          **blue,other_median=metrics(rest)["median"],
                          high=sum(r["gross"]>.13 for r in valid),negative=sum(r["gross"]<0 for r in valid)))
    blocks_table,winners=venue_test(funding)
    export_csv(out/"inverse_cross_venue.csv",table)
    export_csv(out/"inverse_venues.csv",groups)
    export_csv(out/"venue_choice.csv",blocks_table)
    return artifact(out,"international",dict(start=day(START),end_exclusive=day(CUT),days=(CUT-START)//DAY,
              archive=stats,inverse_directory=lists,cohorts=cohorts,comparisons=groups,choice=winners,
              note="Uncompounded notional rates. No mark, exit, fees, spot match, lending or funding guarantee."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    a=p.parse_args()
    z=build(a.out)
    print(z["archive"])
    print([r for r in z["comparisons"] if r["period"]=="84d"])
    print(z["choice"])
