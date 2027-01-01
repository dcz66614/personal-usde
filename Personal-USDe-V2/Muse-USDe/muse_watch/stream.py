"""Foreground subscriber. No persistent scheduling, no authenticated channels."""
from __future__ import annotations
import asyncio
from collections import deque
from contextlib import suppress
from hashlib import sha256
import json
import re
import time
import urllib.error
import urllib.request
import urllib.parse
from .config import URL, FROZEN, ms, iso, dumps
from .feed import Feed
from .engine import Engine
from .journal import Journal


class PublicOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


BULLETINS="https://api.bybit.com/v5/announcements/index?locale=en-US&limit=20&page=1"
GROUPS={
    "产品或抵押品调整":r"delist|discontinu|termination|suspend|suspension|collateral|deprecat|migration|token swap",
    "费率或保证金规则":r"risk limit|funding rate|haircut|margin tier|margin rate|margin ratio",
    "服务或安全事件":r"maintenance|network upgrade|withdrawal|service interruption|exploit|security incident|hack",
}


POOLS="https://api.bybit.com/v5/market/adlAlert"


def pool_snapshot(payload,contracts,now):
    if payload.get("retCode")==10006:
        raise PermissionError("public quota")
    if payload["retCode"]!=0 or abs(payload["time"]-now)>30000:
        raise ValueError("pool source error")
    data=payload["result"]
    at=int(data.get("updatedTime",data.get("updateTime")))
    if not -2000<=now-at<=120000:
        raise ValueError("no current public pool data")
    levels={}
    for x in data["list"]:
        sym=x["symbol"]
        if sym in contracts:
            if sym in levels:
                raise ValueError("duplicate pool symbol")
            levels[sym]=dict(s=sym,c=x["coin"],b=x["balance"],i_pr=x.get("insurancePnlRatio"),
                    pr=x.get("pnlRatio"),adl_tt=x.get("adlTriggerThreshold"),adl_sr=x.get("adlStopRatio"))
    if not levels:
        raise ValueError("no published pool information")
    return at,levels


def read_pools(contracts):
    req=urllib.request.Request(POOLS,method="GET",headers={"User-Agent":"MuseCarryResearch/2.0"})
    with urllib.request.build_opener(PublicOnly).open(req,timeout=12) as f:
        body=f.read(2000001)
    if len(body)>2000000:
        raise ValueError("pool page size")
    return pool_snapshot(json.loads(body),contracts,ms())


async def monitor_pools(feed):
    pairs={sym for k,c,sym in feed.cfg.pairs}
    while not feed.forbidden:
        try:
            at,levels=await asyncio.to_thread(read_pools,pairs)
            if at<feed.rest_at:
                raise ValueError("old pool clock")
            feed.rest_at,feed.rest_pool=at,levels
            feed.pool_status="PUBLIC_SNAPSHOT"
            feed.count["pool_rest"]+=1
        except (OSError,ValueError,TypeError,KeyError,ArithmeticError) as exc:
            feed.pool_status=type(exc).__name__
            if isinstance(exc,PermissionError) or getattr(exc,"code",0) in (401,403,418,429,451):
                feed.pool_status="SERVICE_RESTRICTED"
                feed.forbidden=True
                return
        await asyncio.sleep(65)


def notices(data,stamp,cfg):
    """Retain fixed tags and vetted official slugs, no HTML or instructions from remote titles."""
    if not isinstance(data,list) or not data or len(data)>20:
        raise ValueError("incomplete bulletin page")
    found={}
    for row in data:
        title=str(row["title"])[:600]
        t=int(row["publishTime"])
        url=urllib.parse.urlsplit(row["url"])
        matches=[name for name,pattern in GROUPS.items() if re.search(pattern,title,re.I)]
        if not matches or not stamp-7*86400000<=t<=stamp:
            continue
        if (url.scheme!="https" or url.netloc!="announcements.bybit.com" or
            not re.fullmatch(r"/en(?:-US)?/article/[A-Za-z0-9_-]{5,310}/?",url.path)):
            raise ValueError("unverified bulletin origin")
        label=sha256(url.path.encode()).hexdigest()[:20]
        words=set(re.findall(r"(?<![A-Z0-9])[A-Z][A-Z0-9]{1,20}(?![A-Z0-9])",title))
        linked=[c for c in sorted(set(cfg.coins)|{"USDE","USDC"})
                if c in words or c+"USD" in words or c+"USDT" in words]
        if not linked and any(w.endswith(("USDT","USDC")) and len(w)>4 for w in words):
            continue
        if not linked and not re.search(r"suspend|incident|exploit|hack|delist",title,re.I):
            if re.search(r"support.+network upgrade|zero withdrawal fees",title,re.I):
                continue
        found[label]=dict(key=label,tags=matches,coins=linked,published=iso(t),
                         url="https://announcements.bybit.com"+url.path)
    return found


