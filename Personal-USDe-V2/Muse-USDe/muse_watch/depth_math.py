"""Research-only inverse book arithmetic. USD face, spot in USDT, FX via USDC.

This module never accesses accounts or prepares order requests. All examples use
fixed illustrative taker costs. A visible quote is never a confirmed fill.
"""
from __future__ import annotations
from dataclasses import dataclass
from .config import number,positive
from .feed import stamp

SYMBOLS=tuple("AAVE ADA AVAX BCH BTC DOGE DOT ETH HYPE LINK LTC MNT NEAR SOL SUI UNI XLM XRP".split())
FEE=.001
DERIV=.00055
PAD=.03


class LossOfBook(ValueError):
    pass


def integer(x):
    if type(x) is not int or x<0:
        raise LossOfBook("sequence")
    return x


class Depth:
    def __init__(self,symbol):
        self.s=symbol
        self.b={}
        self.a={}
        self.u=self.seq=self.ts=self.cts=None

    def add(self,row,t):
        x=row["data"]
        ts=stamp(row["ts"])
        cts=stamp(row["cts"]) if row.get("cts") is not None else None
        if x["s"]!=self.s or ts>t+1500 or (cts and cts>t+1500):
            raise LossOfBook("stream clock or symbol")
        u=integer(x["u"])
        seq=integer(x["seq"])
        if self.ts is not None and ts<self.ts:
            raise LossOfBook("reversed timestamp")
        if row["type"]=="snapshot":
            b,a={},{}
        elif row["type"]=="delta" and self.u is not None and u==self.u+1 and seq>=self.seq:
            b,a=self.b.copy(),self.a.copy()
        else:
            raise LossOfBook("no continuous book")
        for name,d in (("a",a),("b",b)):
            levels=x[name]
            if not isinstance(levels,list) or len(levels)>1000:
                raise LossOfBook("level count")
            for p,q in levels:
                p,q=positive(p),number(q,0.)
                if q==0:
                    d.pop(p,None)
                else:
                    d[p]=q
        if len(a)>500 or len(b)>500 or (b and a and max(b)>=min(a)):
            raise LossOfBook("inconsistent levels")
        self.b,self.a=b,a
        self.u,self.seq,self.ts,self.cts=u,seq,ts,cts

    def view(self,t):
        if not self.b or not self.a:
            return None
        return dict(b=sorted(self.b.items(),reverse=True)[:12],a=sorted(self.a.items())[:12],
                    at=min(self.ts,self.cts or self.ts),ts=self.ts,engine=self.cts is not None,
                    age_ms=t-min(self.ts,self.cts or self.ts))


@dataclass(frozen=True)
class Assumptions:
    face:int=100
    slip_bp:float=5.
    edge_bp:float=65.
    loss_limit:float|None=None

    def __post_init__(self):
        if type(self.face)!=int or not 5<=self.face<=5000:
            raise ValueError("illustrative USD face 5..5000")
        number(self.slip_bp,0.,100.)
        number(self.edge_bp,30.,500.)
        if self.loss_limit is not None:
            positive(self.loss_limit)


def walk(levels,qty,inverse=False):
    positive(qty)
    total=0.
    left=qty
    for p,q in levels:
        used=min(left,positive(q))
        total+=used/positive(p) if inverse else used*positive(p)
        left-=used
        if left<=qty*1.e-12:
            return qty/total if inverse else total/qty
    return None


def convert(levels,quote):
    positive(quote)
    total=0.
    left=quote
    for p,q in levels:
        used=min(left,positive(p)*positive(q))
        total+=used/p
        left-=used
        if left<=quote*1e-12:
            return total
    return None


def bp(new,old):
    return (new/positive(old)-1)*1e4


