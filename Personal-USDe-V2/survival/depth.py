"""Observed four-leg costs, inverse face sizing, risk vetos and call premiums.
All results are research-only. A missing field is a reason to withhold an execution claim.
"""
from collections import Counter
from datetime import datetime
from decimal import Decimal as D, ROUND_CEILING
import argparse
import math
from pathlib import Path

from lab.pricing import (book, vwap, floor_step, price as quote, time_flags, positive, num as decimal,
                         mid, ONE, ZERO, BP, FEES)
from lab.public import DAY, read, utc
from .common import CAPTURE, artifact, atlas, metrics, avg, price, export_csv
from .margin import (bybit_isolated_short, tiers, tier_at, cash_fraction, Shock, inverse, linear)

BUDGETS=(100,250,500,1000,2500,5000,10000)
CAPITAL=(1000,5000,10000)


def timestamp(s):
    return int(datetime.fromisoformat(s.replace("Z","+00:00")).timestamp()*1000)


def veto(venue,coin,asof,notices,news):
    if venue!="Bybit":
        return ["OTHER_FEED_UNVERIFIED"]
    flags=[]
    for x in notices:
        if (x["venue"]==venue and coin in x["symbols"] and x["action"]=="REVIEW_BLOCK"
                and timestamp(x["published_by_utc"])<=asof):
            flags.append("MANUAL_"+x["source"])
    if not news or not news.get("sources"):
        flags.append("NO_NOTICE_FEED")
    else:
        observed=max(x["end"] for x in news["sources"])
        if observed>asof or asof-observed>DAY:
            flags.append("NO_CURRENT_NOTICE_SNAPSHOT")
        if any(coin in x["mentioned"] and asof-30*DAY<=x["publish"]<=asof for x in news["rows"]):
            flags.append("TITLE_REVIEW")
    # No NLP result, title match or historical memo grants authorization.
    return sorted(set(flags))


def measure_pair(pair,spec,budget):
    try:
        r=quote(pair,spec,D(budget))
    except (ValueError,ArithmeticError,KeyError) as exc:
        return dict(available=False,error=str(exc)[:72],flags=["BOOK_REJECT"])
    q={k:float(r[k]) if r[k] is not None else None for k in
        ("used","q","entry_basis_bp","exit_basis_bp","impact_bp","cost_bp","stress_bp","fee_bp","depth_x")}
    # Pure illustration: entry at crossed VWAP, assume a future zero exit spread and only fees on exit.
    q["ideal_zero_basis_bp"]=q["entry_basis_bp"]-q["fee_bp"]
    return dict(available=True,flags=r["flags"],**q)


def level_buckets(rows,venue,budget):
    allv=[x for x in rows if x["venue"]==venue and x["budget"]==budget]
    valid=[x for x in allv if x["available"]]
    costs=metrics([x["cost_bp"] for x in valid])
    return dict(venue=venue,budget=budget,sampled=len(allv),four_sides=len(valid),
                stress_liquid=sum(x["stress_bp"] is not None for x in valid),
                clock_ok=sum(not set(x["flags"]) & {"STALE_OR_CLOCK","NO_EXCHANGE_TIME","SKEW","SLOW_FEED"}
                             for x in valid),
                no_book_flags=sum(not x["flags"] for x in valid),
                cost_p50=costs["median"],cost_p95=costs["p95"],impact_p50=metrics([x["impact_bp"] for x in valid])["median"],
                stress_p50=metrics([x["stress_bp"] for x in valid])["median"],
                pos_basis=sum(x["entry_basis_bp"]>0 for x in valid),
                ideal_above_fees=sum(x["ideal_zero_basis_bp"]>0 for x in valid),
                surviving_ideal_above_fees=sum(x["ideal_zero_basis_bp"]>0 and not x["flags"]
                                               and not x["notice_flags"] for x in valid))


