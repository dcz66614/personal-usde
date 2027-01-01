"""Public OKX all-swap daily archives. Validate URL/date/member, read CSV without extraction."""
from __future__ import annotations
from io import BytesIO, TextIOWrapper
from pathlib import Path
import argparse
import hashlib
import re
import time
from urllib.parse import urlencode,urlsplit
from urllib.request import build_opener,Request
from zipfile import ZipFile
from .collect_atlas import fetch, URLS, NoRedirect, now
from .common import read, save, DAY, HOUR, START, END, day, utc, timestamp, csv, num

# Historical funding files are grouped by UTC+8 dates. Preserve their actual record timestamps.
LOCAL=8*HOUR
PATH="https://www.okx.com/api/v5/public/market-data-history"
PREFIX="https://static.okx.com/cdn/okex/traderecords/swaprates/daily/"


def index(folder):
    manifest={}
    missing=set()
    for t in range(START,END,10*DAY):
        u=min(t+10*DAY,END)
        params=dict(module="3",instType="SWAP",instFamilyList="ANY",dateAggrType="daily",begin=t,end=u-DAY)
        key="okx_"+day(t)
        URLS[key]=PATH+"?"+urlencode(params)
        dest=folder/"index"/(key+".json.gz")
        if not dest.is_file():
            time.sleep(1.1)
            page=fetch(key)
            save(dest,page)
        else:
            page=read(dest)
        if page["meta"]["url"]!=URLS[key]:
            raise ValueError("catalogue drift")
        for group in page["rows"]["data"]:
            if group["dateAggrType"]!="daily":
                raise ValueError("wrong aggregation")
            for x in group["details"]:
                for d in x["groupDetails"]:
                    label=int(d["dateTs"])+LOCAL
                    if label%DAY or not t<=label<u or label in manifest:
                        raise ValueError("wrong catalogue day")
                    manifest[label]=d
                    check(label,d)
        missing.update(day(h) for h in range(t,u,DAY) if h not in manifest)
    return manifest,sorted(missing)


def check(t,d):
    label=day(t)
    name=f"allswap-fundingrates-{label}.zip"
    base=PREFIX+label.replace("-","")+"/"+name
    url=d["url"]
    if (d["filename"]!=name or url.split("?")[0]!=base or
        not re.fullmatch(r"(v=[0-9]{1,10})?",urlsplit(url).query)
        or "#" in url or float(d["sizeMB"])>1 or int(d["dateTs"])!=t-LOCAL):
        raise ValueError("unrecognized public archive")
    return url


def parse(data,t,member):
    rows=[]
    with ZipFile(BytesIO(data)) as z:
        entries=z.infolist()
        if (len(entries)!=1 or entries[0].filename!=member or entries[0].file_size>5000000
            or entries[0].is_dir()):
            raise ValueError("invalid CSV container")
        with z.open(entries[0]) as f:
            table=csv.reader(TextIOWrapper(f,encoding="utf-8-sig",newline=""))
            if next(table)!=["instrument_name","funding_rate","funding_time"]:
                raise ValueError("archive schema")
            for name,raw,when in table:
                ts=int(when)
                if (not re.fullmatch(r"[^\\/\r\n,]{1,50}-SWAP",name)
                    or (raw not in ("","None","null") and (num(raw) is None or abs(float(raw))>1))
                    or not t-LOCAL-HOUR<=ts<t+DAY-LOCAL+HOUR):
                    raise ValueError("invalid public row "+repr([name,when,utc(ts)])[:120])
                # Preserve an exchange-reported null verbatim. Never turn it into a 0% payment.
                rows.append([ts,name,raw])
    if not rows or len(rows)>35000:
        raise ValueError("empty or excessive page")
    return rows


def download(t,d):
    url=check(t,d)
    t0=now()
    with build_opener(NoRedirect).open(Request(url,headers={"User-Agent":"PersonalCarryResearch/2.0"}),
                                       timeout=22) as f:
        data=f.read(1200001)
    if len(data)>1200000:
        raise ValueError("oversized download")
    end=now()
    rows=parse(data,t,d["filename"][:-4]+".csv")
    return dict(utc8=day(t),rows=rows,source=dict(url=url,start=t0,end=end,
                sha256=hashlib.sha256(data).hexdigest(),archive_bytes=len(data)))


def main(dest):
    items,missing=index(dest)
    status=dest/"coverage.json"
    save(status,dict(missing_utc8=missing,catalogued=len(items),state="CATALOGUED"))
    print("catalogue",len(items),missing[:8],flush=True)
    failures=[]
    n=0
    for t,d in sorted(items.items()):
        path=dest/"days"/(day(t)+".json.gz")
        if not path.is_file():
            time.sleep(1.15)
            try:
                x=download(t,d)
                save(path,x)
            except Exception as exc:
                failures.append(dict(utc8=day(t),error=repr(exc)[:190],time=now()))
                save(dest/("gaps-"+str(failures[0]["time"])+".json"),failures)
                print(failures[-1],flush=True)
                if (getattr(exc,"code",0) in (401,403,418,429,451)
                    or len(failures)>=4 or isinstance(exc,(ValueError,KeyError))):
                    raise
                continue
        else:
            x=read(path)
        n+=len(x["rows"])
        if (t-START)//DAY%100==0:
            print(day(t),n,utc(now()),flush=True)
    save(status,dict(missing_utc8=missing,catalogued=len(items),observed=n,
                     state="FILES_WITH_GAPS" if failures else "CATALOGUE_READ",
                     unavailable=[x["utc8"] for x in failures]))
    print("read",n,len(failures))
    if failures:
        raise SystemExit(2)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("dest",type=Path)
    main(p.parse_args().dest)
