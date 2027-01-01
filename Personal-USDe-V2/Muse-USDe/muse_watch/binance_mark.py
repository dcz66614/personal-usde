"""Read a single Binance public USD-M mark stream. No keys, orders or account input."""
from __future__ import annotations
from array import array
import argparse
import asyncio
from collections import Counter
import json
import re
import time
from urllib.error import HTTPError
from .config import FROZEN,dumps,ms,iso,positive,reject_dup
from .account_stream import client_type,SILENT
from .survey import request

URL="wss://fstream.binance.com/market/ws/!markPrice@arr@1s"
VALID=re.compile(r"[A-Z0-9\u3400-\u9fff]{1,24}USDT")
SEC=(5,60,300,3600)
SIZE=3606
AGE=3500
CLOCK=2000
RULES={"5S":.02,"60S":.05,"5M":.03,"1H":.10,"MARK_INDEX":.01}
CATALOG_LIMIT=4000


def symbols(rows):
    selected=set()
    for r in rows:
        if not (r.get("status")=="TRADING" and r.get("contractType")=="PERPETUAL"
                and r.get("underlyingType")=="COIN" and r.get("quoteAsset")==r.get("marginAsset")=="USDT"):
            continue
        s=r["symbol"]
        if not VALID.fullmatch(s) or s!=r["baseAsset"]+"USDT" or s in selected:
            raise ValueError("bad catalogue identity")
        selected.add(s)
    if not 2<=len(selected)<=CATALOG_LIMIT or not {"BTCUSDT","ETHUSDT"}<=selected:
        raise ValueError("incomplete catalogue")
    return selected


def timestamp(v):
    if type(v) is not int or not 1_000_000_000_000<=v<=9_999_999_999_999:
        raise ValueError("event clock")
    return v


class OldBatch(ValueError):
    """A complete but expired public batch. Drop whole, preserve evidence of the interruption."""


def parse(data,universe,now,unknown=None,known=None):
    """Arrays may be split and can consist entirely of contracts outside our selection."""
    rows=json.loads(data,object_pairs_hook=reject_dup)
    if not isinstance(rows,list) or not 1<=len(rows)<=6000:
        raise ValueError("frame")
    out=[]
    seen=set()
    expired=False
    for x in rows:
        s=x["s"]
        if s not in universe:
            if (unknown is not None and known is not None and s not in known and x.get("st")==1
                    and VALID.fullmatch(s)):
                unknown.add(s)
            continue
        if (x.get("e")!="markPriceUpdate" or type(x.get("st")) is not int
                or x["st"]!=1 or s in seen):
            raise ValueError("stream identity or duplicate")
        seen.add(s)
        t=timestamp(x["E"])
        if t-now>CLOCK:
            raise ValueError("future mark")
        expired|=now-t>AGE
        p=positive(x["p"])
        i=positive(x["i"])
        out.append((s,t,p,i))
    if expired:
        raise OldBatch("expired")
    return out


def levels(m5,m60,m300,m3600,spread):
    evidence=(m5,m60,m300,m3600,abs(spread))
    hit=[key for (key,threshold),value in zip(RULES.items(),evidence)
         if value is not None and value>=threshold-1.e-12]
    urgent=(m5 is not None and m5>=.05-1.e-12 or m60 is not None and m60>=.1-1.e-12
            or abs(spread)>=.03-1.e-12 or len(set(hit)&{"5M","1H","MARK_INDEX"})>=2)
    return 3 if urgent else 2 if hit else 0,hit


