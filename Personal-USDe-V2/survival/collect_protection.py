"""Options and fresh paired spot asks. No user/account calls."""
import argparse
from pathlib import Path
import time
from .collect_atlas import fetch,URLS
from lab.public import read,save,now

ASSETS=("BTC","ETH","SOL","XRP","DOGE","MNT")


def collect(folder):
    folder.mkdir(parents=True,exist_ok=True)
    for c in ASSETS:
        p=folder/(c+".json.gz")
        if p.exists():
            continue
        for vt in ("by_optspec_","by_options_"):
            URLS[vt+c]=URLS[vt+"BTC"].replace("baseCoin=BTC","baseCoin="+c)
        try:
            s=fetch("by_optspec_"+c)
            time.sleep(1.5)
            op=fetch("by_options_"+c)
            time.sleep(.32)
            spot=fetch("by_spot")
            if s["rows"]["result"].get("nextPageCursor"):
                raise ValueError("incomplete specification")
            row=next(x for x in spot["rows"]["result"]["list"] if x["symbol"]==c+"USDT")
            stamp=spot["rows"]["time"]
            diff=int(stamp)-int(op["rows"]["time"])
            save(p,dict(coin=c,spec=s["rows"]["result"]["list"],options=op["rows"]["result"]["list"],
                        spot=row,spot_ms=stamp,options_ms=op["rows"]["time"],difference_ms=diff,
                        sources=[x["meta"] for x in (s,op,spot)]))
            print(c,len(s["rows"]["result"]["list"]),diff,flush=True)
        except Exception as ex:
            save(folder/("gap-"+str(now())+".json"),dict(coin=c,error=repr(ex)[:160]))
            raise
        time.sleep(1.7)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("folder",type=Path)
    collect(parser.parse_args().folder)
