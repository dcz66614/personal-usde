"""Archive scope for the first calendar offset of the 3% / 2% prepaid scenario."""
from collections import Counter,defaultdict
from pathlib import Path
from urllib.error import HTTPError
import time
from .common import day, CAPTURE, HOUR
from .collect_sync import (now, utc, ms, urls, reduce_one, read, save, path, KINDS)
from .hourly import prepare
from .prepaid import analyze


def members():
    panel=prepare("Bybit")
    a=[]
    for first in (0,731):
        summary,rows=analyze(panel,.03,.02,offset=0,first=first)
        if summary["status"]!="COMPLETE":
            raise ValueError("incomplete original")
        for r in rows:
            a.append(dict(year=2024 if first==0 else 2026,**r))
    return a


def groups(rows):
    times=defaultdict(set)
    for row in rows:
        for side in ("start","end"):
            t=ms(row[side])
            if t%HOUR or row.get("reason")=="period_end":
                raise ValueError("need close-specific sample")
            times[(row["coin"],day(t))].add(t)
    if not 0<len(times)<=50:
        raise ValueError("bounded budget")
    return [dict(asset=c,day=d,anchors=sorted(hours)) for (c,d),hours in sorted(times.items())]


def collect(root,limit=200):
    scope=groups(members())
    root.mkdir(parents=True,exist_ok=True)
    log=root/"plan.json"
    if log.exists() and read(log)!=scope:
        raise ValueError("scope drift")
    if not log.exists():
        save(log,scope)
    n=0
    tally=Counter()
    for k in KINDS:
        for item in scope:
            dest=path(root,item,k)
            if dest.exists():
                continue
            if n>=limit:
                print("bounded",n,dict(tally),flush=True)
                return
            n+=1
            try:
                earlier=path(CAPTURE/"sync",item,k)
                raw=read(earlier) if earlier.is_file() else {}
                if raw.get("plan")==item:
                    result=raw
                    tally["shared"]+=1
                else:
                    result=reduce_one(k,item,root)
                    tally[k]+=1
            except HTTPError as exc:
                if exc.code!=404:
                    raise
                result=dict(plan=item,kind=k,source=urls(item,k)[0],captured=utc(now()),missing="HTTP_404")
                tally["missing"]+=1
            except ValueError as exc:
                if str(exc) not in ("per file budget","unexpected archive"):
                    raise
                result=dict(plan=item,kind=k,source=urls(item,k)[0],captured=utc(now()),missing=str(exc))
                tally["budget"]+=1
            save(dest,result)
            print(n,dest.name,len(result.get("rows",[])),result.get("missing","ok"),flush=True)
            time.sleep(1.75)
    print("scope",len(scope),"new files",dict(tally),flush=True)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("dest",type=Path)
    parser.add_argument("--limit",type=int,default=200)
    args=parser.parse_args()
    if args.dest.resolve()!=CAPTURE/"corebook" or not 1<=args.limit<=200:
        parser.error("dedicated destination and request budget only")
    collect(args.dest,args.limit)
