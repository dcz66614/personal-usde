"""Size a fully paid inverse hedge after fees, with coin debit and residual-inventory budgets.

Paired quotes are research observations. This calculation cannot grant collateral eligibility,
substitute for the venue's actual account engine, submit an order or change a position.
"""
from __future__ import annotations
import argparse
from collections import Counter
from decimal import Decimal as D
from pathlib import Path
from .common import metrics,export_csv,artifact
from .depth import harmonic, rounded_coin
from .margin import tier_at
from lab.pricing import book,vwap,positive,num as dec,floor_step,ONE,ZERO,BP

CASH_FEE=D(".001")
SHORT_FEE=D(".00055")
RESIDUE=D(".003")
KEEP=D(".2")


def shrunk(sides,step):
    """Round the retained volume *per level* down to a visible minimum lot."""
    out=[]
    for side in sides:
        rows=[(p,floor_step(q*KEEP,step)) for p,q in side]
        rows=[(p,q) for p,q in rows if q>0]
        if not rows:
            raise ValueError("NO_STRESSED_BOOK")
        out.append(rows)
    return out


def required(base,mark_units,erosion):
    """One common purchase covers the largest permitted coin requirement for a fixed face."""
    b,m=positive(base),positive(mark_units)
    x=dec(erosion)
    if x<0:
        raise ValueError("negative debit")
    # At 1x use mark units for initial margin, or principal if more. Keep debits on top.
    return max(b,m)+b*(RESIDUE+x+SHORT_FEE)


def spotted(q,amount,spot):
    if q<positive(spot["minimum"]) or amount<positive(spot["notional"]):
        raise ValueError("BELOW_SPOT_MINIMUM")
    if q>positive(spot["max_qty"]) or amount>positive(spot["max_value"]):
        raise ValueError("MAX_SPOT")


def roundtrip(s,f,face,gross,step,spot,debit,mark_units):
    entry=harmonic(f[0],face)
    cover=harmonic(f[1],face)
    base=face/entry
    buy=vwap(s[1],gross)
    cost=gross*buy
    spotted(gross,cost,spot)
    native=gross*(ONE-CASH_FEE)-base*SHORT_FEE
    worst=native-base*debit
    if worst<max(mark_units,base)+base*RESIDUE-D("1e-18"):
        raise ValueError("ORIGINAL_PRINCIPAL_UNDERFUNDED")
    coins=native-base+face/cover*(ONE-SHORT_FEE)
    amount=floor_step(coins,step)
    if amount<=0:
        raise ValueError("BELOW_SPOT_MINIMUM")
    sale=vwap(s[0],amount)
    spotted(amount,amount*sale,spot)
    net=amount*sale*(ONE-CASH_FEE)
    return dict(face=face,entry=entry,cost=cost,base=base,posted=native,spot_buy=buy,spot_sell=sale,
                premium_bp=(entry/buy-ONE)*BP,immediate_loss_bp=(ONE-net/cost)*BP,
                delta=native-base,base_after_debit=worst,erosion_coin=base*debit,exit_dust=coins-amount)


