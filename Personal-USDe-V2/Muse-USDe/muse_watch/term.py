"""Read-only quarterly carry stress screen. Annualized values are conditional scenarios."""
from __future__ import annotations
import argparse
from dataclasses import dataclass,asdict
from math import ceil,floor,isclose
from .config import FROZEN,dumps,ms,iso,positive,number
from .term_data import VENUES,COINS,catalogue,decode,scan,ERRORS,DAY
from .depth_math import walk,convert,bp


@dataclass(frozen=True)
class Limits:
    face:int=100
    bill_pct:float|None=None
    cushion_bp:float=30.
    leg_budget:float|None=None
    slip_bp:float=5.
    extra_pct:float=2.
    spot_bp:float=10.
    future_bp:float=5.5
    fx_bp:float=10.
    delivery_bp:float|None=None
    wire_bp:float=0.

    def __post_init__(self):
        if type(self.face)!=int or not 5<=self.face<=5000:
            raise ValueError("nominal USD 5..5000")
        if self.bill_pct is not None:
            number(self.bill_pct,0.,30.)
        if self.leg_budget is not None:
            positive(self.leg_budget)
        if self.delivery_bp is not None:
            number(self.delivery_bp,0.,100.)
        for x in (self.slip_bp,self.spot_bp,self.future_bp,self.fx_bp,self.wire_bp):
            number(x,0.,200.)
        number(self.cushion_bp,0.,500.)
        number(self.extra_pct,0.,30.)


def flags(spec,m,days):
    reasons=[]
    if any(v is None for v in m["times"].values()):
        reasons.append("MISSING_VENUE_CLOCK")
    if (m["span"]>3000 or m["max_age"]>5000 or m["clock_lead"]>750 or
            m["quote_end"]-m["quote_start"]>5000):
        reasons.append("TIME_MISMATCH")
    if not 14<=days<=210:
        reasons.append("TENOR")
    if spec["spot_grid_assumed"]:
        reasons.append("SPOT_GRID_REVIEW")
    if m["fx"] and max(abs(m["fx"][x][0][0]-1.) for x in ("a","b"))>.003:
        reasons.append("STABLE_PROXY")
    return reasons


