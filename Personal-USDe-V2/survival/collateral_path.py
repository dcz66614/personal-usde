"""Conditional bounds for real-time collateral, using paired minute extrema, not joint ticks."""
from __future__ import annotations
from collections import Counter
from pathlib import Path
import argparse
import csv
from .common import CAPTURE,export_csv,artifact,metrics,utc,timestamp
from .needle import archive,MIN
from .unwind_loss import MARGINS

RATIOS=(0.,.5,.68,.8,.9,.98,1.)
BUFFER=(1,2)
RULES=(("index",0),("index",1),("index",5),("spot",0))
EPS=1.e-12
OUTCOMES=("FORCED","AMBIGUOUS","UNKNOWN","ABOVE")


def extrema(books,asset,cap):
    """Prior completed minutes cap the credit, not the current mark. No carry of empty spot prints."""
    if (asset,cap) not in RULES:
        raise ValueError("out of grid")
    values={i:(x.l,x.h) for i,x in books[asset].items()
            if asset=="index" or x.count and x.volume>0}
    out={}
    for i,(lo,hi) in values.items():
        if i<0:
            continue
        if cap:
            if not all(z in values for z in range(i-cap,i)):
                continue
            earlier=min(values[z][0] for z in range(i-cap,i))
            lo,hi=min(earlier,lo),min(earlier,hi)
        out[i]=(lo,hi)
    return out


def demand(mark,future,cushion,k,maintenance=.05):
    if not future>0 or k not in BUFFER or cushion<0 or maintenance not in (.05,.08):
        raise ValueError("positive face and selected buffer")
    hits=[]
    step=None
    for j,z in enumerate(mark):
        x=z.h/future
        if x>1.5 and step is None:
            step=j
        # If the high cannot require cross credit, no missing reference in that minute matters.
        need=x*(1+k*maintenance+.015)-.99-.97*cushion
        if need>=-EPS:
            if step is None:
                raise ValueError("step not yet applicable in declared p grid")
            hits.append((j,max(0.,need)))
    return hits,step


def envelope(hits,reference,future):
    # At mark high the other price must be within [lo,hi] if both proxies apply continuously.
    lower=upper=None
    lo_at=hi_at=None
    unknown=0
    for j,need in hits:
        pair=reference.get(j)
        if pair is None:
            unknown+=1
            continue
        lo,hi=pair
        if not 0<lo<=hi:
            raise ValueError("bad reference")
        a,b=need*future/hi,need*future/lo
        if lower is None or a>lower:
            lower,lo_at=a,j
        if upper is None or b>upper:
            upper,hi_at=b,j
    return dict(pressure_minutes=len(hits),unknown_minutes=unknown,
                floor=lower,observed_ceiling=upper,ceiling=upper if not unknown else None,
                floor_at=lo_at,observed_ceiling_at=hi_at)


def classify(bound,h,cut=0.):
    """For this grid any support-dependent minute already exceeds the activation threshold."""
    if not 0<=h<=1 or not 0<=cut<=1:
        raise ValueError("recognition range")
    if not bound["pressure_minutes"]:
        return "ABOVE"
    effective=max(0.,h-cut)
    if effective==0. or bound["floor"] is not None and bound["floor"]>=effective-EPS:
        return "FORCED"
    if bound["unknown_minutes"]:
        return "UNKNOWN"
    if bound["ceiling"]>=effective-EPS:
        return "AMBIGUOUS"
    return "ABOVE"


def read_days(base):
    with (base/"unwind_loss_days.csv").open(encoding="utf-8-sig",newline="") as f:
        cases=[r for r in csv.DictReader(f) if r["status"]=="SCREENED"]
    with (base/"unwind_loss_hits.csv").open(encoding="utf-8-sig",newline="") as f:
        old={(r["symbol"],r["day"],float(r["margin"])):r for r in csv.DictReader(f)}
    if len(old)!=len(cases)*len(MARGINS) or not cases:
        raise ValueError("selection")
    for row in cases:
        s,d=row["symbol"],row["day"]
        start=timestamp(d)
        bars={}
        for key in ("mark","index","spot","swap"):
            today,_=archive(CAPTURE/"needle",s,start,key,True)
            if key=="index":
                yesterday,_=archive(CAPTURE/"needle",s,start-1440*MIN,key,False)
                today=yesterday|today
            bars[key]=today
        if set(bars["mark"])!=set(range(1440)):
            raise ValueError("incomplete mark path")
        yield s,d,start,bars,{p:old[(s,d,p)] for p in MARGINS}


def status(s,d,b):
    # Only the notices explicitly recorded in B69 / B15. No complete delisting master.
    published={"ALPACAUSDT":"2025-04-24","PDAUSDT":"2025-04-24","VIBUSDT":"2025-04-24",
               "WINGUSDT":"2025-04-24","HIFIUSDT":"2025-09-03","BAKEUSDT":"2025-09-03",
               "SLFUSDT":"2025-09-03"}.get(s)
    cutoff=540 if s=="ALPACAUSDT" and d=="2025-04-30" else 1440
    printed=sorted(j for j,v in b["swap"].items() if 0<=j<1440 and v.volume and v.count)
    prior=sorted(j for j in printed if j<cutoff)
    gap=max(v-u-1 for u,v in zip([-1]+prior,prior+[cutoff]))
    return dict(symbol=s,day=d,cutoff_exclusive=cutoff,notice=published,
                excluded_by_known_notice=bool(published and d>published),
                last_print=printed[-1] if printed else None,
                pre_cut_printed=len(prior),pre_cut_longest_empty=gap,post_cut_printed=len(printed)-len(prior),
                trailing_unprinted=1439-printed[-1] if printed else 1440)


