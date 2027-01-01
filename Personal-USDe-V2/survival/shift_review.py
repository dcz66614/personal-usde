"""Post-hypothesis robustness and leave-one-opportunity-out checks for T37."""
from __future__ import annotations
from collections import defaultdict,Counter
import csv
from functools import lru_cache
from itertools import product
from pathlib import Path
from .shift import (assess,calendar,episodes,inputs,MODES,Terms,START,END,rates,accrue,artifact,export_csv,utc)

KEY=("policy","amount","venue","fraction","after_days","transfer_bp")
DELAYS=set(product((5,15,60),(.0005,.002)))
CELLS=set(product((0,1,3),(0,5,20)))
EPS=1.e-6


def conditioned(rows):
    """Every planned case in each family is required, even if estimated revenue is zero."""
    cells=defaultdict(dict)
    for r in rows:
        key=tuple(r[k] for k in KEY)
        d=r["lag"],r["slip"]
        if d in cells[key] or d not in DELAYS:
            raise ValueError("duplicate or unknown scenario")
        cells[key][d]=r
    groups=[]
    for key,sub in sorted(cells.items()):
        if set(sub)!=DELAYS:
            raise ValueError("incomplete friction grid")
        excess=[r["excess"] for r in sub.values() if r["status"]=="CONDITIONAL"]
        groups.append(dict(zip(KEY,key),valid=len(excess),wins=sum(v>EPS for v in excess),
                        low=min(excess) if len(excess)==6 else None,high=max(excess,default=None),
                        all_six=len(excess)==6 and min(excess)>EPS))
    return groups


def timing_audit(groups):
    sets=defaultdict(dict)
    for r in groups:
        key=tuple(r[k] for k in KEY[:4])
        pair=r["after_days"],r["transfer_bp"]
        if pair in sets[key]:
            raise ValueError("repeated transfer group")
        sets[key][pair]=r
    outcome=[]
    for key,q in sorted(sets.items()):
        if set(q)!=CELLS:
            raise ValueError("timing grid")
        def ok(pairs):
            return all(q[p]["all_six"] for p in pairs)
        outcome.append(dict(zip(KEY[:4],key),robust_cell_count=sum(x["all_six"] for x in q.values()),
              every_time=ok(CELLS),both_reaction_0=ok([(1,0),(3,0)]),
              both_reaction_5=ok([(1,5),(3,5)]),both_reaction_20=ok([(1,20),(3,20)]),
              both_reaction_all=ok([(d,f) for d,f in CELLS if d])))
    return outcome


def omit(plan,when,lag):
    """Same invitation and transfer clock. No executable volume on the omitted date."""
    z=[]
    seen=False
    for first,t,n,items in plan:
        if t==when and items:
            adjusted=[]
            for r,f in items:
                a,b=(r,f) if lag==0 else f[lag]
                if not b["inverse"] and not b["spot_entry"]:
                    raise ValueError("unexpected empty tape")
                changed=dict(b,inverse={},spot_entry={},flatten={})
                adjusted.append((r,{lag:(a,changed)} if lag else changed))
            seen=True
        else:
            adjusted=items
        z.append((first,t,n,adjusted))
    if not seen:
        raise ValueError("no such invitation")
    return z


def read_fixed(path):
    with path.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            yield {**{k:r[k] for k in ("policy","status")},
                   **{k:int(r[k]) for k in ("amount","after_days","transfer_bp","lag")},
                   **{k:float(r[k]) for k in ("fraction","slip","venue")},
                   "excess":float(r["excess"]) if r["excess"] else None}


