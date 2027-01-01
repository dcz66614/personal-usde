"""A private in-memory join. Only compare like-for-like Bybit short contracts."""
from __future__ import annotations
from .config import positive,iso
from .account_risk import BOUNDS


def public_join(view,begin,end,state,now,interval=30,dirty=False):
    if view.venue!="Bybit":
        raise ValueError("market coverage is Bybit only")
    result=dict(venue="Bybit",utc=iso(now),source="LOCAL_COMPARISON",snapshot_end=iso(end),
                snapshot_begin=iso(begin),read_age_ms=now-begin,historical_estimate=True,
                liquidation_model_verified=False,public_prices_are_not_positions=True,
                pending_recheck=bool(dirty),**BOUNDS)
    def gap(cause):
        return dict(result,state="DATA_GAP",priority=3,reason=cause,linked=None)
    if not 0<=begin<=end<=now or now-begin>2*interval*1000 or end-begin>18000:
        return gap("STALE_ACCOUNT")
    if (state.get("mode")!="PUBLIC" or state.get("fresh") is not True
        or state.get("effective") not in ("OBSERVING","REVIEW","DATA_GAP") or
        not 0<=now-state["at"]<=10000 or state["valid_until"]<=now):
        return gap("STALE_MARKET")
    if state.get("orders_allowed") is not False or state.get("account_known") is not False:
        return gap("WRONG_SOURCE")
    quotes={x["symbol"]:x for x in state["observations"]}
    if len(quotes)!=len(state["observations"]):
        return gap("AMBIGUOUS_PUBLIC_SYMBOL")
    level=0
    if dirty:
        level=2
    if state["effective"]=="DATA_GAP" or state.get("peak_unresolved",0)>=3:
        level=3
    linked={}
    outside=[]
    for key,p in sorted(view.contracts.items()):
        if p["side"]!="short":
            continue
        s=p["symbol"]
        ref=p["coin"]+("USDT" if p["kind"]=="linear" else "USD")
        if (s!=ref or "TOKEN_MULTIPLIER_REVIEW" in view.flags or
            "UNMAPPED_CONTRACT" in view.flags or s not in quotes):
            outside.append(s)
            level=max(level,2)
            continue
        z=quotes[s]
        if not 0<=now-z["ts"]<=8000 or z["ts"]<begin:
            linked[key]=dict(state="AWAITING_NEW_MARK",sample_age_ms=now-z["ts"])
            level=max(level,2)
            continue
        mark,hi,lo=positive(z["mark"]),positive(z["mark_high"]),positive(z["mark_low"])
        if not lo<=mark<=hi:
            return gap("MARK_SAMPLE")
        codes=[]
        old=positive(p["mark"])
        move=hi/old-1
        if move>=.05-1.e-12:
            codes.append("MARK_ROSE")
            level=max(level,3 if move>=.10-1.e-12 else 2)
        gap_now=gap_high=None
        if p["liq"] is not None:
            line=positive(p["liq"])
            gap_now=line/mark-1
            gap_high=line/hi-1
            if gap_high<=.25:
                codes.append("SAMPLED_LINE_CROSS" if gap_high<=0 else "SAMPLED_NEAR_LINE")
                level=max(level,3 if gap_high<=.10 else 2)
        else:
            codes.append("NO_REPORTED_LINE")
            level=max(level,1)
        if z["ts"]<end:
            codes.append("OVERLAPS_ACCOUNT_READ")
            level=max(level,1)
        linked[key]=dict(state="SAMPLED",reported_gap_now=gap_now,
              reported_gap_at_sample_high=gap_high,move_from_snapshot=move,
              public_ms=z["ts"],sample_age_ms=now-z["ts"],check=codes)
    return dict(result,linked=linked,not_monitored=sorted(outside),public_status=state["effective"],
                public_urgent=state.get("peak_unresolved",0)>=3,priority=level,
                state="URGENT" if level==3 else "REVIEW" if level or outside else "OBSERVATION")
