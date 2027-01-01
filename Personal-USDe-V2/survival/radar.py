"""A read-only same-coin collateral desk. It has no account, position or trading endpoints.

A gate can only reject or describe a research scenario; no private margin relief is inferred.
"""
from __future__ import annotations
import asyncio
from dataclasses import dataclass
from decimal import Decimal as D
from .common import CAPTURE, DAY, HOUR, utc, day, read, atlas, artifact, export_csv, num
from .collect_history import History, load_range
from .collect_books import inverse as book_pair
from .collect_notices import fetch as fetch_titles, select
from .margin import (inverse, inverse_boundary, Shock, pos, value, fraction, tiers, tier_at)
from .depth import inverse_quote, veto
from lab.pricing import time_flags
from lab.public import asset, now
from lab.instruments import by_leg


@dataclass(frozen=True)
class Rules:
    capital: float=5000.
    venue_fraction: float=.20
    hurdle: float=.02
    reserve: float=.10
    down: float=.05
    jump: float=20.
    mm: float=.05
    close: float=.015
    debit_events: int=1
    slip: float=.001
    horizon: int=28
    bill: float|None=None
    prefund: bool=False
    extra_budget: float=.005

    def __post_init__(self):
        value(self.capital,strict=True,hi=1.e8)
        value(self.venue_fraction,strict=True,hi=1.)
        value(self.reserve,lo=.01,hi=.9)
        value(self.hurdle,hi=1.)
        value(self.jump,lo=1,hi=10000)
        value(self.down,strict=True,hi=1)
        value(self.mm,strict=True,hi=.4)
        value(self.close,hi=.5)
        if 2*self.mm+self.close>=1:
            raise ValueError("impossible stress coverage")
        if type(self.debit_events)!=int or not 1<=self.debit_events<=24:
            raise ValueError("invalid event count")
        if type(self.horizon)!=int or not 1<=self.horizon<=91:
            raise ValueError("invalid horizon")
        value(self.slip,hi=.5)
        if type(self.prefund)!=bool:
            raise ValueError('invalid sizing switch')
        value(self.extra_budget,strict=True,hi=1.)
        if self.bill is not None:
            value(self.bill,hi=1.)

    @property
    def budget(self):
        return self.capital*self.venue_fraction


def valid_product(row):
    code=asset(row["baseCoin"])
    sym=asset(row["symbol"])
    typ=row["contractType"]
    stamp=int(row.get("deliveryTime") or 0)
    if (row["status"]!="Trading" or row["quoteCoin"]!="USD" or row["settleCoin"]!=code
        or row.get("isPreListing") or row.get("underlyingTicker")
        or pos(row["leverageFilter"]["minLeverage"])>1):
        return False
    if typ=="InversePerpetual":
        return sym==code+"USD" and stamp==0 and int(row["fundingInterval"])>0
    if typ=="InverseFutures":
        return sym.startswith(code+"USD") and sym!=code+"USD" and stamp>0
    return False


