"""Point-in-time public tier schedules for the separate-venue stress diagnostic."""
import argparse
from pathlib import Path
import re
import time
from .common import read,save
from .collect_atlas import URLS,fetch,now


def current(coin):
    if not re.fullmatch("[A-Z0-9]{1,20}",coin):
        raise ValueError("instrument")
    key="tiers_"+coin
    URLS[key]="https://www.okx.com/api/v5/public/position-tiers?instType=SWAP&tdMode=isolated&instFamily="+coin+"-USDT"
    result=fetch(key)
    records=result["rows"]["data"]
    if not records or any(x["instFamily"]!=coin+"-USDT" or not 0<float(x["mmr"])<1 for x in records):
        raise ValueError("venue did not return these tiers")
    return result


def run(root):
    for c in sorted({x["coin"] for x in read(root/"selection.json")}):
        path=root/"risk"/(c+".json.gz")
        if path.is_file():
            continue
        time.sleep(2.3)
        try:
            z=current(c)
        except Exception as exc:
            save(root/("gap-tiers-"+str(now())+".json"),dict(coin=c,problem=repr(exc)[:120]))
            raise
        save(path,z)
        print(c,len(z["rows"]["data"]),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    run(p.parse_args().root)
