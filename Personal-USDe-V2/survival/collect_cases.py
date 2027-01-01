"""Bounded L2 case observations near a public funding boundary, independent of the 1m ticker study."""
import argparse
import asyncio
import time
from pathlib import Path
from lab.public import Client, now, save, read, utc
from .collect_history import CAPTURE

CODES=("INIT","SONIC","ZEREBRO","PIEVERSE","FIGHT","BTC","ETH","SOL")


async def samples(dest,n):
    if not 1<=n<=8:
        raise ValueError("limited to eight rounds")
    dest.mkdir(exist_ok=False,parents=True)
    cfg=read(CAPTURE/"pulse"/"spec.json.gz")["linear"]["pairs"]
    api=Client()
    t=time.monotonic()
    for i in range(n):
        wait=t+i*180-time.monotonic()
        if wait<-45:
            raise RuntimeError("missed sample, no catchup")
        await asyncio.sleep(max(0,wait))
        for c in CODES:
            if c not in cfg:
                continue
            p=await api.pair("Bybit",c,100)
            save(dest/f"{i}-{c}.json.gz",p)
            await asyncio.sleep(.8)
        print(i+1,utc(now()),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("dest",type=Path)
    p.add_argument("--rounds",type=int,default=5)
    args=p.parse_args()
    asyncio.run(samples(args.dest,args.rounds))
