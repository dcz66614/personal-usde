"""Collateral-free alternatives viewed in cash terms. No portfolio borrowing or premium financing."""
from datetime import datetime
import argparse
from pathlib import Path
from math import floor,ceil
from .common import (CAPTURE, DAY, END, utc, num, price, metrics, rates, export_csv, artifact, read, atlas)
from .collect_rates import USDE,SUSDE


def bill_apr():
    # Only a fixed-rate extrapolation of the latest prior observed quote. Not a forward curve.
    return rates()[END-DAY]


def discount(apy,days):
    if not days>0 or not apy>-1:
        raise ValueError("bad maturity or APY")
    return (1+apy)**(-days/365)


def pt_outcome(apy,days,annual,capital,roundtrip_bp,flat):
    """Apply a percentage of the terminal return plus a fixed cash expense.
    A unit loss covers a peg event, impaired redemption or extra redemption haircut.
    """
    if not 0<=roundtrip_bp<10000 or not capital>flat>=0:
        raise ValueError("costs")
    raw=1/discount(apy,days)
    growth=raw*(1-roundtrip_bp/10000)
    bill=(1+annual/365)**days
    return dict(raw_term=raw-1,cost_bp=roundtrip_bp,capital=capital,flat=flat,
                bill=bill-1,net=growth-flat/capital-1,net_excess=growth-flat/capital-bill,
                loss_budget=1-(bill+flat/capital)/growth,
                stressed_excess=growth*.98-flat/capital-bill)


def pendle(out):
    rows=[]
    n=0
    seen=set()
    raw=[]
    ref=bill_apr()
    for p in sorted((CAPTURE/"fixed").glob("page_*.json.gz")):
        snapshot=read(p)
        data=snapshot["rows"]
        n=data["total"]
        t=int(snapshot["meta"]["end"])
        for x in data["results"]:
            identity=(x["chainId"],x["address"])
            if identity in seen:
                raise ValueError("repeated market")
            seen.add(identity)
            maturity=datetime.fromisoformat(x["expiry"].replace("Z","+00:00")).timestamp()*1000
            days=(maturity-t)/DAY
            info=x["details"]
            apy=num(info.get("impliedApy"))
            units=x["accountingAsset"].lower()
            direct=(x["chainId"]==1 and units=="1-"+USDE.lower())
            simple=(direct and x["protocol"]=="Ethena" and x["underlyingAsset"].lower() in
                    ("1-"+USDE.lower(),"1-"+SUSDE.lower()))
            row=dict(market=x["address"],chain=x["chainId"],protocol=x["protocol"],
                asset=x["name"],accounting=units,mainnet_usde=direct,simple_ethena=simple,
                expiry=x["expiry"],snapshot=utc(t),dte=days,apy=apy,
                pt_roi=num(info.get("ptRoi")),liquidity=num(info.get("liquidity")),
                volume=num(info.get("tradingVolume")),tvl=num(info.get("totalTvl")))
            raw.append(row)
            if not direct or not (1<=days<=730) or apy is None or not -.9<apy<10:
                continue
            for capital in (200.,1000.,5000.,10000.):
                for charges,fixed in [(0,0),(10,1),(30,5),(100,10)]:
                    v=pt_outcome(apy,days,ref,capital,charges,fixed)
                    rows.append(dict(row,**v,share_of_pool=capital/row["liquidity"] if row["liquidity"] else None))
    if len(seen)!=n:
        raise ValueError("incomplete fixed income inventory")
    export_csv(out/"pt_markets.csv",raw)
    export_csv(out/"pt_outcomes.csv",rows)
    active=[r for r in raw if r["dte"]>0]
    return dict(known=n,future=len(active),chains=len(set(r["chain"] for r in active)),
                usde_active=sum(r["mainnet_usde"] for r in active),
                ethena_active=sum(r["simple_ethena"] for r in active),
                bill_approx=ref,usde=[r for r in rows if r["capital"]==5000 and r["cost_bp"]==30])


def payoff(delivery,spot,closing_index,k,delivery_fee,spot_exit=.0015):
    if min(delivery,spot,closing_index)<0 or k<=0 or not 0<=spot_exit<1 or not 0<=delivery_fee<1:
        raise ValueError("invalid prices")
    gross=max(k-delivery,0.)
    return spot*(1-spot_exit)+gross-min(.125*gross,delivery_fee*closing_index)


def protective_floor(strike,dislocation,fee_rate,max_index=1.02,exit_cost=.0015):
    """Conditional lower envelope when cash spot >= (1-gap)*settlement and final
    index <= max_index*settlement. The minimum of this piecewise linear payoff
    occurs at a kink or at an endpoint. Spot and the index can break these assumptions.
    """
    if not 0<=dislocation<1 or not max_index>0:
        raise ValueError("invalid spot haircut or index bound")
    points=[0.,strike,.125*strike/(.125+fee_rate*max_index)]
    return min(payoff(d,d*(1-dislocation),d*max_index,strike,fee_rate,exit_cost) for d in points)


