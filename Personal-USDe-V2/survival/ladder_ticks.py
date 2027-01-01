"""Verify original weekly calendar invitations with the second-level flow diagnostic."""
from collections import Counter,defaultdict
from pathlib import Path
from .collect_ladder_ticks import route_map,chosen,brief,MODES,LEGS,job,read,START,END
from .dated_ticks import windows,Bounds,test,summarize
from .common import day,utc,HOUR,DAY,rates,ann,accrue,artifact,export_csv


def normalized(row):
    item=brief(row)
    unit=100 if item["coin"]=="BTC" else 10
    return dict(item,unit=unit,settle=float(row["comparison"]),pnl=float(row["pnl"]),
                cost=float(row["cost"]),face=int(float(row["face"])),source=row["settlement_source"],
                policy=row["label"])


def timing(rows,ref,idle=True):
    grouped=defaultdict(list)
    for r in rows:
        grouped[r["entry"]].append(r)
    capital=5000.
    last=START
    income=0.
    seen=0
    margin=1e8
    status="COMPLETE"
    for a,sub in sorted(grouped.items()):
        b=sub[0]["sale"]
        if a<last or any(r["sale"]!=b or r["policy"]!=sub[0]["policy"] for r in sub):
            raise ValueError("crossing")
        if any(r["state"]!="BOTH_FLOW" for r in sub):
            status="FLOW_NOT_MATCHED"
            break
        k=capital*accrue(ref,last,a) if idle else 0.
        capital+=k
        income+=k
        weight=.2 if sub[0]["policy"]=="three_sleeves" else 1.
        if weight*len(sub)>1:
            raise ValueError("excess sleeves")
        remaining=capital*.9*weight-max(r["cost"] for r in sub)
        margin=min(margin,remaining)
        if remaining<-.00001:
            status="SLOT_LIMIT"
            break
        # Same convention as the original ladder. Allocated sleeves do not earn idle yield.
        extra=capital*(1-weight*len(sub))*accrue(ref,a,b) if idle else 0.
        income+=extra
        capital+=extra+sum(r["net"] for r in sub)
        last=b
        seen+=len(sub)
    if not rows:
        raise ValueError("no invitations")
    finish=status=="COMPLETE"
    extra=capital*accrue(ref,last,END) if finish and idle else 0.
    capital+=extra
    income+=extra
    if finish and abs(capital-5000-income-sum(r["net"] for r in rows))>1e-6:
        raise ValueError("cash mismatch")
    return dict(state=status,n=len(rows),passed=seen,minimum_slot_room=None if margin==1e8 else margin,
                interest=income if finish else None,ending=capital if finish else None,
                conditional_annual=ann(capital/5000,(END-START)/DAY) if finish else None)


def audit(out):
    mapping,new=route_map(out)
    pos=[normalized(x) for x in chosen(out)]
    results=[]
    coverage={}
    for row in pos:
        active={}
        for k in LEGS:
            route,t=job(row,k)
            r=read(mapping[route,t])
            if r["clock"]!=t or r["kind"]!=k or job(r["plan"],k)!=(route,t):
                raise ValueError("reused data differ")
            active[k]=r
            p=r["source"]
            coverage[route]=dict(archive=p["url"],nbytes=p["length"],sha256=p["sha256"],status=r["status"])
        for sec in (1,5):
            known=all(x["status"]=="VERIFIED" for x in active.values())
            if known:
                groups=tuple(windows(active[k]["rows"],active[k]["clock"],1 if k=="spot_entry" else -1,sec)
                             for k in LEGS)
            for horizon in (60,300):
                for frac in (1.,.1):
                    for slip in (.0005,.002):
                        bounds=Bounds(sec,horizon,frac,slip)
                        for size in ("100","1000","original"):
                            face=row["face"] if size=="original" else int(size)
                            evidence=test(row,face,groups,bounds) if known else dict(state="NO_FILE")
                            labels={k:v for k,v in row.items() if k not in ("cost","pnl","face")}
                            results.append(dict(**labels,size=size,face=face,**vars(bounds),**evidence))
    if len(results)!=31*48:
        raise ValueError("row count")
    return list(coverage.values()),len(new),results


def build(out):
    files,added,rows=audit(out)
    summary=summarize(rows)
    bank=rates()
    cash=[]
    for x in summary:
        if x["size"]!="original":
            continue
        labels={k:x[k] for k in ("policy","size","seconds","until","fraction","friction")}
        keep=[r for r in rows if all(r[k]==v for k,v in labels.items())]
        for paid in (True,False):
            cash.append(dict(**labels,idle=paid,**timing(keep,bank,paid)))
    for k,t in (("files",files),("trades",rows),("summary",summary),("slots",cash)):
        export_csv(out/("ladder_ticks_"+k+".csv"),t)
    primary=[x for x in summary if x["seconds"]==5 and x["until"]==60 and x["friction"]==.0005]
    return artifact(out,"ladder_ticks",dict(nfiles=len(files),supplemental=added,summary=primary,slots=cash,
        note="Conditional flow audit. No portfolio return if any invitation lacks flow or exceeds its original slot."))


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    build(p.parse_args().out)
