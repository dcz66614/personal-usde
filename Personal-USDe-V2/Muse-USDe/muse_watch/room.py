"""Observed top size only. Four sides, base-coin units, no execution or account calls."""
from __future__ import annotations

from collections import Counter
from math import isfinite
from .config import number,positive

SPOT_FEE=.001
METHOD="BOOK_ROOM_V1"
SIDES=("spot_buy","spot_sell","perp_sell","perp_buy")


def capacities(r,fee=SPOT_FEE):
    """Maximum matched coin value at the spot ask. Excludes tick sizes, funding and collateral."""
    if r["kind"]!="linear" or r["assumption"]!="USDT":
        raise ValueError("linear USDT only")
    fee=number(fee,0.,.99)
    sb,sa,bs,az=r["spot_book"]
    fb,fa,bf,af=r["perp_book"]
    unit=positive(r["unit"])
    sb,sa,fb,fa=map(positive,(sb,sa,fb,fa))
    if sb>sa or fb>fa or abs(number(r["edge"])-(fb/sa-1))>1.e-9:
        raise ValueError("inconsistent quotes")
    amounts=[number(x,0.) for x in (bs,az,bf,af)]
    bs,az,bf,af=amounts
    value=[az*(1-fee)*sa,bs*sa,bf*unit*sa,af*unit*sa]
    if not all(isfinite(v) for v in value):
        raise ValueError("size")
    return dict(zip(SIDES,value))


def room(r):
    d=capacities(r)
    return dict(open_only=min(d["spot_buy"],d["perp_sell"]),four=min(d.values()),
                limiting=[k for k,v in d.items() if v==min(d.values())])


def review(recent,face=100.,threshold_bp=31.,remain=.2):
    face,threshold_bp,remain=number(face),number(threshold_bp),number(remain)
    if not recent or not 0<remain<=1 or not 0<face<=1.e7 or not 0<=threshold_bp<=1000:
        raise ValueError("bounds")
    runs={}
    for t,period,rows in recent[-3:]:
        seen=set()
        counts=Counter()
        future={}
        for r in rows:
            if r["kind"]!="linear":
                continue
            key=(r["venue"],r["instrument"])
            if key in seen:
                raise ValueError("duplicate in scan")
            seen.add(key)
            try:
                depth=room(r)
                if type(r["asof"]) is not int or not r.get("quality"):
                    raise ValueError("clock")
            except (KeyError,TypeError,ValueError,ArithmeticError):
                counts["unknown"]+=1
                continue
            if r["edge"]<=threshold_bp/10000+1.e-12:
                continue
            counts["above"]+=1
            if depth["open_only"]<face:
                continue
            counts["opening"]+=1
            if depth["four"]<face:
                continue
            counts["closing_as_well"]+=1
            if depth["four"]*remain<face:
                continue
            counts["stress"]+=1
            prev=runs.get(key)
            if (prev is None or prev["period"]!=period or not .8*period<=t-prev["t"]<=1.35*period
                    or not .8*period<=r["asof"]-prev["asof"]<=1.35*period):
                prev=dict(n=0,least=depth["four"],min_edge_bp=r["edge"]*1.e4)
            future[key]=dict(n=prev["n"]+1,t=t,period=period,asof=r["asof"],
                least=min(depth["four"],prev["least"]),min_edge_bp=min(r["edge"]*1.e4,prev["min_edge_bp"]),
                limiting=depth["limiting"],clock=r["quality"])
        runs=future
    display=[dict(venue=k[0],instrument=k[1],**v) for k,v in sorted(runs.items()) if v["n"]==3]
    if len(seen)==counts["unknown"]:
        return dict(method=METHOD,linear=len(seen),unknown=counts["unknown"],
            observed="SIZE_OR_TIME_UNKNOWN" if seen else "NO_LINEAR_SAMPLE",face=face,threshold_bp=threshold_bp,
            retained=remain,above=None,entry_depth=None,four_sides=None,stressed=None,three_consecutive=None,
            examples=[],executable=False,account_checked=False,exposure_limit_known=False)
    return dict(method=METHOD,observed="VISIBLE_ROWS_ONLY",linear=len(seen),unknown=counts["unknown"],face=face,threshold_bp=threshold_bp,retained=remain,
        above=counts["above"],entry_depth=counts["opening"],four_sides=counts["closing_as_well"],
        stressed=counts["stress"],three_consecutive=len(display),examples=display[:8],
        executable=False,account_checked=False,exposure_limit_known=False)
