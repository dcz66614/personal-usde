"""OKX daily public 1-minute archives. Keep the predeclared window and aggregates only."""
from __future__ import annotations
import argparse
from collections import Counter
from hashlib import sha256
from pathlib import Path
import re
import time
from io import BytesIO
from zipfile import ZipFile
from urllib.parse import urlencode
from urllib.request import build_opener, Request
from .common import HOUR, DAY, day, read, save, num, utc, price
from .collect_atlas import URLS, fetch, NoRedirect, now
from .collect_okarchive import PATH,LOCAL
from .international import blocks

PREFIX="https://static.okx.com/cdn/okex/traderecords/candlesticks/daily/"
MINUTE=60000
FIELDS="instrument_name,open,high,low,close,vol,vol_ccy,vol_quote,open_time,confirm"
KEEP=("o","h","l","c","qty","units","quote","confirmed")


def boundaries():
    return sorted({t for _,a,b in blocks() for t in (a,b)})


def source(kind,t):
    group="instIdList" if kind=="SPOT" else "instFamilyList"
    params={"module":"2","instType":kind,group:"ANY","dateAggrType":"daily","begin":t,"end":t}
    label=day(t)
    key=kind+"_"+label
    URLS[key]=PATH+"?"+urlencode(params)
    entry=fetch(key)
    rows=entry["rows"]
    if rows.get("code")!="0" or len(rows["data"])!=1:
        raise ValueError("missing public archive "+key)
    [detail]=rows["data"][0]["details"]
    [target]=detail["groupDetails"]
    name="all"+kind.lower()+"-candlesticks-"+label+".zip"
    url=target["url"]
    expected=PREFIX+label.replace("-","")+"/"+name
    if (not re.fullmatch(re.escape(expected)+r"(?:\?v=[0-9]{1,10})?",url)
            or target["filename"]!=name or int(target["dateTs"])!=t-LOCAL
            or float(target["sizeMB"])>42 or detail["instType"]!=kind):
        raise ValueError("unrecognized public archive")
    return entry,url,name[:-4]+".csv"


def reduce_data(body,member,t,kind):
    stamp=t-HOUR
    first=stamp-6*HOUR
    suffix=(b"-USDT-SWAP",b"-USD-SWAP") if kind=="SWAP" else (b"-USDT",)
    book={}
    total=0
    flags=Counter()
    with ZipFile(BytesIO(body)) as z:
        entries=z.infolist()
        if (len(entries)!=1 or entries[0].filename!=member
                or entries[0].file_size>370000000 or entries[0].is_dir()):
            raise ValueError("archive member")
        with z.open(entries[0]) as f:
            columns=f.readline(1000).decode("utf-8-sig").strip()
            if columns!=FIELDS:
                raise ValueError("unknown header "+columns[:140])
            for row in f:
                total+=1
                if len(row)>1024:
                    raise ValueError("line size")
                sym,_,raw=row.partition(b",")
                if not sym.endswith(suffix):
                    continue
                prefix,when,last=raw.rstrip().rsplit(b",",2)
                at=int(when)
                if not first<=at<=stamp:
                    continue
                if at%MINUTE:
                    raise ValueError("non-minute timestamp")
                data=book.get(sym)
                if data is None:
                    data=[0,0,0,0.,None,set()]
                    book[sym]=data
                if at in data[-1]:
                    raise ValueError("duplicate minute "+str(sym))
                data[-1].add(at)
                volume=prefix.rsplit(b",",1)[-1]
                v=num(volume)
                flags[last.decode("ascii")]+=1
                if v is None or v<0 or last not in (b"0",b"1"):
                    continue
                if at==stamp:
                    parts=prefix.decode("ascii").split(",")+[last.decode("ascii")]
                    if len(parts)!=len(KEEP) or any(price(x) is None for x in parts[:4]):
                        continue
                    o,h,l,c=map(float,parts[:4])
                    if l<=min(o,c)<=max(o,c)<=h:
                        data[4]=parts
                else:
                    data[0]+=1
                    data[1]+=int(v>0)
                    data[2]+=int(last==b"1")
                    data[3]+=v
    summary={k.decode("utf-8"):v[:5] for k,v in sorted(book.items())}
    if not summary:
        raise ValueError("empty selection")
    return dict(fields=["prior_min","active_min","confirmed_min","total_quote","minute"],
                minute_fields=KEEP,market=kind,at=stamp,boundary=t,input_rows=total,
                selected_flags=dict(flags),summary=summary)


def capture(root,limit=None):
    done=0
    for t in boundaries():
        for kind in ("SPOT","SWAP"):
            dest=root/(day(t)+"-"+kind+".json.gz")
            if dest.exists():
                if read(dest)["at"]!=t-HOUR:
                    raise ValueError("wrong snapshot "+dest.name)
                continue
            time.sleep(1.85)
            try:
                entry,url,member=source(kind,t)
                time.sleep(.6)
                start=now()
                with build_opener(NoRedirect).open(Request(url,headers={"User-Agent":"PersonalCarryResearch/2.0"}),
                                                    timeout=45) as f:
                    body=f.read(45000001)
                end=now()
                if len(body)>45000000:
                    raise ValueError("archive cap")
                data=reduce_data(body,member,t,kind)
                data["source"]=dict(index=entry,url=url,start=start,end=end,
                                  sha256=sha256(body).hexdigest(),size=len(body))
                del body
                save(dest,data)
                done+=1
                print(day(t),kind,len(data["summary"]),data["selected_flags"],utc(now()),flush=True)
            except Exception as exc:
                save(root/("gap-"+str(now())+".json"),
                     dict(utc=utc(now()),kind=kind,date=day(t),error=repr(exc)[:200]))
                raise
            if limit is not None and done>=limit:
                return


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("dest",type=Path)
    p.add_argument("--limit",type=int)
    a=p.parse_args()
    capture(a.dest,a.limit)
