"""Risk observations for one venue at a time. No account can rescue another."""
from __future__ import annotations
import math
from .account_api import Unavailable
from .budget import linear_view
from .account_views import token,View
from .config import number,iso

BOUNDS=dict(paper_only=True,live=False,broker_submission=False,orders_allowed=False,
            writes_allowed=False,collateral_verified=False,autonomous_action=False)


def two_legs(cash,long_units,short_units,prior_short=0.,uncertain=False):
    """Economic imbalance only. Fractions use marked principal units, not account equity."""
    unknown={"direction":"UNKNOWN","ruler":None,"residual_fraction":None,
             "if_up_50pct":None,"if_doubles":None,"if_down_50pct":None}
    if cash is None or uncertain:
        return unknown
    signed=cash+long_units-short_units
    units=short_units or prior_short
    reference="CURRENT_SHORT_PRINCIPAL" if short_units else ("PREVIOUS_SHORT_PRINCIPAL" if prior_short else None)
    if abs(signed)<=1.e-12*max(units,abs(cash),long_units):
        direction="MATCHED_UNITS"
    elif signed<0:
        direction="NET_SHORT"
    else:
        direction="NET_LONG"
    if not units:
        return dict(unknown,direction=direction)
    delta=signed/units
    return dict(direction=direction,ruler=reference,residual_fraction=delta,
                if_up_50pct=delta*.5,if_doubles=delta,if_down_50pct=-delta*.5)


def disappearing_spot(previous,coin,cash,needed,delta_limit):
    before=previous.holdings.get(coin,{})
    prev_units=math.fsum(p["base"] for p in previous.contracts.values()
                          if p["coin"]==coin and p["side"]=="short")
    if not needed or not prev_units or not before or any(q["amount"] is None for q in before.values()):
        return prev_units,None
    initial=math.fsum(q["amount"] for q in before.values())
    if initial<=0:
        return prev_units,None
    if cash is None:
        return prev_units,"PREVIOUS_SPOT_NOW_UNKNOWN"
    if cash<=0:
        return prev_units,"SPOT_GONE_SHORT_REMAINS"
    # Respect a completed matched reduction. Alert on lost coverage beyond the chosen tolerance.
    if cash<initial and (initial/prev_units-cash/needed)>=delta_limit-1.e-12 and cash<needed:
        return prev_units,"SPOT_REDUCED_CHECK_REMAINING_SHORT"
    return prev_units,None


def rate_shock(legs,extra,low,payments,details=False):
    """Independent current-mark debit test for a coin wallet, not a liquidation-price model."""
    if not legs or any(x.get("short_debit_cap") is None for x in legs):
        return None
    p=math.fsum(x["base"] for x in legs)
    debit=math.fsum(x["quantity"]*x["short_debit_cap"]/x["mark"] for x in legs)*payments
    reserve=.003*p
    needed=reserve+debit/low
    target=debit/(extra-reserve) if extra>reserve and debit else None
    remaining=(extra-needed)/p
    out=dict(before_reserve_fraction=extra/p,allowed_low=low,assumed_debits=payments,
             debit_at_low_over_principal=debit/low/p,retained_principal_buffer=.003,
             headroom_over_principal=remaining,lowest_factor_at_equality=target,
             only_delivery=all(x.get("interval_min")==0 for x in legs),
             eligibility_verified=False,immediate_credit=None)
    if details:
        out.update(required_extra_coin=needed,observed_extra_coin=extra,
                   extra_deficit_coin=max(0.,needed-extra))
    return out