def quotes(b):
    c=b["coin"]
    ask=price(b["spot"]["ask1Price"])
    count=price(b["spot"]["ask1Size"])
    specs={r["symbol"]:r for r in b["spec"]}
    if not ask or not count:
        return
    for v in b["options"]:
        symbol=v["symbol"]
        s=specs.get(symbol)
        if not s or s["optionsType"]!="Put" or s["baseCoin"]!=c or s["status"]!="Trading":
            continue
        if s["quoteCoin"]!="USDT" or s["settleCoin"]!="USDT":
            continue
        strike=price(symbol.split("-")[2])
        idx,prem,avail=[price(v.get(k)) for k in ("indexPrice","ask1Price","ask1Size")]
        days=(int(s["deliveryTime"])-int(b["options_ms"]))/DAY
        if not all((idx,prem,avail,strike)) or not 7<=days<=365:
            continue
        lot=s["lotSizeFilter"]
        fee=min(.0003*idx,.07*prem)
        dfee=.00015 if c in ("BTC","ETH") else .0002
        yield dict(coin=c,symbol=symbol,time=utc(b["options_ms"]),dte=days,
                   timing_ms=b["difference_ms"],clock_ok=abs(b["difference_ms"])<=1500,
                   strike=strike,spot=ask,spot_size=count,index=idx,ask=prem,ask_size=avail,
                   moneyness=strike/idx,fee=fee,delivery_rate=dfee,step=float(lot["qtyStep"]),
                   minimum=float(lot["minOrderQty"]),maximum=float(lot["maxOrderQty"]))


def protect(v,lot,capital,ref):
    # Spot fee taken from base. Round UP, then value no dust, no margin and no loan.
    step=v["step"]
    base_step=float(lot["basePrecision"])
    spend=v["spot"]/.999+v["ask"]+v["fee"]
    qty=floor((min(capital/spend,v["maximum"],v["ask_size"],v["spot_size"]*.999)+1e-12)/step)*step
    while qty+1e-12>=v["minimum"]:
        base=ceil(qty/.999/base_step-1e-10)*base_step
        used=base*v["spot"]+qty*(v["ask"]+v["fee"])
        if (used<=capital and base<=v["spot_size"]+1e-12 and base<=float(lot["maxOrderQty"])
            and base>=float(lot["minOrderQty"]) and base*v["spot"]>=float(lot["minOrderAmt"])
            and base*v["spot"]<=float(lot["maxOrderAmt"])):
            break
        qty=round(qty-step,12)
    else:
        return dict(v,capital=capital,visible=False)
    growth=(1+ref/365)**v["dte"]
    payoff0=qty*protective_floor(v["strike"],0.,v["delivery_rate"])
    payoff2=qty*protective_floor(v["strike"],.02,v["delivery_rate"])
    payoff20=qty*protective_floor(v["strike"],.2,v["delivery_rate"])
    return dict(v,capital=capital,visible=True,qty=qty,spot_qty=base,
                used=used,premium=qty*(v["ask"]+v["fee"]),bill=growth-1,
                conditional_min=payoff0/used-1,excess=payoff0/used-growth,
                net_on_capital_zero_idle=(payoff0-used)/capital,
                gap2_min=payoff2/used-1,gap20_min=payoff20/used-1,
                terminal_spot_1x=(qty*payoff(v["index"],v["index"],v["index"],v["strike"],v["delivery_rate"])/used-1))


def protections(out):
    specs={x["symbol"]:x["lotSizeFilter"] for x in atlas("by_spotspec")["result"]["list"] if x["status"]=="Trading"}
    ref=bill_apr()
    a=[]
    coins=[]
    for p in sorted((CAPTURE/"protection").glob("*.json.gz")):
        b=read(p)
        c=b["coin"]
        coins.append(c)
        for v in quotes(b):
            for capital in (200,1000,5000,10000):
                a.append(protect(v,specs[c+"USDT"],capital,ref))
    export_csv(out/"spot_put.csv",a)
    details=[]
    for capital in (200,1000,5000,10000):
        for c in coins+["all"]:
            subset=[r for r in a if r["capital"]==capital and (c=="all" or r["coin"]==c)]
            ok=[r for r in subset if r["visible"] and r["clock_ok"]]
            details.append(dict(coin=c,capital=capital,pairs=len(subset),enough=len(ok),
                nonnegative=sum(r["conditional_min"]>=0 for r in ok),beats_bill=sum(r["excess"]>=0 for r in ok),
                best=max(ok,key=lambda r:r["excess"],default=None),
                typical_near_30=min(ok,key=lambda r:abs(r["dte"]-30)+abs(r["moneyness"]-1),default=None)))
    return dict(coins=coins,reference=ref,summary=details)


def build(out):
    return artifact(out,"alternatives",dict(pt=pendle(out),put=protections(out)))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    cli.add_argument("--pt-only",action="store_true")
    a=cli.parse_args()
    if a.pt_only:
        p=pendle(a.out)
        print(p["known"],p["future"],p["chains"],p["ethena_active"],p["bill_approx"])
        for r in p["usde"]:
            print(r["asset"],r["expiry"][:10],round(100*r["apy"],3),round(100*r["loss_budget"],4))
    else:
        report=build(a.out)
        for q in report["put"]["summary"]:
            if q["capital"]==5000 or q["coin"]=="all":
                best=q["best"]
                print(q["coin"],q["capital"],q["pairs"],q["enough"],q["nonnegative"],q["beats_bill"],
                      (best["symbol"],round(100*best["excess"],4)) if best else "-")