def describe(x,source,b,intervals,f,t):
    j=x["floor_at"]
    if j is None:
        return {}
    return dict(floor_time=utc(t+j*MIN),floor_mark_high=b["mark"][j].h,
           floor_raw_high=b[source][j].h,floor_raw_low=b[source][j].l,
           credited_lo=intervals[j][0],credited_hi=intervals[j][1],
           relative_mark_high=b["mark"][j].h/f,
           mark_to_reference_high=b["mark"][j].h/b[source][j].h-1,
           future_prints=b["swap"][j].count if j in b["swap"] else None)


def analyse(out):
    records=[]
    audit=[]
    diagnostics=[]
    for s,d,t,books,ref in read_days(out):
        meta=status(s,d,books)
        audit.append(meta)
        end=meta["cutoff_exclusive"]
        marks=[books["mark"][i] for i in range(1440)]
        bounds={(asset,n):extrema(books,asset,n) for asset,n in RULES}
        for k in BUFFER:
            for p in MARGINS:
                f=float(ref[p]["future_prior"])
                hits,begin=demand(marks[:end],f,p,k)
                if k==1 and ((ref[p]["crossed"]=="True")!=bool(hits)
                      or hits and ref[p]["utc"]!=utc(t+hits[0][0]*MIN)):
                    raise ValueError("inconsistent uncredited crossing")
                for (asset,n),intervals in bounds.items():
                    result=envelope(hits,intervals,f)
                    tag=dict(symbol=s,day=d,source=asset,cap_minutes=n,margin=p,coverage=k,
                         future_entry=f,excluded_by_known_notice=meta["excluded_by_known_notice"])
                    records.append(dict(**tag,through_exclusive=end,shock_start=begin,
                         first_uncredited=hits[0][0] if hits else None,**result,
                         **describe(result,asset,books,intervals,f,t)))
                    if end<1440:
                        for rule,maint,stop in (("ARCHIVE_ONLY_DO_NOT_TRADE",.05,1440),
                                ("BEFORE_SETTLEMENT_FIXED_GRID",.05,end),
                                ("BEFORE_SETTLEMENT_8PCT",.08,end)):
                            checks,_=demand(marks[:stop],f,p,k,maint)
                            emp=envelope(checks,intervals,f)
                            diagnostics.append(dict(**tag,through_exclusive=stop,rule=rule,
                                maintenance=maint,first_uncredited=checks[0][0] if checks else None,
                                **emp,**describe(emp,asset,books,intervals,f,t)))
    return records,audit,diagnostics


def build(out):
    records,audit,diagnostics=analyse(out)
    table=[]
    needs=[]
    for asset,cap in RULES:
        for k in BUFFER:
            for p in MARGINS:
                path=[x for x in records if (x["source"],x["cap_minutes"],x["coverage"],x["margin"])==
                      (asset,cap,k,p)]
                fragile=[x for x in path if x["pressure_minutes"]]
                full=[x for x in fragile if not x["unknown_minutes"]]
                tag=dict(source=asset,cap_minutes=cap,coverage=k,margin=p)
                needs.append(dict(**tag,n=len(path),without_credit=len(fragile),complete=len(full),
                     lower=metrics(x["floor"] for x in full),upper=metrics(x["ceiling"] for x in full),
                     certain_over_one=sum(x["floor"]>=1-EPS for x in full)))
                for ratio in RATIOS:
                    for cut in (0.,.2):
                        tally=Counter(classify(x,ratio,cut) for x in path)
                        table.append(dict(**tag,credit=ratio,step_cut=cut,
                           **{name:tally[name] for name in OUTCOMES},total=len(path)))
    selected=[]
    for row in table:
        same=[x for x in records if not x["excluded_by_known_notice"] and
              all(x[k]==row[k] for k in ("source","cap_minutes","margin","coverage"))]
        count=Counter(classify(x,row["credit"],row["step_cut"]) for x in same)
        selected.append(dict(row,total=len(same),**{k:count[k] for k in OUTCOMES}))
    for tag,rows in (("days",records),("audit",audit),("diagnostic",diagnostics),
                     ("notice",selected)):
        export_csv(out/("collateral_path_"+tag+".csv"),rows)
    export_csv(out/"collateral_path_table.csv",table)
    export_csv(out/"collateral_path_required.csv",needs)
    return artifact(out,"collateral_path",dict(table=table,required=needs,excluded=[[x["symbol"],x["day"]] for x in audit if x["excluded_by_known_notice"]],
         note="Ex-post selected doubling days, long one coin and short one linear unit. Matched minute "
              "bounds only, assume stated proxies available during each minute. Unknowns preserved. "
              "B69 scheduled cutoff applied. B69/B15 notice exclusions are post hoc. No measurement of actual credited balances, intraminute fills or liquidation."))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    data=build(cli.parse_args().out)
    print(len(data["table"]),len(data["required"]))
