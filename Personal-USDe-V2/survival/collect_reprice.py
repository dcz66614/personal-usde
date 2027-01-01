"""Post-selection, public archives. Preserve selected frames and hash full inputs."""
from __future__ import annotations
import argparse
from collections import defaultdict
import csv
import gzip
from hashlib import sha256
import io
from math import isfinite
from pathlib import Path
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request,build_opener
from zipfile import BadZipFile
from .common import CAPTURE,DAY,RESULTS,day,read,save,timestamp
from .collect_sync import NoRedirect,asset,book,ms,now,utc

POLICY="safe28"
SETTING="rise30_15m_margin1.55_slip5_idle"
DEST=CAPTURE/"reprice"


def frozen(base):
    with (base/"m15_trades.csv").open(encoding="utf-8-sig",newline="") as f:
        rows=[r for r in csv.DictReader(f) if r["policy"]==POLICY and r["name"]==SETTING]
    if len(rows)!=10 or any(r["state"]!="COMPLETE" for r in rows):
        raise ValueError("unexpected trade sample")
    return rows


def plan(base):
    axes=defaultdict(set)
    for row in frozen(base):
        for t in (timestamp(row["start"]),ms(row["target"])):
            if t%900000 or t%DAY+360000>DAY:
                raise ValueError("incompatible clock")
            axes[asset(row["coin"]),day(t)].add(t)
    return sorted([dict(asset=c,day=d,anchors=sorted(v)) for (c,d),v in axes.items()],
                  key=lambda q:(q["day"],q["asset"]))


def route(item,kind):
    m,type_=kind.split("_")
    if m not in ("linear","spot") or type_ not in ("book","ticks"):
        raise ValueError(kind)
    d=item["day"]
    if day(timestamp(d))!=d:
        raise ValueError("day mismatch")
    symbol=asset(item["asset"])+"USDT"
    if type_=="book":
        depth=200 if m=="spot" or d>="2025-09-01" else 500
        return f"https://quote-saver.bycsi.com/orderbook/{m}/{symbol}/{d}_{symbol}_ob{depth}.data.zip"
    market,sep=("spot","_") if m=="spot" else ("trading","")
    return f"https://public.bybit.com/{market}/{symbol}/{symbol}{sep}{d}.csv.gz"


def local(item,kind,root=DEST):
    return root/(item["asset"]+"-"+item["day"]+"-"+kind+".json.gz")


def reduce_tape(source,item,spot):
    start=timestamp(item["day"])
    symbol=item["asset"]+"USDT"
    result=[]
    count=outside=backward=0
    first=last=None
    with gzip.GzipFile(fileobj=source) as f:
        reader=csv.reader(io.TextIOWrapper(f,encoding="utf-8-sig",newline=""))
        header=[s.strip().lower() for s in next(reader)]
        ti,pi,qi,si=[header.index(k) for k in ("timestamp","price","volume" if spot else "size","side")]
        ri=header.index("rpi") if "rpi" in header else None
        sym=header.index("symbol") if "symbol" in header else None
        if not spot and sym is None:
            raise ValueError("no linear symbol")
        for r in reader:
            count+=1
            if count>13_000_000:
                raise ValueError("row cap")
            if sym is not None and r[sym]!=symbol:
                raise ValueError("wrong asset")
            s=r[ti]
            t=int(s) if spot else int(s.split(".")[0])*1000+int((s.partition(".")[2]+"000")[:3])
            if not start<=t<start+DAY:
                outside+=1
                if not start-5000<=t<start+DAY+5000:
                    raise ValueError("trade date")
                continue
            if last is not None and t<last:
                backward+=1
            first=t if first is None else first
            last=t
            if not any(a<=t<a+360000 for a in item["anchors"]):
                continue
            price,qty,side=float(r[pi]),float(r[qi]),r[si].lower()
            if not isfinite(price*qty) or price<=0 or qty<=0 or side not in ("buy","sell"):
                raise ValueError("trade value")
            special=ri is not None and r[ri].lower() not in ("false","0","")
            result.append([t,price,qty,1 if side=="buy" else -1,int(special)])
    result.sort(key=lambda r:r[0])
    return dict(rows=result,first=first,last=last,full_rows=count,boundary=outside,backwards=backward,
                columns="UTC ms,price,base qty,taker +/-1,RPI flag")


def collect_one(item,kind):
    url=route(item,kind)
    is_book=kind.endswith("book")
    limit=320_000_000 if is_book else 160_000_000
    h=sha256()
    result=dict(plan=item,kind=kind,source=url)
    req=Request(url,headers={"User-Agent":"public-research-archive/1"})
    try:
        with tempfile.TemporaryFile(dir=DEST) as f:
            with build_opener(NoRedirect).open(req,timeout=55) as r:
                total=int(r.headers.get("Content-Length") or 0)
                if total>limit:
                    raise ValueError("file cap")
                while chunk:=r.read(1<<20):
                    if f.tell()+len(chunk)>limit:
                        raise ValueError("file cap")
                    h.update(chunk)
                    f.write(chunk)
            n=f.tell()
            if not n or total and n!=total:
                raise ValueError("short archive")
            result.update(nbytes=n,sha256=h.hexdigest())
            f.seek(0)
            # Both legs have a USDT suffix. The last argument of book selects the suffix only.
            result.update(book(f,item,True) if is_book else reduce_tape(f,item,kind.startswith("spot")))
    except HTTPError as e:
        if e.code!=404:
            raise
        result.update(missing="HTTP_404")
    except (ValueError,BadZipFile,gzip.BadGzipFile,UnicodeError,IndexError,StopIteration) as e:
        result.update(missing=type(e).__name__+" "+str(e)[:52])
    result.update(captured=utc(now()))
    return result


KINDS=("linear_book","spot_book","spot_ticks","linear_ticks")


def run(mode):
    items=plan(RESULTS)
    if not 1<=len(items)<=20:
        raise ValueError("scope changed")
    DEST.mkdir(exist_ok=True)
    path=DEST/"plan.json"
    if path.exists():
        if read(path)!=items:
            raise ValueError("unstable sampling plan")
    else:
        save(path,items)
    n=0
    for item in ([items[-1],items[0]] if mode=="trial" else items):
        for kind in KINDS:
            p=local(item,kind)
            if p.exists():
                continue
            row=collect_one(item,kind)
            save(p,row)
            n+=1
            print(n,p.name,row.get("nbytes"),len(row.get("rows",[])),row.get("missing","OK"),flush=True)
            if row.get("missing","") not in ("","HTTP_404") and mode=="trial":
                raise ValueError("check historical data format")
            time.sleep(2.2)
    print("requests",n,"days",len(items),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=("trial","remaining"))
    run(p.parse_args().mode)
