"""Matched public L2 snapshots and tier schedules. Never submit orders."""
import argparse
import asyncio
from pathlib import Path
import re
from lab.instruments import instruments
from lab.public import Client, VENUES, now, utc, read, save, asset
from .collect_history import CAPTURE


async def margin(api,category):
    rows={}
    sources=[]
    args=dict(category=category)
    for _ in range(100):
        r,m=await api.get("b_mm",**args)
        sources.append(m)
        if r.get("category")!=category or not r.get("list"):
            raise ValueError("missing or unrecognized tier response")
        for tier in r["list"]:
            rows.setdefault(tier["symbol"],[]).append(tier)
        cursor=r.get("nextPageCursor")
        if not cursor:
            break
        if cursor==args.get("cursor"):
            raise ValueError("stuck tier cursor")
        args["cursor"]=cursor
        await asyncio.sleep(.9)
    else:
        raise ValueError("tier page cap")
    for levels in rows.values():
        if len(set(float(t["riskLimitValue"]) for t in levels))!=len(levels):
            raise ValueError("ambiguous tiers")
    return dict(category=category,rows=rows,sources=sources)


async def inverse(api,symbol,coin):
    async def get():
        r,m=await api.get("b_book",category="inverse",symbol=symbol,limit=100)
        if r["s"]!=symbol:
            raise ValueError("wrong symbol")
        return dict(b=r["b"],a=r["a"],ts=int(r["ts"]),meta=m)
    spot,perp=await asyncio.gather(api.book("Bybit",asset(coin),True,100),get())
    return dict(venue="Bybit",coin=coin,contract=symbol,spot=spot,perp=perp,read_ms=now())


async def tiers(dest):
    dest.mkdir(parents=True,exist_ok=True)
    api=Client()
    for cat in ("inverse","linear"):
        path=dest/(cat+".json.gz")
        if not path.exists():
            data=await margin(api,cat)
            save(path,data)
            print(cat,len(data["rows"]),len(data["sources"]),flush=True)
    for key in ("b_tier","o_tier"):
        path=dest/(key+".json.gz")
        if not path.exists():
            raw,m=await api.get(key)
            save(path,dict(rows=raw,sources=[m]))


async def books(dest,venues,with_inverse,limit=0):
    dest.mkdir(parents=True,exist_ok=True)
    api=Client()
    gaps=[]
    consecutive=0

    async def query(path,venue,coin,fn):
        nonlocal consecutive
        if path.exists():
            return
        await asyncio.sleep(.84)
        try:
            pair=await fn()
            save(path,pair)
            consecutive=0
        except Exception as exc:
            gaps.append(dict(venue=venue,coin=coin,t=now(),error=repr(exc)[:180]))
            save(dest/("gaps-"+str(gaps[0]["t"])+".json"),gaps)
            print(gaps[-1],flush=True)
            consecutive+=1
            if api.stop_hosts or consecutive>=3:
                raise

    if with_inverse:
        rows=read(CAPTURE/"atlas"/"by_invspec.json.gz")["rows"]["result"]["list"]
        for x in rows:
            name=x["symbol"]
            c=asset(x["baseCoin"])
            if (x["status"]!="Trading" or c!=x["settleCoin"]
                    or not re.fullmatch(c+"USD[A-Z0-9]{0,6}",name)):
                continue
            await query(dest/"Inverse"/(name+".json.gz"),"Inverse",name,
                        lambda:inverse(api,name,c))
    for v in venues:
        path=dest/(v+".json.gz")
        if not path.exists():
            save(path,await instruments(api,v))
        pairs=read(path)["pairs"]
        print(v,len(pairs),utc(now()),flush=True)
        names=sorted(pairs,key=lambda c:(c not in ("BTC","SOL","ETH","ENA"),c))
        for i,c in enumerate(names[:limit] if limit else names):
            await query(dest/v/(c+".json.gz"),v,c,lambda:api.pair(v,c,50))
            if i%100==99:
                print(v,i+1,utc(now()),flush=True)
    print("finished",len(gaps),"gaps",flush=True)
    if gaps:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("task",choices=["tiers","books","inverse"])
    cli.add_argument("folder",type=Path)
    cli.add_argument("--venues",nargs="+",choices=VENUES,default=["Bybit","Binance","OKX"])
    cli.add_argument("--limit",type=int,choices=range(0,501),metavar="0..500",default=0)
    args=cli.parse_args()
    if args.task=="tiers":
        asyncio.run(tiers(args.folder))
    else:
        asyncio.run(books(args.folder,args.venues if args.task=="books" else [],
                          "Bybit" in args.venues or args.task=="inverse",args.limit))
