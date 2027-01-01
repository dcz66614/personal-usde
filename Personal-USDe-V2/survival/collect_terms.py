"""Finite public data diagnostic for the Muse standalone term scanner."""
from __future__ import annotations
import sys
import argparse
from pathlib import Path
from .common import CAPTURE,ROOT,save,read
sys.path.insert(0,str(ROOT/"Muse-USDe"))
from muse_watch.term_data import scan,catalogue,decode,VENUES,COINS,ERRORS


def check(data):
    item=data[0]
    v=item["venue"]
    failed=[]
    def reasons(packet):
        return {k:x["failure"] for k,x in packet.items() if "failure" in x}
    try:
        rows=catalogue(v,item["coins"],item["pages"])
    except ERRORS as e:
        print(v,"catalogue",reasons(item["pages"]),type(e).__name__,flush=True)
        return False
    for x,packet in zip(rows,data[1:]):
        try:
            if x["contract"]!=packet["contract"]:
                raise ValueError("identity")
            d=decode(x,packet["pages"])
            print(x["contract"],d["span"],d["max_age"],flush=True)
        except ERRORS as e:
            failed.append((x["contract"],type(e).__name__,reasons(packet["pages"])))
    print(v,"rows",len(rows),"raw",len(data)-1,"failures",failed,flush=True)
    return len(data)-1==len(rows)==4 and not failed


def collect(root,only):
    if root.resolve()!=CAPTURE/"terms":
        raise ValueError("dedicated output only")
    root.mkdir(parents=True,exist_ok=True)
    success=True
    for v in VENUES:
        if v not in only:
            continue
        p=root/(v+".json.gz")
        if not p.exists():
            data=list(scan(v,list(COINS)))
            save(p,data)
        if not check(read(p)):
            success=False
    return success


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    p.add_argument("--only",choices=VENUES,nargs="+",default=VENUES)
    a=p.parse_args()
    raise SystemExit(0 if collect(a.root,a.only) else 2)
