"""Reaction, committed cash, and missed invitations. No peek at a later selected day."""
from __future__ import annotations
from collections import Counter,defaultdict
from functools import lru_cache
from pathlib import Path
from .collect_shift import path,items,deferred
from .collect_ladder_ticks import MODES, job
from .common import utc,day,timestamp,accrue,rates,read,CAPTURE,START,END,DAY,HOUR,ann,artifact,export_csv
from .slices import Terms,groups,sequence,windows,STEP


def calendar():
    out={}
    for p in sorted((CAPTURE/"settle").glob("BTCUSD_*.json.gz")):
        x=read(p)
        end=x["expiry"]
        first=timestamp(day(end)[:4]+"-%02d-01"%(int(day(end)[5:7])-2))+8*HOUR
        if first in out or not START<=first<end<END:
            raise ValueError("quarter identity")
        out[first]=tuple(t for t in range(first,first+76*DAY,7*DAY) if t+14*DAY<=end)
    if len(out)!=12:
        raise ValueError("calendar coverage")
    return dict(sorted(out.items()))


def inputs(out,bank):
    if read(CAPTURE/"shift"/"plan.json")!=items(out):
        raise ValueError("date drift")
    cohort=groups(out)
    source={}
    for lag in (1,3):
        for mode in MODES:
            for row,frames in cohort[mode]:
                shifted=deferred(row,lag)
                shifted.update(bill=max(row["bill"],bank[shifted["entry"]//DAY*DAY]),tenor=row["tenor"]-lag)
                later={"spot_exit":frames["spot_exit"]}
                for leg,sign in (("inverse",-1),("spot_entry",1)):
                    file=path(shifted,leg,lag)
                    item=read(file)
                    clock=shifted["entry"]
                    if (item["kind"]!=leg or item["clock"]!=clock or item["status"]!="VERIFIED"
                            or job(item["plan"],leg)!=job(shifted,leg)):
                        raise ValueError("flow gap")
                    later[leg]=windows(item["rows"],clock,sign,STEP)
                    if leg=="spot_entry":
                        later["flatten"]=windows(item["rows"],clock,-1,STEP)
                    z=item["source"]
                    source[file.name]=dict(filename=file.name,source=z["url"],sha256=z["sha256"],
                                           compressed=z["length"],archive_rows=item["archive_rows"],
                                           day=day(clock),lag=lag,records=len(item["rows"]))
                frames[lag]=(shifted,later)
    if len(source)!=72:
        raise ValueError("archive count")
    return cohort,list(source.values())


def episodes(panel,dates):
    """The original choices are frozen. Inactive checks also require cash prepositioning."""
    targets=defaultdict(list)
    for q,f in panel:
        t=q["entry"]
        if q["coin"] in {x[0]["coin"] for x in targets[t]}:
            raise ValueError("duplicate name")
        targets[t].append((q,f))
    seen=set()
    outcome=[]
    for first,grid in dates.items():
        candidates=[d for d in grid if d in targets]
        if len(candidates)>1 or not grid or grid[0]!=first:
            raise ValueError("one opportunity per quarter")
        last=candidates[0] if candidates else grid[-1]
        trials=sum(x<=last for x in grid)
        outcome.append((first,last,trials,targets.get(last,[])))
        if candidates:
            seen.add(last)
    if seen!=set(targets):
        raise ValueError("lost dates")
    return outcome


def assess(plan,mode,cfg,lag,fee,liquid,ref,detail=False):
    """Transfers are on the full initial venue budget. Conservative, scheduled fees.
    For lag zero, keep funds reserved for each weekly attempt, even one rejected.
    Lag one or three needs the cash back in time for each fresh transfer.
    """
    if mode not in MODES or lag not in (0,1,3) or fee not in (0,5,20):
        raise ValueError("scenario")
    initial=cfg.amount*cfg.venue
    slots=3 if mode=="three_sleeves" else 1
    outside=(cfg.amount-initial)*ref
    nav=initial
    position=False
    release=cursor=START
    days=pnl=income=sensitivity=0.
    cycles=missed=selected=checks=0
    stop=None
    logs=[]
    pieces=[]
    episodes_log=[]
    fixed=initial*fee/10000
    def credit(a,b):
        nonlocal nav,income,sensitivity
        if a>b:
            raise ValueError("cash clock")
        z=liquid(a,b)
        income+=nav*z
        nav*=1+z
        sensitivity*=1+z
    for first,t,n,items_ in plan:
        if len(items_)>slots:
            raise ValueError("slot count")
        selected+=len(items_)
        checks+=n
        # Even checks that lead to no trade require prescheduled cash availability.
        if lag and not items_:
            continue
        a=max(START,(t if lag else first-3*DAY))
        if position and release>a and lag:
            missed+=len(items_)
            episodes_log.append(dict(check=utc(t),state="PRIOR_CASH_IN_TRANSIT",next_ready=utc(release)))
            continue
        if not position or release<a or (lag and release==a):
            if position:
                days+=(release-cursor)/DAY
                cursor=release
            credit(cursor,a)
            position=True
            cursor=a
            cycles+=1
            # Fixed full-cycle cost reserved at launch, before any entry.
            nav-=fixed
            sensitivity+=1
            if nav<=0:
                stop="FUNDING_DEFICIT"
                break
        cap=min(nav,initial)
        pnl_group=paid=0.
        # If enough flow does not print we release after the observation window.
        end=t+lag*DAY+300000
        open_leg=False
        for r,f in items_:
            if lag:
                r,f=f[lag]
            if r["entry"]!=t+lag*DAY or r["tenor"]<14:
                raise ValueError("tenor")
            z,lots=sequence(r,f,cap/slots,cfg)
            rec=dict(check=utc(t),applied=utc(r["entry"]),contract=r["contract"],tenor=r["tenor"],
                     floor_quote=r["bill"],**z)
            logs.append(rec)
            pieces.extend(dict(contract=r["contract"],applied=rec["applied"],**lot) for lot in lots)
            paid+=z["paid"]
            if z["net"] is None:
                open_leg=True
            else:
                pnl_group+=z["net"]
            if z["pairs"]:
                end=max(end,r["sale"]+300000)
        if paid>cap+1e-6:
            raise ValueError("cap breach")
        if open_leg:
            stop="OPEN"
            break
        pnl+=pnl_group
        nav+=pnl_group
        if nav<0:
            raise ValueError("borrowed funds")
        release=min(END,max(release,end+3*DAY))
        episodes_log.append(dict(check=utc(t),first=utc(first),checks=n,state="PROCESSED",
                  selected=len(items_),cap=cap,system_return=pnl_group,paid=paid,available=utc(release)))
    if position:
        days+=(release-cursor)/DAY
        cursor=release
    credit(cursor,END)
    if abs(nav-initial-pnl-income+fixed*cycles)>1e-5:
        raise ValueError("cash drift")
    if not stop and abs(sum(x["proceeds"]-x["paid"] for x in logs)-pnl)>1e-6:
        raise ValueError("unreconciled events")
    money=nav-initial+outside
    y=(END-START)/DAY
    threshold=ref*cfg.amount
    # Maximum cost at a fixed set of lots. More fees can change the discrete allocation.
    cost_at_zero_size_change=((money-threshold)/sensitivity+fixed if sensitivity>0 else None)
    labels=dict(policy=mode,**vars(cfg),after_days=lag,transfer_bp=fee)
    result=dict(**labels,status=stop or "CONDITIONAL",checks=checks,invitations=selected,
         missed_rows=missed,matched_rows=sum(x["pairs"]>0 for x in logs),
         spot_buys=len(pieces),pairs=sum(x["pairs"] for x in logs),forced=sum(x["returned"] for x in logs),
         cycles=cycles,days=days if not stop else None,cost=fixed*cycles,
         peak_leg=max((x["paid"] for x in pieces),default=0.),
         unpaired_pnl=sum(r["failed_leg_net"] or 0. for r in logs) if not stop else None,
         carry=pnl if not stop else None,venue_interest=income if not stop else None,other_interest=outside,
         profit=money if not stop else None,excess=money-threshold if not stop else None,
         cagr=ann(1+money/cfg.amount,y) if not stop else None,
         bill_cagr=ann(1+ref,y),bill_gain=threshold,
         same_size_cost_per_cycle=cost_at_zero_size_change if not stop else None,
         same_size_bp=cost_at_zero_size_change/initial*1e4 if not stop and sensitivity>0 else None)
    def label(rows):
        return [dict(**labels,**r) for r in rows] if detail else []
    return result,label(logs),label(pieces),label(episodes_log)


def build(out):
    bank=rates()
    whole=accrue(bank,START,END)
    @lru_cache(None)
    def liquid(a,b):
        return accrue(bank,a,b)
    panel,files=inputs(out,bank)
    cal=calendar()
    total=[]
    cash=[]
    pieces=[]
    details=[]
    focus=[]
    for mode in MODES:
        agenda=episodes(panel[mode],cal)
        for amount in (1000,5000,10000):
            for venue in (.05,.20,1.):
                for delay in (5,15,60):
                    for share in (.01,.1,1.):
                        for slip in (.0005,.002):
                            cfg=Terms(amount,venue,delay,share,slip)
                            main=cfg==Terms()
                            for wait in (0,1,3):
                                for fee in (0,5,20):
                                    x,d,z,g=assess(agenda,mode,cfg,wait,fee,liquid,whole,main)
                                    total.append(x)
                                    if main:
                                        focus.append(x)
                                    cash.extend(g)
                                    pieces.extend(z)
                                    details.extend(d)
    if len(total)!=4374 or len(focus)!=27:
        raise ValueError("missing sensitivity")
    grid=[]
    for wait in (0,1,3):
        for fee in (0,5,20):
            sub=[x for x in total if (x["after_days"],x["transfer_bp"])==(wait,fee)]
            survivors=[x for x in sub if x["status"]=="CONDITIONAL"]
            good=[x for x in survivors if x["excess"]>1e-6]
            grid.append(dict(after_days=wait,fee=fee,n=len(sub),complete=len(survivors),
                  positive_size=sum(r["pairs"]>0 for r in survivors),better=len(good),
                  better_at_10pct_or_less=sum(x["fraction"]<=.1 for x in good),
                  better_at_1pct=sum(x["fraction"]==.01 for x in good),
                  better_at_slip20=sum(x["slip"]==.002 for x in good)))
    for key,rows in (("files",files),("summary",total),("grid",grid),("primary",focus),
                     ("cash",cash),("pieces",pieces),("ledger",details)):
        export_csv(out/("shift_"+key+".csv"),rows)
    return artifact(out,"shift",dict(rows=len(total),status=dict(Counter(x["status"] for x in total)),
         grid=grid,primary=focus,
         note="Calendar days. Extra capacity is never bought on credit. All paths are conditional on hypothetical taker fills."))


if __name__=="__main__":
    import argparse
    a=argparse.ArgumentParser()
    a.add_argument("out",type=Path)
    x=build(a.parse_args().out)
    print(x["status"],[(y["after_days"],y["fee"],y["better"]) for y in x["grid"]])
