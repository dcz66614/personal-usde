"""Reduce explicitly dated inverse + spot archives to paired 15 s research slates.

Saved snapshots are sampled prior to the observation clock. No exchange account.
"""
from collections import Counter
from pathlib import Path
import argparse
import hashlib
import json
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import Request,build_opener
import zipfile
from lab.public import NoRedirect, now
from .common import read, save, utc, CAPTURE, DAY, timestamp
from .collect_sync import Slate, urls, BOUND
from .panel import universe

BUDGET=4_800_000_000
RESOLUTION=15000
LAG=3000
EVENTS={"XLM":["2026-05-31"],"HYPE":["2026-07-07","2026-07-08","2026-12-25","2026-12-26"],
        "UNI":["2025-10-10","2025-10-11"]}
DAYS=("2026-11-10","2026-11-14")
KINDS=("book_inverse","book_spot")


def plan():
    a=[(c,d,"case") for c in EVENTS for d in EVENTS[c]]
    for d in DAYS:
        for c in universe("Bybit","inverse"):
            a.append((c,d,"calendar"))
    if len(a)!=43 or len(set(a))!=len(a):
        raise ValueError("sample selection drift")
    return [dict(asset=c,day=d,kind=k,group=g) for c,d,g in a for k in KINDS]


def file(root,p):
    return root/("-".join(p[k] for k in ("asset","day","kind"))+".json.gz")


def frame(s,target):
    r=s.freeze(target)
    if r["status"]!="OK":
        return [r["status"],r.get("ts"),r.get("cts"),None,None,None]
    return [r["status"],r["ts"],r["cts"],r["u"],r["b"][:12],r["a"][:12]]


def sample_frames(lines,symbol,first,last,step):
    state=Slate(symbol)
    t=first
    data=[]
    reverse=False
    for line in lines:
        if len(line)>2_000_000:
            raise ValueError("frame limit")
        msg=json.loads(line)
        if state.at is not None and int(msg["ts"])<state.at:
            reverse=True
        while t<last and t<int(msg["ts"]):
            data.append(frame(state,t))
            t+=step
        state.update(msg)
    while t<last:
        data.append(frame(state,t))
        t+=step
    if reverse:
        return {"missing":"REVERSED_CLOCK","frame_count":dict(state.stats)}
    return dict(start=first,cadence=step,rows=data,
                counts=dict(Counter(x[0] for x in data)),frame_count=dict(state.stats))


def download(item,root,balance):
    sym=item["asset"]+("USDT" if item["kind"]=="book_spot" else "USD")
    url=urls(item,item["kind"])[0]
    meta=dict(plan=item,source=url)
    if balance<=0:
        return dict(**meta,missing="BUDGET",nbytes=0)
    with tempfile.TemporaryFile(dir=root) as f:
        digest=hashlib.sha256()
        req=Request(url,headers={"User-Agent":"public-research-archive/1"})
        with build_opener(NoRedirect).open(req,timeout=75) as r:
            expected=int(r.headers.get("Content-Length") or 0)
            cap=min(BOUND,balance)
            if expected>cap:
                return dict(**meta,missing="BUDGET",advertised=expected,nbytes=0,captured=utc(now()))
            while True:
                chunk=r.read(min((1<<20),cap-f.tell()+1))
                if not chunk:
                    break
                if f.tell()+len(chunk)>cap:
                    return dict(**meta,missing="BUDGET",nbytes=f.tell()+len(chunk),captured=utc(now()))
                f.write(chunk)
                digest.update(chunk)
        if expected and expected!=f.tell():
            raise ValueError("short read")
        meta.update(nbytes=f.tell(),sha256=digest.hexdigest(),captured=utc(now()))
        previous=file(CAPTURE/"sync",item)
        if previous.exists():
            earlier=read(previous)
            if earlier.get("sha256") and earlier["sha256"]!=meta["sha256"]:
                return dict(**meta,missing="ARCHIVE_CHANGED")
        f.seek(0)
        with zipfile.ZipFile(f) as archive:
            entries=archive.infolist()
            if len(entries)!=1 or entries[0].file_size>2_600_000_000 or sym not in entries[0].filename:
                return dict(**meta,missing="MEMBER_BOUND")
            with archive.open(entries[0]) as lines:
                t=timestamp(item["day"])
                results=sample_frames(lines,sym,t+LAG,t+DAY,RESOLUTION)
    return dict(**meta,**results)


def collect(root,limit):
    root.mkdir(exist_ok=True,parents=True)
    tasks=plan()
    log=root/"plan.json"
    if log.exists() and read(log)!=tasks:
        raise ValueError("scope changed")
    if not log.exists():
        save(log,tasks)
    n=0
    balance=BUDGET-sum(read(file(root,item)).get("nbytes",0) for item in tasks if file(root,item).exists())
    for item in tasks:
        dest=file(root,item)
        if dest.exists():
            continue
        if n>=limit:
            break
        try:
            r=download(item,root,balance)
        except HTTPError as exc:
            if exc.code!=404:
                raise
            r=dict(plan=item,missing="HTTP_404",source=urls(item,item["kind"])[0],captured=utc(now()))
        n+=1
        balance-=r.get("nbytes",0)
        save(dest,r)
        print(n,dest.name,balance,r.get("missing") or r["counts"],flush=True)
        time.sleep(2.)
    print("archived",n,"remaining byte allowance",balance,flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("dest",type=Path)
    parser.add_argument("--limit",type=int,default=86)
    p=parser.parse_args()
    if p.dest.resolve()!=CAPTURE/"slates" or not 1<=p.limit<=86:
        parser.error("bounded slate target only")
    collect(p.dest,p.limit)
