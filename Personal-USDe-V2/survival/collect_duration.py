"""Observation of sUSDe unstake duration at each UTC redemption date only.
Use after the initial public archive calls have completed, not concurrently.
"""
from datetime import date
from pathlib import Path
import argparse
import time
from .collect_capital import anchor,FIELDS,eth_read
from .common import CAPTURE,read,save


def collect(folder):
    folder.mkdir(exist_ok=True,parents=True)
    n=0
    for year in (2024,2025,2026):
        for month in range(1,13):
            d=date(year,month,1)
            if d<date(2024,3,1):
                continue
            p=folder/f"{d}-cooldown.json.gz"
            if p.is_file() or (CAPTURE/"capital"/p.name).is_file():
                continue
            if n:
                time.sleep(70)
            block,stamp,meta=anchor(d)
            x,m=eth_read(block,"cooldown")
            if not 0<=int(x)<=86400*90:
                raise ValueError("invalid duration")
            addr,selector=FIELDS["cooldown"]
            save(p,dict(date=str(d),block=block,timestamp=stamp,key="cooldown",raw=x,
                        address=addr,call=selector,sources=[meta,m]))
            n+=1
            print(n,d,x,flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("dest",type=Path)
    collect(parser.parse_args().dest)
