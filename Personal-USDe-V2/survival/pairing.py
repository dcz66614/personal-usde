"""Point-in-time pair evidence for the OKX fee census. Volume and identity, never a fill."""
from __future__ import annotations
import argparse
import csv
from collections import Counter,defaultdict
from pathlib import Path
from .collect_okbars import boundaries, KEEP
from .common import (DAY,HOUR, CAPTURE, atlas, read, num, day,timestamp,export_csv,artifact,metrics)
from .international import score

CAPACITY=500.       # illustrative face, not personal capital
PARTICIPATION=.001  # maximum fraction of prior six-hour quote turnover


def archives():
    result={}
    stats=Counter()
    for t in boundaries():
        for k in ("SPOT","SWAP"):
            snap=read(CAPTURE/"okbars"/(day(t)+"-"+k+".json.gz"))
            if (snap["boundary"]!=t or snap["at"]!=t-HOUR or snap["market"]!=k or
                    tuple(snap["minute_fields"])!=KEEP or not snap["summary"]):
                raise ValueError("wrong minute snapshot")
            result[t,k]=snap["summary"]
            stats["archives"]+=1
            stats["source_bytes"]+=snap["source"]["size"]
            stats["input_rows"]+=snap["input_rows"]
            stats["selected"]+=sum(snap["selected_flags"].values())
            stats["flags_zero"]+=snap["selected_flags"].get("0",0)
            stats["flag_zero_pages"]+=int("0" in snap["selected_flags"])
    return result,dict(stats)


def match(spot,swap,face=CAPACITY,part=PARTICIPATION):
    if not 0<part<=1 or face<=0:
        raise ValueError("invalid diagnostic size")
    present=bool(spot and swap)
    out=dict(present=present,turnover=False,traded=False,confirmed=False,
             capacity=None,basis=None,loose=None)
    if not present or not all(x[0]==360 for x in (spot,swap)):
        return out
    cap=part*min(x[3] for x in (spot,swap))
    out["capacity"]=cap
    out["turnover"]=cap>=face
    if not all(x[4] and float(x[4][6])>0 for x in (spot,swap)):
        return out
    a,b=spot[4],swap[4]
    out.update(traded=True,confirmed=all(x[2]==360 and x[4][7]=="1" for x in (spot,swap)),
               basis=float(b[3])/float(a[3])-1,
               loose=float(b[1])/float(a[2])-float(b[2])/float(a[1]))
    return out


def split(row,book,catalog):
    s=row["symbol"]
    c,quote,_=s.rsplit("-",2)
    if quote not in ("USD","USDT"):
        raise ValueError("unidentified currency")
    spec=catalog.get(s)
    if c.startswith("TEST"):
        kind="test_code"
    elif not spec:
        kind="absent"
    elif spec["instCategory"]=="1" and spec["ruleType"]=="normal":
        kind="crypto"
    else:
        kind="other_current_product"
    def inspect(k):
        date=timestamp(row[k])
        return match(book[date,"SPOT"].get(c+"-USDT"),book[date,"SWAP"].get(s))
    a,b=inspect("start"),inspect("exclusive_end")
    # Calendar evidence gives an independent label for disappeared pairs. No claim
    # about whether the same symbol denoted the same legal asset throughout history.
    entry=kind in ("crypto","absent") and a["present"] and a["turnover"] and a["traded"]
    both=entry and b["traded"]
    paired=both and b["turnover"]
    strict=paired and a["confirmed"] and b["confirmed"]
    return dict(symbol=s,kind=kind,segment=row["segment"],quote=quote,
             start=row["start"],end=row["exclusive_end"],prior=float(row["prior"]),forward=num(row["forward"]),
             entry_test=entry,both_traded=both,volume_both=paired,confirmed_both=strict,
             basis_delta=a["basis"]-b["basis"] if both else None,
             **{"in_"+k:v for k,v in a.items()},**{"out_"+k:v for k,v in b.items()})


def summary(rows):
    groups=defaultdict(list)
    for r in rows:
        for window in (r["start"][:4],"all"):
            for category in ("all",r["kind"]):
                groups[r["quote"],r["segment"],window,category].append(r)
    result=[]
    for (quote,segment,year,kind),g in sorted(groups.items()):
        high=[x for x in g if x["prior"]>.13]
        e=[x for x in g if x["entry_test"]]
        paired=[x for x in g if x["volume_both"]]
        strict=[x for x in g if x["confirmed_both"]]
        event=[x for x in high if x["volume_both"]]
        result.append(dict(quote=quote,segment=segment,window=year,class_now=kind,
               windows=len(g),high=len(high),in_catalogue=sum(x["in_present"] for x in high),
               traded_in=sum(x["in_traded"] for x in high),
               tested_entry=sum(x["entry_test"] for x in high),
               later_no_print=sum(x["entry_test"] and not x["out_traded"] for x in high),
               exited=len(event),
               delta_median=metrics(x["basis_delta"] for x in event)["median"],
               **{prefix+"_"+k:v for prefix,items in [("entry",e),("paired",paired),("strict",strict)]
                  for k,v in score(items).items()}))
    return result


def build(out):
    out=Path(out)
    book,stats=archives()
    catalog={r["instId"]:r for r in atlas("ok_swapspec")["data"] if r["state"]=="live"}
    with (out/"okx_persistence.csv").open(encoding="utf-8-sig",newline="") as f:
        rows=[split(row,book,catalog) for row in csv.DictReader(f)]
    groups=summary(rows)
    export_csv(out/"okx_pair_tests.csv",rows)
    export_csv(out/"okx_pair_summary.csv",groups)
    return artifact(out,"pairing",dict(stats=stats,groups=groups,face=CAPACITY,participation=PARTICIPATION,
             note="Historical exact spot & swap codes. Gross fee persistence, not net profit or confirmed execution."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    r=build(p.parse_args().out)
    print(r["stats"])
    for x in r["groups"]:
        if x["class_now"]=="all" and x["segment"]=="other":
            print(x["quote"],x["window"],*(x[k] for k in (
                "high","tested_entry","exited","paired_resolved","paired_retained","paired_toll60",
                "strict_resolved","strict_retained","strict_toll60")))
