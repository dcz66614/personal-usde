"""Compress public Gate deal history into auditable minute clocks for two cases only."""
from __future__ import annotations
import argparse
import gzip
import hashlib
import math
import time
from pathlib import Path
from urllib.request import build_opener
from .common import HOUR,utc,save,read,timestamp
from .collect_pair_minutes import bounds,MIN
from .collect_atlas import now,NoRedirect

MONTHS={"LAB":["202604","202605"],"BEAT":["202605","202606"]}
FIELDS=("ms","open","high","low","close","quote","count","first_ms","last_ms",
        "sell_quote","sell_5s","sell_30s","min_sell_30s","max_buy_30s","first_id","last_id")


def address(c,m):
    if m not in MONTHS[c]:
        raise ValueError("outside fixed archive list")
    return f"https://download.gatedata.org/spot/deals/{m}/{c}_USDT-{m}.csv.gz"


def grab(c,m,d):
    src=address(c,m)
    d.mkdir(parents=True,exist_ok=True)
    path=d/src.split("/")[-1]
    if not path.exists():
        start=now()
        with build_opener(NoRedirect).open(src,timeout=90) as response:
            if response.status!=200:
                raise ValueError("incomplete archive")
            length=response.getheader("Content-Length")
            if length and int(length)>155_000_000:
                raise ValueError("size limit")
            size=0
            with path.with_suffix(".partial").open("wb") as f:
                while x:=response.read(1<<20):
                    size+=len(x)
                    if size>155_000_000:
                        raise ValueError("size limit")
                    f.write(x)
            if size==0 or (length and size!=int(length)):
                raise ValueError("truncated download")
            meta=dict(start=start,end=now(),url=src,bytes=size,stamp=response.getheader("Last-Modified"))
        path.with_suffix(".partial").replace(path)
        with path.open("rb") as f:
            meta["sha256"]=hashlib.file_digest(f,"sha256").hexdigest()
        save(path.with_suffix(".json"),meta)
    meta=read(path.with_suffix(".json"))
    with path.open("rb") as f:
        if meta["url"]!=src or meta["sha256"]!=hashlib.file_digest(f,"sha256").hexdigest():
            raise ValueError("archive changed")
    return meta,path


def aggregate(trades,a,b):
    bars={}
    cnt=gaps=back=kept=0
    previous=0
    for line in trades:
        cnt+=1
        if len(line)>240 or cnt>30_000_000:
            raise ValueError("unexpected file")
        stamp,index,p,q,side=line.strip().split(b",")
        us=round(float(stamp)*1.e6)
        if not a*1000<=us<b*1000:
            continue
        k=us//60000000*MIN
        offset=(us-k*1000)//1000
        index=int(index)
        if previous and index!=previous+1:
            if index>previous:
                gaps+=index-previous-1
            else:
                back+=1
        previous=index
        x,y=float(p),float(q)
        value=x*y
        if side not in (b"1",b"2") or min(x,y)<=0 or not math.isfinite(value) or index<=0:
            raise ValueError("invalid trade")
        if k not in bars:
            bars[k]=[k,x,x,x,x,0.,0,offset,offset,0.,0.,0.,None,None,index,index]
        r=bars[k]
        r[2]=max(r[2],x)
        r[3]=min(r[3],x)
        if index<r[14]:
            r[1],r[7],r[14]=x,offset,index
        if index>=r[15]:
            r[4],r[8],r[15]=x,offset,index
        r[5]+=value
        r[6]+=1
        if side==b"1":
            r[9]+=value
            if offset<5000:
                r[10]+=value
            if offset<30000:
                r[11]+=value
                r[12]=min(x,r[12] or x)
        elif offset<30000:
            r[13]=max(x,r[13] or x)
        kept+=1
    return dict(rows=[bars[k] for k in sorted(bars)],fields=list(FIELDS),source_rows=cnt,
                kept=kept,id_discontinuities=gaps,backwards=back)


def capture(root,cache):
    for c,months in MONTHS.items():
        a,b=bounds(c)
        for month in months:
            dest=root/c/("Gate-"+month+".json.gz")
            if dest.exists():
                continue
            meta,path=grab(c,month,cache)
            print(utc(now()),c,month,meta["bytes"],flush=True)
            with gzip.open(path,"rb") as f:
                r=aggregate(f,a-HOUR,b+HOUR)
            if not r["rows"]:
                raise ValueError("empty archive")
            save(dest,dict(meta=meta,**r))
            print(c,month,r["source_rows"],r["kept"],len(r["rows"]),
                  r["id_discontinuities"],r["backwards"],flush=True)
            time.sleep(2.)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    parser.add_argument("cache",type=Path)
    args=parser.parse_args()
    capture(args.root,args.cache)
