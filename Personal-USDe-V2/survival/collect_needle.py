"""Binance 1m archive audit. Preserve the membership and failures of the day-level census."""
from __future__ import annotations
from collections import Counter
from decimal import Decimal as D
import argparse
import csv
import hashlib
from http.client import HTTPSConnection
import io
from pathlib import Path
import re
import time
import zipfile
from .common import CAPTURE,DAY,START,END,day,read,save,utc
from lab.public import now

PATHS={"mark":"futures/um/daily/markPriceKlines","index":"futures/um/daily/indexPriceKlines",
       "swap":"futures/um/daily/klines","spot":"spot/daily/klines"}
HOST="data.binance.vision"
MIN=60000


def cohort():
    cases=[]
    for f in sorted((CAPTURE/"binance"/"mark").glob("*.json.gz")):
        r=read(f)
        s=r["symbol"]
        if s+".json.gz"!=f.name or r["kind"]!="mark" or r["ms"]!=DAY:
            raise ValueError("bad day file")
        days={x[0]:x for x in r["rows"]}
        for t,b in sorted(days.items()):
            if t-DAY not in days:
                continue
            y=days[t-DAY]
            if D(b[2])<2*D(y[4]):
                continue
            ctrl=t-14*DAY
            for role,at in (("hit",t),("prior",ctrl)):
                a=days.get(at)
                prev=days.get(at-DAY)
                eligible=bool(a and prev)
                cases.append(dict(symbol=s,event=day(t),group=role,at=at,
                                  ref=prev[4] if prev else None,daily=a[1:5] if a else None,eligible=eligible))
    if len(cases)!=348 or len({x["symbol"] for x in cases})!=133:
        raise ValueError("changed daily census")
    return cases


def jobs(rows):
    # Collect a complete day when one episode is the previous day of another.
    wanted={}
    for r in rows:
        if not r["eligible"]:
            continue
        for k in PATHS:
            for offset in (0,-DAY):
                key=(r["symbol"],r["at"]+offset,k)
                wanted[key]=bool(wanted.get(key) or offset==0)
    return wanted


def path(symbol,t,k):
    if not re.fullmatch("[A-Z0-9]{1,22}USDT",symbol) or not START<=t<END or t%DAY:
        raise ValueError("archive outside range")
    return f"/data/{PATHS[k]}/{symbol}/1m/{symbol}-1m-{day(t)}.zip"


def local(root,s,t,k):
    path(s,t,k)
    return root/k/(s+"-"+day(t)+".json.gz")


class Archive:
    def __init__(self,delay):
        if delay<1.1:
            raise ValueError("pace")
        self.gap=delay
        self.total=0
        self.conn=None
        self.next=0.

    def stop(self):
        if self.conn:
            self.conn.close()
        self.conn=None

    def fetch(self,route,cap):
        if not route.startswith("/data/") or self.total>=5600:
            raise ValueError("route or call budget")
        self.total+=1
        time.sleep(max(0,self.next-time.monotonic()))
        self.next=time.monotonic()+self.gap
        start=now()
        if not self.conn:
            self.conn=HTTPSConnection(HOST,timeout=25)
        self.conn.request("GET",route,headers={"User-Agent":"MinuteCandleStudy/2.0"})
        resp=self.conn.getresponse()
        status=resp.status
        data=resp.read(cap+1)
        meta=dict(url="https://"+HOST+route,begin=start,end=now(),status=status,length=len(data),
                  sha256=hashlib.sha256(data).hexdigest())
        if status in (401,403,418,429,451):
            raise PermissionError("access or quota "+str(status))
        if status not in (200,404) or len(data)>cap:
            raise ValueError("invalid response "+str(status))
        return meta,data


def check(data,checksum,route):
    words=checksum.decode("ascii").split()
    if (len(words)!=2 or words[1].lstrip("*")!=route.split("/")[-1]
          or hashlib.sha256(data).hexdigest()!=words[0].lower()):
        raise ValueError("archive checksum")


