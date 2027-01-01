"""Read-only historical share supply, locked assets and cooldown checks.
All calls are fixed public ABI views invoked at verified calendar anchors. No wallet inputs.
"""
from pathlib import Path
from datetime import date
import argparse
import time
from lab.public import read, save
from .collect_history import CAPTURE
from .collect_rates import FIELDS, SUSDE, END, EVENTS, eth_read, get, BLOCK, midnight
import json

FIELDS["cooldown"]=(SUSDE,"0x35269315")
COOLDOWN=(date(2026,12,27),date(2026,11,25),date(2026,11,27),
          date(2025,2,21),date(2025,10,10),date(2024,6,1),date(2026,12,1))


def anchor(d):
    x=CAPTURE/"chain"/(str(d)+".json.gz")
    if x.exists():
        a=read(x)
        block,when,meta=a["block"],a["timestamp"],a["meta"]["anchor"]
    else:
        b,meta=get(BLOCK+str(midnight(d)))
        r=json.loads(b)
        block,when=r["height"],r["timestamp"]
    if abs(int(when)-midnight(d))>90:
        raise ValueError("mismatched block time")
    return int(block),int(when),meta


def collect(dest):
    dest.mkdir(exist_ok=True,parents=True)
    dates=[date(y,m,1) for y in range(2024,2027) for m in range(1,13)]+[END]
    todo=[(d,"cooldown") for d in COOLDOWN]
    for y in reversed(dates):
        todo.extend((y,k) for k in ["shares","assets","usde"])
    sent=0
    for d,k in todo:
        p=dest/f"{d}-{k}.json.gz"
        if p.exists():
            continue
        if sent:
            time.sleep(68)
        block,when,meta=anchor(d)
        v,m=eth_read(block,k)
        sent+=1
        if k=="cooldown" and not 0<=int(v)<=90*86400:
            raise ValueError("unreasonable cooldown")
        save(p,dict(date=str(d),block=block,timestamp=when,key=k,raw=v,
                    address=FIELDS[k][0],call=FIELDS[k][1],sources=[meta,m]))
        if sent%8==1 or k=="cooldown":
            print(sent,d,k,v,flush=True)
    print("available",len(todo),"new",sent,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("dest",type=Path)
    collect(p.parse_args().dest)
