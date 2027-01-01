"""T35. Sequential, prepaid chunks on the frozen weekly invitations.

Directional tick volume is a scenario bound only. The experiment assumes an
all-or-nothing entry if there is enough directional flow at acceptable prices.
No queue priority, API order, polling service or user accounts.
"""
from __future__ import annotations
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from math import ceil, floor, isfinite
from pathlib import Path
from .common import artifact,export_csv,read,utc,rates,ann,accrue,DAY
from .collect_ladder_ticks import LEGS, MODES, START, END, chosen, job, route_map
from .dated_ticks import windows
from .ladder_ticks import normalized
from .quarter import SPOT_FEE as S, FUT_FEE as F, COIN_PAD

# Research grids only, not an archive of venue filters.
GRIDS=dict(BTC=.00001,ETH=.0001,LTC=.001,XRP=.1,LINK=.01,ADA=.1)
N=100
STEP=5
LEN=300//STEP
MIN_SALE=5.


@dataclass(frozen=True)
class Terms:
    amount:int=5000
    venue:float=.20
    lag:int=15
    fraction:float=.10
    slip:float=.0005

    def __post_init__(self):
        if (self.amount not in (1000,5000,10000) or self.venue not in (.05,.2,1.)
                or self.lag not in (5,15,60) or self.fraction not in (.01,.1,1.)
                or self.slip not in (.0005,.002)):
            raise ValueError("frozen sensitivity only")


def groups(out):
    files,_=route_map(out)
    cohort=defaultdict(list)
    signatures=set()
    for r in chosen(out):
        row=normalized(r)
        key=row["policy"],row["entry"],row["coin"]
        if key in signatures:
            raise ValueError("flow would be reused")
        signatures.add(key)
        t,b=row["entry"],row["sale"]
        tenor=(b-300000-t)/DAY
        if (tenor!=float(r["tenor"]) or tenor<14 or row["source"]!="REPORTED"
                or not 0<float(r["quoted"])<.2 or not row["settle"]>0):
            raise ValueError("eligibility")
        frames={}
        for k in LEGS:
            target=job(row,k)
            item=read(files[target])
            if (job(item["plan"],k)!=target or item["status"]!="VERIFIED"
                    or item["clock"]!=target[1] or item["kind"]!=k):
                raise ValueError("unverified file")
            frames[k]=windows(item["rows"],target[1],1 if k=="spot_entry" else -1,STEP)
            if k=="spot_entry":
                frames["flatten"]=windows(item["rows"],t,-1,STEP)
        row.update(tenor=tenor,bill=float(r["quoted"]))
        cohort[row["policy"]].append((row,frames))
    return cohort


def cushion(q,f):
    return q*(1-S)-N/f*(1+F)


def solve(row,f,p,q,basis_cost,cfg):
    # f and p include entry impact. Evaluate the flat spot scenario before pairing.
    rest=cushion(q,f)
    pad=rest*f/N
    future=(N/p*(1-F)+rest)
    cash=future*p*(1-cfg.slip)*(1-S)
    gate=(row["bill"]+.02)*row["tenor"]/365
    qualifies=COIN_PAD<=pad<=.015 and cash>=basis_cost*(1+gate)
    return dict(qualifies=qualifies,extra_coin=rest,extra=pad,
                flat_gain=cash/basis_cost-1,required=gate)


def dispose(q,books,first,cfg,grid):
    """Observed sale path. Proceeds from full tradable grids only, no stale carry."""
    if q<=0 or grid<=0 or not isfinite(q+grid):
        raise ValueError("quantity")
    cash=0.
    sold=0.
    last=None
    uses=0
    largest=0.
    for i in range(first,LEN):
        if i not in books:
            continue
        price,qty,_,_=books[i]
        left=q-sold
        ask=price*(1-cfg.slip)
        size=floor(min(qty*cfg.fraction,left)/grid+1e-10)*grid
        if size*ask<MIN_SALE:
            continue
        if size>left+grid*1e-7 or size>qty*cfg.fraction+grid*1e-7:
            raise ValueError("overfill")
        largest=max(largest,size/qty)
        sold+=size
        cash+=size*ask*(1-S)
        last=i
        uses+=1
        if q-sold<grid-1e-10*grid:
            break
    left=max(0.,q-sold)
    # Only write off dust if there was a price on an actual disposal bin.
    value=None if last is None else books[last][0]*left
    complete=last is not None and (left<grid or value<MIN_SALE)
    return dict(closed=complete,received=cash,sold=sold,remainder=left,
                residual_mark=value,last_bin=last,used_bins=uses,peak_share=largest)