def read_news(cfg):
    req=urllib.request.Request(BULLETINS,method="GET",headers={"User-Agent":"MuseCarryResearch/2.0"})
    with urllib.request.build_opener(PublicOnly).open(req,timeout=12) as f:
        body=f.read(1000001)
    if len(body)>1000000:
        raise ValueError("bulletin response limit")
    payload=json.loads(body)
    now=ms()
    if payload.get("retCode")==10006:
        raise PermissionError("public quota")
    if payload.get("retCode")!=0 or abs(int(payload["time"])-now)>30000:
        raise ValueError("news clock or source")
    return notices(payload["result"]["list"],now,cfg)


class BulletinState:
    def __init__(self,cfg,enabled):
        self.cfg=cfg
        self.status="WAITING" if enabled else "DISABLED"
        self.at=0
        self.items={}

    async def monitor(self,feed):
        await asyncio.sleep(4)
        while not feed.forbidden:
            try:
                self.items=await asyncio.to_thread(read_news,self.cfg)
                self.at=ms()
                self.status="PUBLIC_PAGE_ONLY"
            except (OSError,ValueError,TypeError,KeyError,ArithmeticError) as exc:
                self.status=type(exc).__name__
                if isinstance(exc,PermissionError) or getattr(exc,"code",0) in (401,403,418,429,451):
                    self.status="SERVICE_RESTRICTED"
                    feed.forbidden=True
                    return
            await asyncio.sleep(600)

    def apply(self,r):
        if self.status!="PUBLIC_PAGE_ONLY" or not 0<=r.at-self.at<720000:
            r.health("NEWS",[self.status],0)
        else:
            r.health("NEWS",[],self.at)
        for key,x in self.items.items():
            if key not in self.cfg.acknowledged_news:
                r.add("NEWS."+key,"CHECK",2,"公告标题触发风险词，需人工查看官方原文",**x)
        for key in self.cfg.acknowledged_news:
            r.verified("NEWS."+key,r.at)


async def pulse(ws,k):
    while True:
        await asyncio.sleep(18)
        await ws.send("ping" if k=="ref" else '{"op":"ping"}')


async def finish_streams(tasks,timeout=8.):
    """Close foreground clients. Detect swallowed cancellation and surface a shutdown overrun."""
    if not tasks:
        return True
    for task in tasks:
        task.cancel()
    done,pending=await asyncio.wait(tasks,timeout=timeout)
    ontime=not pending
    if pending:
        for task in pending:
            task.cancel()
        again,pending=await asyncio.wait(pending,timeout=timeout)
        done|=again
    healthy=True
    for task in done:
        if not task.cancelled() and task.exception() is not None:
            healthy=False
    return healthy and ontime and not pending


async def listen(feed,k,connect):
    retry=3
    attempts=deque()
    invalid=0
    while not asyncio.current_task().cancelling():
        now=time.monotonic()
        while attempts and now-attempts[0]>=3600:
            attempts.popleft()
        if len(attempts)>=24:
            feed.clear(k,"RECONNECT_BUDGET")
            return
        attempts.append(now)
        try:
            async with connect(URL[k],open_timeout=15,close_timeout=5,ping_interval=20,
                               ping_timeout=18,max_size=2000000,max_queue=64) as ws:
                feed.connected(k,ms())
                requested=feed.cfg.topics(k)
                for i in range(0,len(requested),10):
                    await ws.send(dumps(dict(op="subscribe",args=requested[i:i+10])))
                    if i+10<len(requested):
                        await asyncio.sleep(.25)
                keep=asyncio.create_task(pulse(ws,k))
                try:
                    while not asyncio.current_task().cancelling():
                        if keep.done():
                            keep.result()
                        async with asyncio.timeout(32):
                            payload=await ws.recv()
                        if payload!="pong":
                            feed.receive(k,json.loads(payload),ms())
                finally:
                    keep.cancel()
                    with suppress(asyncio.CancelledError,Exception):
                        await keep
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            # Public access restrictions are terminal for this process. Never switch domains.
            status=getattr(getattr(exc,"response",None),"status_code",None)
            note=type(exc).__name__
            feed.count[k+"_disconnects"]+=1
            if status in (401,403,418,429,451) or "subscription rejected" in str(exc):
                feed.clear(k,"PUBLIC_UNAVAILABLE")
                return
            if isinstance(exc,(TypeError,KeyError,ValueError,ArithmeticError,IndexError)):
                invalid+=1
            if time.monotonic()-now>120:
                retry=3
                invalid=0
            feed.clear(k,"RECONNECT_"+note)
            if invalid>=3:
                feed.clear(k,"SCHEMA_ERROR")
                return
            await asyncio.sleep(retry)
            retry=min(120,retry*2)