def calculate(s,f,fx,mark,when,r):
    """The funding estimate and any hoped-for convergence are excluded from cash now."""
    missing=[n for x,n in ((s,"SPOT"),(f,"INVERSE"),(fx,"FX"),(mark,"MARK")) if not x]
    if missing:
        return dict(stage="UNVERIFIED",issues=["MISSING_"+x for x in missing])
    source={"SPOT":s,"INVERSE":f,"FX":fx,"MARK":mark}
    ages={k:when-x["at"] for k,x in source.items()}
    skew=max(ages.values())-min(ages.values())
    timing=dict(ages_ms=ages,skew_ms=skew,engine_clocks=all(x["engine"] for x in (s,f,fx)))
    invalid=["TIMING_"+k for k,v in ages.items() if v>5000 or v< -750]
    if skew>3000:
        invalid.append("CLOCK_SKEW")
    if invalid:
        return dict(stage="UNVERIFIED",issues=invalid,**timing)
    size=r.face
    slip=r.slip_bp/1e4
    short=walk(f["b"],size,True)
    back=walk(f["a"],size,True)
    if not short or not back:
        return dict(stage="UNVERIFIED",issues=["INVERSE_DEPTH"],**timing)
    principal=size/(short*(1-slip))
    take=principal*(1+PAD+DERIV)/(1-FEE)
    released=size/(back*(1+slip))*(1-DERIV)+PAD*principal
    ask,bid=walk(s["a"],take),walk(s["b"],released)
    if not ask or not bid:
        return dict(stage="UNVERIFIED",issues=["SPOT_DEPTH"],**timing)
    cost=take*ask*(1+slip)
    recovery=bid*released*(1-FEE)*(1-slip)
    equivalent=convert(fx["b"],cost/((1-FEE)*(1-slip)))
    converted=convert(fx["a"],recovery/(1+slip))
    if not equivalent or not converted:
        return dict(stage="UNVERIFIED",issues=["FX_DEPTH"],**timing)
    fx_bid=cost/((1-FEE)*(1-slip)*equivalent)
    fx_round_bp=bp(converted*(1-FEE),equivalent)
    in_bp=bp(short,ask)
    after_fx=bp(short*fx_bid,ask)
    future_width=bp(f["a"][0][0],f["b"][0][0])
    spot_width=bp(s["a"][0][0],s["b"][0][0])
    direct=bp(recovery,cost)
    distance=bp(mark["mark"],mark["index"])
    ref=bp(ask/fx_bid,mark["index"])
    remaining=(mark["next"]-when)/1e3
    # A flat-basis scenario is an illustration, not a forecast or a held position.
    # Keep spot exit bid and hypothetical future buyback fixed at the spot reference.
    flat=bid*(1-FEE)*(1-slip)*(size/(bid/fx_bid*(1+slip))*(1-DERIV)+PAD*principal)
    flat_fx=convert(fx["a"],flat/(1+slip))
    flags=[]
    for check,reason in (
          (not timing["engine_clocks"],"MISSING_ENGINE_TIME"),
          (abs(fx_bid-1)>.003 or abs(fx["a"][0][0]-1)>.003,"USD_PROXY"),
          (future_width>100 or spot_width>25,"WIDE_BOOK"),
          (abs(distance)>100 or abs(ref)>100,"INDEX_BASIS"),
          (remaining<=120,"SETTLEMENT_CLOCK"),
          (mark["rate"]<-.001,"NEGATIVE_ESTIMATE"),
          (r.loss_limit is not None and cost>r.loss_limit,"FULL_SINGLE_LEG_NOTIONAL"),
          (min(in_bp,after_fx)<r.edge_bp,"THIN_EDGE"),
          (not flat_fx or bp(flat_fx*(1-FEE),equivalent)<10,"FLAT_EXIT_INADEQUATE")):
        if check:
            flags.append(reason)
    return dict(stage="OBSERVE" if flags else "CHECK_AGAIN",issues=flags,**timing,
                entry_bp=in_bp,entry_fx_bp=after_fx,spot_width_bp=spot_width,inverse_width_bp=future_width,
                round_trip_bp=direct,round_fx_bp=fx_round_bp,flat_usdt_scenario_bp=bp(flat,cost),spot_paid_usdt=cost,fx_paid_usdc=equivalent,
                flat_fx_scenario_bp=None if not flat_fx else bp(flat_fx*(1-FEE),equivalent),
                spot_minus30_loss_before_exit_cost=cost*.30,unhedged_cost_at_risk=cost,
                mark_index_bp=distance,spot_index_bp=ref,estimated_rate=mark["rate"],
                to_reported_funding_s=remaining)
