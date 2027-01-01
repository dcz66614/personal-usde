"""Public hourly spot archives for the LAB and BEAT counterexamples. No account data."""
from __future__ import annotations
import argparse
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
import gzip
import hashlib
from pathlib import Path
from time import sleep
from urllib.request import Request,build_opener
from .collect_atlas import NoRedirect, now
from .collect_l2 import DATES, MIN, timeline
from .common import HOUR, timestamp, utc, save, read

ENTRY={"LAB":timestamp("2026-04-21")-HOUR,"BEAT":timestamp("2026-05-19")-HOUR}
MAX_BYTES=70_000_000


def windows(c):
    return (ENTRY[c],)+tuple(DATES[c]+i*HOUR for i in (-1,0,1))


def address(c,t):
    if t not in set(windows(c))|{x+HOUR for x in windows(c)}:
        raise ValueError("outside sample")
    key=datetime.fromtimestamp(t//1000,tz=timezone.utc).strftime("%Y%m%d%H")
    return f"https://download.gatedata.org/spot/orderbooks/{key[:6]}/{c}_USDT-{key}.csv.gz"


def grab(c,t,folder):
    url=address(c,t)
    dst=folder/url.split("/")[-1]
    info=dst.with_suffix(".json")
    if not dst.exists():
        sleep(1.2)
        start=now()
        with build_opener(NoRedirect).open(Request(url),timeout=90) as r:
            length=r.getheader("Content-Length")
            if r.status!=200 or (length and int(length)>MAX_BYTES):
                raise ValueError("not a whole archive")
            buf=r.read(MAX_BYTES+1)
            if not 0<len(buf)<=MAX_BYTES or (length and int(length)!=len(buf)):
                raise ValueError("size")
            meta=dict(begin=start,end=now(),url=url,bytes=len(buf),sha256=hashlib.sha256(buf).hexdigest(),
                      stamp=r.getheader("Last-Modified"))
        dst.write_bytes(buf)
        save(info,meta)
    meta=read(info)
    with dst.open("rb") as f:
        if meta["url"]!=url or meta["sha256"]!=hashlib.file_digest(f,"sha256").hexdigest():
            raise ValueError("log identity mismatch")
    return dst,meta


def download(folder):
    folder.mkdir(exist_ok=True,parents=True)
    for c in ENTRY:
        for t in sorted(set(windows(c))|{x+HOUR for x in windows(c)}):
            p,meta=grab(c,t,folder)
            with gzip.open(p,"rb") as f:
                first=f.readline(320)
                if len(first)>300 or len(first.split(b","))!=7:
                    raise ValueError("format")
            print(c,utc(t),meta["bytes"],flush=True)



def fields(z):
    if len(z)>310:
        raise ValueError("oversized row")
    ts,side,act,p,q,start,count=z.strip().split(b",")
    stamp=Decimal(ts.decode("ascii"))*1000
    p,q=Decimal(p.decode("ascii")),Decimal(q.decode("ascii"))
    start,count=int(start),int(count)
    if (side not in (b"1",b"2") or act not in (b"set",b"make",b"take") or
        not p.is_finite() or not q.is_finite() or not stamp.is_finite() or stamp!=int(stamp)
        or not 0<p<10**9 or not 0<=q<=10**15 or (q==0 and act==b"set") or start<0 or count<0):
        raise ValueError("bad depth fields")
    return int(stamp),side==b"1",act,p,q,start,count


def initial(stream,t):
    book=({}, {})
    prior=None
    for row in stream:
        stamp,side,act,p,q,num,n=fields(row)
        if act!=b"set":
            if prior is None or not min(map(len,book)):
                raise ValueError("missing first snapshot")
            return book,prior,row
        if stamp!=t or n!=0 or p in book[side] or (prior is not None and num!=prior):
            raise ValueError("invalid SET")
        book[side][p]=q
        prior=num
    raise ValueError("no archived changes")


def mutate(book,side,act,p,q):
    levels=book[side]
    if q==0 and act in (b"make",b"take"):
        return
    if act==b"make":
        levels[p]=levels.get(p,0)+q
    elif act==b"take":
        amount=levels.get(p,0)-q
        if amount<0:
            raise ValueError("negative size")
        if amount:
            levels[p]=amount
        else:
            levels.pop(p,None)
    else:
        raise ValueError("unexpected snapshot")


def record(book,due,stamp,n=40):
    ask,bid=sorted(book[1].items())[:n],sorted(book[0].items(),reverse=True)[:n]
    crossed=not ask or not bid or ask[0][0]<=bid[0][0]
    def levels(x):
        return [[float(p),float(q)] for p,q in x]
    return [due,stamp,levels(ask),levels(bid),bool(crossed)]


def replay(stream,other,t,clocks):
    from itertools import chain
    if sorted(set(clocks))!=clocks or any(not t<=k<t+HOUR for k in clocks):
        raise ValueError("unordered clocks")
    book,num,first=initial(stream,t)
    end,end_id,_=initial(other,t+HOUR)
    started=num
    stamp=t
    empty=0
    largest=0
    rows=[]
    stats=Counter()
    for raw in chain([first],stream):
        t1,side,act,p,q,begin,n=fields(raw)
        if not (stamp<=t1<t+HOUR+10_000 and begin==num+1 and n>=1):
            raise ValueError(f"clock or sequence {t1-stamp} {begin-num} {n}")
        while len(rows)<len(clocks) and clocks[len(rows)]<t1:
            rows.append(record(book,clocks[len(rows)],stamp))
        largest=max(largest,t1-stamp)
        mutate(book,side,act,p,q)
        stamp=t1
        empty+=int(q==0)
        num+=n
        stats[act.decode("ascii")]+=1
    while len(rows)<len(clocks):
        rows.append(record(book,clocks[len(rows)],stamp))
    changes=sum(1 for a,b in zip(book,end) for price in a.keys()|b.keys() if a.get(price)!=b.get(price))
    if num!=end_id or changes:
        raise ValueError(f"next hour disagrees: ids={end_id-num}, levels={changes}")
    return dict(hour=t,initial_id=started,final_id=num,events=num-started,records=dict(stats),
                zero_changes=empty,max_interval_ms=largest,last_ms=stamp,changed_levels=changes,next_levels=list(map(len,book)),
                crossed=sum(r[-1] for r in rows),kept=rows)


def scan(folder,dest):
    from .collect_entry import entry_clocks
    dest.mkdir(parents=True,exist_ok=True)
    for c in ENTRY:
        for h in windows(c):
            k=h-ENTRY[c] if h==ENTRY[c] else (h-DATES[c])//HOUR
            name="entry" if h==ENTRY[c] else "risk"+str(k)
            path=dest/(c+"-gate-"+name+".json.gz")
            if path.exists():
                continue
            pattern=entry_clocks(h) if h==ENTRY[c] else timeline(DATES[c])
            schedule=[u for u in pattern if h<=u<h+HOUR]
            p,source=grab(c,h,folder)
            q,confirmation=grab(c,h+HOUR,folder)
            with gzip.open(p,"rb") as f,gzip.open(q,"rb") as g:
                out=replay(f,g,h,schedule)
            save(path,dict(source=source,confirmation=confirmation,**out))
            print(c,name,utc(h),len(out["kept"]),out["events"],out["crossed"],out["last_ms"]-h-HOUR,flush=True)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("folder",type=Path)
    cli.add_argument("--to",type=Path)
    opts=cli.parse_args()
    if opts.to:
        scan(opts.folder,opts.to)
    else:
        download(opts.folder)
