"""Diagnostic, not parameter selection. Check post-queue composition and all four L1 amounts."""
from __future__ import annotations
import csv
from math import isclose
from pathlib import Path
import sys

from .common import ROOT,CAPTURE,read,artifact,export_csv,utc
from .forward import frames
sys.path.insert(0,str(ROOT/"Muse-USDe"))
from muse_watch.room import room,review

GROUPS={"BTC_ETH_SOL":{"BTCUSDT","ETHUSDT","SOLUSDT"},"HYPE_INIT":{"HYPEUSDT","INITUSDT"}}


def segment(rows):
    n=len(rows)
    pairs=sum(r["condition"]=="PAIRED" for r in rows)
    part=sum(r["condition"]=="PARTIAL" for r in rows)
    single=sum(r["condition"]=="FULL_UNPAIRED" for r in rows)
    touched=part+single+pairs
    return dict(possible=n,filled=touched,paired=pairs,partial=part,full_unpaired=single,
                ratio=(part+single)/touched if touched else None)


def composition(base):
    with (base/"orphan_decisions.csv").open(encoding="utf-8-sig",newline="") as f:
        seen=[r for r in csv.DictReader(f) if r["pre_share"]]
    names=set.union(*GROUPS.values())
    if {r["symbol"] for r in seen}!=names:
        raise ValueError("unexpected universe")
    out=[]
    for s in ("main","roll"):
        for method in ("HEDGE","SPOT"):
            subset=[r for r in seen if r["session"]==s and r["method"]==method]
            for label,bucket in [("all",names),*GROUPS.items(),*((a,{a}) for a in sorted(names))]:
                chosen=[r for r in subset if r["symbol"] in bucket]
                for policy,test in (("all",None),("depth",1.),("fifth",.2)):
                    group=[r for r in chosen if test is None or float(r["pre_share"])<=test]
                    out.append(dict(session=s,side=method,group=label,policy=policy,**segment(group)))
    with (base/"orphan_grid.csv").open(encoding="utf-8-sig",newline="") as f:
        for r in csv.DictReader(f):
            if r["stress"]!="now":
                continue
            entry,=[q for q in out if q["session"]==r["session"] and q["group"]=="all" and
                    q["side"]==r["method"] and q["policy"]==r["policy"]]
            for a,b in (("possible","possible"),("paired","pairs"),("partial","partial"),("full_unpaired","unpaired")):
                if entry[a]!=int(r[b]):
                    raise ValueError("composition check")
    return out


def bound(r):
    # Independent reconciliation in matched base units, then mark at spot ask.
    sb,sa,bs,az=r["spot_book"]
    fb,fa,bf,af=r["perp_book"]
    max_open=min(az*.999,bf*r["unit"])*sa
    all_sides=min(az*.999,bs,min(bf,af)*r["unit"])*sa
    b=room(r)
    if (not isclose(max_open,b["open_only"],rel_tol=1e-12)
            or not isclose(all_sides,b["four"],rel_tol=1e-12)):
        raise ValueError("four-side reconciliation")
    return b


def build(out):
    out=Path(out)
    buckets=composition(out)
    scans=read(CAPTURE/"muse/night_survey.json.gz")["scans"]
    stamps,series=frames(scans)
    samples=[]
    expected={}
    for (venue,c),observations in sorted(series.items()):
        for i,r in observations.items():
            b=bound(r)
            samples.append(dict(venue=venue,coin=c,index=i,time=utc(stamps[i]),edge_bp=r["edge"]*1.e4,
                 **b,quality=r["quality"],reverse_bp=r["reverse_edge"]*1.e4))
            expected[venue,c,i]=b
    if len(samples)!=76925 or len(scans)!=100:
        raise ValueError("unexpected coverage")
    totals=[]
    examples=[]
    for amount in (25,100,500):
        for bp in (10,31,72):
            counts=dict(above=0,entry_depth=0,four_sides=0,stressed=0,three_consecutive=0)
            persistent=set()
            starts=0
            recent=[]
            worst_check=0
            for i,scan in enumerate(scans):
                recent.append((scan["t"],scan["period"],scan["entries"]))
                recent=recent[-3:]
                values=review(recent,face=amount,threshold_bp=bp)
                flags=set()
                for x in scan["entries"]:
                    if x["kind"]!="linear" or x["edge"]<=bp/10000+1.e-12:
                        continue
                    key=(x["venue"],x["coin"])
                    ok=True
                    for j in range(i-2,i+1):
                        y=series[key].get(j)
                        b=expected.get((*key,j))
                        if (not y or not b or b["four"]*.2<amount or y["edge"]<=bp/10000+1.e-12
                          or j>i-2 and not 240000<=y["asof"]-series[key][j-1]["asof"]<=405000):
                            ok=False
                            break
                    if ok:
                        flags.add(key)
                if values["three_consecutive"]!=len(flags):
                    raise ValueError("clock or continuity discrepancy")
                for name in counts:
                    counts[name]+=values[name]
                worst_check=max(worst_check,values["stressed"])
                for key in sorted(flags-persistent):
                    starts+=1
                    examples.append(dict(face=amount,threshold_bp=bp,start_of_third=utc(scan["t"]),
                            venue=key[0],coin=key[1],min_capacity=min(expected[(*key,j)]["four"]
                            for j in range(i-2,i+1))))
                persistent=flags
            totals.append(dict(face=amount,threshold_bp=bp,**counts,distinct_runs=starts,max_in_one_round=worst_check))
    export_csv(out/"capacity_composition.csv",buckets)
    export_csv(out/"capacity_above10.csv",[x for x in samples if x["edge_bp"]>10+1.e-8])
    export_csv(out/"capacity_grid.csv",totals)
    export_csv(out/"capacity_starts.csv",examples,keys=["face","threshold_bp","start_of_third","venue","coin","min_capacity"])
    return artifact(out,"room_capacity",dict(posthoc=True,executable=False,all_rows=len(samples),
            rounds=len(scans),table=totals,composition=buckets))
