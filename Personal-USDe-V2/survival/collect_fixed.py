"""Optional fixed-rate inventory. No user addresses, no routes or transaction templates."""
from pathlib import Path
import argparse
from .collect_atlas import URLS, capture
from lab.public import read


def collect(dest):
    URLS["pendle"]="https://api-v2.pendle.finance/core/v2/markets/all"
    capture(dest,["pendle"])
    n=int(read(dest/"pendle.json.gz")["rows"]["total"])
    if not 0<n<=2500:
        raise ValueError("page budget")
    keys=[]
    for i in range(0,n,100):
        key=f"page_{i:04d}"
        URLS[key]=URLS["pendle"]+f"?limit=100&skip={i}"
        keys.append(key)
    capture(dest,keys)
    unique=set()
    for i,k in enumerate(keys):
        page=read(dest/(k+".json.gz"))["rows"]
        if (page["skip"]!=100*i or page["total"]!=n or page["limit"]!=100
            or len(page["results"])!=min(n-100*i,100)):
            raise ValueError("pages changed during snapshot")
        unique.update((r["chainId"],r["address"]) for r in page["results"])
    if len(unique)!=n:
        raise ValueError("non-unique cross-chain inventory")
    print("markets",n)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("dest",type=Path)
    collect(parser.parse_args().dest)