def sequence(r,frames,budget,cfg):
    """Spot first. Never pledge proposed, delayed or missing coin to the hedge."""
    if not isfinite(budget) or budget<0:
        raise ValueError("cash")
    step=GRIDS[r["coin"]]
    if N%r["unit"] or r["settle"]<=0:
        raise ValueError("face")
    inverse=frames["inverse"]
    buy=frames["spot_entry"]
    i=0
    reservations=0.
    coins=0.
    hedged=0
    raw_pad=[]
    attempts=[]
    forced=None
    skipped=Counter()
    # signal i, buy i+1, wait lag after buy bin, ask for next three bins,
    # keep at least five more bins for the failed-hedge sale.
    lag=cfg.lag//STEP
    while i+2+lag+3<=LEN-5:
        signal=i
        j=i+1
        i+=1
        if signal not in inverse or signal not in buy:
            skipped["NO_PREVIOUS_JOINT_PRINT"]+=1
            continue
        raw,qty,*_=inverse[signal]
        offer,sqty,*_=buy[signal]
        f0=raw*(1-cfg.slip)
        expected=ceil((N/f0*(1.005+F)/(1-S))/step)*step
        if min(qty*cfg.fraction*r["unit"]/N,sqty*cfg.fraction/expected)<1:
            skipped["INDICATION_SIZE"]+=1
            continue
        # A price ceiling fixed using the previous bin and uncommitted funds.
        ceiling=min(offer*(1+cfg.slip)*1.002,(budget-reservations)/expected)
        if ceiling<offer*(1+cfg.slip)-1e-10:
            skipped["CASH"]+=1
            continue
        p0=offer*(1+cfg.slip)
        view=solve(r,f0,p0,expected,expected*p0,cfg)
        if not view["qualifies"]:
            skipped["INDICATION_ECONOMICS"]+=1
            continue
        if j not in buy:
            skipped["NEXT_SPOT_ABSENT"]+=1
            continue
        px,avail,*_=buy[j]
        paid_px=px*(1+cfg.slip)
        if paid_px>ceiling or avail*cfg.fraction<expected:
            skipped["NEXT_SPOT_LIMIT_OR_SIZE"]+=1
            continue
        cost=expected*paid_px
        reservations+=cost
        if reservations>budget+1e-7:
            raise ValueError("budget")
        trial=dict(signal=signal,buy_bin=j,qty=expected,paid=cost,spot=paid_px,
                   spot_share=expected/avail,first_eligible=j+1+lag)
        attempts.append(trial)
        for k in range(j+1+lag,j+4+lag):
            if k not in inverse:
                continue
            base,avail,*_=inverse[k]
            f=base*(1-cfg.slip)
            if avail*cfg.fraction*r["unit"]<N:
                continue
            check=solve(r,f,paid_px,expected,cost,cfg)
            if not check["qualifies"]:
                continue
            # Only now has a short leg been assumed. Do not use the realized exit
            # in any remaining selection. Accumulate coin at entry separately.
            trial.update(result="PAIR",inverse_bin=k,inverse=f,share=N/r["unit"]/avail,**check)
            raw_pad.append(check["extra"])
            coins+=check["extra_coin"]
            hedged+=1
            i=k+1
            break
        else:
            trial["result"]="RETURN_SPOT"
            forced=dispose(expected*(1-S),frames["flatten"],j+4+lag,cfg,step)
            break
    mature=coins+hedged*N/r["settle"]*(1-F)
    sale=dispose(mature,frames["spot_exit"],0,cfg,step) if hedged else None
    blocked=[]
    for name,x in (("RETURN",forced),("DELIVERY",sale)):
        if x and not x["closed"]:
            blocked.append(name)
    receipt=sum(x["received"] for x in (forced,sale) if x)
    back_pnl=forced["received"]-attempts[-1]["paid"] if forced and forced["closed"] else None
    pnl=None if blocked else receipt-reservations
    row=dict(state="OPEN_"+("_".join(blocked)) if blocked else (
                 "PAIRED" if hedged else "ONLY_SPOT" if forced else "SKIPPED"),
             buys=len(attempts),pairs=hedged,face=N*hedged,returned=int(forced is not None),
             budget=budget,paid=reservations,proceeds=receipt,net=pnl,
             at_risk=max((x["paid"] for x in attempts),default=0.),
             min_pad=min(raw_pad,default=None),max_pad=max(raw_pad,default=None),
             failed_leg_net=back_pnl,unlocked=forced,settled=sale,ignored=dict(skipped))
    if len(attempts)!=hedged+int(forced is not None):
        raise ValueError("coin accounting")
    return row,attempts


def transfer_ranges(rows):
    spans=[]
    for r in rows:
        # Fund the full cap three days before each scheduled invitation, even if
        # nothing fills, and allow three days after the last required sale.
        a=max(START,r["entry"]-3*DAY)
        b=min(END,(r["sale"] if r["pairs"] else r["entry"])+300000+3*DAY)
        if a>=b:
            raise ValueError("date")
        if spans and spans[-1][1]>=a:
            spans[-1]=(spans[-1][0],max(spans[-1][1],b))
        else:
            spans.append((a,b))
    return tuple(spans)