def candidate(face,markets,spot,mark,table,debit,cfg):
    (s,f),(sp,fp)=markets
    step=positive(spot["step"])
    low=face/f[0][0][0]
    high=face/harmonic(fp[0],face)
    m=face/mark
    if high<low-D("1e-18"):
        raise ValueError("DEPTH_ORDER")
    max_principal=max(m,high/dec(cfg.down))
    level=tier_at(table,max_principal)
    if level is None:
        raise ValueError("UNKNOWN_TIER")
    maintenance=max(level.maintenance,cfg.mm)
    if 2*maintenance+cfg.close>=1.:
        raise ValueError("TIER_MARGIN_UNCOVERED")
    gross=rounded_coin(required(high,m,debit)/(ONE-CASH_FEE),step)
    original=roundtrip(s,f,face,gross,step,spot,debit,m)
    reduced=roundtrip(sp,fp,face,gross,step,spot,debit,m)
    extra_upper=gross*(ONE-CASH_FEE)-low*(ONE+SHORT_FEE)
    cash_upper=max(original["cost"],reduced["cost"])
    extra_cost=extra_upper*max(original["spot_buy"],reduced["spot_buy"])
    if cash_upper>dec(cfg.budget)*(ONE-dec(cfg.reserve)):
        raise ValueError("PLATFORM_BUDGET")
    if extra_cost>dec(cfg.capital)*dec(cfg.extra_budget):
        raise ValueError("COIN_BUDGET")
    for q in (original,reduced):
        q.update(remaining_cash=dec(cfg.budget)-q["cost"],
                 delta_weight=q["delta"]*q["spot_buy"]/dec(cfg.budget))
    convert=lambda r:{k:float(v) for k,v in r.items()}
    envelope=dict(coin_buy=float(gross),native_fee_basis="spot paid in base, contract fee in base",
            principal_at_bad_fill=float(high),one_x_at_mark=float(m),upper_extra_coin=float(extra_upper),
            extra_cost_bound=float(extra_cost),capital_at_risk_for_extra=float(extra_cost)/cfg.capital,
            extra_budget=cfg.extra_budget*cfg.capital,stressed_cash=float(cash_upper),
            debit_to_base=float(debit),max_tier_quantity=float(max_principal),
            worst_mmr=maintenance,tier_cap=level.cap,retained_depth=float(KEEP),
            min_principal_fraction=float(min(q["base_after_debit"]/q["base"] for q in (original,reduced))),
            haircut_not_proven=True,account_verified=False)
    return convert(original),convert(reduced),envelope


def solve(pair,spot,contract,cfg,table,cap,mark):
    """Descending lot search from a provable upper bound. Fail explicitly if the scan is truncated."""
    f=book(pair["perp"],dict(scale="1",tick=contract["priceFilter"]["tickSize"]))
    s=book(pair["spot"],spot)
    limit=contract["lotSizeFilter"]
    step=positive(limit["qtyStep"])
    step_s=positive(spot["step"])
    levels=[(s,f),(shrunk(s,step_s),shrunk(f,step))]
    fs=levels[1][1]
    if not table or not 0<=dec(cap)<=1:
        raise ValueError("NO_TIER_OR_CAP")
    erosion=dec(cap)*dec(cfg.debit_events)/dec(cfg.down)
    peak=f[0][0][0]
    spot_min=s[1][0][0]
    low=max(positive(limit["minOrderQty"]),positive(limit["minNotionalValue"]))
    # Every legal quantity must fit the best possible entry price, residual and both shallow books.
    upper={
        "minimum_price_cost":dec(cfg.budget)*(ONE-dec(cfg.reserve))*(ONE-CASH_FEE)*peak/
                             (spot_min*(ONE+RESIDUE+SHORT_FEE+erosion)),
        "extra_asset_limit":dec(cfg.capital)*dec(cfg.extra_budget)*peak/(spot_min*(RESIDUE+erosion)),
        "bid_depth":sum(x[1] for x in fs[0]),"ask_depth":sum(x[1] for x in fs[1]),
        "top_tier":dec(table[-1].cap)*peak*dec(cfg.down),"maximum":positive(limit["maxMktOrderQty"])}
    first=min(upper,key=upper.get)
    maximum=floor_step(upper[first],step)
    failed=Counter()
    face=maximum
    for _ in range(4096):
        if face<low:
            raise ValueError("NO_PAIR_WITHIN_LIMITS "+first+" "+str(dict(failed)))
        try:
            q,reduced,detail=candidate(face,levels,spot,positive(mark),table,erosion,cfg)
        except ValueError as exc:
            key=str(exc)
            if key in ("DEPTH_ORDER","ORIGINAL_PRINCIPAL_UNDERFUNDED"):
                raise
            failed[key]+=1
            face-=step
            continue
        detail.update(first_constraint=first,start_face=float(maximum),steps_removed=sum(failed.values()),
                      rejected_lots=dict(failed))
        return q,reduced,detail
    raise ValueError("LOT_SEARCH_INCOMPLETE")