def linear_books(root,out):
    rows=[]
    stats=[]
    news=read(CAPTURE/"notices.json.gz")
    notices=read(CAPTURE/"reviewed_notices.json")
    for venue in ("Bybit","Binance","OKX"):
        catalog=read(root/(venue+".json.gz"))["pairs"]
        for coin,spec in catalog.items():
            path=root/venue/(coin+".json.gz")
            if not path.exists():
                for z in BUDGETS:
                    rows.append(dict(venue=venue,coin=coin,budget=z,available=False,flags=["MISSING"]))
                continue
            pair=read(path)
            alerts=veto(venue,coin,pair["read_ms"],notices,news)
            for z in BUDGETS:
                rows.append(dict(venue=venue,coin=coin,budget=z,at=utc(pair["read_ms"]),
                                 notice_flags=alerts,**measure_pair(pair,spec,z)))
        stats.extend(level_buckets(rows,venue,z) for z in BUDGETS)
    export_csv(out/(root.name+"_costs.csv"),rows)
    alerts=sorted([x for x in rows if x["budget"]==100 and x["available"]],
                  key=lambda x:-x["entry_basis_bp"])[:8]
    return dict(stats=stats,top_raw=alerts,examples=[x for x in rows if x["venue"]=="Bybit"
               and x["coin"] in ("BTC","INIT","SONIC","ZEREBRO","PIEVERSE") and x["budget"] in (100,1000)])


def harmonic(levels,face,retain=ONE):
    """Each inverse fill consumes size / price coins. The effective price is harmonic."""
    face=positive(face)
    keep=positive(retain)
    if keep>ONE:
        raise ValueError("invalid depth fraction")
    left=face
    coin=ZERO
    for price0,size in levels:
        n=min(left,positive(size)*keep)
        coin+=n/positive(price0)
        left-=n
        if left==ZERO:
            return face/coin
    raise ValueError("insufficient inverse depth")


def rounded_coin(needed,step):
    return (positive(needed)/positive(step)).to_integral_value(rounding=ROUND_CEILING)*decimal(step)


def inverse_quote(pair,spot,contract,capital,free=D(".10"),keep=ONE):
    """Price a collateralized inverse *short*. Posted coin serves as the long leg once.
    Buy enough spot to retain required coin after a possible base-asset fee. Include extra
    0.30% native coin and the entry fee. The surplus and rounding dust have residual delta.
    """
    s=book(pair["spot"],spot)
    perp={"scale":"1","tick":contract["priceFilter"]["tickSize"]}
    fut=book(pair["perp"],perp)
    lot=contract["lotSizeFilter"]
    budget=positive(capital)*(ONE-decimal(free))
    if not ZERO<budget<=positive(capital):
        raise ValueError("budget")
    spotfee,fee,extra=D(".001"),D(".00055"),D(".003")
    step=positive(lot["qtyStep"])
    target=floor_step(budget*fut[0][0][0]/s[1][0][0]*(ONE-spotfee)/(ONE+fee+extra),step)
    required=max(positive(lot["minOrderQty"]),positive(lot["minNotionalValue"]))
    if target<required or target>positive(lot["maxMktOrderQty"]):
        raise ValueError("inverse lot")
    # Close enough to the economic target; never shrink a thin book into a full-size observation.
    face=target
    for _ in range(8):
        if face<required:
            raise ValueError("below minimum")
        entry=harmonic(fut[0],face,keep)
        cover=harmonic(fut[1],face,keep)
        base=face/entry
        gross=rounded_coin(base*(ONE+fee+extra)/(ONE-spotfee),spot["step"])
        buy=vwap(s[1],gross,keep)
        cost=gross*buy
        if cost<=budget:
            break
        face=min(face-step,floor_step(face*budget/cost,step))
    else:
        raise ValueError("cannot find matching size")
    if face/target<D(".95"):
        raise ValueError("price impact sizing")
    if cost<decimal(spot["notional"]) or gross<positive(spot["minimum"]):
        raise ValueError("spot lot")
    native=gross*(ONE-spotfee)-base*fee
    if native<base:
        raise ValueError("insufficient posted coin")
    if native/base>D("1.02"):
        raise ValueError("coin surplus too large")
    post_close=native+face*(ONE/cover-ONE/entry)-fee*face/cover
    sell_amount=floor_step(post_close,spot["step"])
    sell=vwap(s[0],sell_amount,keep)
    if sell_amount<positive(spot["minimum"]) or sell_amount*sell<decimal(spot["notional"]):
        raise ValueError("exit spot lot")
    net=sell_amount*sell*(ONE-spotfee)
    result=dict(face=face,entry=entry,cost=cost,base=base,posted=native,spot_buy=buy,spot_sell=sell,
                premium_bp=(entry/buy-ONE)*BP,immediate_loss_bp=(ONE-net/cost)*BP,
                remaining_cash=decimal(capital)-cost,delta=native-base,delta_weight=(native-base)*buy/decimal(capital))
    return {k:float(v) for k,v in result.items()}

