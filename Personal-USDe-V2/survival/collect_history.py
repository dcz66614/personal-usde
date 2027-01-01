"""Bybit historical v5 market endpoints. Data-only requests with an explicit page budget."""
from __future__ import annotations
import argparse
import asyncio
from pathlib import Path
import time
from datetime import datetime, timezone

from lab.public import Client, DAY, PANEL, read, save, now, utc, asset

ROOT = Path(__file__).resolve().parents[1]
CAPTURE = ROOT/"v2data"
START = 1704067200000  # 2024-01-01 UTC
END = 1798329600000    # 2026-12-27 UTC
HOUR = DAY//24


class History:
    def __init__(self, pace=1.55):
        self.pace = pace
        self.client = Client()
        self.since = time.monotonic()
        self.requests = 0

    async def get(self, key, **params):
        if self.requests>=13200:
            raise ValueError("session budget")
        await asyncio.sleep(max(0,self.since+self.pace-time.monotonic()))
        self.since=time.monotonic()
        self.requests += 1
        return await self.client.get(key, **params)


def products(spec):
    all_names=set(spec["linear"]["pairs"])
    focus=(set(PANEL)|set(spec["inverse"])|{"FIGHT","PIEVERSE","CAP","ETHFI","FET"}) & all_names
    return sorted(focus),sorted(all_names-focus)


def parse(cat, sym, kind, payload):
    if payload.get("category")!=cat:
        raise ValueError("category mismatch")
    arr = payload["list"]
    if kind=="fund":
        if any(r["symbol"]!=sym for r in arr):
            raise ValueError("unexpected funding product")
        return [[int(r["fundingRateTimestamp"]),r["fundingRate"]] for r in arr]
    if payload["symbol"]!=sym:
        raise ValueError("unexpected kline product")
    return [[int(r[0]),*r[1:5],*([r[6]] if cat=="spot" else [])] for r in arr]


async def load_range(api,cat,c,kind,ms,start=START,end=END):
    """Read backwards. Explicitly bound the last row, deduplicate and keep gaps."""
    if cat not in ("spot","linear","inverse") or kind not in ("fund","trade","mark"):
        raise ValueError("unknown market type")
    sym=asset(c)+("USD" if cat=="inverse" else "USDT")
    total,last={},end
    pages=[]
    interval={HOUR:"60", DAY:"D",60000:"1",300000:"5"}[ms]
    n=200 if kind=="fund" else 1000
    for _ in range(153):
        args=dict(symbol=sym,category=cat,limit=n)
        if kind=="fund":
            payload,m=await api.get("b_hist",endTime=last-1,**args)
        else:
            payload,m=await api.get("b_m" if kind=="mark" else "b_c",end=last-1,
                                    interval=interval,**args)
        pages.append(m)
        rows=parse(cat,sym,kind,payload)
        if not rows:
            break
        least=min(r[0] for r in rows)
        if least>=last:
            raise ValueError("pagination stalled")
        for row in rows:
            t=row[0]
            if t>=last:
                raise ValueError("backward cursor violation")
            if t<start:
                continue
            if t in total and total[t]!=row:
                raise ValueError("conflicting duplicate")
            if kind!="fund" and t%ms:
                raise ValueError("unaligned bar")
            total[t]=row
        last=least
        if last<=start or len(rows)<n:
            break
    else:
        raise ValueError("page cap exceeded")
    return dict(venue="Bybit",category=cat,coin=c,kind=kind,ms=ms if kind!="fund" else None,
                start=start,end=end,rows=[total[t] for t in sorted(total)],sources=pages)


async def collect(out,subset,phase):
    spec=read(CAPTURE/"pulse"/"spec.json.gz")
    focus,rest=products(spec)
    api=History()
    names=focus if subset=="core" else rest
    names=sorted(names,key=lambda c:(c not in ("BTC","ETH","SOL","DOGE","ENA"),c))
    out.mkdir(parents=True,exist_ok=True)
    ms=HOUR if subset=="core" else DAY
    print(subset,len(names),phase,flush=True)
    fail_log=[]
    failed_in_row=0
    for i,c in enumerate(names):
        cats=["linear"]+(["inverse"] if c in spec["inverse"] else [])
        tasks=[]
        if phase in ("all","fund"):
            tasks.extend((cat,"fund") for cat in cats)
        if phase in ("all","price"):
            tasks.append(("spot","trade"))
            for cat in cats:
                tasks.append((cat,"trade"))
                tasks.append((cat,"mark"))
        size=[]
        for cat,kind in tasks:
            path=out/f"{c}-{cat}-{kind}.json.gz"
            if path.exists():
                size.append("cached")
                continue
            try:
                data=await load_range(api,cat,c,kind,ms)
                save(path,data)
                size.append(len(data["rows"]))
                failed_in_row=0
            except Exception as exc:
                error=dict(coin=c,category=cat,kind=kind,error=repr(exc)[:240],time=now())
                fail_log.append(error)
                save(out/("gaps-"+str(fail_log[0]["time"])+".json"),fail_log)
                failed_in_row+=1
                print(error,flush=True)
                if api.client.stop_hosts or 'Bybit 10006' in str(exc) or failed_in_row>=3:
                    raise
        print(utc(now()),i+1,c,size,api.requests,flush=True)
    print("finished",len(names),"errors",len(fail_log),flush=True)
    if fail_log:
        raise SystemExit(2)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("dest",type=Path)
    p.add_argument("subset",choices=["core","wide"])
    p.add_argument("--phase",choices=["fund","price","all"],default="all")
    a=p.parse_args()
    asyncio.run(collect(a.dest,a.subset,a.phase))
