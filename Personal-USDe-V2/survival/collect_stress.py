"""Short public event windows. Selection includes post-hoc extremes, not strategy training."""
import argparse
import asyncio
from datetime import datetime, timezone
from pathlib import Path
from lab.public import read, now, save
from .collect_history import History, HOUR, load_range
from .collect_binance import prices, Throttle
from .common import timestamp

# UTC hour buckets. Media and incident clocks are specified separately from the windows.
WINDOWS={
 "bybit":("2025-02-21T15:44",6,8,{"Bybit":["USDE","BTC","ETH","ENA","USDC"],
                                      "Binance":["USDE","BTC","ETH","ENA","USDC"]}),
 "oct":("2025-10-10T21:30",5,6,{"Bybit":["USDE","BTC","ETH","ENA","SOL","ARB","DOGE","USDC"],
                                    "Binance":["USDE","BTC","ETH","ENA","SOL","ARB","DOGE","USDC"]}),
 "fight":("2026-11-29T16:00",4,8,{"Bybit":["FIGHT"],"Binance":["FIGHT"]}),
 "pie":("2025-11-20T18:00",4,8,{"Bybit":["PIEVERSE"],"Binance":["PIEVERSE"]}),
 "uni":("2024-02-23T14:00",4,8,{"Bybit":["UNI"],"Binance":["UNI"]}),
 "siren":("2026-02-07T19:00",7,6,{"Bybit":["SIREN"],"Binance":["SIREN"]}),
 "rave":("2026-04-18T07:00",7,7,{"Bybit":["RAVE"],"Binance":["RAVE"]}),
 "om":("2025-04-13T19:00",4,9,{"Bybit":["OM"],"Binance":["OM"]}),
 "ada":("2025-03-02T15:00",4,8,{"Bybit":["ADA"],"Binance":["ADA"]}),
 "mnt":("2024-03-27T05:00",4,8,{"Bybit":["MNT"]})
}


def ms(s):
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()*1000)


async def main(dest):
    dest.mkdir(exist_ok=True,parents=True)
    b=History(pace=1.8)
    n=Throttle(1.25,300)
    gaps=[]
    stopped=set()
    planned=[]
    for key,(ref,h1,h2,venues) in WINDOWS.items():
        start=ms(ref)-h1*HOUR
        end=ms(ref)+h2*HOUR
        for venue,names in venues.items():
            for c in names:
                for kind in (["spot"] if c in ("USDC","USDE") else ["spot","mark","trade"]):
                    planned.append((key,venue,c,kind,start,end,60000))
    for v in ["Bybit","Binance"]:
        for c in ["USDE","USDC"]:
            planned.append(("full",v,c,"spot",timestamp("2024-01-01"),timestamp("2026-12-27"),HOUR))
    for i,(key,v,c,kind,start,end,step) in enumerate(planned):
        p=dest/(f"{key}-{v}-{c}-{kind}.json.gz")
        if p.exists() or v in stopped:
            continue
        try:
            if v=="Bybit":
                data=await load_range(b,"spot" if kind=="spot" else "linear",c,
                                      "mark" if kind=="mark" else "trade",step,start,end)
            else:
                data=prices(c+"USDT",kind,n,start,end,"1m" if step==60000 else "1h")
            save(p,data)
            if not data["rows"]:
                raise ValueError("zero bars")
        except Exception as exc:
            gaps.append(dict(key=key,venue=v,coin=c,kind=kind,error=repr(exc)[:130],t=now()))
            save(dest/("gaps-"+str(gaps[0]["t"])+".json"),gaps)
            if getattr(exc,"code",0) in (401,403,418,429,451) or "10006" in str(exc):
                stopped.add(v)
        if i%20==0:
            print(i+1,len(planned),key,v,flush=True)
    print("requested",len(planned),"gaps",len(gaps),"host stops",sorted(stopped),flush=True)
    if gaps:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("dest",type=Path)
    args=cli.parse_args()
    asyncio.run(main(args.dest))