class Coverage:
    """Observed foreground intervals since first check. Overruns >1.5s are counted as unknown."""
    def __init__(self):
        self.previous=None
        self.current=set()
        self.rows={}
        self.measured=0
        self.missing=0
        self.unknown=0
        self.longest=0
        self.streak=0
        self.periods=0

    def record(self,stamp,gaps):
        if self.previous is not None:
            span=stamp-self.previous
            if span<0:
                raise ValueError("invalid monotonic clock")
            if span>1500:
                self.unknown+=span
                self.streak=0
                for item in self.rows.values():
                    item["streak_ms"]=0
            else:
                self.measured+=span
                if self.current:
                    self.missing+=span
                    if not self.streak and span:
                        self.periods+=1
                    self.streak+=span
                    self.longest=max(self.longest,self.streak)
                    for key in self.current:
                        z=self.rows.setdefault(key,dict(missing_ms=0,longest_ms=0,streak_ms=0,periods=0))
                        z["missing_ms"]+=span
                        if not z["streak_ms"] and span:
                            z["periods"]+=1
                        z["streak_ms"]+=span
                        z["longest_ms"]=max(z["longest_ms"],z["streak_ms"])
                else:
                    self.streak=0
                for key in set(self.rows)-self.current:
                    self.rows[key]["streak_ms"]=0
        self.previous=stamp
        self.current=set(gaps)

    def summary(self):
        return dict(sampled_ms=self.measured,unobserved_ms=self.unknown,any_gap_ms=self.missing,
               longest_gap_ms=self.longest,gap_periods=self.periods,
               by_source={k:self.rows[k] for k in sorted(self.rows)},
               caveat="Last check carried to next check, up to 1500 ms. Includes startup. Gaps overlap.")


async def observe(cfg,root,seconds,news=True,quiet=False):
    from websockets.asyncio.client import connect
    if not 10<=seconds<=86400*7:
        raise ValueError("use 10 seconds to 7 days per foreground session")
    feed=Feed(cfg)
    engine=Engine(feed)
    info=BulletinState(cfg,news)
    writer=Journal(root,"PUBLIC")
    tasks=[asyncio.create_task(listen(feed,k,connect)) for k in cfg.sources]
    if news:
        tasks.append(asyncio.create_task(info.monitor(feed)))
    tasks.append(asyncio.create_task(monitor_pools(feed)))
    start=time.monotonic()
    displayed=-60.
    print(dumps(dict(phase="BEGIN",version=writer.status["version"],run=writer.run,
                     channels=cfg.sources,duration_s=seconds,**FROZEN)),flush=True)
    reason="STOPPED"
    ready_frames=0
    valid_frames=0
    events=0
    steps=0
    gaps={}
    last_loop=0.
    longest=0.
    coverage=Coverage()
    try:
        while True:
            elapsed=time.monotonic()-start
            longest=max(longest,elapsed-last_loop)
            last_loop=elapsed
            steps+=1
            out=engine.step()
            info.apply(out)
            coverage.record(round(elapsed*1000),out.gaps)
            if abs((out.at-writer.started)/1000-elapsed)>5:
                raise RuntimeError("system clock changed: re-establish all snapshots")
            if elapsed>=12:
                for key in set(out.gaps):
                    gaps[key]=gaps.get(key,0)+1
            healthy_market=not [x for x in out.gaps if x!="NEWS"]
            valid_frames+=int(healthy_market)
            ready_frames+=int(not out.gaps)
            if elapsed<12 and elapsed<seconds-1 and out.gaps:
                # Keep STARTING until snapshots arrive. Do not page on ordinary subscription handshakes.
                out.alerts={k:v for k,v in out.alerts.items() if not k.startswith("DATA.")}
                if not out.alerts:
                    await asyncio.sleep(.5)
                    continue
            updates=writer.record(out,feed,force=elapsed>=seconds)
            events+=len(updates)
            if not quiet:
                for row in updates:
                    print(dumps(row),flush=True)
            if elapsed-displayed>=60:
                displayed=elapsed
                print(dumps(dict(utc=iso(out.at),state=writer.status["state"],
                         active=len(writer.active),gaps=out.gaps,observations=len(out.quotes),
                         valid_frames=valid_frames,ready_frames=ready_frames)),flush=True)
            if elapsed>=seconds:
                break
            await asyncio.sleep(.5)
    except (KeyboardInterrupt,asyncio.CancelledError):
        reason="INTERRUPTED"
        raise
    except BaseException:
        reason="FAILED"
        raise
    finally:
        last=writer.status.copy()
        # Invalidate the heartbeat durably even when a client is slow to close.
        try:
            writer.close(reason)
        finally:
            clean=await finish_streams(tasks)
        print(dumps(dict(phase=reason,shutdown_clean=clean,live=False,last=last.get("state"),gaps=last.get("current_gaps"),
             quotes={k:v for k,v in feed.count.items() if k.endswith("_quotes")},valid_frames=valid_frames,
             ready_frames=ready_frames,steps=steps,gap_after_warmup=gaps,coverage=coverage.summary(),
             max_step_s=round(longest,3),events=events,duration_s=round(time.monotonic()-start,2))),flush=True)
    return 0 if clean and valid_frames and last.get("state") not in ("STARTING","DATA_GAP") and ready_frames else 2
