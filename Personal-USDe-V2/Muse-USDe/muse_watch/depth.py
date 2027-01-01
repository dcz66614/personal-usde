"""Independent public Bybit depth review, never an execution engine."""
from __future__ import annotations
import argparse
import asyncio
from collections import Counter
import time
from .config import ms, iso, dumps, FROZEN, positive, number
from .feed import stamp
from .stream import listen,finish_streams
from .depth_math import SYMBOLS,Depth,Assumptions,calculate,integer


def coins(text):
    names=tuple(text.split(","))
    if text=="ALL":
        return SYMBOLS
    if not names or len(set(names))!=len(names) or not set(names)<=set(SYMBOLS):
        raise ValueError("use ALL or known comma-separated symbols, no duplicate")
    return names


class Paired:
    def __init__(self,names,cfg):
        self.cfg=self
        self.r=cfg
        self.names=coins(",".join(names))
        self.products=dict(spot={c+"USDT" for c in self.names}|{"USDCUSDT"},
                           inverse={c+"USD" for c in self.names})
        self.status={}
        self.books={}
        self.ticks={}
        self.count=Counter()
        self.previous={}
        self.revision=0

    def topics(self,k):
        items=sorted(self.products[k])
        return (["orderbook.200."+x for x in items]+
                (["tickers."+x for x in items] if k=="inverse" else []))

    def clear(self,k,note):
        self.status[k]=note
        for sym in self.products[k]:
            self.books.pop(sym,None)
        if k=="inverse":
            self.ticks.clear()
        self.previous.clear()
        self.revision+=1

    def connected(self,k,now):
        self.clear(k,"CONNECTED")

    def receive(self,k,msg,now):
        if not isinstance(msg,dict) or self.status.get(k)!="CONNECTED":
            raise ValueError("public stream state")
        if "topic" not in msg:
            if msg.get("success") is False:
                raise ValueError("subscription rejected")
            return
        ts=stamp(msg["ts"])
        if ts>now+1500:
            raise ValueError("clock ahead")
        topic=msg["topic"]
        symbol=topic.split(".")[-1]
        if symbol not in self.products[k]:
            raise ValueError("identity")
        if topic=="orderbook.200."+symbol:
            if symbol not in self.books:
                self.books[symbol]=Depth(symbol)
            self.books[symbol].add(msg,now)
            self.count[k+"_levels"]+=1
        elif k=="inverse" and topic=="tickers."+symbol:
            pre=self.ticks.get(symbol)
            seq=integer(msg["cs"])
            if pre and (ts<pre[0] or seq<pre[1]):
                raise ValueError("stale derivative sequence")
            if msg["type"]=="snapshot":
                row=dict(msg["data"])
            elif msg["type"]=="delta" and pre:
                row={**pre[2],**msg["data"]}
            else:
                raise ValueError("no derivative seed")
            if row["symbol"]!=symbol:
                raise ValueError("ticker symbol")
            self.ticks[symbol]=(ts,seq,row)
            self.count["reference"]+=1
        else:
            raise ValueError("unrequested topic")

    def quote(self,symbol,t):
        b=self.books.get(symbol)
        return b.view(t) if b else None

    def ticker(self,symbol):
        z=self.ticks.get(symbol)
        if not z:
            return None
        ts,_,row=z
        try:
            return dict(mark=positive(row["markPrice"]),index=positive(row["indexPrice"]),
                    at=ts,rate=number(row["fundingRate"],-1.,1.),next=stamp(row["nextFundingTime"]))
        except (KeyError,TypeError,ValueError):
            return None

    def assess(self,coin,t):
        row=calculate(self.quote(coin+"USDT",t),self.quote(coin+"USD",t),
                     self.quote("USDCUSDT",t),self.ticker(coin+"USD"),t,self.r)
        earlier,n=self.previous.get(coin,(0,0))
        if not 13500<=t-earlier<=16500:
            n=0
        if row["stage"]=="CHECK_AGAIN":
            n+=1
        else:
            n=0
        self.previous[coin]=(t,n)
        if n>=3:
            row["stage"]="MANUAL_REVIEW"
        return dict(coin=coin,consecutive=n,**row)

    def packet(self,t):
        rows=[self.assess(c,t) for c in self.names]
        state=Counter(x["stage"] for x in rows)
        return dict(phase="SAMPLE",utc=iso(t),modes=dict(self.status),revision=self.revision,
                    state=dict(state),review=[x["coin"] for x in rows if x["stage"]=="MANUAL_REVIEW"],
                    observations=rows,**FROZEN)


