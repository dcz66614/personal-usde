"""Public, joint spread books and two independent books. No account reads or execution."""
from __future__ import annotations
import argparse
import asyncio
from lab.public import Client
from pathlib import Path
from urllib.parse import urlencode
from lab.public import read, save, now, utc, asset
from .collect_atlas import URLS, fetch

CAT={"Bybit":"https://api.bybit.com/v5/spread/instrument?limit=500",
     "OKX":"https://www.okx.com/api/v5/sprd/spreads"}


def catalogue(venue,dest):
    key=venue+"_list"
    path=dest/(key+".json.gz")
    if not path.exists():
        URLS[key]=CAT[venue]
        save(path,fetch(key))
    d=read(path)["rows"]
    if venue=="Bybit" and d["result"].get("nextPageCursor"):
        raise ValueError("incomplete spread universe")
    return d["result"]["list"] if venue=="Bybit" else d["data"]


def normalize(venue,row):
    if venue=="OKX":
        c=asset(row["baseCcy"])
        if (row["state"]!="live" or row["quoteCcy"]!="USDT" or row["sprdType"]!="linear"
             or row["szCcy"]!=c):
            return
        legs={(x["instId"],x["side"]) for x in row["legs"]}
        if len(row["legs"])!=2 or legs!={(c+"-USDT","sell"),(c+"-USDT-SWAP","buy")}:
            return
        name=row["sprdId"]
        if name!=c+"-USDT_"+c+"-USDT-SWAP":
            raise ValueError("ambiguous OKX spread")
        return dict(venue=venue,coin=c,combo=name,step=row["lotSz"],minimum=row["minSz"],
                    tick=row["tickSz"],maximum=None)
    if venue!="Bybit":
        raise ValueError("unsupported catalogue")
    c=asset(row["baseCoin"])
    if (row["status"]!="Trading" or row["quoteCoin"]!="USDT" or
        row["contractType"]!="FundingRateArb"):
        return
    if [(x["symbol"],x["contractType"]) for x in row["legs"]]!=[
            (c+"USDT","LinearPerpetual"),(c+"USDT","Spot")]:
        return
    if row["symbol"]!=c+"USDT_"+c+"/USDT":
        raise ValueError("ambiguous Bybit spread")
    return dict(venue=venue,coin=c,combo=row["symbol"],step=row["lotSize"],minimum=row["minSize"],
                tick=row["tickSize"],maximum=row["maxSize"])


async def capture(client,spec):
    venue,c,key=spec["venue"],spec["coin"],spec["combo"]
    if venue=="Bybit":
        url="https://api.bybit.com/v5/spread/orderbook?"+urlencode({"symbol":key})
    elif venue=="OKX":
        url="https://www.okx.com/api/v5/sprd/books?"+urlencode({"sprdId":key})
    else:
        raise ValueError("unknown spread")
    code=venue+"_"+asset(c)
    URLS[code]=url
    combo,pair=await asyncio.gather(asyncio.to_thread(fetch,code),client.pair(venue,c,100))
    return dict(venue=venue,coin=c,spec=spec,joint=combo,pair=pair,read_ms=now())


async def activity(dest):
    for row in catalogue("OKX",dest):
        spec=normalize("OKX",row)
        if not spec:
            continue
        for key,path in (("trades","sprd/public-trades"),("tick","market/sprd-ticker")):
            name=key+"_"+spec["coin"]
            out=dest/(name+".json.gz")
            if out.exists():
                continue
            await asyncio.sleep(1.2)
            URLS[name]="https://www.okx.com/api/v5/"+path+"?"+urlencode(dict(sprdId=spec["combo"]))
            q=fetch(name)
            if any(z["sprdId"]!=spec["combo"] for z in q["rows"]["data"]):
                raise ValueError("wrong instrument")
            save(out,q)
            print(name,len(q["rows"]["data"]))


async def collect(venue,dest,list_only):
    arr=catalogue(venue,dest)
    rows=[y for x in arr if (y:=normalize(venue,x))]
    print(len(arr),len(rows),[x["coin"] for x in rows][:20])
    if list_only:
        print(arr[:1])
        return
    if len(rows)>65 or len(rows)!=len({r["coin"] for r in rows}):
        raise ValueError("spread count or symbol collision")
    api=Client()
    for row in rows:
        path=dest/(venue+"_"+row["coin"]+".json.gz")
        if path.exists():
            continue
        await asyncio.sleep(2 if venue=="OKX" else 6)
        try:
            result=await capture(api,row)
            save(path,result)
            print(row["combo"],utc(result["read_ms"]),flush=True)
        except Exception as exc:
            save(dest/f"gaps-{now()}.json",[dict(venue=venue,coin=row["coin"],time=now(),error=repr(exc)[:150])])
            raise


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("venue",choices=CAT)
    p.add_argument("dest",type=Path)
    p.add_argument("--list-only",action="store_true")
    p.add_argument("--activity",action="store_true")
    a=p.parse_args()
    if a.activity and a.venue!="OKX":
        p.error("separate activity data for OKX only")
    asyncio.run(activity(a.dest) if a.activity else collect(a.venue,a.dest,a.list_only))