class Track:
    """Direct time indexing, no interpolation across missing updates."""
    def __init__(self):
        self.times=array("q",[0])*SIZE
        self.values=array("d",[0.])*SIZE
        self.since=self.last=self.sent=self.rank=self.quiet=self.n=self.skips=0
        self.mark=self.index=0.
        self.prior=()
        self.last_sign=0
        self.maxima=[None]*5

    def reference(self,t,delta):
        target=t-1000*delta
        if target<self.since:
            return None
        k=(target//1000)%SIZE
        for index in (k,(k-1)%SIZE):
            then=self.times[index]
            if self.since<=then<=target and target-then<=1200:
                return self.values[index]
        return None

    def ingest(self,s,t,p,i):
        if t<=self.last:
            if self.last==t and (p,i)==(self.mark,self.index):
                return None
            raise ValueError("decreasing time or contradictory mark")
        gap=bool(self.last and t-self.last>1500)
        previous=t-self.last if self.last else None
        step=p/self.mark-1 if self.last else None
        if not self.last or gap:
            self.since=t
            self.quiet=0
            self.skips+=int(gap)
        changes=[]
        for d in SEC:
            base=self.reference(t,d)
            changes.append(p/base-1 if base else None)
        k=(t//1000)%SIZE
        self.times[k]=self.last=t
        self.values[k]=self.mark=p
        self.index=i
        self.n+=1
        spread=p/i-1
        for j,v in enumerate((*changes,abs(spread))):
            if v is not None and (self.maxima[j] is None or v>self.maxima[j]):
                self.maxima[j]=v
        rank,hit=levels(*changes,spread)
        if step is not None and step>=.02-1.e-12:
            hit.append("AFTER_GAP" if gap else "ONE_UPDATE")
            rank=max(rank,3 if gap or step>=.05-1.e-12 else 2)
        if not rank:
            self.quiet+=1
            if self.quiet>=5:
                self.rank=0
                self.prior=()
            return None
        self.quiet=0
        # A new criterion or higher severity interrupts the display cooldown.
        # Opposite sides of the index are different events even within a display cooldown.
        sign=(1 if spread>0 else -1) if "MARK_INDEX" in hit else 0
        changed=(rank>self.rank or bool(set(hit)-set(self.prior)) or
                 bool(sign and self.last_sign and sign!=self.last_sign))
        if sign:
            self.last_sign=sign
        self.prior=tuple(hit)
        self.rank=rank
        if not changed and t-self.sent<60000:
            return None
        self.sent=t
        return dict(symbol=s,asof=iso(t),priority=rank,criteria=hit,mark=p,index=i,
                    mark_index=spread,rise=dict(zip(map(str,SEC),changes)),continuous_ms=t-self.since,previous_ms=previous,last_change=step)


def send(phase,priority=0,**x):
    print(dumps(dict(phase=phase,utc=iso(ms()),source="BINANCE_MARK",priority=priority,
                     **x,**FROZEN)),flush=True)


class Tape:
    def __init__(self,universe):
        self.items={s:Track() for s in sorted(universe)}
        self.first=0
        self.received=0
        self.frames=self.other=self.prices=0
        self.counts=Counter()
        self.issues=Counter()
        self.alerts=Counter()
        self.gaps=set()
        self.worst_age=0
        self.ahead=0

    def accept(self,rows,now):
        self.frames+=1
        if not rows:
            self.other+=1
            return [],[],[]
        self.received=now
        if not self.first:
            self.first=now
        messages=[]
        marks=[]
        lapse=[]
        for s,t,p,i in rows:
            v=self.items[s]
            start=v.last
            item=v.ingest(s,t,p,i)
            if start==t:
                self.counts["duplicate"]+=1
                continue
            if start and t-start>1500:
                lapse.append(s)
            self.worst_age=max(self.worst_age,now-t)
            self.ahead=max(self.ahead,t-now)
            self.prices+=1
            marks.append((s,t,p))
            if item:
                messages.append(item)
                self.counts["alert_"+str(item["priority"])]+=1
                self.alerts[s]+=1
        self.issues["skipped_update"]+=len(lapse)
        return messages,marks,lapse

    def stale(self,now):
        missing={s for s,v in self.items.items() if not v.last or not -CLOCK<=now-v.last<=AGE}
        fresh=sorted(self.gaps-missing)
        new=sorted(missing-self.gaps)
        self.gaps=missing
        if new:
            self.issues["clock_gap"]+=len(new)
        return new,fresh

    def report(self,now):
        a=list(self.items.values())
        return dict(symbols=len(a),frames=self.frames,unrelated_frames=self.other,prices=self.prices,
                    min_updates=min(v.n for v in a),max_updates=max(v.n for v in a),
                    current=len(a)-len(self.gaps),stale=sorted(self.gaps),
                    ready={str(s):sum(bool(v.last and v.last-v.since>=s*1000
                             and -CLOCK<=now-v.last<=AGE) for v in a) for s in SEC},
                    counters=dict(self.counts),issues=dict(self.issues),max_positive_lag_ms=self.worst_age,
                    max_clock_ahead_ms=self.ahead)

    def extremes(self):
        return {s:dict(zip(("rise5","rise60","rise300","rise3600","index_gap_abs"),v.maxima),
                       n=v.n,skips=v.skips,alerts=self.alerts[s]) for s,v in self.items.items()}

def checked(raw,universe,now,unknown,known,tape):
    try:
        return parse(raw,universe,now,unknown,known)
    except OldBatch:
        tape.issues["expired_batch"]+=1
        send("GAP",3,reason="STALE_BATCH")
        return None


def category(exc):
    # Only fixed labels, never exception details or received data.
    return {"decreasing time or contradictory mark":"SEQUENCE","future mark":"FUTURE",
            "event clock":"BAD_TIMESTAMP","frame":"BAD_SHAPE",
            "local clock moved":"CLOCK_CHANGE",
            "stream identity or duplicate":"DUPLICATE_OR_PRODUCT"}.get(str(exc),"SCHEMA")


async def receive(ws,tape,end,relay,universe,known):
    start=time.monotonic()
    first=ms()
    useful=start
    next_stale=start+4
    next_show=start+4
    unknown=set()
    while time.monotonic()<end:
        try:
            async with asyncio.timeout(max(.01,min(1.,end-time.monotonic()))):
                raw=await ws.recv()
        except TimeoutError:
            raw=None
        now=ms()
        t=time.monotonic()
        if abs(now-first-(t-start)*1000)>2000:
            raise ValueError("local clock moved")
        rows=checked(raw,universe,now,unknown,known,tape) if raw is not None else None
        if rows is not None:
            notes,marks,lapse=tape.accept(rows,now)
            if marks:
                useful=t
                if relay:
                    send("PUBLIC_MARKS",ticks=marks,received=now)
            if lapse:
                send("MISSING_UPDATES",2,symbols=lapse)
            for z in notes:
                send("REVIEW",**z)
            # Never add a newly seen symbol to the frozen set without a fresh directory.
            fresh=sorted(unknown-known)
            if fresh:
                send("CATALOG_REVIEW",2,symbols=fresh,not_in_starting_directory=True,new_listing_proven=False)
                tape.counts["outside_starting_directory"]+=len(fresh)
                known.update(fresh)
                unknown.clear()
        if t>=next_stale:
            new,back=tape.stale(now)
            if new:
                send("GAP",3,symbols=new,reason="STALE_SYMBOL")
            if back:
                send("DATA_RESUMED",1,symbols=back,account_cleared=False)
            next_stale=t+.9
        if t>=next_show:
            send("SAMPLE",2 if tape.gaps else 0,**tape.report(now))
            next_show=t+10.
        if t-useful>8.:
            raise TimeoutError("missing usable prices")


async def monitor(seconds,relay):
    get=client_type()
    from websockets.exceptions import ConnectionClosed,InvalidStatus
    try:
        data=await asyncio.to_thread(request,"Binance","l")
        universe=symbols(data["rows"])
        known={z["symbol"] for z in data["rows"]}
    except HTTPError as exc:
        send("GAP",3,reason="CATALOG_HTTP",status=exc.code)
        return 2
    except Exception:
        send("GAP",3,reason="DIRECTORY")
        return 2
    if len(universe)<50:
        send("GAP",3,reason="PARTIAL_DIRECTORY")
        return 2
    tape=Tape(universe)
    start=time.monotonic()
    end=start+seconds
    attempts=0
    clean=False
    cutoff=None
    send("BEGIN",catalog_utc=iso(data["received"]),seconds=seconds,symbols=sorted(universe),
         mark_only=True,level_rules=RULES)
    try:
        while time.monotonic()<end:
            attempts+=1
            try:
                async with get(URL,ping_interval=30,ping_timeout=12,open_timeout=10,close_timeout=3,
                         logger=SILENT,max_size=4_000_000,max_queue=32,compression=None,proxy=None) as ws:
                    await receive(ws,tape,end,relay,universe,known)
                    cutoff=ms()  # Last assessment before the closing handshake.
                clean=True
                break
            except InvalidStatus:
                tape.issues["refused"]+=1
                send("GAP",3,reason="ACCESS_OR_UPGRADE")
                break
            except (ConnectionClosed,TimeoutError,OSError):
                tape.issues["transport"]+=1
                send("GAP",3,reason="DISCONNECTED",attempt=attempts)
                if attempts>=4:
                    break
                await asyncio.sleep(max(0,min(end-time.monotonic(),5*attempts)))
            except Exception as exc:
                tape.issues["schema_or_clock"]+=1
                send("GAP",3,reason="BAD_VIEW",error=type(exc).__name__,category=category(exc))
                break
    finally:
        closed=ms()
        now=cutoff if cutoff is not None and clean else closed
        tape.stale(now)
        stop=clean and not tape.gaps and min(x.n for x in tape.items.values())>0
        ok=stop and not sum(tape.issues.values())
        send("END",0 if ok else 2,shutdown_clean=clean,selected_stream_check=ok,coverage_proven=False,attempts=attempts,
                sampled_through=iso(now),close_ms=closed-now,running=False,
                seconds=round(time.monotonic()-start,2),by_symbol=tape.extremes(),**tape.report(now))
    return 0 if ok else 2


def demo():
    start=1704067200000
    a=Track()
    for k,p in enumerate((100.,101.,101.,102.,103.,111.,108.,125.)):
        note=a.ingest("TESTUSDT",start+1000*k,p,100. if k==5 else p)
        if note:
            send("FIXTURE",simulation=True,**note)


def main(argv=None):
    p=argparse.ArgumentParser(description="币安公开 USDT 线性永续标记变动，手动复核")
    choice=p.add_mutually_exclusive_group(required=True)
    choice.add_argument("--demo",action="store_true")
    choice.add_argument("--public",action="store_true")
    p.add_argument("--seconds",type=int,default=300)
    p.add_argument("--relay",action="store_true",help="会话模块内部用，每秒输出公开标记数组")
    a=p.parse_args(argv)
    if not 30<=a.seconds<=86400:
        p.error("duration 30 to 86400 seconds")
    if a.demo:
        demo()
        return 0
    try:
        return asyncio.run(monitor(a.seconds,a.relay))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        send("GAP",3,reason="UNAVAILABLE",error=type(exc).__name__)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