def build(out):
    bank=rates()
    bill=accrue(bank,START,END)
    @lru_cache(None)
    def liquid(a,b):
        return accrue(bank,a,b)
    panel,_=inputs(out,bank)
    cal=calendar()
    plans={m:episodes(panel[m],cal) for m in MODES}
    rows=list(read_fixed(out/"shift_summary.csv"))
    groups=conditioned(rows)
    cross=timing_audit(groups)
    if len(rows)!=4374 or len(groups)!=729 or len(cross)!=81:
        raise ValueError("reference count")
    robust={tuple(g[k] for k in KEY) for g in groups if g["all_six"]}
    audits=[]
    paths=[]
    for r in rows:
        if r["status"]!="CONDITIONAL" or r["excess"]<=EPS:
            continue
        labels={k:r[k] for k in (*KEY,"lag","slip")}
        lag,fee,mode=r["after_days"],r["transfer_bp"],r["policy"]
        a=plans[mode]
        cfg=Terms(**{k:r[k] for k in ("amount","venue","fraction","lag","slip")})
        baseline,sales,lots,ledger=assess(a,mode,cfg,lag,fee,liquid,bill,True)
        if abs(baseline["excess"]-r["excess"])>1.e-7:
            raise ValueError("replay disagreement")
        by_date={z["check"]:z.get("system_return",0.) for z in ledger}
        delta=[]
        for first,t,n,items in a:
            if not items:
                continue
            new=omit(a,t,lag)
            alt=assess(new,mode,cfg,lag,fee,liquid,bill)[0]
            stat=dict(**labels,check=utc(t),date_pnl=by_date[utc(t)],original_excess=r["excess"],
                   omitted_excess=alt["excess"],status=alt["status"],
                   original_pairs=baseline["pairs"],new_pairs=alt["pairs"],new_missed=alt["missed_rows"])
            audits.append(stat)
            delta.append(stat)
        if len(delta)!=7:
            raise ValueError("expected seven quarters")
        possible=[x for x in delta if x["omitted_excess"] is not None]
        worst=min(possible,key=lambda x:x["omitted_excess"]) if len(possible)==7 else {}
        profit=max(by_date.values())
        paths.append(dict(**labels,initial_excess=r["excess"],
            friction_robust=tuple(r[k] for k in KEY) in robust,
            wins_after_drop=sum(x["omitted_excess"]>EPS for x in possible),
            weakest_date_omitted=worst.get("check"),min_excess=worst.get("omitted_excess"),
            survives_every_omission=bool(worst and worst["omitted_excess"]>EPS),
            largest_day_carry=profit,
            still_above_if_day_gross_lost=r["excess"]-profit>EPS))
    breakdown=[]
    for lag,fee in sorted(CELLS):
        q=[r for r in groups if (r["after_days"],r["transfer_bp"])==(lag,fee)]
        p=[r for r in paths if (r["after_days"],r["transfer_bp"])==(lag,fee)]
        good=[r for r in q if r["all_six"]]
        def omit_ok(f):
            z=[r for r in p if r["survives_every_omission"] and r["fraction"]<=f]
            return sum(k==6 for k in Counter(tuple(r[n] for n in KEY) for r in z).values())
        breakdown.append(dict(after_days=lag,fee=fee,groups=len(q),all_six=len(good),
                       all_six_up_to_tenth=sum(r["fraction"]<=.10 for r in good),
                       all_six_up_to_one_pct=sum(r["fraction"]==.01 for r in good),
                       positive=len(p),leave_one=sum(x["survives_every_omission"] for x in p),
                       leave_one_up_to_tenth=sum(x["survives_every_omission"] and x["fraction"]<=.1 for x in p),
                       full_robust=omit_ok(1.),full_robust_to_tenth=omit_ok(.1)))
    for k,q in (("groups",groups),("timing",cross),("paths",paths),("omitted",audits),("cells",breakdown)):
        export_csv(out/("shift_review_"+k+".csv"),q)
    return artifact(out,"shift_review",dict(groups=len(groups),baseline=len(paths),omissions=len(audits),
        cells=breakdown,both_dates=sum(x["both_reaction_0"] for x in cross),
        every_timing=sum(r["every_time"] for r in cross),
        both_all_fees=sum(x["both_reaction_all"] for x in cross),
        note="Post-selection stress. No new dates are added when removing flow. A skipped transfer may become possible."))


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    x=build(p.parse_args().out)
    print(x["groups"],x["baseline"],x["omissions"])
