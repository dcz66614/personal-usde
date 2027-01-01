"""PT dollar-size checks. RouterStatic views are indications, not fills or guaranteed redemption."""
from __future__ import annotations
import argparse
import math
from pathlib import Path
from .collect_ptsize import (ROOT,STAKED,DOLLAR,TARGET,UNIT,SIZES,MARKETS,assets,plan,
                             instruction,decode)
from .collect_rates import RPC
from .common import read,DAY,export_csv,artifact,utc
from .collect_sync import ms
from .curve import panel,records


def verified(v,block,pool,kind,size):
    to,payload,width=instruction(pool,kind,size)
    if (v["block"]!=block or v["market"]!=pool["market"] or v["kind"]!=kind or
            v["size"]!=size or v["to"]!=to or v["data"]!=payload or v["origin"]["url"]!=RPC):
        raise ValueError("wrong read")
    if v["status"]=="REVERT" and kind in ("in","out"):
        return None
    if v["status"]!="VIEW":
        raise ValueError("not a direct view")
    z=decode(v["raw"],width)
    if kind=="tokens" and z!=[int(x,16) for x in pool["tokens"]]:
        raise ValueError("market identity")
    if kind=="scale" and z!=[18]:
        raise ValueError("units")
    if kind in ("in","out") and not (0<z[0]<5*size*UNIT and z[1]>0):
        raise ValueError("unexpected size")
    return z


def collect():
    anchor=read(ROOT/"seed.json")
    block=anchor["block"]
    ts=anchor["timestamp"]
    if anchor["target"]!=TARGET or abs(ts-TARGET)>90:
        raise ValueError("wrong clock")
    ref={}
    for name in ("block","rate","cooldown"):
        packet=read(ROOT/(name+".json.gz"))
        if packet["block"]!=block or packet["field"]!=name or packet["origin"]["url"]!=RPC:
            raise ValueError("inconsistent clock")
        ref[name]=packet["value"]
    if ref["block"]["timestamp"]!=ts or len(ref["block"]["hash"])!=66:
        raise ValueError("not anchored")
    rate=int(ref["rate"])/UNIT
    cooldown=int(ref["cooldown"])/86400
    if not 1<=rate<10 or not 0<=cooldown<=90:
        raise ValueError("redeem unit")
    pools=assets()
    gathered={}
    for name,pool,kind,size in plan(pools):
        raw=read(ROOT/(name+".json.gz"))
        gathered[pool["market"],kind,size]=verified(raw,block,pool,kind,size)
    return dict(anchor=block,at_utc=utc(ts*1000),timestamp=ts*1000,
                block_hash=ref["block"]["hash"],shares_to_usde=rate,cooldown_days=cooldown),pools,gathered


def point(pool,size,info,raw,at):
    stamp=info["timestamp"]
    m=pool["market"]
    route=pool["exit_asset"]
    sec=route==STAKED
    days=(ms(pool["expiry"])-stamp)/DAY
    delay=info["cooldown_days"] if sec else 0.
    if not 1<=days<=365 or route not in (STAKED,DOLLAR):
        raise ValueError("expiry or denomination")
    excess=(1+pool["apy"])**(days/365)-1
    quote=at(stamp,days+delay)
    forward=raw[m,"in",size]
    reverse=raw[m,"out",size]
    result=dict(market=m,asset=pool["asset"],expiry=pool["expiry"],size_usde=size,days=days,
              cooldown_stress_days=delay,exit_unit="sUSDe" if sec else "USDe",
              displayed_apy=pool["apy"],display_term=excess,
              lag_to_display_seconds=(pool["asof"]-stamp)/1000,
              **quote,entry="VIEW" if forward else "REVERT",sale="VIEW" if reverse else "REVERT")
    # Reverse is for selling a separate face of PT, not the amount just bought.
    if reverse:
        received=reverse[0]/UNIT
        bid=received/size*(info["shares_to_usde"] if sec else 1.)
        result.update(exit_amount=received,exit_equivalent_per_pt=bid,
                  exit_fee_sy=reverse[2]/UNIT,exit_impact_raw=reverse[3])
    if forward:
        received=forward[0]/UNIT
        ask=size/received
        result.update(pt=received,entry_usde_per_pt=ask,implied_gain_term=received/size-1,
                pool_apy=(received/size)**(365/days)-1,entry_fee_sy=forward[2]/UNIT,
                entry_impact_raw=forward[3],difference_bp=(received/size-1-excess)*1e4,
                gap_per_pt_bp=(1-bid/ask)*1e4 if reverse else None)
    return result


def charge(row,bp=30,flat=5):
    if row["entry"]!="VIEW":
        return {}
    size=row["size_usde"]
    if not 0<=bp<10000 or not 0<=flat<size:
        raise ValueError("fee")
    # Fees charged by the AMM are embedded in the amount of PT. Additional amounts
    # model only non-pool conversion, exit frictions and gas.
    g=row["pt"]/size*(1-bp/10000)
    b=1+row["matched_proxy"]
    cash=flat/size
    value=g-cash
    if not math.isfinite(value) or value<=0:
        raise ValueError("net principal")
    return dict(outside_cost_bp=bp,fixed=flat,quoted_gain_after_cost=value-1,
                net_excess=value-b,net_excess_usde=size*(value-b),loss_budget=1-(b+cash)/g,
                extra_loss_2pct=g*.98-cash-b,extra_loss_10pct=g*.90-cash-b,
                max_fixed_for_par=size*(g-b))


def build(out):
    info,pools,raw=collect()
    at=panel(records())
    quotes=[]
    cases=[]
    for pool in pools:
        for size in SIZES:
            row=point(pool,size,info,raw,at)
            quotes.append(dict(**row,**charge(row)))
            for bp,flat in ((0,0),(10,1),(30,5),(100,10)):
                cases.append(dict(**row,**charge(row,bp,flat),requested_bp=bp,requested_fixed=flat))
    if len(quotes)!=len(MARKETS)*len(SIZES):
        raise ValueError("missing rows")
    export_csv(out/"ptsize_quotes.csv",quotes)
    export_csv(out/"ptsize_charges.csv",cases)
    return artifact(out,"ptsize",dict(**info,quotes=quotes,
            note="Separate pretrade static buy/sell indications. No guaranteed exit or recovery. Unit is USDe."))


if __name__=="__main__":
    a=argparse.ArgumentParser()
    a.add_argument("out",type=Path)
    result=build(a.parse_args().out)
    print(result["anchor"],result["cooldown_days"],len(result["quotes"]))
    for row in result["quotes"]:
        if row["size_usde"]==5000:
            print(row["asset"],row["expiry"][:10],row["entry"],row["sale"],row.get("net_excess"))
