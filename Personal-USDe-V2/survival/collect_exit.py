"""Actual 1-minute trading and marking on Binance dated futures immediately before delivery."""
import argparse
from pathlib import Path
import time
from .collect_quarter import ARCHIVE, info, get, unpack, midnight, HOUR
from .common import CAPTURE, read, save
from lab.public import now


def bars(s,k):
    _,_,expiry=info(s)
    at=midnight(expiry)+8*HOUR
    folder={"trade":"klines","mark":"markPriceKlines"}[k]
    name=f"{s}-1m-{expiry}"
    base=f"{ARCHIVE}daily/{folder}/{s}/1m/{name}.zip"
    time.sleep(1.04)
    raw,a=get(base)
    time.sleep(1.04)
    c,b=get(base+".CHECKSUM",2000)
    series=unpack(raw,c,name,k,60000)
    rows=[x for x in series if at-HOUR<=x[0]<at]
    return dict(name=s,expiry=at,kind=k,rows=rows,sources=[a,b],missing=60-len(rows))


def capture(dest):
    dest.mkdir(parents=True,exist_ok=True)
    fail=[]
    n=0
    for f in sorted((CAPTURE/"settle").glob("*.json.gz")):
        s=f.name.split(".")[0]
        for k in ("trade","mark"):
            p=dest/f"{s}-{k}.json.gz"
            if p.is_file():
                continue
            try:
                result=bars(s,k)
                save(p,result)
                n+=1
                if n%24==1 or result["missing"]:
                    print(n,s,k,result["missing"],flush=True)
            except Exception as ex:
                fail.append(dict(symbol=s,series=k,error=repr(ex)[:150],t=now()))
                save(dest/f"gaps-{fail[0]['t']}.json",fail)
                if len(fail)>=3 or getattr(ex,"code",0) in (401,403,418,429,451):
                    raise
    print("new",n,"gaps",len(fail),flush=True)
    if fail:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("dest",type=Path)
    capture(cli.parse_args().dest)
