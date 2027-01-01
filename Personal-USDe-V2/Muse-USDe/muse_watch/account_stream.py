"""Optional foreground Bybit/OKX read notifications plus periodic account reconciliation."""
from __future__ import annotations
import argparse
import asyncio
import base64
from functools import lru_cache
import hmac
import json
import logging
from pathlib import Path
import time
from .config import dumps,ms,iso,reject_dup
from .account import Tracker
from .account_api import Credentials,Unavailable
from .account_events import Events,SUBSCRIPTIONS
from .account_link import public_join
from .account_risk import BOUNDS
from .journal import read_only

HOSTS={"Bybit":"wss://stream.bybit.com/v5/private","OKX":"wss://ws.okx.com/ws/v5/private"}
SILENT=logging.Logger("muse-private-ws",level=logging.CRITICAL+1)
SILENT.propagate=False
SILENT.addHandler(logging.NullHandler())


def login(c,at):
    if c.venue=="Bybit":
        expiry=at+5000
        sig=hmac.digest(c.secret.encode("ascii"),f"GET/realtime{expiry}".encode("ascii"),"sha256")
        return dict(op="auth",args=[c.key,expiry,sig.hex()])
    if c.venue=="OKX":
        t=str(at//1000)
        sig=hmac.digest(c.secret.encode("ascii"),(t+"GET/users/self/verify").encode("ascii"),"sha256")
        return dict(op="login",args=[dict(apiKey=c.key,passphrase=c.passphrase,timestamp=t,
                                           sign=base64.b64encode(sig).decode("ascii"))])
    raise Unavailable("NO_ROUTE")


def request(venue):
    if venue=="Bybit":
        return dict(op="subscribe",args=list(SUBSCRIPTIONS["Bybit"]))
    if venue=="OKX":
        return dict(op="subscribe",args=[dict(channel="balance_and_position"),
                                         dict(channel="liquidation-warning",instType="ANY")])
    raise Unavailable("NO_ROUTE")


def message(raw):
    x=json.loads(raw,object_pairs_hook=reject_dup)
    if not isinstance(x,dict):
        raise Unavailable("FORMAT")
    return x


def accepted(venue,r):
    if venue=="Bybit":
        return r.get("op")=="auth" and r.get("success") is True
    return venue=="OKX" and r.get("event")=="login" and str(r.get("code"))=="0"


def control(venue,r,remaining):
    """Return true only for handled controls. Unknown or negative replies fail closed."""
    if venue=="Bybit":
        if "topic" in r:
            return False
        if r.get("op")=="subscribe" and r.get("success") is True:
            remaining.clear()
            return True
        if r.get("op") in ("ping","pong") and r.get("success") is not False:
            return True
    elif venue=="OKX":
        if "event" not in r and "data" in r:
            return False
        ch=r.get("arg",{}).get("channel")
        if r.get("event")=="subscribe" and ch in SUBSCRIPTIONS[venue] and str(r.get("code","0"))=="0":
            remaining.discard(ch)
            return True
        if r.get("event")=="channel-conn-count":
            return True
    raise Unavailable("PERMISSION_OR_REGIONAL")


@lru_cache(maxsize=1)
def client_type():
    import websockets
    from websockets.asyncio.client import connect
    if websockets.__version__!="17.4":
        raise Unavailable("OPTIONAL_DEPENDENCY")
    class FixedEndpoint(connect):
        def process_redirect(self,exc):
            return exc
    return FixedEndpoint


def send_local(row):
    print(dumps(row),flush=True)


class Monitor:
    """All shared fields on the asyncio thread. The most recent successful GET view stays in RAM."""
    def __init__(self,venue,args,emit=send_local):
        self.venue=venue
        self.args=args
        self.emit=emit
        self.tracker=Tracker(venue,args)
        self.wake=asyncio.Event()
        self.pending=1
        self.reviewed=0
        self.seen=0
        self.last=None
        self.gap=False
        self.connected=False
        self.failed=False
        self.disabled=False
        self.reading=False
        self.stream_done=False
        self.latest=None

    def notify(self,tag,level,**facts):
        self.emit(dict(utc=iso(ms()),venue=self.venue,source="ACCOUNT_CHANNEL",phase=tag,
                    priority=level,subscribed=self.connected,
                    state="DATA_GAP" if tag=="GAP" else "URGENT" if level==3 else
                          "REVIEW" if level else "OBSERVATION",
                    baseline_known=self.last is not None and not self.gap,
                    pending_recheck=self.pending>self.reviewed,
                    incomplete_push=True,**facts,**BOUNDS))

    def signal(self):
        self.pending+=1
        self.wake.set()

    def lost(self,label):
        self.connected=False
        self.failed=True
        self.signal()
        self.notify("GAP",3,issue=label)

    async def read_account(self,end):
        clock=time.monotonic
        earliest=clock()
        scheduled=earliest
        while clock()<end and not self.disabled:
            left=min(end,scheduled)-clock()
            if left>0:
                try:
                    async with asyncio.timeout(left):
                        await self.wake.wait()
                except TimeoutError:
                    pass
            if clock()<min(end,earliest):
                await asyncio.sleep(max(0,min(end,earliest)-clock()))
            if clock()>=end:
                break
            self.wake.clear()
            status=self.pending
            start=clock()
            at=ms()
            self.reading=True
            row=await asyncio.to_thread(self.tracker.once)
            self.reading=False
            done=ms()
            if row["state"]=="DATA_GAP":
                self.failed=self.gap=True
                self.disabled=bool(self.tracker.disabled)
            else:
                self.last=(self.tracker.last,at,done)
                self.gap=False
                # A push that raced this GET remains pending until the next read.
                self.reviewed=status
            self.emit(dict(row,phase="SNAPSHOT",subscribed=self.connected,
                           raced_update=self.pending!=status,pending_recheck=self.pending>self.reviewed))
            earliest=start+15
            scheduled=start+self.args.interval

    async def join(self,end):
        previous=None
        last=-1.e3
        while time.monotonic()<end and not self.disabled:
            if self.last is not None and not self.gap:
                try:
                    market=await asyncio.to_thread(read_only,self.args.public_root)
                    row=public_join(*self.last,market,ms(),self.args.interval,self.pending>self.reviewed)
                    ident=(market["at"],self.last[2],row["state"],row["pending_recheck"])
                except Exception:
                    row=None
                    ident=("BAD_SOURCE",)
                    self.failed=True
                if ident!=previous or time.monotonic()-last>=15:
                    if row is None:
                        self.notify("GAP",3,issue="LOCAL_MARKET_UNAVAILABLE")
                    else:
                        if row["state"]=="DATA_GAP":
                            self.failed=True
                        self.emit(row)
                    previous=ident
                    last=time.monotonic()
            await asyncio.sleep(max(0,min(1,end-time.monotonic())))

    def update(self,r):
        self.seen+=1
        self.latest=ms()
        if r["priority"]>=2 or not self.last or r.get("event")=="BALANCE_POSITION_NOTICE":
            self.signal()
        self.notify("PUSH",r["priority"],notification=r,received=self.seen)

    async def receive(self,ws,c,end):
        venue=self.venue
        parser=Events(venue)
        await ws.send(dumps(login(c,ms())))
        async with asyncio.timeout(9):
            if not accepted(venue,message(await ws.recv())):
                raise Unavailable("CLOCK_OR_AUTH")
        await ws.send(dumps(request(venue)))
        missing=set(SUBSCRIPTIONS[venue])
        clock=time.monotonic
        ack_due=clock()+12
        ping=clock()+16
        heard=clock()
        while clock()<end and not self.disabled:
            t=clock()
            if missing and t>=ack_due or t-heard>=27:
                raise TimeoutError()
            if t>=ping:
                await ws.send('{"op":"ping"}' if venue=="Bybit" else "ping")
                self.notify("HEARTBEAT",0 if self.connected and self.last and not self.gap else 2,
                            count=self.seen,snapshot_end_ms=self.last[2] if self.last else None,
                            last_update_ms=self.latest)
                ping=t+16
            try:
                async with asyncio.timeout(max(.01,min(2,end-clock()))):
                    data=await ws.recv()
            except TimeoutError:
                continue
            heard=clock()
            if data=="pong" and venue=="OKX":
                continue
            r=message(data)
            if control(venue,r,missing):
                if not missing and not self.connected:
                    self.connected=True
                    self.signal()
                    self.notify("SUBSCRIBED",1,topics=list(SUBSCRIPTIONS[venue]))
                continue
            prior=self.last[0] if self.last and not self.gap and ms()-self.last[1]<=2000*self.args.interval else None
            for item in parser.parse(r,ms(),prior):
                self.update(item)

    async def stream(self,end):
        try:
            c=Credentials.environment(self.venue)
            connect=client_type()
            from websockets.exceptions import ConnectionClosed,InvalidStatus
        except Unavailable as e:
            self.lost(e.label)
            return
        except Exception:
            self.lost("OPTIONAL_DEPENDENCY")
            return
        attempts=0
        while time.monotonic()<end and not self.disabled:
            attempts+=1
            try:
                async with connect(HOSTS[self.venue],open_timeout=10,close_timeout=4,
                              ping_interval=20,ping_timeout=12,max_queue=64,max_size=4000000,
                              compression=None,logger=SILENT) as ws:
                    await self.receive(ws,c,end)
                return
            except InvalidStatus:
                self.lost("PERMISSION_OR_REGIONAL")
                return
            except Unavailable as e:
                self.lost(e.label)
                return
            except (TimeoutError,ConnectionClosed,OSError):
                self.lost("TRANSPORT")
                if attempts>=6:
                    return
                await asyncio.sleep(max(0,min(5*attempts,end-time.monotonic())))
            except Exception:
                self.lost("BAD_VIEW")
                return
            finally:
                self.connected=False

    async def run(self,end):
        try:
            async with asyncio.timeout(max(1,end-time.monotonic())+40):
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(self.read_account(end))
                    tasks.create_task(self.stream(end))
                    if self.venue=="Bybit" and self.args.public_root:
                        tasks.create_task(self.join(end))
        except Exception:
            self.lost("SESSION_STOPPED")
        finally:
            self.connected=False
            self.notify("STOPPED",2,received=self.seen,had_gap=self.failed)
        return self.failed


def demo():
    """Local examples. No reads from environment or network."""
    x=Events("Bybit")
    t=ms()
    r=dict(category="linear",symbol="TESTUSDT",side="Sell",size="3",positionIdx=0,seq=43,
           positionStatus="Normal",markPrice="100",liqPrice="155",adlRankIndicator=2)
    a=dict(topic="position",creationTime=t,data=[r])
    b=dict(topic="position",creationTime=t,data=[dict(r,seq=44,size="1",markPrice="148",adlRankIndicator=5)])
    for row in (a,b):
        send_local(dict(source="SIMULATED",venue="Bybit",messages=x.parse(row,t),**BOUNDS))
    y=Events("OKX")
    z=dict(arg={"channel":"balance_and_position"},data=[dict(pTime=t,eventType="adl",
           posData=[dict(instId="TEST-USDT-SWAP",instType="SWAP",pos="0")])])
    send_local(dict(source="SIMULATED",venue="OKX",messages=y.parse(z,t),**BOUNDS))
    return 0


async def observe(args):
    end=time.monotonic()+args.seconds
    monitors=[Monitor(venue,args) for venue in args.venues]
    results=await asyncio.gather(*(x.run(end) for x in monitors))
    return 2 if any(results) else 0


def main(argv=None):
    ap=argparse.ArgumentParser(description="只读账户推送与快照复核。运行在持有人指定的私有终端。")
    src=ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--demo",action="store_true",help="离线通知演练")
    src.add_argument("--venues",nargs="+",choices=tuple(HOSTS))
    ap.add_argument("--seconds",type=int,default=300)
    ap.add_argument("--interval",type=int,default=30,help="快照轮询秒数，事件可提前复核，最少间隔 15 秒")
    ap.add_argument("--public-root",type=Path,help="同一 VM 已启动的 watch 目录，仅连接 Bybit 的公开标记")
    ap.add_argument("--reserve",type=float,default=.02)
    ap.add_argument("--limit",type=float,default=.03)
    ap.add_argument("--debit-low",type=float,default=.05)
    ap.add_argument("--payments",type=int,default=1)
    ap.add_argument("--details",action="store_true",help="私有终端显示快照详情")
    args=ap.parse_args(argv)
    if args.demo:
        return demo()
    if (not 20<=args.seconds<=604800 or not 15<=args.interval<=300 or
        len(set(args.venues))!=len(args.venues) or (args.public_root and "Bybit" not in args.venues)
        or not 0<=args.reserve<=.5 or not .0001<=args.limit<=1 or not .001<=args.debit_low<=1
        or not 1<=args.payments<=24):
        ap.error("invalid monitor arguments")
    args.products=("UM","CM")
    args.focus=()
    try:
        return asyncio.run(observe(args))
    except KeyboardInterrupt:
        return 130
    except Exception:
        send_local(dict(state="DATA_GAP",source="ACCOUNT_CHANNEL",issue="MONITOR_FAILED",priority=3,**BOUNDS))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