async def monitor(names,cfg,seconds):
    from websockets.asyncio.client import connect
    v=Paired(names,cfg)
    print(dumps(dict(phase="START",utc=iso(ms()),symbols=names,seconds=seconds,
          assumptions=vars(cfg),holdback=.03,spot_fee=.001,future_fee=.00055,
          cadence_s=15,account_linked=False,**FROZEN)),flush=True)
    jobs=[asyncio.create_task(listen(v,k,connect)) for k in ("spot","inverse")]
    start=time.monotonic()
    next_sample=start+4
    sampled=0
    clean=False
    seen=Counter()
    alerts=Counter()
    failed=None
    try:
        while time.monotonic()<start+seconds:
            if any(q.done() for q in jobs):
                failed="STOPPED_SOURCE"
                break
            at=time.monotonic()
            if at>=next_sample:
                packet=v.packet(ms())
                print(dumps(packet),flush=True)
                sampled+=1
                for x in packet["observations"]:
                    if x["stage"]!="UNVERIFIED":
                        seen[x["coin"]]+=1
                    if x["stage"]=="MANUAL_REVIEW":
                        alerts[x["coin"]]+=1
                next_sample+=15.
                if time.monotonic()>=next_sample:
                    v.previous.clear()
                    next_sample=time.monotonic()+15.
            await asyncio.sleep(.2)
    finally:
        clean=await finish_streams(jobs)
        print(dumps(dict(phase="END",utc=iso(ms()),seconds=round(time.monotonic()-start,2),
             samples=sampled,verified=dict(seen),review_clocks=dict(alerts),counts=dict(v.count),
             missing=sorted(set(v.names)-set(seen)),failure=failed,shutdown_clean=clean,
             modes=v.status,**FROZEN)),flush=True)
    return 0 if clean and not failed and sampled and len(seen)==len(names) else 2


def example():
    t=ms()
    v=Paired(("BTC",),Assumptions())
    v.connected("spot",t)
    v.connected("inverse",t)
    for j in range(4):
        dt=t+15000*j
        for sym,k,b,a in (("BTCUSDT","spot",100.,100.02),("BTCUSD","inverse",102.,102.05),
                          ("USDCUSDT","spot",.9999,1.0001)):
            if j==3 and k=="spot":
                continue
            v.receive(k,dict(type="snapshot",topic="orderbook.200."+sym,ts=dt,cts=dt-10,
                      data=dict(s=sym,a=[[a,1000]],b=[[b,1000]],u=j,seq=j)),dt)
        v.receive("inverse",dict(type="snapshot",cs=j,topic="tickers.BTCUSD",ts=dt,
                  data=dict(symbol="BTCUSD",markPrice="100",indexPrice="100",
                  fundingRate=".0001",nextFundingTime=dt+300000)),dt)
        yield dict(synthetic=True,**v.packet(dt))


def main():
    p=argparse.ArgumentParser(description="Public depth comparison. No account or trading.")
    p.add_argument("--demo",action="store_true")
    p.add_argument("--coins",default="BTC,ETH,SOL")
    p.add_argument("--face",type=int,default=100)
    p.add_argument("--slip-bp",type=float,default=5.)
    p.add_argument("--edge-bp",type=float,default=65.)
    p.add_argument("--leg-budget",type=float,help="optional cap on complete unhedged cash outlay, USDT")
    p.add_argument("--seconds",type=int,default=300)
    a=p.parse_args()
    if a.demo:
        for x in example():
            print(dumps(x))
        return 0
    if not 20<=a.seconds<=7*86400:
        p.error("20 seconds to 7 days")
    try:
        names=coins(a.coins)
        r=Assumptions(a.face,a.slip_bp,a.edge_bp,a.leg_budget)
    except ValueError as exc:
        p.error(str(exc))
    return asyncio.run(monitor(names,r,a.seconds))


if __name__=="__main__":
    raise SystemExit(main())