def strategy(mode,panel,cfg,ref,liquid):
    allocated=cfg.amount*cfg.venue
    slots=3 if mode=="three_sleeves" else 1
    rows=[]
    chunks=[]
    done=0.
    prior=START
    batches=defaultdict(list)
    stop=False
    for q,b in panel:
        if q["policy"]!=mode:
            raise ValueError("different invitations")
        batches[q["entry"]].append((q,b))
    for t,items in sorted(batches.items()):
        if t<prior or len(items)>slots or len({q["coin"] for q,b in items})<len(items):
            raise ValueError("overlap")
        cap=min(allocated,allocated+done)
        if cap<0:
            raise ValueError("deficit")
        for q,frames in items:
            x,lots=sequence(q,frames,cap/slots,cfg)
            fields=dict(policy=mode,**vars(cfg),contract=q["contract"],coin=q["coin"],
                        entry=t,sale=q["sale"],entry_utc=utc(t),sale_utc=utc(q["sale"]))
            rows.append(dict(**fields,**x))
            for lot in lots:
                chunks.append(dict(**fields,**lot))
            if x["net"] is None:
                stop=True
            else:
                done+=x["net"]
            prior=max(prior,q["sale"]+300000)
        if stop:
            break
    if not rows:
        raise ValueError("no invitations")
    if abs(sum(x["paid"] for x in rows)-sum(q["paid"] for q in chunks))>1e-6:
        raise ValueError("duplicated debit")
    s=transfer_ranges(rows)
    # Keep balances conserved in the temporary-funding comparison. The same
    # exposure caps and observed transactions are used across financing cases.
    transfer_balance=allocated
    cursor=START
    if not stop:
        for a,b in s:
            transfer_balance*=1+liquid(cursor,a)
            transfer_balance+=sum(r["net"] for r in rows if a<=r["entry"]<b)
            cursor=b
        transfer_balance*=1+liquid(cursor,END)
    income=transfer_balance-allocated-done
    outside=(cfg.amount-allocated)*ref
    if not stop and abs(sum(x["proceeds"]-x["paid"] for x in rows)-done)>1e-6:
        raise ValueError("proceeds")
    terminal=dict(cash_zero=done,permanent=done+outside,transfer=done+outside+income)
    years=(END-START)/DAY
    rate={k+"_cagr":ann(1+p/cfg.amount,years) if not stop else None for k,p in terminal.items()}
    return (dict(policy=mode,**vars(cfg),invitations=len(panel),observations=len(rows),
              skipped=sum(x["state"]=="SKIPPED" for x in rows),
              status="OPEN" if stop else "CONDITIONAL",buy_count=len(chunks),
              paired=sum(x["pairs"] for x in rows),dates_with_pairs=len(set(x["entry"] for x in rows if x["pairs"])),
              failed=sum(x["returned"] for x in rows),
              expense_of_unpaired=None if stop else sum(x["failed_leg_net"] or 0 for x in rows),
              max_single=max(x["at_risk"] for x in rows),
              min_buffer=min((x["min_pad"] for x in rows if x["pairs"]),default=None),
              gross_paid=sum(x["paid"] for x in rows),
              revenue=done if not stop else None,
              outside_interest=outside,venue_idle_interest=None if stop else income,
              bound_days=sum((b-a)/DAY for a,b in s),benchmark=ann(1+ref,years),
              bill_dollars=cfg.amount*ref,**rate),rows,chunks)


def build(out):
    panel=groups(out)
    bank=rates()
    ref=accrue(bank,START,END)
    @lru_cache(None)
    def liquid(a,b):
        return accrue(bank,a,b)
    total=[]
    ledger=[]
    pieces=[]
    choices=[]
    for mode in MODES:
        for capital in (1000,5000,10000):
            for venue in (.05,.20,1.):
                for lag in (5,15,60):
                    for fraction in (.01,.10,1.):
                        for slip in (.0005,.002):
                            cfg=Terms(capital,venue,lag,fraction,slip)
                            x,rows,lots=strategy(mode,panel[mode],cfg,ref,liquid)
                            total.append(x)
                            if cfg==Terms():
                                choices.append(x)
                            ledger.extend(rows)
                            pieces.extend(lots)
    if len(total)!=486 or len(choices)!=3:
        raise ValueError("grid drift")
    for k,rows in (("summary",total),("ledger",ledger),("pieces",pieces)):
        export_csv(out/("slices_"+k+".csv"),rows)
    described=[x for x in total if x["revenue"] is not None]
    return artifact(out,"slices",dict(rows=len(total),status=dict(Counter(x["status"] for x in total)),
                with_pairs=sum(x["paired"]>0 for x in described),
                permanent_above=sum(x["permanent_cagr"]>x["benchmark"] for x in described),
                transfer_above=sum(x["transfer_cagr"]>x["benchmark"] for x in described),
                primary=choices,note="Observed-flow scenarios on previously selected invitations. No execution evidence."))


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("out",type=Path)
    a=build(parser.parse_args().out)
    print(a["status"],a["with_pairs"],a["permanent_above"],a["transfer_above"])
