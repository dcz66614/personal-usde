"""Bounded synchronized mark, spot and inverse books (same catalogue as the earlier study)."""
import argparse
import asyncio
from pathlib import Path
from .common import CAPTURE, read, save, utc, atlas
from .collect_books import inverse as book_pair
from .radar import valid_product
from lab.public import Client, now


async def collect(dest):
    api=Client()
    dest.mkdir(parents=True,exist_ok=True)
    for row in atlas("by_invspec")["result"]["list"]:
        if not valid_product(row):
            continue
        sym,c=row["symbol"],row["baseCoin"]
        path=dest/(sym+".json.gz")
        if path.exists():
            continue
        await asyncio.sleep(8.)
        try:
            pair,(data,source)=await asyncio.gather(book_pair(api,sym,c),
                                      api.get("b_tick",category="inverse",symbol=sym))
            if (data["category"]!="inverse" or len(data["list"])!=1 or
                    data["list"][0]["symbol"]!=sym):
                raise ValueError("contract mismatch")
            x=data["list"][0]
            tick=dict(symbol=sym,stamp=source["server"],mark=x["markPrice"],index=x["indexPrice"],
                      rate=x["fundingRate"],next=int(x.get("nextFundingTime") or 0))
            save(path,dict(pair=pair,read_ms=now(),tick=tick,raw=x,source=source))
            print(sym,utc(now()),flush=True)
        except Exception as exc:
            save(dest/f"gaps-{now()}.json",[dict(symbol=sym,error=repr(exc)[:150],time=now())])
            raise


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("dest",type=Path)
    asyncio.run(collect(p.parse_args().dest))
