"""Finite, anonymous Bybit L1 and trade tape. One connection per product family."""
from __future__ import annotations
import argparse
import asyncio
from collections import Counter
import csv
import gzip
from hashlib import sha256
import json
from pathlib import Path
from time import time_ns
from .common import save, utc

BASE = ("BTC", "ETH", "SOL", "HYPE", "INIT")
TICKERS = {k:tuple(c+"USDT" for c in BASE) for k in ("spot","linear")}
TICKERS["inverse"] = tuple(c+"USD" for c in BASE[:4])+("BTCUSDH27",)
SOURCES = {k:f"wss://stream.bybit.com/v5/public/{k}" for k in TICKERS}
PART = 900_000
HEADER = ("recv_ms","published_ms","engine_ms","kind","symbol","seq","update_or_trade",
          "bid_or_price","size","ask_or_taker","ask_size","block","rpi")


def now():
    return time_ns()//1_000_000


def requests_for(group):
    return [topic+s for s in TICKERS[group] for topic in ("orderbook.1.","publicTrade.")]


def parse(group,r,when):
    topic = r.get("topic")
    if topic is None:
        if r.get("success") is False or r.get("retCode",0):
            raise PermissionError("subscription refused")
        return []
    if topic not in requests_for(group) or r["type"]!="snapshot":
        raise ValueError("unexpected response")
    s=topic.rsplit(".",1)[1]
    ts,d=int(r["ts"]),r["data"]
    if topic.startswith("orderbook."):
        if d["s"]!=s or len(d["b"])>1 or len(d["a"])>1:
            raise ValueError("wrong L1 message")
        bid,bq=(d["b"] or [["",""]])[0]
        ask,aq=(d["a"] or [["",""]])[0]
        return [(when,ts,int(r.get("cts") or 0),"Q",s,int(d["seq"]),int(d["u"]),
                 bid,bq,ask,aq,"","")]
    rows=[]
    for x in d:
        if x["s"]!=s or x["S"] not in ("Buy","Sell") or not x.get("i"):
            raise ValueError("unexpected public trade")
        flags=[]
        for k in ("BT","RPI"):
            a=x.get(k)
            if a is not None and type(a)!=bool:
                raise ValueError("wrong trade flag")
            flags.append(int(a) if a is not None else "")
        rows.append((when,ts,int(x["T"]),"T",s,x.get("seq",""),x["i"],x["p"],x["v"],x["S"],"",*flags))
    return rows


class Recorder:
    def __init__(self,folder,seconds):
        self.start=now()
        self.end=self.start+1000*seconds
        self.parts={}
        self.ids={}
        self.files={}
        self.count=Counter()
        self.frames=Counter()
        self.size=Counter()
        self.status=[]
        self.folder=folder

    def record(self,k,when,rows,size):
        self.frames[k]+=1
        self.size[k]+=size
        if not rows:
            return
        j=max(0,(when-self.start)//PART)
        if self.ids.get(k)!=j:
            if k in self.parts:
                self.parts[k][0].close()
            path=self.folder/f"{k}-{j:03}.csv.gz"
            f=gzip.open(path,"xt",encoding="utf-8",compresslevel=4,newline="")
            self.parts[k]=(f,csv.writer(f,lineterminator="\n"))
            self.parts[k][1].writerow(HEADER)
            self.ids[k]=j
        self.parts[k][1].writerows(rows)
        for row in rows:
            self.count[k+":"+row[4]+":"+row[3]]+=1

    def change(self,k,state):
        self.status.append(dict(t=now(),group=k,state=state))
        print(utc(self.status[-1]["t"]),k,state,flush=True)

    def finalize(self):
        complete=now()
        for f,_ in self.parts.values():
            f.close()
        for path in sorted(self.folder.glob("*.csv.gz")):
            with path.open("rb") as r:
                self.files[path.name]=dict(bytes=path.stat().st_size,sha256=sha256(r.read()).hexdigest())
        meta=dict(begin=self.start,until=self.end,finished=complete,endpoints=SOURCES,
                  subjects=TICKERS,subscription={k:requests_for(k) for k in TICKERS},events=self.status,
                  public_rows=self.count,frames=self.frames,decoded_bytes=self.size,archives=self.files)
        save(self.folder/"index.json",meta)
        print(utc(self.start),utc(complete),sum(self.count.values()),sum(self.size.values()),
              sum(a["bytes"] for a in self.files.values()),flush=True)


async def listen(k,rec):
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed, InvalidStatus
    attempts=0
    loop=asyncio.get_running_loop()
    while now()<rec.end:
        attempts+=1
        try:
            async with connect(SOURCES[k],open_timeout=12,close_timeout=3,ping_interval=20,
                               ping_timeout=15,max_size=2000000,max_queue=128) as ws:
                await ws.send(json.dumps(dict(op="subscribe",args=requests_for(k))))
                rec.change(k,"SUBSCRIBE")
                next_ping=loop.time()+18
                while now()<rec.end:
                    if loop.time()>=next_ping:
                        await ws.send('{"op":"ping"}')
                        next_ping=loop.time()+18
                    try:
                        async with asyncio.timeout(min(15,max(.01,(rec.end-now())/1000))):
                            msg=await ws.recv()
                    except TimeoutError:
                        if now()>=rec.end-5:
                            break
                        raise
                    t=now()
                    if t<rec.end:
                        r=json.loads(msg)
                        if r.get("op")=="subscribe" and r.get("success") is True:
                            rec.change(k,"ACK")
                        rec.record(k,t,parse(k,r,t),len(msg))
                rec.change(k,"END")
                return
        except InvalidStatus:
            rec.change(k,"DENIED")
            raise
        except (TimeoutError,ConnectionClosed,OSError) as e:
            rec.change(k,type(e).__name__)
            if attempts>=6 or isinstance(e,PermissionError):
                raise
            await asyncio.sleep(min(4*attempts,max(0,(rec.end-now())/1000)))


async def run(folder,seconds):
    if not 15<=seconds<=7200:
        raise ValueError("duration")
    folder.mkdir(exist_ok=False,parents=True)
    rec=Recorder(folder,seconds)
    try:
        async with asyncio.timeout(seconds+45):
            async with asyncio.TaskGroup() as tg:
                for k in TICKERS:
                    tg.create_task(listen(k,rec))
    finally:
        rec.finalize()
    if any(not rec.count[f"{k}:{s}:Q"] for k,assets in TICKERS.items() for s in assets):
        raise ValueError("missing instrument in sample")


if __name__=="__main__":
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument("directory",type=Path)
    a.add_argument("--seconds",type=int,default=30)
    args=a.parse_args()
    asyncio.run(run(args.directory,args.seconds))