def funding_window(rows,until,interval=None):
    """Complete previous 28 UTC days; keep 00:00 at 'until' out of the sample."""
    start=until-28*DAY
    by_day=[0.]*28
    seen=[]
    for t,rate,*_ in rows:
        if start<=t<until:
            if t%HOUR or (seen and t<=seen[-1]):
                raise ValueError("funding ordering")
            by_day[(t-start)//DAY]+=value(rate,lo=-1.,hi=1.)
            seen.append(t)
    if (until%DAY or not seen or seen[0]!=start or
        any(y-x>8*HOUR for x,y in zip(seen,seen[1:]+[until]))):
        raise ValueError("incomplete funding window")
    if interval is not None:
        step=int(interval)*60000
        if not 0<step<=8*HOUR or any(y-x!=step for x,y in zip(seen,seen[1:]+[until])):
            raise ValueError("payment cadence changed or incomplete")
    r7=sum(by_day[-7:])/7
    r28=sum(by_day)/28
    return dict(receipts=len(seen),last_payment=utc(seen[-1]),carry_7d_per_day=r7,
                carry_28d_per_day=r28,carry_estimate_per_day=min(r7,r28,.0008),
                negative_days=sum(x<0 for x in by_day),worst_day=min(by_day))


def bill_rate(asof,cfg):
    if cfg.bill is not None:
        return cfg.bill,"USER_SCENARIO"
    raw=read(CAPTURE/"macro"/"t_bill.json.gz")["rows"]
    for i in range(1,9):
        t=day(asof-i*DAY)
        if t in raw and num(raw[t]) is not None:
            return value(raw[t],hi=100.)/100,t
    return None,"STALE_BILL"


def debit_stress(quote,table,cap,cfg):
    """Uses coin quantities. Both the fall and the subsequent mark jump are checked."""
    needed=pos(quote["base"])
    posted=pos(quote["posted"])/needed
    loss=fraction(cap)*cfg.debit_events/cfg.down
    flags=[]
    grid=[]
    for ratio,paid in ((1.,0.),(cfg.down,loss),(cfg.jump,0.),(cfg.jump,loss)):
        level=tier_at(table,needed/ratio)
        if level is None:
            flags.append("UNKNOWN_TIER")
            grid.append(dict(mark=ratio,debit=paid,state="UNKNOWN_TIER"))
            continue
        mm=max(level.maintenance,cfg.mm)
        sh=Shock(mark=ratio,spot=ratio,mm=mm,close=cfg.close)
        s=inverse(sh,posted,paid)
        state="ABOVE_BUFFER" if s["above_buffer"] else ("FLOOR_BREACH" if not s["above_floor"] else "BUFFER_BREACH")
        if state!="ABOVE_BUFFER":
            flags.append(state)
        grid.append(dict(mark=ratio,debit=paid,state=state,mm=mm,
                         tier_cap_coin=level.cap,above_required=s["buffer_surplus"]*ratio,
                         required_coin=s["min_posted"]*needed))
    last=grid[-1]
    known=all("required_coin" in z for z in grid)
    add=max(0.,max(z["required_coin"] for z in grid)-quote["posted"]) if known else None
    boundary=inverse_boundary(posted,loss,mm=last["mm"],close=cfg.close) if known else None
    return dict(mark_low=cfg.down,mark_rebound=cfg.jump,cap_per_event=cap,
                debit_events=cfg.debit_events,coin_loss_per_base=loss,
                minimum_extra_coin=add,buffer_price_multiple=boundary,
                residual_ratio=posted-1-loss,path=grid,blockers=sorted(set(flags)))


def validate_levels(sym,raw):
    if not raw or any(row["symbol"]!=sym for row in raw):
        raise ValueError("invalid risk table")
    return tiers(raw)


def clock_veto(pair,asof,snapshot,online,dated=False):
    flags=time_flags(pair,asof)
    if not snapshot:
        return flags+["MARK_UNAVAILABLE"]
    m=snapshot["stamp"]
    if abs(m-max(pair[k]["ts"] for k in ("spot","perp")))>(1500 if online else 60000):
        flags.append("MARK_CLOCK")
    if asof-m>2000 or m-asof>1000:
        flags.append("MARK_NOT_CONTEMPORANEOUS")
    if abs(pos(snapshot["mark"])/pos(snapshot["index"])-1)>.01:
        flags.append("TERM_MARK_INDEX_REVIEW" if dated else "MARK_INDEX")
    if abs(pos(pair["spot"]["a"][0][0])/pos(snapshot["index"])-1)>.02:
        flags.append("SPOT_INDEX")
    return flags


def assess(row,spot,raw,pair,history,snapshot,news,cfg,asof,online=False):
    if not valid_product(row):
        raise ValueError("wrong contract")
    c,sym=row["baseCoin"],row["symbol"]
    if (pair["coin"]!=c or sym!=pair["contract"] or pair["venue"]!="Bybit"
        or spot["id"]!=c+"USDT" or snapshot and snapshot["symbol"]!=sym):
        raise ValueError("mismatched hedge legs")
    table=validate_levels(sym,raw)
    dated=row["contractType"]=="InverseFutures"
    cap=0. if dated else -value(row["lowerFundingRate"],lo=-1.,hi=0.)
    prefunded=None
    if cfg.prefund:
        from .resize import solve
        if not snapshot:
            raise ValueError("no mark for 1x requirement")
        q,stress_quote,prefunded=solve(pair,spot,row,cfg,table,cap,snapshot["mark"])
    else:
        q=inverse_quote(pair,spot,row,cfg.budget,free=D(str(cfg.reserve)))
    memo=read(CAPTURE/"reviewed_notices.json")
    flags=veto("Bybit",c,asof,memo,news)+clock_veto(pair,asof,snapshot,online,dated)
    bill,source=bill_rate(asof,cfg)
    if bill is None:
        flags.append("STALE_BILL")
    if abs(q["premium_bp"])>200:
        flags.append("TERM_BASIS_REVIEW" if dated else "BASIS_DISLOCATION")
    # Identify counterparty capital and residual coin independently from margin headroom.
    result=dict(venue="Bybit",coin=c,symbol=sym,at=utc(asof),capital=cfg.capital,
                source="PUBLIC_READ" if online else "ARCHIVE",
                venue_budget=cfg.budget,venue_budget_fraction=cfg.venue_fraction,
                unallocated=cfg.capital-cfg.budget,bill=bill,bill_date=source,
                state="REVIEW_ONLY",can_trade=False,**q)
    if prefunded is not None:
        result["prefunding"]=prefunded
    loss=q["immediate_loss_bp"]*.0001*q["cost"]
    try:
        thin=stress_quote if cfg.prefund else inverse_quote(pair,spot,row,cfg.budget,free=D(str(cfg.reserve)),keep=D(".2"))
        result["thin_loss_bp"]=thin["immediate_loss_bp"]
        result["thin_face"]=thin["face"]
        if thin["face"]<q["face"] or thin["immediate_loss_bp"]-q["immediate_loss_bp"]>15:
            flags.append("DEPTH_SHOCK")
        loss=max(loss,thin["immediate_loss_bp"]*.0001*q["cost"])
    except (ArithmeticError,ValueError,KeyError):
        flags.append("DEPTH_UNKNOWN")
    if dated:
        days=(int(row["deliveryTime"])-asof)/DAY
        if not 0<days<=400:
            raise ValueError("invalid time to delivery")
        if days<14:
            flags.append("DELIVERY_NEAR")
        # Ignore any positive residual coins and assume a spot sale at the settlement index.
        settlement=fraction(row["deliveryFeeRate"])
        payout=q["face"]*(1-settlement)*(.999-cfg.slip)
        pnl=payout-q["cost"]
        result.update(delivery=utc(int(row["deliveryTime"])),conditional_payout=payout,
                      if_2pct_exit_gap=payout*.98-q["cost"])
    else:
        days=cfg.horizon
        terms=funding_window(history,(asof//DAY)*DAY,row["fundingInterval"])
        result.update(terms)
        # Cost is measured at the current round trip. Ignore a possible favorable basis move.
        # Also stress an unfavorable close to par if opening below spot.
        pnl=q["face"]*(terms["carry_estimate_per_day"]*days+
                       min(0.,q["premium_bp"]/10000)-cfg.slip)-loss
        if snapshot:
            r=value(snapshot["rate"],lo=-1.,hi=1.)
            result.update(estimate_next=r,next_clock=utc(snapshot["next"]))
            if r<=0:
                flags.append("NONPOSITIVE_NEXT")
            if not asof+120000<snapshot["next"]<=asof+8*HOUR+2000:
                flags.append("FUNDING_CLOCK")
    tail=debit_stress(q,table,cap,cfg)
    flags.extend(tail["blockers"])
    if cfg.prefund:
        thin_tail=debit_stress(stress_quote,table,cap,cfg)
        flags.extend(thin_tail["blockers"])
        prefunded["thin_tail"]=thin_tail
    # No assumption that free cash can arrive or be converted during a squeeze.
    hurdle=(bill+cfg.hurdle)*q["cost"]*days/365 if bill is not None else None
    if hurdle is None or pnl<=hurdle:
        flags.append("NET_HURDLE")
    # No account information, automatic credit, or claim to stake/redeem or trade.
    checks=["ACCOUNT_MODE_UNCONFIRMED","NOTICE_BODY_UNVERIFIED","USD_USDT_PARITY_ASSUMED",
            "ADL_AND_SETTLEMENT_UNINSURED","FILLS_UNPROVEN"]
    result.update(term_days=days,scenario_net=pnl,hurdle_dollars=hurdle,
                  total_capital_return=pnl/cfg.capital,committed_simple_apr=pnl/q["cost"]*365/days,
                  checks=checks,flags=sorted(set(flags)),stress=tail)
    if flags:
        result["state"]="FILTERED"
    return result


def archived_tick(symbol,c,observations,asof):
    if symbol!=c+"USD":
        # The dated ticker is older than the paired books. Retain the time mismatch.
        data=atlas("by_inverse")
        r=next((v for v in data["result"]["list"] if v["symbol"]==symbol),None)
        if r and int(data["time"])<=asof:
            return dict(symbol=symbol,stamp=int(data["time"]),mark=r["markPrice"],index=r["indexPrice"])
        return None
    for j in reversed(observations):
        if "error" in j or c not in j["inverse"]:
            continue
        stamp=j["meta"]["inverse"]["server"]
        if max(j["read_ms"],stamp)<=asof:
            r=j["inverse"][c]
            return dict(symbol=symbol,stamp=stamp,mark=r[4],index=r[5],rate=r[6],next=int(r[7]))
    return None


def unavailable(c,sym,error,cfg):
    return dict(venue="Bybit",coin=c,symbol=sym,capital=cfg.capital,state="DATA_BLOCK",
                can_trade=False,flags=["REJECTED_INPUT"],reason=str(error)[:120])


def with_max(rule,record):
    data=record["lotSizeFilter"]
    if (record["symbol"]!=rule["id"] or D(str(data["basePrecision"]))!=D(str(rule["step"]))
        or D(str(data["minOrderQty"]))!=D(str(rule["minimum"]))
        or D(str(data["minOrderAmt"]))!=D(str(rule["notional"]))):
        raise ValueError("two spot specifications disagree")
    return dict(rule,max_qty=data["maxMarketOrderQty"],max_value=data["maxOrderAmt"])


def archive(cfg,coin=None,combined=True):
    from .pulse import observations
    if coin is not None:
        asset(coin)
    root=CAPTURE/"l2b"
    market=read(CAPTURE/"pulse"/"spec.json.gz")["linear"]["pairs"]
    table=read(CAPTURE/"tiers"/"inverse.json.gz")["rows"]
    specs={x["symbol"]:x for x in atlas("by_spotspec")["result"]["list"]} if cfg.prefund else {}
    news=read(CAPTURE/"notices.json.gz")
    ticker=[] if combined else observations()
    results=[]
    for row in sorted(atlas("by_invspec")["result"]["list"],key=lambda r:r["symbol"]):
        c,sym=row["baseCoin"],row["symbol"]
        if (coin and c!=coin) or not valid_product(row):
            continue
        try:
            if combined:
                d=read(CAPTURE/"desk"/(asset(sym)+".json.gz"))
                pair,asof,snap=d["pair"],d["read_ms"],d["tick"]
            else:
                path=root/"Inverse"/(asset(sym)+".json.gz")
                pair=read(path)
                asof=pair["read_ms"]
                snap=archived_tick(sym,c,ticker,asof)
            history=read(CAPTURE/"core"/(asset(c)+"-inverse-fund.json.gz"))["rows"] if sym==c+"USD" else []
            rule=market[c]["spot"]
            if cfg.prefund:
                rule=with_max(rule,specs[rule["id"]])
            results.append(assess(row,rule,table[sym],pair,history,snap,news,cfg,asof))
        except (ValueError,KeyError,IndexError,ArithmeticError,OSError,TypeError) as exc:
            results.append(unavailable(c,sym,exc,cfg))
    if not results:
        results.append(unavailable(coin,coin,"no eligible same-coin inverse product",cfg))
    return results


async def current(cfg,c,contract=None):
    """One user-triggered, bounded, public read on one symbol. Never retries."""
    c=asset(c)
    sym=asset(contract or c+"USD")
    if not sym.startswith(c+"USD"):
        raise ValueError("not a matching USD contract")
    api=History(1.7)
    data,_=await api.get("b_list",category="inverse",symbol=sym)
    rows=[r for r in data["list"] if r["symbol"]==sym and r["baseCoin"]==c and valid_product(r)]
    if len(rows)!=1 or data.get("nextPageCursor"):
        raise ValueError("no verified eligible inverse product")
    row=rows[0]
    raw,_=await api.get("b_list",category="spot",symbol=c+"USDT")
    products=[by_leg(v,True) for v in raw["list"] if v["symbol"]==c+"USDT"]
    if len(products)!=1 or not products[0] or products[0][0]!=c:
        raise ValueError("spot unavailable or tagged")
    info,_=await api.get("b_mm",category="inverse",symbol=sym)
    if info.get("nextPageCursor"):
        raise ValueError("partial tier response")
    history=[]
    if sym==c+"USD":
        end=now()//DAY*DAY
        history=(await load_range(api,"inverse",c,"fund",HOUR,end-28*DAY,end))["rows"]
    titles,meta=await asyncio.to_thread(fetch_titles,1)
    reviewed=[select(x,{c}) for x in titles]
    news=dict(sources=[meta],rows=[x for x in reviewed if x])
    await asyncio.sleep(1.8)
    # Three public books/tickers on the shared paced client, no credentials.
    pair,(tick,source)=await asyncio.gather(book_pair(api.client,sym,c),
                                           api.client.get("b_tick",category="inverse",symbol=sym))
    mark=tick["list"]
    if len(mark)!=1 or mark[0]["symbol"]!=sym or tick.get("category")!="inverse":
        raise ValueError("no usable mark")
    x=mark[0]
    snap=dict(symbol=sym,stamp=source["server"],mark=x["markPrice"],index=x["indexPrice"],
               rate=x["fundingRate"],next=int(x.get("nextFundingTime") or 0))
    rule=products[0][1]
    if cfg.prefund:
        rule=with_max(rule,next(v for v in raw["list"] if v["symbol"]==rule["id"]))
    result=assess(row,rule,info["list"],pair,history,snap,news,cfg,now(),True)
    result.update(public_sources=[pair["spot"]["meta"],pair["perp"]["meta"],source,meta])
    return [result]


def build(out):
    rows=[]
    for capital in (200,1000,5000,10000):
        rows.extend(archive(Rules(capital=capital)))
    if not any("face" in z for z in rows):
        raise ValueError("no usable synchronized books")
    export_csv(out/"radar.csv",rows)
    return artifact(out,"radar",dict(offline_only=True,paper_only=True,live=False,
                                      broker_submission=False,rows=rows))
