"""Fill a failed public REST history from published monthly archives, not with reconstructed prices."""
import argparse
from pathlib import Path
import urllib.parse
from xml.etree import ElementTree as ET
import time
import re
import hashlib
import urllib.request

from lab.public import NoRedirect, now, read, save, DAY
from .collect_history import START, END
from .collect_quarter import unpack
from .collect_binance import INDEX

BASE="https://data.binance.vision/"
GAPS=("AERGOUSDT","BTCSTUSDT","SXPUSDT")


def get(url):
    if not url.startswith((BASE+"data/futures/um/monthly/klines/",INDEX+"?")):
        raise ValueError("invalid origin")
    time.sleep(.85)
    t=now()
    with urllib.request.build_opener(NoRedirect).open(url,timeout=15) as response:
        b=response.read(2000001)
    if len(b)>2000000:
        raise ValueError("oversized archive")
    return b,dict(start=t,end=now(),url=url,sha256=hashlib.sha256(b).hexdigest())


def load_symbol(s,cache):
    if s not in GAPS:
        raise ValueError("outside gap list")
    prefix="data/futures/um/monthly/klines/"+s+"/1d/"
    b,m=get(INDEX+"?"+urllib.parse.urlencode(dict(prefix=prefix)))
    root=ET.fromstring(b)
    if root.findtext("{*}IsTruncated")!="false":
        raise ValueError("incomplete archive index")
    sources=[m]
    rows=[]
    for node in root.findall(".//{*}Key"):
        filename=node.text
        if not re.fullmatch(prefix+s+r"-1d-202[456]-[01][0-9]\.zip",filename):
            continue
        name=filename.split("/")[-1][:-4]
        path=cache/(name+".json.gz")
        if path.exists():
            d=read(path)
            data,meta=d["rows"],d["sources"]
        else:
            raw,m1=get(BASE+filename)
            check,m2=get(BASE+filename+".CHECKSUM")
            data=unpack(raw,check,name,"trade",DAY)
            meta=[m1,m2]
            save(path,dict(rows=data,sources=meta))
        rows.extend(row for row in data if START<=row[0]<END)
        sources.extend(meta)
    rows.sort()
    if not rows or any(a[0]>=b[0] for a,b in zip(rows,rows[1:])):
        raise ValueError("no valid archive")
    return dict(symbol=s,kind="trade",start=START,end=END,venue="Binance",ms=DAY,rows=rows,
                sources=sources,format="archive_with_volume_count")


def main(dest,cache):
    for s in GAPS:
        p=dest/(s+".json.gz")
        if not p.exists():
            r=load_symbol(s,cache)
            save(p,r)
            print(s,len(r["rows"]),sum(int(x[6])>0 for x in r["rows"]),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("dest",type=Path)
    p.add_argument("--cache",type=Path,default=Path("output/um_cache"))
    a=p.parse_args()
    main(a.dest,a.cache)