def inverse_books(root,out):
    specs=read(root/"Bybit.json.gz")["pairs"]
    table=read(CAPTURE/"tiers"/"inverse.json.gz")["rows"]
    rows=[]
    for r in atlas("by_invspec")["result"]["list"]:
        sym=r["symbol"]
        path=root/"Inverse"/(sym+".json.gz")
        if not path.exists() or r["status"]!="Trading":
            continue
        c=r["baseCoin"]
        pair=read(path)
        expiry=int(r.get("deliveryTime") or 0)
        dte=(expiry-pair["read_ms"])/DAY if expiry else None
        for size in CAPITAL:
            row=dict(coin=c,contract=sym,capital=size,dte=dte,time=utc(pair["read_ms"]),clock=time_flags(pair,pair["read_ms"]))
            tier=tiers(table[sym]) if sym in table else []
            try:
                x=inverse_quote(pair,specs[c]["spot"],r,size)
                row.update(x,available=True)
                try:
                    thin=inverse_quote(pair,specs[c]["spot"],r,size,keep=D(".2"))
                    row["thin_cost_bp"]=thin["immediate_loss_bp"]
                except (ArithmeticError,ValueError,KeyError):
                    row["thin_cost_bp"]=None
                missed=[]
                for ratio in (.01,.05,.1,.5,1.,2.2,5.,20.,100.):
                    step=tier_at(tier,x["base"]/ratio)
                    if not step:
                        missed.append(f"UNKNOWN_{ratio}")
                    else:
                        sh=Shock(ratio,ratio,step.maintenance)
                        if not inverse(sh,x["posted"]/x["base"])["above_buffer"]:
                            missed.append(f"BUFFER_{ratio}")
                row["stress_flags"]=missed
                if dte and dte>0:
                    # Assumes expiry near spot entry and one exit spot fee. This is a scenario only.
                    dfee=float(r["deliveryFeeRate"])
                    payout=(x["face"]*(1-dfee)+x["delta"]*x["spot_buy"])*.999
                    row.update(illustrative_annual=(payout-x["cost"])/size*365/dte,delivery_fee=dfee)
            except (ArithmeticError,ValueError,KeyError) as exc:
                row.update(available=False,error=str(exc)[:90])
            rows.append(row)
    export_csv(out/(root.name+"_inverse.csv"),rows)
    return dict(n=len(rows),valid=sum(x["available"] for x in rows),
                selected=[x for x in rows if x["capital"]==5000 and x["coin"] in ("BTC","ETH","SOL","SUI")])


def option_snapshot(base):
    opt=read(CAPTURE/"atlas"/f"by_options_{base}.json.gz")
    stamp=int(opt["rows"]["time"])
    spec=atlas("by_optspec_"+base)["result"]
    if spec.get("nextPageCursor"):
        raise ValueError("incomplete options catalogue")
    quotes={x["symbol"]:x for x in opt["rows"]["result"]["list"]}
    available=[]
    for x in spec["list"]:
        if (x.get("optionsType")!="Call" or x["status"]!="Trading" or
                x["quoteCoin"]!="USDT" or x.get("settleCoin")!="USDT" or x["baseCoin"]!=base):
            continue
        q=quotes.get(x["symbol"])
        if not q:
            continue
        idx,ask,size=(price(q.get(k)) for k in ("indexPrice","ask1Price","ask1Size"))
        if not (idx and ask and size):
            continue
        strike=price(x["symbol"].split("-")[2])
        dte=(int(x["deliveryTime"])-stamp)/DAY
        if not strike or dte<=0:
            continue
        fee=min(.0003*idx,.07*ask)
        lot=x["lotSizeFilter"]
        available.append(dict(base=base,symbol=x["symbol"],timestamp=utc(stamp),dte=dte,
            index=idx,strike=strike,moneyness=strike/idx,ask=ask,ask_size=size,fee_per_unit=fee,
            premium_bp=10000*(ask+fee)/idx,step=float(lot["qtyStep"]),minimum=float(lot["minOrderQty"]),
            annual_burn=(ask+fee)/idx*365/dte))
    return available


