"""Public announcement metadata. An empty or old page cannot clear risk."""
from pathlib import Path
import argparse
import hashlib
import json
import re
import time
import urllib.request
import urllib.parse
from lab.public import NoRedirect, now, save, read
from .collect_history import CAPTURE

URL="https://api.bybit.com/v5/announcements/index"
ALERT=re.compile(r"(?i)delist|discontinu|suspensi|suspend|deprecat|terminat|risk limit|withdrawal|collateral|"
                 r"maintenance|incident|liquidat|security|hack|exploit|funding (?:fee|rate|interval)|"
                 r"margin (?:ratio|trading|tier)|migrat|token swap|settlement|parameter|network upgrade")


def fetch(page):
    if not 1<=page<=25:
        raise ValueError("news page budget")
    u=URL+"?"+urllib.parse.urlencode(dict(locale="en-US",limit=20,page=page))
    start=now()
    with urllib.request.build_opener(NoRedirect).open(u,timeout=15) as r:
        b=r.read(1000001)
    if len(b)>1000000:
        raise ValueError("oversized answer")
    obj=json.loads(b)
    if obj["retCode"]!=0:
        raise ValueError("announcement endpoint unavailable")
    meta=dict(url=u,start=start,end=now(),sha256=hashlib.sha256(b).hexdigest(),
              server=obj.get("time"),total=obj["result"]["total"])
    return obj["result"]["list"],meta


def select(x,coins):
    title=x["title"]
    tags=x.get("tags") or []
    if not ALERT.search(title+" "+" ".join(tags)):
        return None
    url=x["url"]
    u=urllib.parse.urlsplit(url)
    if u.scheme!="https" or u.hostname!="announcements.bybit.com":
        return None
    # Ticker extraction is deliberately one-sided. No hit is not a safety clearance.
    words=set(re.findall(r"(?<![A-Za-z0-9])[A-Z][A-Z0-9]{1,23}(?![A-Za-z0-9])",title))
    linked=sorted(c for c in coins if c in words or c+"USDT" in words or c+"USD" in words)
    return dict(title=" ".join(title.split()[:22]),url=url,publish=int(x["publishTime"]),
                mentioned=linked,tags=tags,date=x.get("dateTimestamp"))


def capture(dest,pages):
    if not 1<=pages<=25:
        raise ValueError("pages")
    meta=[]
    rows={}
    names=set(read(CAPTURE/"pulse"/"spec.json.gz")["linear"]["pairs"])
    for i in range(1,pages+1):
        if i>1:
            time.sleep(1.25)
        data,m=fetch(i)
        meta.append(m)
        for r in data:
            x=select(r,names)
            if x and 0<x["publish"]<=m["server"]:
                rows[x["url"]]=x
        if len(data)<20:
            break
    save(dest,dict(venue="Bybit",locale="en-US",sources=meta,rows=sorted(rows.values(),key=lambda x:x["publish"])))
    print(len(meta),len(rows),sum(bool(r["mentioned"]) for r in rows.values()),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("file",type=Path)
    parser.add_argument("--pages",type=int,default=8)
    args=parser.parse_args()
    capture(args.file,args.pages)
