"""Collateral accounting for research. No orders and no estimates of forced execution prices.

USD exposure is normalized by entry notional. An inverse contract instead posts the
underlying: multiplying normalized coin equity by the stressed mark gives coverage.
Both the native equity and the spot valuation must be checked. See R01-R04, R12, R17.
"""
from dataclasses import dataclass
from math import isfinite
from typing import Sequence


def value(x, *, lo=0.0, hi=None, strict=False):
    if isinstance(x,bool) or x is None:
        raise ValueError("missing or invalid numeric input")
    x=float(x)
    if not isfinite(x) or x<lo or (strict and x==lo) or (hi is not None and x>hi):
        raise ValueError("invalid risk input")
    return x


def pos(x):
    return value(x,strict=True)


def fraction(x):
    return value(x,hi=1)


@dataclass(frozen=True)
class Tier:
    cap: float
    maintenance: float
    deduction: float=0.0

    def __post_init__(self):
        pos(self.cap)
        if not 0<pos(self.maintenance)<1:
            raise ValueError("invalid maintenance rate")
        value(self.deduction)


def tiers(rows: Sequence[dict]):
    table=sorted((Tier(pos(r["riskLimitValue"]),pos(r["maintenanceMargin"]),
                       value(r.get("mmDeduction") or 0)) for r in rows),key=lambda t:t.cap)
    if not table or any(a.cap>=b.cap or a.maintenance>b.maintenance for a,b in zip(table,table[1:])):
        raise ValueError("missing, duplicate or decreasing risk tier")
    return tuple(table)


def tier_at(table,exposure):
    units=pos(exposure)
    return next((t for t in table if units<=t.cap),None)


def bybit_isolated_short(kind,entry,size,leverage,tier,extra=0,taker=.00055):
    """Algebraic reference for ONE fixed tier, before funding/debits (R01).
    Returned None means no positive finite root of this equation. Tier applicability,
    account type, funding and the exchange's actual margin engine need separate checks.
    Size is base for linear or USD face for inverse. Extra is in collateral currency.
    """
    e,q,lev,add,fee=pos(entry),pos(size),value(leverage,lo=1),value(extra),value(taker,hi=.1)
    m,d=tier.maintenance,tier.deduction
    if kind=="linear":
        return (e*q*(1+1/lev)+add/(1+fee)+d)/(q*(1+m))
    if kind=="inverse":
        denom=q/e*(1-1/lev)-add/(1-fee)-d
        return q*(1-m)/denom if denom>0 else None
    raise ValueError("unknown contract")


def consistent_reference(kind,entry,size,leverage,table,extra=0,taker=.00055):
    """Search all applicable tiers, never extrapolate a bracket past its cap."""
    if not table:
        return dict(state="MISSING_TABLE",price=None)
    previous=0
    for i,tier in enumerate(table):
        x=bybit_isolated_short(kind,entry,size,leverage,tier,extra,taker)
        if x is not None:
            qty=pos(size)*x if kind=="linear" else pos(size)/x
            if previous<qty<=tier.cap:
                return dict(state="FIXED_TIER_REFERENCE",price=x,level=i+1)
        previous=tier.cap
    state="NO_FINITE_ROOT_IN_IDEAL_MODEL" if (kind=="inverse" and
           bybit_isolated_short(kind,entry,size,leverage,table[0],extra,taker) is None) else "UNRESOLVED_TIER"
    return dict(state=state,price=None)


@dataclass(frozen=True)
class Credit:
    """Hypothetical credit flags only; this project never establishes private entitlement."""
    same_bucket: bool=False
    enabled: bool=False
    independently_verified: bool=False

    def admit(self,v):
        x=fraction(v)
        return x if (self.same_bucket is True and self.enabled is True
                     and self.independently_verified is True) else 0.0


@dataclass(frozen=True)
class Shock:
    mark: float
    spot: float
    mm: float=.03
    coverage: float=2.
    close: float=.015

    def __post_init__(self):
        pos(self.mark)
        value(self.spot)
        value(self.mm,strict=True,hi=1.)
        value(self.coverage,lo=1.)
        value(self.close,hi=1.)


def summarize(equity,mm,close,k):
    head=equity-mm-close
    extra=equity-k*mm-close
    return dict(equity=equity,maintenance=mm,close_budget=close,
                headroom=head,buffer_surplus=extra,above_floor=head>0,above_buffer=extra>0)


def linear(shock,posted,stable=.97,debit=.01,collateral=0,credit=Credit(),
           strike=None,option_index=None,option_credit=0,option_proof=Credit()):
    """Normalized margin equity of a linear short.
    Mark and spot are stressed prices divided by the *entry future* price.
    Stable is an independent haircut of posted collateral versus the margin unit,
    not automatically a second discount when both are the same stablecoin.
    """
    x=shock.mark
    h=credit.admit(collateral)
    p=option_proof.admit(option_credit)
    carry=value(debit)
    option=0.
    if strike is not None:
        option=p*max(0.,value(option_index)-pos(strike))
    elif p:
        raise ValueError("missing option terms")
    outside=value(posted)*fraction(stable)+1-carry+h*shock.spot+option
    out=summarize(outside-x,shock.mm*x,shock.close*x,shock.coverage)
    out.update(spot_credit=h*shock.spot,call_credit=option,
               required_posted=max(0.,x*(1+shock.coverage*shock.mm+shock.close)
                                   -1+carry-h*shock.spot-option)/stable if stable else None)
    return out