def stress_accounting(q,cfg):
    """Index-spot parity simplification. No relief for unverified future cash."""
    b=q["base"]
    face=q["face"]
    pre=q["posted"]
    paid=q["prefunding"]["debit_to_base"]*b
    gap=pre-paid-b
    if gap<0:
        raise ValueError("negative unencumbered principal")
    return dict(net_native_after_debit=pre-paid,delta_if_not_charged=pre-b,
                delta_if_charged=gap,worst_charge_units=paid,
                static_price_coin_loss=(pre-b)*q["spot_buy"],
                par_exit_net_of_purchase=face+gap*q["entry"]-q["cost"],
                collapsed_net_of_purchase=(face+gap*q["entry"]*cfg.down)-q["cost"],
                rebound_net_of_purchase=(face+gap*q["entry"]*cfg.jump)-q["cost"],
                only_mark_jumps_value=(face/cfg.jump+gap*q["entry"])*1.05,
                note="Excludes settlement, future exit fees and delivery slippage. Assumes spot=mark except mark-only.")


def build(out):
    from .radar import Rules,archive
    sizes=(200,1000,5000,10000)
    reference={(v,x["symbol"]):x for v in sizes for x in archive(Rules(capital=v))}
    table=[]
    summary=[]
    studies=[("reserve",.05,1,.005),("double",.05,2,.005),("milder",.25,2,.005),
             ("wide",.05,1,.02),("severe",.02,2,.005)]
    for principal in sizes:
        for label,down,count,fraction in studies:
            rule=Rules(capital=principal,down=down,debit_events=count,extra_budget=fraction,prefund=True)
            batch=[]
            for q in archive(rule):
                key=(principal,q["symbol"])
                ref=reference[key]
                orig=ref.get("face")
                row=dict(study=label,symbol=q["symbol"],capital=principal,original=orig,
                     down=down,events=count,residual_budget=fraction,face=q.get("face"),
                     kind="perpetual" if q["symbol"]==q["coin"]+"USD" else "dated",
                     status=q["state"],flags=q["flags"],issue=q.get("reason"))
                if row["face"] is not None:
                    p=q["prefunding"]
                    row.update(share=q["face"]/orig if orig else None,
                         required_assumption=q["stress"]["cap_per_event"],budget=rule.budget,
                         charge_to_base=p["debit_to_base"],paid=q["cost"],cost_high=p["stressed_cash"],
                         principal=q["base"],native=q["posted"],coins_to_buy=p["coin_buy"],
                         minimum_principal=p["min_principal_fraction"],worst_mmr=p["worst_mmr"],
                         constraint=p["first_constraint"],extra=p["extra_cost_bound"],
                         issue_full=q["stress"]["blockers"],issue_thin=p["thin_tail"]["blockers"],
                         conditional_net=q["scenario_net"],scenario_hurdle=q["hurdle_dollars"],
                         **stress_accounting(q,rule))
                batch.append(row)
            table.extend(batch)
            for kind in ("perpetual","dated"):
                part=[r for r in batch if r["kind"]==kind]
                ok=[r for r in part if r["face"] is not None]
                summary.append(dict(kind=kind,study=label,capital=principal,scope=len(part),sized=len(ok),
                     status=dict(Counter(r["status"] for r in part)),retained=metrics(r["share"] for r in ok),
                     no_modeled_break=sum(not r["issue_full"] and not r["issue_thin"] for r in ok),
                     net_above=sum(r["scenario_hurdle"] is not None and r["conditional_net"]>r["scenario_hurdle"] for r in ok),
                     indicative_positive=sum(r["conditional_net"]>0 for r in ok)))
    export_csv(out/"resize_inventory.csv",table)
    export_csv(out/"resize_summary.csv",summary)
    return artifact(out,"resize",dict(summary=summary,
        sample=[r for r in table if r["study"]=="reserve" and r["capital"] in (200,5000)],
        warning="All filters and account caveats remain in force. The residual cap does not cap total losses."))


if __name__=="__main__":
    cmd=argparse.ArgumentParser()
    cmd.add_argument("out",type=Path)
    parsed=cmd.parse_args()
    print([(r["capital"],r["kind"],r["sized"],r["no_modeled_break"],r["net_above"])
           for r in build(parsed.out)["summary"] if r["study"]=="reserve"])