def summarize(v,now,previous=None,focus=(),details=False,origin="GET",budget=.02,delta_limit=.03,
              span=0,gap=False,low=.05,payments=1):
    low=number(low,.001,1.)
    if type(payments)!=int or not 1<=payments<=24:
        raise ValueError("unsupported shock count")
    """Compare principal coin units, not USD marks. A read snapshot is never an execution permit."""
    budget=number(budget,0,.5)
    delta_limit=number(delta_limit,.0001,1.)
    if previous is not None and (previous.venue!=v.venue or previous.scope!=v.scope):
        raise Unavailable("BAD_VIEW")
    notices=[]
    def add(level,key,asset=None):
        x=dict(level=level,code=key,asset=asset)
        if x not in notices:
            notices.append(x)

    if gap:
        add(2,"PRIOR_READ_GAP")
    if span>5000:
        add(2,"SNAPSHOT_SKEW")
    for key in sorted(v.flags):
        danger=key in ("PM_AT_OR_BELOW_120","PM_NEGATIVE_BALANCE") or key.startswith("PM_STATE_")
        add(3 if danger else 2,key)
    health={}
    for k,m in v.margins.items():
        use=m["mm_usage"]
        if m["at_or_over"] or (use is not None and use>=.8):
            add(3,"HIGH_MM_USAGE",k)
        elif use is not None and use>=.5:
            add(2,"MM_USAGE_WATCH",k)
        elif use is None and (m["required"] is None or m["required"]>0) and v.contracts:
            add(1,"MM_DATA_UNKNOWN",k)
        if m["available"] is not None and m["available"]<=0 and (m["required"] or 0)>0:
            add(2,"NO_FREE_MARGIN",k)
        health[k]=dict(m) if details else {z:m[z] for z in ("mm_usage","reported_coverage","at_or_over")}
    positions={}
    for k,p in sorted(v.contracts.items()):
        side=p["side"]
        dist=((p["liq"]/p["mark"]-1)*(1 if side=="short" else -1)) if p["liq"] is not None else None
        if dist is None:
            add(1,"LIQUIDATION_PRICE_UNKNOWN",k)
        elif dist<=.25:
            add(3 if dist<=.10 else 2,"LIQUIDATION_NEAR",k)
        elif side=="short" and dist<=1.:
            add(2,"TWO_FOLD_REACHES_REPORTED_LIQ",k)
        if p["adl"] is None:
            add(1,"ADL_UNKNOWN",k)
        elif p["adl"]>=p["adl_top"]-1:
            add(3 if p["adl"]>=p["adl_top"] else 2,"ADL_PRIORITY",k)
        if p["coverage"] is not None and p["coverage"]<=2.:
            add(3 if p["coverage"]<=1.25 else 2,"LOW_COVERAGE",k)
        if p["venue_state"] in ("LIQ","ADL"):
            add(3,"VENUE_"+p["venue_state"],k)
        elif p["venue_state"]!="NORMAL":
            add(2,"VENUE_"+p["venue_state"],k)
        if p["mode"]=="unknown":
            add(1,"POSITION_MODE_UNKNOWN",k)
        short=side=="short"
        mark_change=None
        if previous:
            prior=previous.contracts.get(k)
            if prior and prior["mark"]>0 and short:
                mark_change=p["mark"]/prior["mark"]-1
                if mark_change>=.05-1.e-12:
                    add(3 if mark_change>=.10-1.e-12 else 2,"ADVERSE_MOVE_SINCE_READ",k)
            if prior and p["quantity"]<prior["quantity"] and short:
                add(3,"SHORT_SHRANK_CHECK_BOTH_LEGS",k)
            if prior and prior["adl"] is not None and p["adl"] is not None and p["adl"]>prior["adl"]:
                add(2,"ADL_RISING",k)
            if not prior:
                add(2,"POSITION_APPEARED",k)
        shown=dict(p) if details else {n:p[n] for n in ("kind","mode","adl","adl_top","venue_state","coverage","short_debit_cap","interval_min")}
        steps=(1.1,1.25,1.5,2.,3.,5.,10.)
        # Counterfactual using the current reported line only, no assumed dynamic cross-margin credit.
        crossed=([x for x in steps if x*p["mark"]>=p["liq"]] if short and dist is not None else None)
        positions[k]=dict(**shown,adverse_fraction_to_reported_liq=dist,mark_change_since_read=mark_change,
                          crossing_mark_multiples=crossed,liquidation_model_verified=False)
        if short and p["kind"]=="linear":
            positions[k]["linear_stress"]=linear_view(p,details)
    if previous:
        for k,p in previous.contracts.items():
            if k not in v.contracts and p["side"]=="short":
                add(3,"SHORT_DISAPPEARED_CHECK_BOTH_LEGS",k)

    coins={token(x) for x in focus}|{x["coin"] for x in v.contracts.values()}
    if previous:
        coins.update(x["coin"] for x in previous.contracts.values())
    entries={}
    for c in sorted(coins):
        wallets=v.holdings.get(c,{})
        positions_here=[x for x in v.contracts.values() if x["coin"]==c]
        shorts=[p for p in positions_here if p["side"]=="short"]
        inv=[p for p in shorts if p["kind"]=="inverse"]
        longs=[p for p in positions_here if p["side"]=="long"]
        required=math.fsum(p["base"] for p in shorts)
        long_units=math.fsum(p["base"] for p in longs)
        numeric=wallets and all(x["amount"] is not None for x in wallets.values())
        debt=any(x["debt"] not in (None,0.) for x in wallets.values())
        if debt:
            add(3,"BORROWED_COIN_REVIEW",c)
        if any(x["locked"] is not None and x["locked"]>0 for x in wallets.values()):
            add(1,"LOCKED_COIN",c)
        if longs:
            add(2,"LONG_DERIVATIVE_PRESENT",c)
        if not numeric:
            add(2 if required else 1,"BALANCE_UNKNOWN",c)
        if any(q["collateral"] is False for q in wallets.values()):
            add(2,"COLLATERAL_SWITCH_OFF",c)
        cash=math.fsum(x["amount"] for x in wallets.values()) if numeric else None
        remainder=cash+long_units-required if cash is not None else None
        gap_fraction=remainder/required if remainder is not None and required else None
        prior_units,issue=(disappearing_spot(previous,c,cash,required,delta_limit)
                           if previous else (0.,None))
        if issue:
            add(3,issue,c)
        uncertain=debt or bool(v.flags.intersection({"UNMAPPED_CONTRACT","UNCONFIRMED_SIZE",
                                                      "TOKEN_MULTIPLIER_REVIEW","UNMAPPED_BALANCE"}))
        exposure=two_legs(cash,long_units,required,prior_units,uncertain)
        if gap_fraction is not None and abs(gap_fraction)>=delta_limit-1.e-12:
            add(3 if abs(gap_fraction)>=.1 else 2,"QUANTITY_MISMATCH",c)
        if v.scope!="SPOT ONLY" and not shorts and cash is not None and cash>0:
            add(3,"SPOT_WITHOUT_OBSERVED_SHORT",c)
        # This is a balance screen, never a grant of margin credit. Cash for a linear spot
        # hedge cannot simultaneously pay the inverse hedge's debit.
        paid_room=cap_test=None
        if inv:
            bucket={"Bybit":"UTA","Binance":"CM","OKX":"TRADING"}.get(v.venue,"LOCAL")
            pocket=wallets.get(bucket)
            if any(p["mode"] in ("isolated","unknown") for p in inv):
                add(2,"VERIFY_ISOLATED_ALLOCATION",c)
            if pocket and pocket["amount"] is not None and cash is not None and not debt and not longs:
                inv_units=math.fsum(p["base"] for p in inv)
                capacity=min(pocket["amount"]-inv_units,cash-required)
                face=math.fsum(p["quantity"] for p in inv)
                paid_room=capacity*min(p["mark"] for p in inv)/face
                cap_test=rate_shock(inv,capacity,low,payments,details)
                if cap_test is None:
                    add(1,"RATE_BOUND_UNKNOWN",c)
                elif cap_test["headroom_over_principal"]<=0:
                    add(2,"PREFUND_SCENARIO_SHORTFALL",c)
                if paid_room<0:
                    add(3,"INVERSE_PRINCIPAL_DEFICIT",c)
                elif paid_room<=budget and not (cap_test and cap_test['only_delivery']):
                    add(2,"INVERSE_RESERVE_THIN",c)
            else:
                add(2,"INVERSE_RESERVE_UNKNOWN",c)
        entries[c]=dict(coin_gap_fraction=gap_fraction,inverse_debit_capacity_proxy=paid_room,
                         directional_shock=exposure,cap_scenario=cap_test,usable_reserve_verified=False,
                         observed_short=bool(shorts),debt_flag=debt,margin_credit=None,
                         after_two_debits_proxy=(paid_room-.02 if paid_room is not None and not
                                                 (cap_test and cap_test['only_delivery']) else None))
        if details:
            entries[c].update(holdings=wallets,observed_coin=cash,short_principal=required,
                              long_principal=long_units,economic_residual=remainder)
    notices.sort(key=lambda x:(-x["level"],x["code"],x["asset"] or ""))
    priority=max((x["level"] for x in notices),default=0)
    return dict(utc=iso(now),venue=v.venue,scope=v.scope,source=origin,
             account_observed=origin in ("GET","PUBLIC_ADDRESS"),origin_authenticated=origin=="GET",
             state="URGENT" if priority==3 else "REVIEW" if priority else "OBSERVATION",
             span_ms=span,principal_gap_limit=delta_limit,prepaid_threshold=budget,priority=priority,
             warnings=notices,margins=health,positions=positions,coins=entries,private_details=details,
             not_atomic=True,entire_account_covered=False,**BOUNDS)