def option_cover(row,capital,face_ratio=.35):
    # Face is a hypothetical isolated linear hedge. Full lots are charged even for excess protection.
    desired=capital*face_ratio/row["index"]
    qty=max(row["minimum"],float(rounded_coin(desired,row["step"])))
    premium=qty*(row["ask"]+row["fee_per_unit"])
    credit=0 # never assume an external premium or payoff is exchange margin
    return dict(capital=capital,target_base=desired,cover=qty,excess=qty/desired-1,
                size_visible=qty<=row["ask_size"],outlay=premium,
                burn_of_capital=premium/capital*365/row["dte"],credited_to_margin=credit,
                total_needed=2.5*capital*face_ratio+premium,within_cash=2.5*capital*face_ratio+premium<=capital*.9)


def options(out):
    hits=[]
    for c in ("BTC","ETH","SOL","DOGE","XRP"):
        quotes=option_snapshot(c)
        for tenor,lo,hi in [(30,25,40),(7,5,14)]:
            group=[x for x in quotes if lo<=x["dte"]<=hi]
            if not group:
                continue
            closest=min(group,key=lambda x:abs(x["dte"]-tenor))["dte"]
            same=[x for x in group if x["dte"]==closest]
            for target in (1.1,1.3,1.5,2.):
                candidates=[x for x in same if abs(x["moneyness"]/target-1)<=.08 and x["moneyness"]>1]
                if not candidates:
                    continue
                r=min(candidates,key=lambda x:abs(x["moneyness"]-target))
                for capital in CAPITAL:
                    hits.append(dict(target=target,tenor=tenor,**r,**option_cover(r,capital)))
    export_csv(out/"calls.csv",hits)
    return dict(n=len(hits),selected=[x for x in hits if x["capital"]==5000 and x["tenor"]==30])


def risk_table(out):
    pairs=read(CAPTURE/"pulse"/"spec.json.gz")["linear"]["pairs"]
    raw=read(CAPTURE/"tiers"/"linear.json.gz")["rows"]
    collateral={x["currency"]:x["collateralRatioList"] for x in read(CAPTURE/"tiers"/"b_tier.json.gz")["rows"]["list"]}
    rows=[]
    for name in sorted(pairs):
        bands=collateral.get(name)
        table=tiers(raw[name+"USDT"]) if name+"USDT" in raw else []
        for capital in CAPITAL:
            for mark in (1.5,2.2,3.6,5.,10.,20.,100.):
                # Whole face moves into the new tier. No deduction is used for stress approval.
                best=None
                for i,tier in enumerate(table):
                    min_margin=linear(Shock(mark,mark,tier.maintenance),0.)["required_posted"]
                    possible=min(tier.cap/mark,capital*cash_fraction(min_margin))
                    prev=table[i-1].cap/mark if i else 0.
                    if possible>prev and (not best or possible>best[0]):
                        best=(possible,tier.maintenance,min_margin,i+1)
                rows.append(dict(coin=name,capital=capital,mark_multiple=mark,
                        max_face=best[0] if best else None,mm=best[1] if best else None,
                        margin_multiple=best[2] if best else None,tier=best[3] if best else None,
                        reported_first_credit=float(bands[0]["collateralRatio"]) if bands else None,
                        recognized_spot_credit=0))
    export_csv(out/"linear_stress_limits.csv",rows)
    return dict(first_credit_count=sum(c in collateral for c in pairs),rows=len(rows),
                limits=[x for x in rows if x["coin"] in ("BTC","ETH","SUI","SONIC","INIT","FIGHT")
                        and x["capital"]==5000 and x["mark_multiple"] in (2.2,5.,10.)])


def build(out):
    feeds={}
    for root in sorted(CAPTURE.glob("l2*")):
        if (root/"OKX.json.gz").is_file():
            feeds[root.name]=dict(linear=linear_books(root,out),inverse=inverse_books(root,out))
    return artifact(out,"depth",dict(samples=feeds,calls=options(out),risk=risk_table(out)))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    s=build(cli.parse_args().out)
    print(len(s["samples"]),s["calls"]["n"],s["risk"]["first_credit_count"])
