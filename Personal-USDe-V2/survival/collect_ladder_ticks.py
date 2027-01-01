"""Supplemental exact-date weekly roll invitations; public routes reused across samples."""
from __future__ import annotations
import csv
from collections import Counter
from pathlib import Path
import re
from .collect_sync import ms
from .collect_dated_ticks import Archive,archive,job,CAPTURE,read,save,selection,plan,local,DAY,HOUR,START,END

MODES=("weekly","core","three_sleeves")
LEGS=("inverse","spot_entry","spot_exit")


def chosen(out):
    with (Path(out)/"ladder_ledger.csv").open(encoding="utf-8-sig") as f:
        data=[x for x in csv.DictReader(f) if x["label"] in MODES]
    if Counter(x["label"] for x in data)!=dict(weekly=7,core=7,three_sleeves=17):
        raise ValueError("weekly roster changed")
    return data


def brief(row):
    sym=row["contract"]
    if not re.fullmatch(r"(BTC|ETH|LTC|ADA|LINK|XRP)USD_[0-9]{6}",sym):
        raise ValueError("identity")
    a,b=ms(row["entry_time"]),ms(row["close_time"])
    if not START<=a<b<END or a%DAY!=8*HOUR or b%DAY!=8*HOUR+300000:
        raise ValueError("dated clock")
    return dict(contract=sym,coin=sym.split("USD_")[0],entry=a,sale=b)


def route_map(out):
    files={}
    for term in plan(selection(out)):
        for leg in LEGS:
            files[job(term,leg)]=local(CAPTURE/"dated_ticks",term,leg)
    needed={}
    for x in chosen(out):
        term=brief(x)
        for leg in LEGS:
            route=job(term,leg)
            if route in files:
                continue
            needed[route]=(term,leg)
            f=local(CAPTURE/"ladder_ticks",term,leg)
            if f in files.values():
                raise ValueError("file collision")
            files[route]=f
    if not 0<len(needed)<=48:
        raise ValueError("extra budget")
    return files,list(needed.values())


def fetch(out,dest):
    if dest.resolve()!=CAPTURE/"ladder_ticks":
        raise ValueError("output")
    dest.mkdir(parents=True,exist_ok=True)
    _,requested=route_map(out)
    log=dest/"plan.json"
    names=[dict(row=x,leg=k) for x,k in requested]
    if log.exists() and read(log)!=names:
        raise ValueError("selection drift")
    if not log.exists():
        save(log,names)
    api=Archive(3.)
    try:
        for i,(item,k) in enumerate(requested):
            p=local(dest,item,k)
            if p.exists():
                continue
            r=archive(api,k,item)
            save(p,r)
            print(i,p.name,r["status"],len(r.get("rows",[])),flush=True)
    finally:
        api.stop()
        print("requests",api.total,flush=True)


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("dest",type=Path)
    a=p.parse_args()
    fetch(a.out,a.dest)
