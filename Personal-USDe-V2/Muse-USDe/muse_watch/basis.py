"""Opt-in public survey. Attribute quoted spread without conflating mark with index or expected cashflow."""
from __future__ import annotations
import argparse
from collections import Counter
from contextlib import closing
from pathlib import Path
import time
from .config import FROZEN,dumps,ms,iso,number,positive
from .room import review as room_review
from .survey import URL,request,matched,writer,commit,index,run_length

SEED="INDEX_SPLIT_V1"
SPOT=.001
DERIV=.00055


def split(entry,raw_index):
    """Exact additive decomposition in bp of spot ask. Futures bid and index must both be USDT."""
    if entry["kind"]!="linear" or entry["assumption"]!="USDT":
        return dict(method=SEED,state="SEPARATE_UNITS",eligible=False)
    bid,ask=(positive(x) for x in entry["spot_book"][:2])
    short,cover=(positive(x) for x in entry["perp_book"][:2])
    if bid>ask or short>cover or abs(short/ask-1-number(entry["edge"]))>1.e-9:
        raise ValueError("inconsistent book")
    edge=(short-ask)/ask*1.e4
    raw=entry.get("visible_rate")
    rate=None if raw is None else number(raw,-1,1)*1.e4
    rate_flag=("UNKNOWN" if rate is None else "SHORT_PAYS_IF_UNCHANGED" if rate<0
               else "ZERO" if rate==0 else "NOT_SETTLED")
    # If an exit were possible now, what premium could the hedge still afford?
    flat=short*(1-DERIV)-ask*(1+SPOT)+bid*(1-SPOT)
    result=dict(method=SEED,state="INDEX_UNKNOWN",eligible=False,
        entry_bp=edge,spot_discount_bp=None,swap_premium_bp=None,index_price=None,
        mark_vs_index_bp=None,short_below_index=None,
        immediate_roundtrip_bp=(flat-cover*(1+DERIV))/ask*1.e4,
        cover_limit_bp=(flat/(1+DERIV)/bid-1)*1.e4,
        displayed_rate_bp=rate,rate_flag=rate_flag,clock_quality=entry["quality"],
        executable=False,settled=False)
    try:
        x=positive(raw_index)
    except (ValueError,ArithmeticError,TypeError):
        return result
    gap=(x-ask)/ask*1.e4
    premium=(short-x)/ask*1.e4
    if abs(gap+premium-edge)>1.e-7:
        raise ValueError("basis arithmetic")
    if edge<=0:
        state="NONPOSITIVE"
    elif gap>0 and short<=x:
        state="LOCAL_DISCOUNT_ONLY"
    elif gap>premium:
        state="LOCAL_DISCOUNT_LARGER"
    else:
        state="CONTRACT_PREMIUM_LARGER_OR_EQUAL"
    result.update(state=state,index_price=x,spot_discount_bp=gap,swap_premium_bp=premium,
                  mark_vs_index_bp=(positive(entry["mark"])/x-1)*1.e4,short_below_index=short<x)
    return result


def enrich(venue,pages,rows):
    if venue=="Binance":
        refs=index(pages["linear_mark"]["rows"],"symbol")
    elif venue=="Bybit":
        refs=index(pages["linear"]["rows"],"symbol")
    elif venue=="OKX":
        refs={}
    else:
        raise ValueError("unsupported venue")
    for row in rows:
        raw=refs.get(row["instrument"],{}).get("indexPrice")
        row["basis_review"]=split(row,raw)


def obtain(venue):
    pages={}
    for k in URL[venue]:
        if pages:
            time.sleep(.45)
        pages[k]=request(venue,k)
    info,rows=matched(venue,pages,ms())
    enrich(venue,pages,rows)
    return info,rows