def calculate(spec,m,r):
    n=r.face
    now=m["quote_end"]
    days=(spec["expiry"]-now)/DAY
    why=flags(spec,m,days)
    out=dict(venue=spec["venue"],coin=spec["coin"],symbol=spec["contract"],at=iso(now),
             expiry=spec["delivery_utc"],days=days,step_usd=spec["step"],minimum_usd=spec["minimum"],
             face=n,span_ms=m["span"],oldest_ms=m["max_age"],clocks=m["times"],
             max_request_interval_ms=now-m["quote_start"],issues=why,mode="PUBLIC_DATA_GAP",**FROZEN)
    s,d,x=m["spot"],m["future"],m["fx"]
    if n<spec["minimum"] or not isclose(n/spec["step"],round(n/spec["step"]),abs_tol=1e-9,rel_tol=0.):
        out["mode"]="INCOMPATIBLE_FACE"
        why.append("FACE_OFF_GRID")
        return out
    if days<=0:
        why.append("EXPIRED")
        return out
    slip=r.slip_bp/1e4
    sf,ff,xf=r.spot_bp/1e4,r.future_bp/1e4,r.fx_bp/1e4
    df=spec["delivery_fee"] if r.delivery_bp is None else r.delivery_bp/1e4
    offer=walk(d["b"],n,True)
    reverse=walk(d["a"],n,True)
    if not offer or not reverse:
        out["mode"]="INSUFFICIENT_DEPTH"
        why.append("FUTURE_SIZE")
        return out
    f=offer*(1-slip)
    principal=n/f
    desired=principal*(1+ff+r.cushion_bp/1e4)/(1-sf)
    unit=spec["step_coin"]
    q=ceil(desired/unit)*unit
    extra=q*(1-sf)-principal*(1+ff)
    if extra+1e-13<principal*r.cushion_bp/1e4:
        raise ValueError("principal")
    paid=walk(s["a"],q)
    back_coin=n/(reverse*(1+slip))*(1-ff)+extra
    q_back=floor(back_coin/unit)*unit
    back=walk(s["b"],q_back) if q_back>0 else None
    if not paid or not back:
        out["mode"]="INSUFFICIENT_DEPTH"
        why.append("SPOT_SIZE")
        return out
    if min(q,q_back)<spec["min_coin"] or min(paid*q,back*q_back)<spec["min_spot_value"]:
        why.append("SPOT_MIN")
    quote_cost=paid*q*(1+slip)
    flat=back*q_back*(1-sf)*(1-slip)
    mid=(x["b"][0][0]+x["a"][0][0])*.5 if x else 1.
    cash=convert(x["b"],quote_cost/((1-xf)*(1-slip))) if x else quote_cost
    def back_to_usdc(quote):
        if not x:
            return quote
        total=convert(x["a"],quote/(1+slip))
        return total*(1-xf) if total else None
    exit_now=back_to_usdc(flat)
    if not cash or not exit_now:
        out["mode"]="INSUFFICIENT_DEPTH"
        why.append("CONVERSION_SIZE")
        return out
    wire=cash*r.wire_bp/1e4
    offset=bp(paid/mid,m["index"])
    diff=bp(offer,m["mark"])
    if abs(offset)>100 or abs(diff)>100:
        why.append("REFERENCE_DIVERGENCE")
    if bp(d["a"][0][0],d["b"][0][0])>100 or bp(s["a"][0][0],s["b"][0][0])>25:
        why.append("WIDE_QUOTES")
    if r.leg_budget is not None and cash>r.leg_budget:
        why.append("SINGLE_LEG_BUDGET")
    if r.bill_pct is None:
        why.append("BILL_UNKNOWN")
    if spec["step_coin"]/principal>.01 or extra/principal>.02:
        why.append("DIRECTIONAL_DUST")
    # Reference D = current index to control lot values, not a prediction. Charge
    # the current bid/ask haircut, ignore positive reserve and one whole lot.
    quote_haircut=s["b"][0][0]/s["a"][0][0]
    def receipt(adverse):
        ref=m["index"]
        coin=n/ref*(1-df)
        sell=max(0.,coin-unit)
        expected=ref*mid*(1-adverse)*quote_haircut
        if sell<spec["min_coin"] or sell*expected<spec["min_spot_value"]:
            return None
        return back_to_usdc(sell*expected*(1-sf)*(1-slip))
    payouts=[receipt(u) for u in (0.,.005,.02,.10)]
    if any(v is None for v in payouts):
        out["mode"]="INSUFFICIENT_DEPTH"
        why.append("EXIT_SIZE_ASSUMPTION")
        return out
    pnl=[v-cash-wire for v in payouts]
    need=None if r.bill_pct is None else cash*(r.bill_pct+r.extra_pct)/100*days/365
    room=None
    if need is not None:
        if pnl[0]<=need:
            why.append("BILL_PLUS_PREMIUM")
        if pnl[1]<=need:
            why.append("EXIT_STRESS_50BP")
        # Solve the shortfall, including depth-dependent conversion at each point.
        if pnl[0]>=need:
            lo,hi=0.,.1
            for _ in range(25):
                gap=(lo+hi)/2
                amount=receipt(gap)
                if amount is not None and amount>=cash+wire+need:
                    lo=gap
                else:
                    hi=gap
            room=lo*1e4
    out.update(mode="OBSERVE" if why else "MANUAL_REVIEW",delivery_fee=df,
               delivery_source=spec["delivery_source"] if r.delivery_bp is None else "override",
               spot_quote="USDT" if x else "USDC",spot_step=unit,price_index=m["index"],mark=m["mark"],
               spot_paid_quote=quote_cost,spot_average=paid,contract_bid=offer,contract_ask=reverse,
               entry_gross_bp=bp(offer*mid,paid),gross_simple_pct=bp(offer*mid,paid)*3.65/days,offer_mark_bp=diff,spot_index_bp=offset,
               coin_principal=principal,initial_extra_coin=extra,coin_excess_bp=extra/principal*1e4,
               full_single_leg_usdc=cash,withdrawal_assumption_usdc=wire,
               both_close_net_usdc=exit_now-cash-wire,net_flat_usdc=pnl[0],
               net_exit_50_usdc=pnl[1],net_exit_200_usdc=pnl[2],net_exit_1000_usdc=pnl[3],
               simple_apr_pct=100*pnl[0]/cash*365/days,need_usdc=need,
               excess_50_usdc=None if need is None else pnl[1]-need,
               tolerance_to_1000_bp=room)
    if any(reason in why for reason in ("MISSING_VENUE_CLOCK","TIME_MISMATCH")):
        out["mode"]="CLOCK_UNVERIFIED"
    return out