def decode(data,route,t,k,full):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        info,=archive.infolist()
        if (info.filename!=route.split("/")[-1][:-3]+"csv" or not 0<info.file_size<=1100000
             or info.compress_size>600000):
            raise ValueError("archive member")
        with archive.open(info) as f:
            raw=f.read(1100001)
    if len(raw)!=info.file_size:
        raise ValueError("unpacked size")
    rows=[]
    prior=t-1
    units=Counter()
    for j,row in enumerate(csv.reader(io.StringIO(raw.decode("utf-8-sig")))):
        if j==0 and row and row[0] in ("open_time","open time"):
            continue
        if len(row)!=12 or j>1440:
            raise ValueError("archive fields")
        stamp=int(row[0])
        unit=1000 if stamp>=10**15 else 1
        units[str(unit)]+=1
        stamp,rem=divmod(stamp,unit)
        if rem or not t<=stamp<t+DAY or stamp%MIN or stamp<=prior:
            raise ValueError("archive grid")
        prior=stamp
        if int(row[6])//unit!=stamp+MIN-1:
            raise ValueError("bar boundary")
        o,h,l,c,v=map(D,row[1:5]+[row[7]])
        if (not all(x.is_finite() for x in (o,h,l,c,v)) or
            not 0<l<=min(o,c)<=max(o,c)<=h or v<0 or int(row[8])<0):
            raise ValueError("bad prices")
        if full or stamp>=t+DAY-60*MIN:
            rows.append([stamp,*row[1:5],row[7],int(row[8])])
    return dict(raw_units=units,observed=sum(units.values()),rows=rows)


def one(api,s,t,k,full):
    route=path(s,t,k)
    main,b=api.fetch(route,700000)
    record=dict(k=k,symbol=s,day_ms=t,full=full,archive=main)
    if main["status"]==404:
        return dict(**record,status="NO_ARCHIVE",rows=[])
    side,v=api.fetch(route+".CHECKSUM",4000)
    if side["status"]!=200:
        return dict(**record,checksum=side,status="NO_CHECKSUM",rows=[])
    check(b,v,route)
    return dict(**record,checksum=side,checksum_text=v.decode("ascii").strip(),
                status="OK",**decode(b,route,t,k,full))


def fetch(root,small,pace):
    cases=cohort()
    spec=root/"cases.json.gz"
    if spec.exists() and read(spec)!=cases:
        raise ValueError("frozen census")
    if not spec.exists():
        save(spec,cases)
    orders=jobs(cases)
    if small:
        orders={k:v for k,v in orders.items() if k[0] in ("HIFIUSDT","PEOPLEUSDT") and v}
    api=Archive(pace)
    seen=Counter()
    bad=[]
    consecutive=0
    print("archives",len(orders),flush=True)
    try:
        for i,((s,t,k),full) in enumerate(orders.items()):
            dest=local(root,s,t,k)
            if dest.exists():
                continue
            try:
                result=one(api,s,t,k,full)
                save(dest,result)
                seen[result["status"]]+=1
                consecutive=0
            except Exception as exc:
                api.stop()
                bad.append(dict(at=now(),symbol=s,t=t,k=k,reason=repr(exc)[:220]))
                save(root/("gaps-"+str(bad[0]["at"])+".json"),bad)
                consecutive+=1
                print(bad[-1],flush=True)
                if isinstance(exc,PermissionError) or len(bad)>=25 or consecutive>=3:
                    raise
            if i%100==0 or small:
                print(utc(now()),i,s,k,day(t),dict(seen),flush=True)
    finally:
        api.stop()
    print("calls",api.total,"new",dict(seen),"errors",len(bad))
    if bad:
        raise SystemExit(2)


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dest",type=Path)
    ap.add_argument("--small",action="store_true")
    ap.add_argument("--pace",type=float,default=1.5)
    a=ap.parse_args()
    fetch(a.dest,a.small,a.pace)
