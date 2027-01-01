"""T53: narrowly scoped public spot seconds at T52's fixed price events. One request per clock."""
from __future__ import annotations
from collections import Counter
import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import time
from urllib import request,error,parse
from lab.public import NoRedirect,now
from .common import CAPTURE,DAY,timestamp,save,read,utc

HERE=CAPTURE/"unwind_seconds"
URL="https://data-api.binance.vision/api/v3/klines"
PILOT=("TUTUSDT",timestamp("2026-08-09")+(7*60+10)*60000)
PAUSE=4.


def query(s,t):
    if (not re.fullmatch(r"[A-Z0-9]{1,20}USDT",s) or type(t) is not int or t%60000
            or not timestamp("2024-01-01")<=t<timestamp("2026-12-27")):
        raise ValueError("identity")
    n=min(1000,(DAY-t%DAY)//1000)
    return URL+"?"+parse.urlencode(dict(symbol=s,interval="1s",startTime=t,endTime=t+n*1000-1,limit=n)),n


def file(s,t):
    query(s,t)
    return HERE/(s+"_"+str(t)+".json.gz")


def jobs(root):
    with (root/"unwind_loss_hits.csv").open(encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    jobs=set()
    for r in rows:
        if r["crossed"]=="True":
            t=timestamp(r["day"])+int(r["when"])*60000
            if utc(t)!=r["utc"]:
                raise ValueError("event clock")
            s=r["symbol"]
            query(s,t)
            jobs.add((s,t))
    if PILOT not in jobs or len(jobs)!=116:
        raise ValueError("changed event set")
    return sorted(jobs)


def fetch(s,t):
    url,n=query(s,t)
    req=request.Request(url,headers={"User-Agent":"PublicCarryResearch/2.1"},method="GET")
    code=200
    start=now()
    try:
        with request.build_opener(NoRedirect).open(req,timeout=25) as r:
            raw=r.read(800001)
            code=r.status
    except error.HTTPError as exc:
        code=exc.code
        if code!=400:
            raise RuntimeError("public data endpoint HTTP "+str(code)) from None
        raw=exc.read(4000)
    if len(raw)>800000:
        raise ValueError("oversized")
    end=now()
    body=json.loads(raw)
    if code==400 and isinstance(body,dict) and body.get("code")==-1121:
        state="UNKNOWN_SYMBOL"
        rows=[]
    elif code==200 and isinstance(body,list) and len(body)<=n:
        rows=body
        if not all(len(r)==12 and t<=r[0]<t+1000*n and r[6]==r[0]+999 for r in rows):
            raise ValueError("unexpected data")
        state="COMPLETE" if len(rows)==n else "SHORT_PAGE"
    else:
        raise ValueError("unsupported public response")
    return dict(url=url,requested_s=n,symbol=s,start=t,from_ms=start,received_ms=end,
          http=code,sha256=sha256(raw).hexdigest(),status=state,rows=rows)


def collect(root,mode):
    q=jobs(root)
    if mode=="pilot":
        q=[PILOT]
    status=Counter()
    prior=0
    for j,job in enumerate(q):
        path=file(*job)
        if path.exists():
            record=read(path)
            if record["url"]!=query(*job)[0]:
                raise ValueError("stale identity")
        else:
            time.sleep(max(0.,prior+PAUSE-time.monotonic()))
            record=fetch(*job)
            prior=time.monotonic()
            save(path,record)
        status[record["status"]]+=1
        if mode=="pilot" or not (j+1)%20:
            print(j+1,len(q),job[0],len(record["rows"]),dict(status),flush=True)
    print(len(q),dict(status))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    p.add_argument("mode",choices=("pilot","all"))
    a=p.parse_args()
    collect(a.root,a.mode)