def mirror(raw,now):
    """A small normalized JSON snapshot written locally by an already authorized reader."""
    if set(raw)!={"timestamp_ms","balances","positions","margins"}:
        raise Unavailable("BAD_VIEW")
    t=raw["timestamp_ms"]
    if type(t) is not int or not -2000<=now-t<=20000:
        raise Unavailable("STALE")
    v=View("Local","NORMALIZED_MIRROR")
    v.flags.add("LOCAL_SOURCE_UNVERIFIED")
    for name in ("balances","positions","margins"):
        if not isinstance(raw[name],list) or len(raw[name])>400:
            raise Unavailable("BAD_VIEW")
    for b in raw["balances"]:
        v.balance(token(b["coin"]),"LOCAL",b["wallet"],free=b.get("free"),locked=b.get("locked"),debt=b.get("debt"))
    for p in raw["positions"]:
        if p.get("top") not in (4,5):
            raise Unavailable("BAD_VIEW")
        v.position(p["symbol"],p["coin"],p["kind"],p["side"],p["units"],p["entry"],p["mark"],
                   p.get("liq"),p.get("adl"),p["top"],p["mode"],coverage=p.get("coverage"))
    for i,m in enumerate(raw["margins"]):
        v.margin("LOCAL"+str(i+1),value=m.get("equity"),mm=m.get("required"),usage=m.get("usage"),
                coverage=m.get("coverage"),available=m.get("available"))
    return v
