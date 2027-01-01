"""T46. All Binance mark days high >=1.50 plus fixed uniform sample of other days by year."""
from __future__ import annotations
import argparse
from collections import Counter
from decimal import Decimal
from hashlib import sha256
import heapq
from pathlib import Path
from .collect_needle import Archive,cohort,jobs,local,one,now
from .collect_rebound import days
from .common import CAPTURE,START,END,timestamp,read,save,day,utc

DIRECTORY=CAPTURE/"sentinel"
YEARS=("2024","2025","2026")
SAMPLE=500
SEED="Personal-USDe/T46/no-1.50/v1"


def key(s,t):
    return int.from_bytes(sha256(f"{SEED}|{s}|{t}".encode("ascii")).digest()[:16],"big")


def design():
    frames={y:[] for y in YEARS}
    extremes=[]
    counts=Counter()
    yr24,yr25=timestamp("2025-01-01"),timestamp("2026-01-01")
    for s,t,r,y in days():
        if not START<=t<END:
            raise ValueError("census boundary")
        year="2024" if t<yr24 else "2025" if t<yr25 else "2026"
        record=(s,t,r[1:5],y[4])
        if Decimal(r[2])>=Decimal('1.50')*Decimal(y[4]):
            extremes.append(record)
            counts[year+":allhigh"]+=1
        else:
            rows=frames[year]
            pair=(-key(s,t),record)
            if len(rows)<SAMPLE:
                heapq.heappush(rows,pair)
            elif pair>rows[0]:
                heapq.heapreplace(rows,pair)
            counts[year+":lower"]+=1
    if sum(counts.values())!=401105 or len(extremes)!=1005 or min(map(len,frames.values()))!=SAMPLE:
        raise ValueError("census changed")
    cache={(s,t):"needle" for (s,t,k),full in jobs(cohort()).items() if full and k=="mark"}
    for v in read(CAPTURE/"rebound"/"plan.json.gz"):
        if v["full"]:
            cache.setdefault((v["s"],v["t"]),v["cache"])
    plan=[]
    for label,sel in [("allhigh",extremes),("lower",[v for year in YEARS for _,v in frames[year]])]:
        for s,t,ohlc,ref in sorted(sel):
            plan.append(dict(coin=s,session=t,year=day(t)[:4],group=label,ohlc=ohlc,ref=ref,
                             source=cache.get((s,t),"sentinel")))
    if len(set((v["coin"],v["session"]) for v in plan))!=2505:
        raise ValueError("duplicate or incomplete selection")
    return dict(seed=SEED,total=dict(counts),records=plan)

def collect(folder):
    if folder.resolve()!=DIRECTORY:
        raise ValueError("dedicated capture folder")
    folder.mkdir(exist_ok=True)
    plan=design()
    index=folder/"inventory.json.gz"
    if not index.exists():
        save(index,plan)
    if read(index)!=plan:
        raise ValueError("changed sampling design")
    todo=[]
    for r in plan["records"]:
        p=local(CAPTURE/r["source"],r["coin"],r["session"],"mark")
        if p.exists():
            continue
        if r["source"]!="sentinel":
            raise ValueError("T09 and T41 must finish first")
        todo.append(r)
    print("new",len(todo),plan["total"],flush=True)
    a=Archive(1.8)
    status=Counter()
    bad=[]
    successive=0
    try:
        for i,r in enumerate(todo):
            s,t=r["coin"],r["session"]
            try:
                item=one(a,s,t,"mark",True)
                save(local(folder,s,t,"mark"),item)
                status[item["status"]]+=1
                successive=0
            except Exception as e:
                a.stop()
                bad.append(dict(coin=s,t=t,clock=now(),error=repr(e)[:130]))
                save(folder/("gaps-"+str(bad[0]["clock"])+".json"),bad)
                print("gap",bad[-1],flush=True)
                successive+=1
                if isinstance(e,PermissionError) or successive>=3 or len(bad)>=10:
                    raise
            if i%100==0:
                print(utc(now()),i+1,status,flush=True)
    finally:
        a.stop()
        print("requests",a.total,dict(status),"exceptions",len(bad),flush=True)
    if bad:
        raise SystemExit(2)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("folder",type=Path)
    collect(p.parse_args().folder)
