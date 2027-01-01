"""Validate actual quarterly settlement against final index minutes, without treating a bar as a fill."""
from datetime import timedelta
from pathlib import Path
import time
import argparse

from lab.public import read, save, now
from .collect_history import CAPTURE, HOUR
from .collect_quarter import (SYMBOL, ASSETS, ARCHIVE, info, get, unpack, midnight)
from .collect_binance import prices, Throttle


def minute(symbol,api):
    c,_,expiry=info(symbol)
    end=midnight(expiry)+8*HOUR
    name=f"{c}USD-1m-{expiry}"
    url=f"{ARCHIVE}daily/indexPriceKlines/{c}USD/1m/{name}.zip"
    time.sleep(1)
    data,m=get(url)
    time.sleep(1)
    check,m2=get(url+".CHECKSUM",2000)
    rows=unpack(data,check,name,"mark",60000)
    rows=[r for r in rows if end-HOUR<=r[0]<end]
    if [x[0] for x in rows]!=list(range(end-HOUR,end,60000)):
        raise ValueError("incomplete index minutes")
    spot=prices(c+"USDT","spot",api,end-HOUR,end+2*HOUR,"1m")
    return dict(symbol=symbol,expiry=end,coin=c,index=rows,spot=spot["rows"],
                sources=[m,m2,*spot["sources"]])


def collect(dest):
    dest.mkdir(exist_ok=True,parents=True)
    syms=read(CAPTURE/"binance"/"index-coin.json.gz")["rows"]
    syms=[s for s in syms if SYMBOL.fullmatch(s) and s.split("USD_")[0] in ASSETS]
    api=Throttle(.8,120)
    errors=[]
    consecutive=0
    for i,s in enumerate(sorted(syms,key=lambda s:(s[:3]!="BTC",s))):
        p=dest/(s+".json.gz")
        if p.exists():
            continue
        try:
            info0=minute(s,api)
            save(p,info0)
            consecutive=0
            if i%20==0:
                print(i+1,len(syms),s,len(info0["spot"]),flush=True)
        except Exception as exc:
            errors.append(dict(symbol=s,error=repr(exc)[:160],t=now()))
            save(dest/("gaps-"+str(errors[0]["t"])+".json"),errors)
            consecutive+=1
            print(errors[-1],flush=True)
            if getattr(exc,"code",0) in (401,403,418,429,451) or consecutive>=3:
                raise
    if errors:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("dest",type=Path)
    collect(cli.parse_args().dest)
