"""Reconstruct rolling quarterly CM contracts from public checked Binance archives."""
import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import time
import urllib.request
import urllib.parse
import zipfile
from lab.public import DAY, NoRedirect, now, read, save, utc
from .collect_history import CAPTURE, HOUR, START, END
from .collect_binance import Throttle, prices

DELIVERY="https://dapi.binance.com/futures/data/delivery-price?"
ARCHIVE="https://data.binance.vision/data/futures/cm/"
SYMBOL=re.compile("([A-Z0-9]{1,15})USD_(2[456][0-9]{4})")
ASSETS="BTC ETH SOL XRP BNB ADA BCH DOT LINK LTC".split()


def midnight(d):
    return int(datetime(d.year,d.month,d.day,tzinfo=timezone.utc).timestamp()*1000)


def info(symbol):
    m=SYMBOL.fullmatch(symbol)
    if not m or m[1] not in ASSETS:
        raise ValueError("not in quarterly universe")
    d=datetime.strptime(m[2],"%y%m%d").date()
    if d.month not in (3,6,9,12) or d.weekday()!=4:
        raise ValueError("not quarterly")
    start=date(d.year,d.month-2,1)
    return m[1],start,d


def get(url,limit=2000000):
    if not (url.startswith(ARCHIVE) or url.startswith(DELIVERY)):
        raise ValueError("unexpected source")
    a=now()
    with urllib.request.build_opener(NoRedirect).open(url,timeout=20) as r:
        b=r.read(limit+1)
    if len(b)>limit:
        raise ValueError("unexpected size")
    return b,dict(url=url,sha256=hashlib.sha256(b).hexdigest(),start=a,end=now())


def settlement(c):
    if c not in ASSETS:
        raise ValueError("unknown contract")
    url=DELIVERY+urllib.parse.urlencode(dict(pair=c+"USD",limit=60))
    b,m=get(url)
    rows={int(x["deliveryTime"]):x["deliveryPrice"] for x in json.loads(b)}
    return dict(rows=rows,sources=[m],pair=c+"USD")


def periods(start,expiry):
    d=start
    while d<=expiry:
        if d.year==2026 and d.month==12:
            yield "daily",str(d)
            d+=timedelta(days=1)
        else:
            yield "monthly",str(d)[:7]
            d=(d+timedelta(days=32)).replace(day=1)


def unpack(data,check,name,kind,step=HOUR):
    if (check.decode().strip().split()!=[hashlib.sha256(data).hexdigest(),name+".zip"]
            or not name.isascii() or "/" in name):
        raise ValueError("file integrity")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        files=z.infolist()
        if len(files)!=1 or files[0].file_size>800000 or files[0].filename!=name+".csv":
            raise ValueError("unexpected archive members")
        text=z.read(files[0]).decode("utf-8-sig")
    rows=[]
    for i,x in enumerate(csv.reader(text.splitlines())):
        if i==0 and x[0] in ("open_time","openTime"):
            continue
        ts=int(x[0])
        if ts%step or len(x)!=12 or (rows and ts<=rows[-1][0]) or min(map(float,x[1:5]))<=0:
            raise ValueError("invalid OHLC archive row")
        rows.append([ts,*x[1:5],*([x[5],x[8]] if kind=="trade" else [])])
    return rows


def read_bar_archive(symbol,kind,freq,part):
    _,start,expiry=info(symbol)
    if (freq,part) not in periods(start,expiry):
        raise ValueError("out-of-window request")
    folder={"trade":"klines","mark":"markPriceKlines"}[kind]
    name=symbol+"-1h-"+part
    url=f"{ARCHIVE}{freq}/{folder}/{symbol}/1h/{name}.zip"
    time.sleep(.65)
    b,m=get(url)
    time.sleep(.65)
    check,m2=get(url+".CHECKSUM",2000)
    rows=unpack(b,check,name,kind)
    return rows,[m,m2]


def archive(symbol,kind,cache):
    c,start,delivery=info(symbol)
    # SOL's first quarterly was listed mid-quarter, not on July 1. R25.
    if symbol=="SOLUSD_240927":
        start=date(2024,8,14)
    begin=midnight(start)+(12*HOUR if symbol=="SOLUSD_240927" else 0)
    finish=midnight(delivery)+8*HOUR
    rows=[]
    sources=[]
    for freq,part in periods(start,delivery):
        p=cache/symbol/f"{kind}-{part}.json.gz"
        if p.exists():
            saved=read(p)
            bar,meta=saved["rows"],saved["sources"]
        else:
            bar,meta=read_bar_archive(symbol,kind,freq,part)
            save(p,dict(rows=bar,sources=meta))
        rows.extend(v for v in bar if begin<=v[0]<finish)
        sources.extend(meta)
    if not rows or any(a[0]>=b[0] for a,b in zip(rows,rows[1:])):
        raise ValueError("archive disorder")
    return dict(venue="Binance",coin=c,kind=kind,symbol=symbol,start=begin,end=finish,ms=HOUR,
                rows=rows,sources=sources,missing=(finish-begin)//HOUR-len(rows))


def collect(dest,cache):
    symbols=read(CAPTURE/"binance"/"index-coin.json.gz")["rows"]
    syms=[s for s in symbols if SYMBOL.fullmatch(s) and s.split("USD_")[0] in ASSETS]
    if not 10<len(syms)<160:
        raise ValueError("unexpected archive coverage")
    tasks=[]
    for c in ASSETS:
        tasks.extend((c,k) for k in ("settle","spot"))
    for sym in sorted(syms,key=lambda s:(s[-6:],ASSETS.index(s.split("USD_")[0]))):
        tasks.extend((sym,k) for k in ("trade","mark"))
    api=Throttle(.8,320)
    dest.mkdir(parents=True,exist_ok=True)
    gaps=[]
    consecutive=0
    for i,(s,kind) in enumerate(tasks):
        path=dest/f"{s}-{kind}.json.gz"
        if path.exists():
            continue
        try:
            if kind=="settle":
                data=settlement(s)
            elif kind=="spot":
                data=prices(s+"USDT",kind,api,interval="1h")
            else:
                data=archive(s,kind,cache)
            save(path,data)
            consecutive=0
            if i%10==0 or data.get("missing"):
                print(i+1,len(tasks),s,kind,len(data["rows"]),data.get("missing"),flush=True)
        except Exception as exc:
            gaps.append(dict(symbol=s,kind=kind,t=now(),error=repr(exc)[:180]))
            save(dest/("gaps-"+str(gaps[0]["t"])+".json"),gaps)
            print(gaps[-1],flush=True)
            consecutive+=1
            if getattr(exc,"code",0) in (401,403,418,429,451) or consecutive>=3:
                raise
    print("captured",len(tasks)-len(gaps),"gaps",len(gaps),flush=True)
    if gaps:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("folder",type=Path)
    cli.add_argument("--cache",type=Path,default=Path("output/zip_cache"))
    args=cli.parse_args()
    collect(args.folder,args.cache)