def report(v,coins,packets,cfg,online=False):
    def gap(symbol,note,pages=None):
        failed={k:x["failure"] for k,x in (pages or {}).items() if "failure" in x}
        return dict(venue=v,symbol=symbol,mode="PUBLIC_DATA_GAP",issues=[note],sources=failed,**FROZEN)
    it=iter(packets)
    first=next(it,None)
    try:
        if not first or first["kind"]!="DIRECTORY" or v!=first["venue"] or tuple(coins)!=tuple(first["coins"]):
            raise ValueError("bad directory")
        specs=catalogue(v,coins,first["pages"])
    except ERRORS:
        yield gap(None,"DIRECTORY_UNVERIFIED",first.get("pages") if isinstance(first,dict) else None)
        return
    for c in coins:
        if not any(x["coin"]==c for x in specs):
            yield gap(c,"NO_QUALIFYING_DATE")
    for spec in specs:
        sym=spec["contract"]
        page=next(it,None)
        if not page:
            yield gap(sym,"UNAVAILABLE")
            continue
        try:
            if page["venue"]!=v or page["contract"]!=sym or page["kind"]!="BOOKS":
                raise ValueError("quote identity")
            data=decode(spec,page["pages"])
            row=calculate(spec,data,cfg)
            if online and not -750<=ms()-data["quote_end"]<=5000:
                row["mode"]="PUBLIC_DATA_GAP"
                row["issues"].append("LOCAL_STALENESS")
        except ERRORS:
            row=gap(sym,"BOOKS_UNVERIFIED",page.get("pages") if isinstance(page,dict) else None)
        yield row
    if next(it,None) is not None:
        yield gap(None,"EXTRA_MARKETS")


def sample(cfg):
    t=ms()
    e=t+90*DAY
    def levels(b,a):
        return dict(a=[(a,1e6)],b=[(b,1e6)],t=t)
    spec=dict(venue="EXAMPLE",coin="BTC",contract="SYNTHETIC",expiry=e,
              delivery_utc=iso(e),step=1.,minimum=1.,delivery_fee=.0005,delivery_source="assumption",
              step_coin=.000001,min_coin=.000001,min_spot_value=5.,spot_grid_assumed=False)
    grid=dict(spot=levels(99.99,100.),future=levels(104.,104.01),fx=levels(.9999,1.0001),
              quote_start=t-100,quote_end=t,mark=104.,index=100.,
              span=0,max_age=0,clock_lead=0,times={k:t for k in ("future","spot","fx","mark","index")})
    return dict(synthetic=True,**calculate(spec,grid,cfg))


def main():
    p=argparse.ArgumentParser(description="One public, read-only pass. Report per-venue quarters separately.")
    p.add_argument("--demo",action="store_true")
    p.add_argument("--venues",nargs="+",choices=VENUES,default=VENUES)
    p.add_argument("--coins",nargs="+",choices=COINS,default=COINS)
    p.add_argument("--face",type=int,default=100)
    p.add_argument("--bill-pct",type=float,help="annual opportunity cost in percent, not a fraction")
    p.add_argument("--leg-budget",type=float,help="cap full hypothetical spot cost, USDC")
    for k in ("cushion_bp","slip_bp","extra_pct","spot_bp","future_bp","fx_bp","delivery_bp","wire_bp"):
        p.add_argument("--"+k.replace("_","-"),type=float,default=getattr(Limits(),k))
    a=p.parse_args()
    if len(a.coins)!=len(set(a.coins)) or len(a.venues)!=len(set(a.venues)):
        p.error("duplicate markets")
    try:
        cfg=Limits(**{k:getattr(a,k) for k in asdict(Limits())})
    except (ValueError,TypeError):
        p.error("budgets, fees or percentages out of range")
    if a.demo:
        print(dumps(sample(cfg)))
        return 0
    print(dumps(dict(phase="START",utc=iso(ms()),assumptions=asdict(cfg),
                     coins=a.coins,venues=a.venues,**FROZEN)),flush=True)
    errors=0
    n=0
    for v in a.venues:
        for row in report(v,a.coins,scan(v,a.coins),cfg,online=True):
            print(dumps(row),flush=True)
            errors+=row["mode"]=="PUBLIC_DATA_GAP"
            n+=1
    print(dumps(dict(phase="END",utc=iso(ms()),reports=n,read_errors=errors,**FROZEN)),flush=True)
    return 2 if errors or not n else 0


if __name__=="__main__":
    raise SystemExit(main())
