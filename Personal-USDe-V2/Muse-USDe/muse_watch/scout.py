"""Optional public mark observers for Bybit and OKX linear perpetuals. No account input."""
from __future__ import annotations
from array import array
import argparse
import asyncio
from collections import Counter
import json
import re
import time
from urllib.error import HTTPError
from .account_stream import client_type,SILENT
from .binance_mark import timestamp,levels,SEC,RULES
from .config import URL,FROZEN,positive,reject_dup,dumps,iso,ms
from .survey import request

VENUES=("Bybit","OKX")
SUFFIX={"Bybit":"USDT","OKX":"-USDT-SWAP"}
ENDPOINTS={"Bybit":"linear","OKX":"ref"}
LIMIT=12500
CLOCK=2000
SIZE=3618
COIN=re.compile(r"[A-Z0-9\u3400-\u9fff]{1,24}")
DEFAULT="BTC,ETH,SOL"


def select(text):
    if text=="ALL":
        return None
    names=text.split(",")
    if not 1<=len(names)<=100 or not all(COIN.fullmatch(x) and x!="ALL" for x in names):
        raise ValueError("use ALL or comma-separated codes")
    if len(set(names))!=len(names):
        raise ValueError("duplicate coin")
    return set(names)


def catalog(venue,rows,choice):
    if venue not in VENUES:
        raise ValueError("venue")
    allowed={}
    for x in rows:
        if venue=="Bybit":
            if not (x["status"]=="Trading" and x["quoteCoin"]==x["settleCoin"]=="USDT" and
                    x["contractType"]=="LinearPerpetual" and x.get("symbolType","") in ("","innovation")
                    and x.get("stTag")!="1" and not x.get("isPreListing") and x.get("innovation")!="1"):
                continue
            c,s=x["baseCoin"],x["symbol"]
        else:
            if not (x["instType"]=="SWAP" and x["state"]=="live" and x["ctType"]=="linear"
                    and x["settleCcy"]=="USDT" and x["instCategory"]=="1" and x["ruleType"]=="normal"
                    and x["ctMult"]=="1" and not x.get("expTime")):
                continue
            c,s=x["ctValCcy"],x["instId"]
        if not COIN.fullmatch(c) or s!=c+SUFFIX[venue] or c in allowed:
            raise ValueError("unsupported contract code or duplicate")
        allowed[c]=s
    if not {"BTC","ETH"}<=allowed.keys() or len(allowed)>2000:
        raise ValueError("directory incomplete")
    wanted=select(choice)
    missing=sorted(wanted-allowed.keys()) if wanted else []
    names=sorted(s for c,s in allowed.items() if not wanted or c in wanted)
    if not names:
        raise ValueError("empty selection")
    return names,missing,len(allowed)


def subscription(venue,names):
    ids=list(names)
    if not ids or len(set(ids))!=len(ids):
        raise ValueError("selection")
    if venue=="Bybit":
        args=["tickers."+s for s in ids]
        limit=20900
    elif venue=="OKX":
        args=[dict(channel="mark-price",instId=s) for s in ids]
        limit=63000
    else:
        raise ValueError("venue")
    payload=dumps(dict(op="subscribe",args=args))
    if len(payload.encode())>limit:
        raise ValueError("subscription too large")
    return payload


class Reader:
    """One connection. A Bybit delta has no meaning after reconnect until a new snapshot."""
    def __init__(self,venue,names):
        self.venue=venue
        self.names=set(names)
        self.waiting=set(names)
        self.state={}
        self.stats=Counter()

    def parse(self,raw):
        self.stats["frames"]+=1
        self.stats["payload_bytes"]+=len(raw) if type(raw) is bytes else len(raw.encode())
        if raw=="pong" and self.venue=="OKX":
            return ()
        msg=json.loads(raw,object_pairs_hook=reject_dup)
        if self.venue=="Bybit":
            return self.bybit(msg)
        return self.okx(msg)

    def bybit(self,x):
        if "op" in x:
            if x["op"] in ("ping","pong") and x.get("success") is True:
                return ()
            if x["op"]=="subscribe" and x.get("success") is True:
                self.waiting.clear()
                return ()
            raise PermissionError("subscription refused")
        data=x["data"]
        s=data["symbol"]
        if s not in self.names or x["topic"]!="tickers."+s:
            raise ValueError("Bybit identity")
        t=timestamp(x["ts"])
        cs=x["cs"]
        if type(cs) is not int or cs<0:
            raise ValueError("CS")
        prev=self.state.get(s)
        if x["type"]=="snapshot":
            p=positive(data["markPrice"])
            i=positive(data["indexPrice"])
            self.stats["snapshot"]+=1
        elif x["type"]=="delta" and prev:
            pt,seq,price,index=prev
            if t<pt:
                raise ValueError("reversed time")
            if cs<seq:
                raise ValueError("decreasing cross sequence")
            if cs==seq:
                self.stats["same_cs"]+=1
            # cs is a cross sequence, not a per-symbol contiguous counter.
            # Explicit ticker delta semantics, never an inference from silence.
            p=positive(data["markPrice"]) if "markPrice" in data else price
            i=positive(data["indexPrice"]) if "indexPrice" in data else index
            self.stats["delta"]+=1
            self.stats["delta_mark_unchanged"]+=int("markPrice" not in data)
        else:
            raise ValueError("delta without baseline")
        self.state[s]=(t,cs,p,i)
        return ((s,t,p,i),)

    def okx(self,x):
        if "event" in x:
            if x["event"]!="subscribe":
                raise PermissionError("subscription refused or unavailable")
            arg=x["arg"]
            if arg["channel"]!="mark-price" or arg["instId"] not in self.names:
                raise ValueError("ack")
            self.waiting.discard(arg["instId"])
            return ()
        arg=x["arg"]
        s=arg["instId"]
        rows=x["data"]
        if s not in self.names or arg["channel"]!="mark-price" or not 1<=len(rows)<=100:
            raise ValueError("OKX channel")
        out=[]
        for y in rows:
            if y["instId"]!=s or y["instType"]!="SWAP" or not re.fullmatch(r"[0-9]{13}",y["ts"]):
                raise ValueError("OKX identity")
            out.append((s,timestamp(int(y["ts"])),positive(y["markPx"]),None))
        return out


