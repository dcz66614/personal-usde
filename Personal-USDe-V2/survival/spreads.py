"""Liquidity of true joint spread instruments, separately from ordinary leg books."""
from __future__ import annotations
import argparse
from pathlib import Path
from decimal import Decimal as D
from .common import read, CAPTURE, DAY, artifact, export_csv, utc
from .collect_spreads import normalize
from lab.pricing import positive, num, price


def side_average(levels,buy,q,tick):
    """Spread prices are signed. Do not use the strictly-positive outright price function."""
    target=remaining=positive(q)
    cash=D(0)
    prev=None
    for raw in levels:
        p,qty=num(raw[0]),positive(raw[1])
        if p%positive(tick):
            raise ValueError("unrecognized combo price tick")
        if prev is not None and (prev>=p if buy else prev<=p):
            raise ValueError("incorrect ordering")
        prev=p
        size=min(remaining,qty)
        cash+=size*p
        remaining-=size
        if remaining==0:
            return cash/target
    return None


def status(row):
    data=row["joint"]["rows"]
    if row["venue"]=="Bybit":
        r=data["result"]
        if r["s"]!=row["spec"]["combo"]:
            raise ValueError("invalid combo book")
        return r["b"],r["a"],int(r["ts"])
    r=data["data"][0]
    return r["bids"],r["asks"],int(r["ts"])


def activity(root,spec):
    c=spec["coin"]
    recent=read(root/("trades_"+c+".json.gz"))
    ticker=read(root/("tick_"+c+".json.gz"))
    ticks=ticker["rows"]["data"]
    trades=recent["rows"]["data"]
    if (len(ticks)!=1 or any(x["sprdId"]!=spec["combo"] for x in trades+ticks) or
        len(trades)!=len({t["tradeId"] for t in trades})):
        raise ValueError("symbol or restart issue")
    tape=ticks[0]
    dates=[int(x["ts"]) for x in trades]
    # Timestamps can be slightly out of order. Use max, never the position in the list.
    inversions=[y-x for x,y in zip(dates,dates[1:]) if y>x]
    age=(recent["meta"]["end"]-max(dates))/DAY if dates else None
    if age is not None and age<(-1000/DAY):
        raise ValueError("future transaction")
    return dict(recent_rows=len(trades),latest_seen=utc(max(dates)) if dates else None,
                time_inversions=len(inversions),max_inversion_ms=max(inversions,default=0),
                age_days=age,volume24h=float(tape["vol24h"]),ticker_time=utc(int(tape["ts"])),
                ticker_at=utc(ticker["meta"]["end"]),
                ticker_delay_ms=ticker["meta"]["end"]-int(tape["ts"]))


def build(out):
    root=CAPTURE/"spreads"
    summary,ledger=[],[]
    for venue in ("OKX","Bybit"):
        raw=read(root/(venue+"_list.json.gz"))
        obj=raw["rows"]
        basis=obj["data"] if venue=="OKX" else obj["result"]["list"]
        matches=[x for row in basis if (x:=normalize(venue,row))]
        legs=read(CAPTURE/"l2b"/(venue+".json.gz"))["pairs"]
        for s in matches:
            c=s["coin"]
            row=read(root/(venue+"_"+c+".json.gz"))
            if row["spec"]!=s or row["pair"]["coin"]!=c:
                raise ValueError("pair mapping")
            b,a,t=status(row)
            hist=activity(root,s) if venue=="OKX" else {}
            times=[t]+[row["pair"][part]["ts"] for part in ("spot","perp")]
            if a and b and num(b[0][0])>=num(a[0][0]):
                raise ValueError("crossed combo book")
            for amount in (100,1000,5000):
                z=dict(coin=c,venue=venue,symbol=s["combo"],budget=amount,
                       joint_time=utc(t),captured=utc(row["read_ms"]),
                       skew_ms=max(times)-min(times),age_ms=row["read_ms"]-min(times),
                       joint_bid_levels=len(b),joint_ask_levels=len(a),
                       joint_ok=False,**hist)
                try:
                    separate=price(row["pair"],legs[c],D(amount))
                    q=separate["q"]
                    floor=positive(s["minimum"])
                    z.update(independent_cost_bp=float(separate["cost_bp"]),
                             leg_flags=separate["flags"],base_amount=float(q),
                             min_joint_dollars=float(floor*separate["spot_buy"]))
                    if q<floor or q%positive(s["step"]) or s["maximum"] and q>positive(s["maximum"]):
                        z.update(joint_reason="LOT_MISMATCH")
                    else:
                        sale=side_average(b,False,q,s["tick"])
                        buy=side_average(a,True,q,s["tick"])
                        if sale is None or buy is None:
                            z.update(joint_reason="NO_TWO_SIDED_QUANTITY")
                        else:
                            spread_bp=(buy-sale)*10000/separate["spot_buy"]
                            z.update(joint_ok=True,open_basis_bp=float(sale*10000/separate["spot_buy"]),
                                     close_basis_bp=float(buy*10000/separate["spot_buy"]),
                                     cost_full_bp=float(spread_bp+separate["fee_bp"]),
                                     cost_discount_bp=float(spread_bp+separate["fee_bp"]/2))
                except (KeyError,ValueError,ArithmeticError) as exc:
                    z.update(joint_reason=str(exc)[:90])
                ledger.append(z)
        subset=[x for x in ledger if x["venue"]==venue and x["budget"]==100]
        summary.append(dict(venue=venue,total_catalogue=len(basis),time=utc(raw["meta"]["end"]),
                            aligned=len(matches),joint_depth=sum(x["joint_ok"] for x in subset),
                            empty=sum(not x["joint_bid_levels"] and not x["joint_ask_levels"] for x in subset),
                            positive_volume24h=sum(x.get("volume24h",0)>0 for x in subset) if subset else None,
                            independent=sum(x.get("independent_cost_bp") is not None for x in subset)))
    export_csv(out/"joint_books.csv",ledger)
    return artifact(out,"spreads",dict(summary=summary,examples=[x for x in ledger if x["budget"]==100]))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    print(build(p.parse_args().out)["summary"])