def review(recent):
    """Top 8 for display only. Full explanations stay with each original row in the local database."""
    if not recent:
        raise ValueError("no snapshot")
    linear=[r for r in recent[-1][2] if r["kind"]=="linear"]
    active=[x for x in run_length(recent[-3:],100.,.0031) if x["latest"]["kind"]=="linear"]
    def show(x):
        r=x["latest"]
        return dict(venue=r["venue"],coin=r["coin"],three_samples=x["n"]>=3,top_face=r["top_face"],
                    **r["basis_review"])
    return dict(method=SEED,states=dict(Counter(r["basis_review"]["state"] for r in linear)),
             rows=len(linear),above_31bp_size_100=len(active),three_samples=sum(x["n"]>=3 for x in active),
             local_discount_only=sum(x["latest"]["basis_review"]["state"]=="LOCAL_DISCOUNT_ONLY"
                                     for x in active),
             top=[show(x) for x in active[:8]],execution_allowed=False,public_only=True)


# Keep baseline sampling, source restrictions, database guard, cadence and status explicitly aligned
# with survey.survey. This opt-in worker replaces it for a shift. It never starts a second collector.
def survey(root,venues,rounds,minutes):
    if (not venues or len(venues)!=len(set(venues)) or not set(venues)<=set(URL)
            or not 5<=minutes<=60 or not 1<=rounds<=288 or rounds*minutes>10080):
        raise ValueError("check interval, count or venues")
    blocked=set()
    recent=[]
    for i in range(rounds):
        start=time.monotonic()
        t=ms()
        rows=[]
        statuses={}
        with closing(writer(root,t)) as db:
            for venue in venues:
                try:
                    if venue in blocked:
                        statuses[venue]=dict(status="RESTRICTED")
                        continue
                    info,x=obtain(venue)
                    rows+=x
                    statuses[venue]=dict(status="PUBLIC_SAMPLE",**info)
                except (OSError,ValueError,TypeError,ArithmeticError,KeyError,IndexError) as exc:
                    if isinstance(exc,PermissionError) or getattr(exc,"code",0) in (401,403,418,429,451):
                        blocked.add(venue)
                    statuses[venue]=dict(status="RESTRICTED" if venue in blocked else "MISSING",
                                         cause=type(exc).__name__)
            if not -3000<=ms()-t-(time.monotonic()-start)*1000<=3000:
                raise RuntimeError("clock changed")
            commit(db,t,minutes*60000,statuses,rows)
        recent=(recent+[(t,minutes*60000,rows)])[-3:]
        splits=review(recent)
        print(dumps(dict(basis_review=splits,room_review=room_review(recent),round=i+1,start=iso(t),sources=statuses,**FROZEN)),flush=True)
        if len(blocked)==len(venues):
            return 2
        if i+1<rounds:
            time.sleep(max(0.,minutes*60-(time.monotonic()-start)))
    return 0 if all(z["status"]=="PUBLIC_SAMPLE" for z in statuses.values()) else 2


def main(argv=None):
    p=argparse.ArgumentParser(description="线性现货折价与合约升水分开观察。没有成交认定。")
    sub=p.add_subparsers(dest="mode",required=True)
    sub.add_parser("demo")
    o=sub.add_parser("survey")
    o.add_argument("--root",type=Path,required=True)
    o.add_argument("--venues",nargs="+",choices=list(URL),required=True)
    o.add_argument("--rounds",type=int,required=True)
    o.add_argument("--minutes",type=int,required=True)
    a=p.parse_args(argv)
    if a.mode=="demo":
        row=dict(kind="linear",assumption="USDT",spot_book=[.999,1,200,500],
                 perp_book=[1.005,1.0055,300,200],edge=.005,mark=1.0053,
                 quality="DEMO",visible_rate=-.0008)
        print(dumps(dict(synthetic=True,comparison=split(row,1.007),**FROZEN)))
        return 0
    try:
        return survey(a.root,a.venues,a.rounds,a.minutes)
    except (ArithmeticError,ValueError,RuntimeError,OSError) as ex:
        print(dumps(dict(state="UNAVAILABLE",cause=type(ex).__name__,**FROZEN)))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