def linear_boundary(posted,mm=.03,coverage=2.,close=.015,stable=.97,debit=.01,
                    spot_per_mark=0.,collateral=0.,credit=Credit()):
    """Stress boundary if S/M stays fixed. No option or tier changes in this closed form."""
    denominator=1+value(coverage,lo=1.)*fraction(mm)+fraction(close)-credit.admit(collateral)*value(spot_per_mark)
    numerator=1+fraction(stable)*value(posted)-value(debit)
    if numerator<=0:
        return 0.
    return numerator/denominator if denominator>0 else None


def inverse(shock,posted=1.,coin_debit=0.,recognized=1.):
    """One USD of face, coin quantities scaled by 1/entry.
    A short's realized/unrealized coin PnL is (1/M - 1/E).
    The reserve and all prior net debits use the original 1/E unit, not 1/M.
    """
    x=shock.mark
    delta=value(posted)*fraction(recognized)-1-value(coin_debit)
    native=1/x+delta
    out=summarize(native,shock.mm/x,shock.close/x,shock.coverage)
    out.update(remaining_delta=delta,mark_value=native*x,spot_value=native*shock.spot,
               min_posted=(1+coin_debit-(1-shock.mm*shock.coverage-shock.close)/x)/recognized
                            if recognized else None)
    if out["min_posted"] is not None:
        out["min_posted"]=max(0.,out["min_posted"])
    return out


def inverse_boundary(posted=1.,coin_debit=0.,recognized=1.,mm=.03,coverage=2.,close=.015):
    """First upper stress boundary for constant MM. None is not a guarantee."""
    shortfall=1+value(coin_debit)-value(posted)*fraction(recognized)
    excess=1-fraction(mm)*value(coverage,lo=1)-fraction(close)
    if excess<=0:
        return 0.
    return excess/shortfall if shortfall>0 else None


def funding_cash(kind,quantity,mark,rate):
    """Positive returned for the short. USD amount for linear, native coin for inverse."""
    q,m,r=pos(quantity),pos(mark),value(rate,lo=-1,hi=1)
    if kind=="inverse":
        return q/m*r
    if kind=="linear":
        return q*m*r
    raise ValueError("unknown contract")


def cash_fraction(required_margin,spot_cost=1.,premium=0.,entry_cost=.00155,reserve=.10):
    """Upper bound on face / TOTAL wealth. Strict limit requires a positive extra buffer."""
    return (1-fraction(reserve))/(value(required_margin)+pos(spot_cost)+value(premium)+value(entry_cost))


def inverse_path(face,entry,posted_coin,steps,table,coverage=2.,close=.015,
                 initial_cost_coin=0.,reserve_floor=None,recognize_receipts=False):
    """Independent solvency path. Unknown fee receipt cannot rescue the position.
    Steps in strict chronological order contain mark, spot and a signed funding event.
    No sale or emergency transfer is assumed. Stop at the first deficient checkpoint.
    """
    f,e=pos(face),pos(entry)
    q=f/e
    native=pos(posted_coin)-value(initial_cost_coin)
    cash=0.
    out=[]
    prev=None
    for t,mark,spot,rate in steps:
        t=value(t)
        if prev is not None and t<=prev:
            raise ValueError("unordered timestamps")
        prev=t
        m=pos(mark)
        fund=funding_cash("inverse",f,m,rate)
        cash+=fund
        if fund<0 or recognize_receipts is True:
            native+=fund
        level=tier_at(table,f/m)
        if not level:
            return dict(state="TIER_UNKNOWN",time=t,path=out)
        sh=Shock(m/e,value(spot)/e,level.maintenance,coverage,close)
        result=inverse(sh,posted=max(0.,native/q),coin_debit=max(0.,-native/q))
        out.append(dict(t=t,mark=m,available_coin=native,rate=rate,receipts_coin=cash,
                        floor_coin=q*result["headroom"],buffer_coin=q*result["buffer_surplus"],
                        wallet_value_at_spot=q*e*result["spot_value"]))
        if not result["above_floor"]:
            return dict(state="STRESS_FLOOR_BREACH",time=t,path=out)
        if not result["above_buffer"]:
            return dict(state="BUFFER_BREACH",time=t,path=out)
        if reserve_floor is not None and native/q<1+value(reserve_floor):
            return dict(state="COIN_RESERVE_LOW",time=t,path=out)
    return dict(state="GRID_ONLY" if out else "NO_DATA",path=out)


def evidence():
    grid=[]
    for mark in (.01,.25,1.,1.5,2.2,3.6,5.,10.,20.,100.):
        sh=Shock(mark,mark)
        loss=linear(sh,1.)
        inv=inverse(sh,1.)
        fee=inverse(sh,1.,.01)
        grid.append(dict(mark=mark,required=loss["required_posted"],budget=cash_fraction(loss["required_posted"]),
                         linear=loss["buffer_surplus"],inverse=inv["buffer_surplus"]*mark,
                         inverse_after_loss=fee["buffer_surplus"]*mark))
    legs=[]
    sh=Shock(5.,1.05)
    for known in (False,True):
        c=Credit(known,known,known)
        for k in (1.05,5.):
            x=linear(sh,.5,collateral=.9,credit=c,strike=1.3,
                     option_index=k,option_credit=.9,option_proof=c)
            legs.append(dict(hypothetical=known,index=k,**x))
    return dict(grid=grid,options=legs,mark_only_5x=inverse(sh),
                linear_boundary=linear_boundary(1.),inverse_boundary=inverse_boundary(),
                damaged_inverse=inverse_boundary(1.,.01),
                down_then_squeeze=inverse_boundary(1.,.01/.05))
