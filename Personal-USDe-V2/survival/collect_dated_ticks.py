"""Dated coin futures execution evidence at the exact decision/expiry clocks."""
from __future__ import annotations
import csv
import io
import math
import re
from pathlib import Path
import zipfile
from collections import Counter
from .collect_needle import Archive, check
from .common import read, save, day, DAY, START, END, HOUR, CAPTURE

BAND=300000
FLAGS={"spot_entry","spot_exit","inverse","bid"}


def selection(out):
    with (Path(out)/"quarter_ledger.csv").open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def plan(rows):
    calendar={}
    for x in rows:
        c=x["coin"]
        sym=x["contract"]
        if not re.fullmatch("(BTC|ETH|LTC)",c) or not re.fullmatch(c+"USD_[0-9]{6}",sym):
            raise ValueError("contract set changed")
        entry=int(x["entry_time"])
        exit_time=int(x["exit_time"])
        if not START<=entry<exit_time<END or entry%DAY!=8*HOUR or exit_time%DAY!=8*HOUR+300000:
            raise ValueError("quarter clock")
        r=dict(contract=sym,coin=c,entry=entry,sale=exit_time)
        if calendar.setdefault(sym,r)!=r:
            raise ValueError("inconsistent schedule")
    if len(calendar)!=25:
        raise ValueError("unexpected cohort")
    return sorted(calendar.values(),key=lambda x:(x["entry"],x["coin"]))


def job(row,k):
    if k not in FLAGS:
        raise ValueError("unsupported archive")
    t=row["sale" if k=="spot_exit" else "entry"]
    mode="spot" if k.startswith("spot") else "futures/cm"
    symbol=row["coin"]+"USDT" if mode=="spot" else row["contract"]
    tag="bookTicker" if k=="bid" else "aggTrades"
    return (f"/data/{mode}/daily/{tag}/{symbol}/{symbol}-{tag}-{day(t)}.zip",t)


def local(root,r,k):
    return root/(r["contract"]+"-"+k+".json.gz")


def decode(data,route,target,kind):
    fname=route.rsplit("/",1)[1][:-4]+".csv"
    out=[]
    book=kind=="bid"
    divisor=1000 if kind.startswith("spot") and day(target)>="2025-01-01" else 1
    before=target-10_000
    latest=target+BAND
    lo=target//DAY*DAY
    counter=outside=reversed_t=0
    prior=0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names=z.infolist()
        if len(names)!=1 or names[0].filename!=fname or names[0].file_size>2_000_000_000:
            raise ValueError("member")
        with z.open(names[0]) as f:
            for i,raw in enumerate(f):
                if len(raw)>1200 or i>26_000_000:
                    raise ValueError("row limit")
                r=raw.strip().split(b",")
                if i==0 and r[0] in (b"agg_trade_id",b"update_id"):
                    continue
                if len(r)<7:
                    raise ValueError("columns")
                t=int(r[6] if book else r[5])//divisor
                counter+=1
                reversed_t+=int(t<prior)
                prior=t
                if not lo<=t<lo+DAY:
                    if not lo-60000<=t<lo+DAY+60000:
                        raise ValueError("time units")
                    outside+=1
                if not before<=t<latest:
                    continue
                if book:
                    bid,bq,ask,aq=map(float,r[1:5])
                    if not (math.isfinite(bid+bq+ask+aq) and 0<bid<ask and bq>0 and aq>0):
                        raise ValueError("book levels")
                    out.append([t,bid,bq,ask,aq,int(r[5])])
                else:
                    p,q=float(r[1]),float(r[2])
                    if not (p>0 and q>0 and math.isfinite(p+q)) or r[6].lower() not in (b"true",b"false"):
                        raise ValueError("invalid trade")
                    side=-1 if r[6].lower()==b"true" else 1
                    out.append([t,p,q,side])
    out.sort(key=lambda x:x[0])
    return dict(rows=out,divisor=divisor,archive_rows=counter,reversed_time=reversed_t,outside_day=outside)


def archive(api,k,row):
    route,t=job(row,k)
    payload=dict(plan=row,kind=k,clock=t)
    certificate,s=api.fetch(route+".CHECKSUM",4096)
    if certificate["status"]!=200:
        return dict(**payload,status="NO_CHECKSUM",source=certificate)
    meta,data=api.fetch(route,190_000_000)
    if meta["status"]!=200:
        return dict(**payload,status="NO_DATA",source=meta)
    check(data,s,route)
    rows=decode(data,route,t,k)
    return dict(**payload,status="VERIFIED",source=meta,certificate=certificate,**rows)


def collect(out,dest,limit):
    dest.mkdir(parents=True,exist_ok=True)
    wanted=plan(selection(out))
    log=dest/"plan.json"
    if log.exists() and read(log)!=wanted:
        raise ValueError("selection drift")
    if not log.exists():
        save(log,wanted)
    api=Archive(2.8)
    count=Counter()
    i=0
    try:
        for k in ("inverse","spot_entry","spot_exit","bid"):
            for row in wanted:
                p=local(dest,row,k)
                if p.exists():
                    continue
                if i>=limit:
                    return
                item=archive(api,k,row)
                save(p,item)
                i+=1
                count[item["status"]]+=1
                print(i,p.name,item["status"],len(item.get("rows",[])),flush=True)
    finally:
        api.stop()
        print(api.total,dict(count),flush=True)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("out",type=Path)
    parser.add_argument("dest",type=Path)
    parser.add_argument("--limit",type=int,default=100)
    p=parser.parse_args()
    if p.dest.resolve()!=CAPTURE/"dated_ticks" or not 1<=p.limit<=100:
        parser.error("dedicated destination and budget only")
    collect(p.out,p.dest,p.limit)