class Track:
    """Keep only the last event of each second for lagged references, examine every update."""
    def __init__(self):
        self.times=array("q",[0])*SIZE
        self.values=array("d",[0.])*SIZE
        self.since=self.last=self.sent=self.rank=self.silent=self.n=self.lapses=0
        self.mark=self.index=None
        self.prior=()
        self.last_sign=0
        self.maximum=[None]*5
        self.longest=0

    def ref(self,t,seconds):
        target=t-seconds*1000
        if not self.since or target<self.since:
            return None
        k=target//1000
        for j in range(15):
            a=(k-j)%SIZE
            when=self.times[a]
            if self.since<=when<=target and target-when<=LIMIT:
                return self.values[a],t-when
        return None

    def put(self,s,t,p,i):
        if t<self.last:
            raise ValueError("out of time")
        if t==self.last:
            if (self.mark,self.index)==(p,i):
                return None
            raise ValueError("contradictory event at same time")
        elapsed=t-self.last if self.last else 0
        step=p/self.mark-1 if self.mark else None
        self.longest=max(self.longest,elapsed)
        outage=elapsed>LIMIT
        if not self.last or outage:
            self.since=t
            self.lapses+=int(outage)
            self.silent=0
        references=[self.ref(t,d) for d in SEC]
        moves=[p/z[0]-1 if z else None for z in references]
        k=(t//1000)%SIZE
        self.times[k]=self.last=t
        self.values[k]=self.mark=p
        self.index=i
        self.n+=1
        gap=p/i-1 if i is not None else None
        for j,x in enumerate((*moves,abs(gap) if gap is not None else None)):
            if x is not None and (self.maximum[j] is None or x>self.maximum[j]):
                self.maximum[j]=x
        rank,hit=levels(*moves,gap if gap is not None else 0.)
        if step is not None and step>=.02-1.e-12:
            hit.append("AFTER_GAP" if outage else "ONE_UPDATE")
            rank=max(rank,3 if outage or step>=.05-1.e-12 else 2)
        if not rank:
            self.silent=self.silent or t
            if t-self.silent>=5000:
                self.rank=0
                self.prior=()
            return
        self.silent=0
        # Opposite sides of the index are different events even within a display cooldown.
        sign=(1 if gap>0 else -1) if "MARK_INDEX" in hit else 0
        changed=(rank>self.rank or bool(set(hit)-set(self.prior)) or
                 bool(sign and self.last_sign and sign!=self.last_sign))
        if sign:
            self.last_sign=sign
        self.prior=tuple(hit)
        self.rank=rank
        if not changed and t-self.sent<60000:
            return
        self.sent=t
        return dict(symbol=s,asof=iso(t),priority=rank,criteria=hit,mark=p,index=i,
                    mark_index=gap,rise=dict(zip(map(str,SEC),moves)),
                    reference_ms=dict(zip(map(str,SEC),[z[1] if z else None for z in references])),
                    previous_ms=elapsed,last_change=step,continuous_ms=t-self.since)
def say(venue,phase,priority=0,**details):
    print(dumps(dict(utc=iso(ms()),phase=phase,source="SCOUT",venue=venue,
                     priority=priority,**details,**FROZEN)),flush=True)


class Observations:
    def __init__(self,venue,names,missing,relay,simulation=False):
        self.simulation=simulation
        self.venue=venue
        self.prices={s:Track() for s in names}
        self.relay=relay
        self.batch=[]
        self.issues=Counter()
        self.total=Counter()
        self.stale=set()
        self.messages=Counter()
        self.stops=set()
        self.aggregate=len(names)>20
        self.quiet=Counter()
        self.resumed=set()
        self.affected=set()
        self.seen=self.lag=self.ahead=0
        if missing:
            self.issues["directory_absent"]=len(missing)

    def ingest(self,row,now):
        s,t,p,i=row
        v=self.prices[s]
        if t>now+CLOCK:
            raise ValueError("future event")
        if now-t>LIMIT:
            if s not in self.stops:
                say(self.venue,"GAP",3,reason="STALE_EVENT",symbol=s)
            self.issues["stale_event"]+=1
            self.stops.add(s)
            return
        self.lag=max(now-t,self.lag)
        self.ahead=max(t-now,self.ahead)
        last=v.last
        alert=v.put(s,t,p,i)
        if t==last:
            self.total["duplicate"]+=1
            return
        self.seen+=1
        if s in self.stops:
            self.stops.remove(s)
            say(self.venue,"DATA_RESUMED",1,symbols=[s],account_cleared=False)
        if last and t-last>LIMIT:
            self.issues["interval_exceeded"]+=1
            if self.aggregate:
                self.quiet["long_intervals"]+=1
                self.affected.add(s)
            else:
                say(self.venue,"MISSING_UPDATES",2,symbol=s,interval_ms=t-last)
        if self.relay:
            self.batch.append([s,t,p])
        if alert:
            self.messages[s]+=1
            self.total["alert_"+str(alert["priority"])]+=1
            say(self.venue,"REVIEW",simulation=self.simulation,**alert)

    def send_batch(self):
        if self.batch:
            say(self.venue,"PUBLIC_MARKS",ticks=self.batch)
            self.batch=[]

    def inspect(self,now,notify=True):
        missing={s for s,v in self.prices.items() if not v.last or not -CLOCK<=now-v.last<=LIMIT}
        new,back=sorted(missing-self.stale),sorted(self.stale-missing)
        self.stale=missing
        if new:
            self.issues["stale_symbol"]+=len(new)
            if self.aggregate and len(missing)<len(self.prices):
                self.quiet["aging"]+=len(new)
                self.affected.update(new)
            elif notify:
                say(self.venue,"GAP",3,reason="NO_FRESH_MARK",symbols=new)
        if back and notify:
            if self.aggregate:
                self.quiet["returned"]+=len(back)
                self.resumed.update(back)
            else:
                say(self.venue,"DATA_RESUMED",1,symbols=back,account_cleared=False)

    def flush_quiet(self):
        if self.quiet:
            # Group public-universe delays only. The account path is evaluated independently.
            say(self.venue,"MISSING_UPDATES",2,counts=dict(self.quiet),
                stale=sorted(self.stale),affected=sorted(self.affected),
                returned=sorted(self.resumed),account_cleared=False)
            self.quiet.clear()
            self.affected.clear()
            self.resumed.clear()

    def report(self,now):
        a=list(self.prices.values())
        return dict(symbols=len(a),prices=self.seen,current=len(a)-len(self.stale),
                 stale=sorted(self.stale),min_updates=min(v.n for v in a),max_updates=max(v.n for v in a),
                 max_lag_ms=self.lag,max_ahead_ms=self.ahead,max_interval_ms=max(v.longest for v in a),
                 ready={str(d):sum(bool(v.last and v.last-v.since>=d*1000 and -CLOCK<=now-v.last<=LIMIT)
                     for v in a) for d in SEC},counters=dict(self.total),issues=dict(self.issues))

    def extremes(self):
        return {s:dict(zip(("rise5","rise60","rise300","rise3600","index_gap_abs"),v.maximum),
                       n=v.n,skips=v.lapses,max_interval_ms=v.longest,alerts=self.messages[s])
                for s,v in self.prices.items()}


async def events(ws,obs,finish,sub):
    clock=time.monotonic
    begin=clock()
    wall=ms()
    check=begin+13.
    sample=begin+14.
    last=begin
    relay=begin+.20
    ping=begin+18.
    reader=Reader(obs.venue,obs.prices)
    await ws.send(sub)
    try:
        while clock()<finish:
            try:
                async with asyncio.timeout(max(.01,min(.25,finish-clock()))):
                    raw=await ws.recv()
            except TimeoutError:
                raw=None
            now=ms()
            t=clock()
            if abs(now-wall-1000*(t-begin))>2000:
                raise ValueError("clock moved")
            if raw is not None:
                for row in reader.parse(raw):
                    obs.ingest(row,now)
                    last=t
            if t>=relay or len(obs.batch)>=2500:
                obs.send_batch()
                relay=t+.20
            if t>=check:
                obs.inspect(now)
                check=t+.5
            if t>=sample:
                obs.flush_quiet()
                say(obs.venue,"SAMPLE",2 if obs.stale else 0,awaiting_ack=len(reader.waiting),
                    **obs.report(now))
                sample=t+10.
            if t-last>16:
                raise TimeoutError("no marks")
            if t-begin>16 and reader.waiting:
                raise ValueError("missing subscription")
            if t>=ping:
                await ws.send('{"op":"ping"}' if obs.venue=="Bybit" else "ping")
                ping=t+18.
    finally:
        obs.send_batch()
        obs.total.update(reader.stats)
        if reader.waiting:
            obs.issues["missing_ack"]+=len(reader.waiting)


async def observe(venue,choice,seconds,relay=False):
    get=client_type()
    from websockets.exceptions import ConnectionClosed,InvalidStatus
    try:
        page=await asyncio.to_thread(request,venue,"l")
        names,missing,total=catalog(venue,page["rows"],choice)
        sub=subscription(venue,names)
    except HTTPError as exc:
        say(venue,"GAP",3,reason="CATALOG_HTTP",status=exc.code)
        return 2
    except Exception as exc:
        say(venue,"GAP",3,reason="DIRECTORY",error=type(exc).__name__)
        return 2
    obs=Observations(venue,names,missing,relay)
    start=time.monotonic()
    finish=start+seconds
    attempts=0
    clean=False
    cutoff=None
    address=URL[ENDPOINTS[venue]]
    say(venue,"BEGIN",catalog_utc=iso(page["received"]),seconds=seconds,
        available=total,symbols=names,missing_coins=missing,level_rules=RULES,
        with_index=venue=="Bybit",max_age_ms=LIMIT)
    if missing:
        say(venue,"GAP",2,reason="NOT_IN_CATALOG",missing_coins=missing)
    try:
        while time.monotonic()<finish:
            attempts+=1
            try:
                async with get(address,ping_interval=30,ping_timeout=12,open_timeout=10,
                          close_timeout=3,logger=SILENT,max_size=2_000_000,max_queue=512,
                          proxy=None,compression="deflate") as ws:
                    await events(ws,obs,finish,sub)
                    cutoff=ms()
                clean=True
                break
            except (InvalidStatus,PermissionError):
                obs.issues["refused"]+=1
                say(venue,"GAP",3,reason="ACCESS_OR_SUBSCRIPTION")
                break
            except (ConnectionClosed,OSError,TimeoutError):
                obs.issues["transport"]+=1
                say(venue,"GAP",3,reason="DISCONNECTED",attempt=attempts)
                if attempts>=3:
                    break
                # Never compare lagged changes through a break in the ticker delta stream.
                for v in obs.prices.values():
                    v.since=0
                    v.last=0
                    v.mark=v.index=None
                    v.prior=()
                    v.rank=v.silent=0
                await asyncio.sleep(max(0,min(finish-time.monotonic(),5*attempts)))
            except Exception as exc:
                obs.issues["schema_or_clock"]+=1
                say(venue,"GAP",3,reason="BAD_VIEW",error=type(exc).__name__)
                break
    finally:
        closed=ms()
        now=cutoff if clean and cutoff is not None else closed
        obs.inspect(now,False)
        obs.flush_quiet()
        ok=clean and not sum(obs.issues.values()) and not obs.stale
        say(venue,"END",0 if ok else 2,shutdown_clean=clean,selected_stream_check=ok,
            sampled_through=iso(now),close_ms=closed-now,attempts=attempts,
            coverage_proven=False,running=False,seconds=round(time.monotonic()-start,2),
            by_symbol=obs.extremes(),**obs.report(now))
    return 0 if ok else 2


def demo():
    origin=1704067200000
    obs=Observations("Bybit",["TESTUSDT"],[],False,True)
    for j in range(10):
        obs.ingest(("TESTUSDT",origin+j*1000,100. if j<5 else 140.,100.),origin+j*1000)
    return 0


def main(argv=None):
    p=argparse.ArgumentParser(description="单次 Bybit 或 OKX 的公开合约标记观察")
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--demo",action="store_true")
    g.add_argument("--venue",choices=VENUES)
    p.add_argument("--coins",default=DEFAULT)
    p.add_argument("--seconds",type=int,default=300)
    p.add_argument("--relay",action="store_true",help="合并会话内部中继")
    a=p.parse_args(argv)
    try:
        select(a.coins)
    except ValueError as exc:
        p.error(str(exc))
    if not 30<=a.seconds<=86400:
        p.error("30..86400 seconds")
    if a.demo:
        return demo()
    try:
        return asyncio.run(observe(a.venue,a.coins,a.seconds,a.relay))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        say(a.venue,"GAP",3,reason="UNAVAILABLE",error=type(exc).__name__)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
