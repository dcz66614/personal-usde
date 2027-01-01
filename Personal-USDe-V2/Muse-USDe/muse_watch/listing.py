"""KRW market changes, public Bithumb notices, and opt-in Upbit announcements.

The announcement connection never requests account data. Only sanitized event
attributes are emitted. No user-supplied URL or server-supplied command is used.
"""
from __future__ import annotations
import argparse
import asyncio
from datetime import datetime,timezone,timedelta
from hashlib import sha256
from http.client import HTTPSConnection
import json
import os
import re
import ssl
import time
import uuid
from .config import ms,iso,code,dumps,reject_dup
from .account_api import Unavailable
from .account_stream import client_type,SILENT

KST=timezone(timedelta(hours=9))
STREAM="wss://api.upbit.com/websocket/v1/private"
CATALOG={
   "Upbit":("api.upbit.com","/v1/market/all?is_details=true"),
   "Bithumb":("api.bithumb.com","/v1/market/all?isDetails=true")}
FEED="BithumbNotices"
NOTICES="/v1/notices?count=20"
NOTICE_HOST="feed-api.bithumb.com"
REQUESTS={**CATALOG,FEED:("api.bithumb.com",NOTICES)}
CAP=2_000_000
SYMBOLS=re.compile(r"[(（]([A-Z0-9]{1,16})[)）]")
IDENTIFIER=r"(?:[0-9]{1,18}|[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12})"
IGNORED={"KST","UTC","KRW","BTCM","NFT","API","AM","PM"}


def request(source):
    if source not in REQUESTS:
        raise Unavailable("NO_ROUTE")
    host,path=REQUESTS[source]
    for attempt in range(2):
        conn=HTTPSConnection(host,443,timeout=6,context=ssl.create_default_context())
        try:
            conn.request("GET",path,headers={"Accept":"application/json","User-Agent":"MusePublicResearch/2.1"})
            r=conn.getresponse()
            if r.status in (301,302,307,308):
                target=r.getheader("Location")
                allowed=("https://"+NOTICE_HOST+NOTICES,"https://"+NOTICE_HOST+":443"+NOTICES)
                if source!=FEED or attempt or target not in allowed:
                    raise Unavailable("NO_ROUTE")
                host=NOTICE_HOST
                continue
            if r.status in (418,429):
                raise Unavailable("RATE_LIMIT")
            if r.status in (401,403,451):
                raise Unavailable("PERMISSION_OR_REGIONAL")
            if r.status!=200:
                raise Unavailable("UPSTREAM")
            body=r.read(CAP+1)
            if len(body)>CAP:
                raise Unavailable("OVERSIZE")
            rows=json.loads(body.decode("utf-8"),object_pairs_hook=reject_dup)
            if not isinstance(rows,list):
                raise Unavailable("BAD_VIEW")
            return rows
        finally:
            conn.close()
    raise Unavailable("NO_ROUTE")


def krw(rows,venue):
    if venue not in CATALOG or not 50<=len(rows)<=5000:
        raise Unavailable("INCOMPLETE")
    out={}
    for row in rows:
        name=row["market"]
        if not name.startswith("KRW-"):
            continue
        unit=code(name[4:])
        if unit in out:
            raise Unavailable("DUPLICATE")
        if venue=="Upbit":
            event=row.get("market_event")
            caution=event.get("caution") if isinstance(event,dict) else None
            warning=event.get("warning") if isinstance(event,dict) else None
            if (type(warning) is not bool or not isinstance(caution,dict)
                    or any(type(x) is not bool for x in caution.values())):
                out[unit]="UNKNOWN"
            else:
                out[unit]="WARNING" if warning else "CAUTION" if any(caution.values()) else "NO_FLAG"
        else:
            value=row.get("market_warning")
            out[unit]={"CAUTION":"CAUTION","NONE":"NO_FLAG","WARNING":"WARNING"}.get(value,"UNKNOWN")
    if not {"BTC","ETH"}<=out.keys() or len(out)<50:
        raise Unavailable("INCOMPLETE")
    return out


def event(venue,what,unit,focus,priority):
    return dict(venue=venue,reason=what,coin=unit,focus=unit in focus,priority=priority,
                account_position_proven=False,execution=False)


def diff(a,b,venue,focus):
    if a is not None and len(b)<.85*len(a):
        raise Unavailable("INCOMPLETE")
    alerts=[]
    for unit in sorted(set(b)|set(a or {})):
        caution=b.get(unit) in ("CAUTION","WARNING")
        if a is None:
            if caution or (unit in focus and b.get(unit)=="UNKNOWN"):
                alerts.append(event(venue,"INITIAL_"+b[unit],unit,focus,2 if unit in focus else 1))
        elif a.get(unit)!=b.get(unit):
            why="NEW_PAIR" if unit not in a else "PAIR_MISSING" if unit not in b else "FLAG_"+b[unit]
            alerts.append(event(venue,why,unit,focus,3 if unit in focus else 2))
    return alerts


def local_time(s,naive=False):
    t=datetime.fromisoformat(s)
    if t.tzinfo is None:
        if not naive:
            raise ValueError("timezone")
        t=t.replace(tzinfo=KST)
    return round(t.timestamp()*1000)


def headline(title):
    if not isinstance(title,str) or not 1<=len(title)<=1200:
        raise Unavailable("BAD_VIEW")
    units=sorted(set(SYMBOLS.findall(title))-IGNORED)
    clean=title.replace(" ","")
    lifted=any(x in clean for x in ("지정해제","유의해제","입출금재개"))
    if len(units)>1:
        tag="MULTI_ASSET_REVIEW"
    elif lifted:
        tag="STATUS_CHANGE_REVIEW"
    elif any(x in clean for x in ("거래지원종료","상장폐지","마켓종료","유의종목지정")):
        tag="DELIST_OR_WARNING"
    elif any(x in clean for x in ("신규거래지원","신규상장","마켓추가","디지털자산추가",
                                  "거래지원개시","신규디지털자산","원화마켓에추가")):
        tag="NEW_MARKET_POSSIBLE"
    elif any(x in clean for x in ("입출금","출금중단","입금중단","입출금중지")):
        tag="TRANSFER_CHANGE"
    elif any(x in clean for x in ("점검","서비스중단")):
        tag="SERVICE_CHANGE"
    elif "거래지원" in clean or "원화마켓" in clean:
        tag="MARKET_REVIEW"
    else:
        tag="NOTICE_REVIEW"
    return tag,units


def notice(venue,title,ref,first,changed,when,focus,kind,source_ts=None):
    if (min(first,changed)<=0 or (changed<first and venue!='Bithumb')
            or max(first,changed)>when+30000):
        raise Unavailable("STALE")
    if not re.fullmatch(IDENTIFIER if venue=="Upbit" else "[0-9]{1,18}",ref):
        raise Unavailable("BAD_VIEW")
    tag,units=headline(title)
    relevant=bool(set(units)&set(focus))
    priority=(3 if relevant else 2) if (relevant or tag!="NOTICE_REVIEW") else 1
    if source_ts is not None and (type(source_ts) is not int or source_ts<=0):
        raise Unavailable("BAD_VIEW")
    return dict(venue=venue,notice=ref,kind=kind,reason=tag,coins=units,focus=relevant,
               priority=priority,published=iso(first),modified=iso(changed),
               local_observed=iso(when),since_first_ms=when-first,since_update_ms=when-changed,
               feed_age_ms=when-source_ts if source_ts is not None else None,
               modified_before_publication=changed<first,
               timing_review=changed<first or when-changed>60000 or when<changed-2000 or
                        (source_ts is not None and not -2000<=when-source_ts<=30000),
               title_digest=sha256(title.encode()).hexdigest()[:16],
               ticker_identity_verified=False,execution=False)


def korean_packet(packet,when,focus):
    r=json.loads(packet,object_pairs_hook=reject_dup)
    if (not isinstance(r,dict) or "error" in r or r.get("type")!="announcement" or
            r.get("event_type") not in ("CREATED","UPDATED") or r.get("stream_type")!="REALTIME"):
        raise Unavailable("BAD_VIEW")
    ref=re.fullmatch(r"https://(?:www\.)?upbit\.com/service_center/notice\?id=("+IDENTIFIER+r")(?:&view=share)?",r["url"])
    if not ref or not isinstance(r["uuid"],str) or not re.fullmatch(IDENTIFIER,r["uuid"]):
        raise Unavailable("BAD_VIEW")
    item=notice("Upbit",r["title"],ref[1],local_time(r["first_listed_at"]),local_time(r["listed_at"]),
                  when,focus,r["event_type"],r["timestamp"])
    item["feed_id"]=r["uuid"]
    item["identity_review"]=r["uuid"].lower()!=ref[1].lower()
    return item


def bulletin(rows,previous,when,focus):
    if not 1<=len(rows)<=20:
        raise Unavailable("INCOMPLETE")
    seen={}
    alerts=[]
    for r in rows:
        link=re.fullmatch(r"https://feed\.bithumb\.com/notice/([0-9]{1,18})",r["pc_url"])
        if not link:
            raise Unavailable("BAD_VIEW")
        ref=link[1]
        if ref in seen:
            raise Unavailable("DUPLICATE")
        initial=local_time(r["published_at"],True)
        latest=local_time(r["modified_at"],True)
        if previous is None:
            what="INITIAL_HISTORY"
        elif ref not in previous:
            what="NEW_TO_FEED"
        else:
            what="CHANGED"
        item=notice("Bithumb",r["title"],ref,initial,latest,when,focus,what)
        key=initial,latest,item["title_digest"]
        seen[ref]=key
        if previous is not None and previous.get(ref)==key:
            continue
        if previous is None and not item["focus"] and when-max(initial,latest)>3600000:
            continue
        alerts.append(item)
    gap=previous is not None and not set(previous).intersection(seen)
    return seen,alerts,gap


def authentication():
    try:
        import jwt
    except ImportError:
        raise Unavailable("OPTIONAL_DEPENDENCY") from None
    access=os.environ.get("MUSE_UPBIT_KEY","")
    secret=os.environ.get("MUSE_UPBIT_SECRET","")
    if not access or not secret:
        raise Unavailable("MISSING_VM_SECRET")
    if (not all(s.isascii() and s.isprintable() and s.strip()==s and len(s)<=1024 for s in (access,secret))
            or not secret):
        raise Unavailable("INVALID_VM_SECRET")
    try:
        # Upbit issues a textual secret. No URL parameters on this subscription.
        signed=jwt.encode({"access_key":access,"nonce":str(uuid.uuid4())},secret,algorithm="HS512")
    except Exception:
        raise Unavailable("INVALID_VM_SECRET") from None
    return {"Authorization":"Bearer "+signed}


def ticket():
    return dumps([{"ticket":str(uuid.uuid4())},{"type":"announcement"},{"format":"DEFAULT"}])


def send(row):
    print(dumps(dict(utc=iso(ms()),paper_only=True,live=False,broker_submission=False,**row)),flush=True)


def unavailable(key,what):
    send(dict(source=key,state="GAP",reason=what,priority=2))


async def poll(source,focus,end,interval):
    previous=None
    incomplete=False
    failures=0
    while True:
        began=time.monotonic()
        try:
            rows=await asyncio.to_thread(request,source)
            if time.monotonic()-began>15.:
                raise Unavailable("STALE")
            current=ms()
            if source==FEED:
                seen,alerts,gap=bulletin(rows,previous,current,focus)
                if gap:
                    incomplete=True
                    unavailable(source,"NO_OVERLAP")
                send(dict(source=source,state="BASELINE" if previous is None else "NOTICE_LIST",
                          observed=len(seen),overlap=None if previous is None else not gap,
                          alerts=alerts,priority=max([r["priority"] for r in alerts],default=0)))
                previous=seen
            else:
                listing=krw(rows,source)
                alerts=diff(previous,listing,source,focus)
                send(dict(source=source,state="CATALOG",count=len(listing),
                     focus_flags={c:listing.get(c,"NO_SYMBOL") for c in sorted(focus)},
                     priority=max([r["priority"] for r in alerts],default=0),alerts=alerts))
                previous=listing
            failures=0
        except Unavailable as exc:
            incomplete=True
            unavailable(source,exc.label)
            if exc.label in ("NO_ROUTE","RATE_LIMIT","PERMISSION_OR_REGIONAL","BAD_VIEW","OVERSIZE"):
                break
            failures+=1
        except (TimeoutError,OSError):
            incomplete=True
            unavailable(source,"TRANSPORT")
            failures+=1
        except Exception:
            incomplete=True
            unavailable(source,"BAD_VIEW")
            break
        if failures>=4 or not end or time.monotonic()>=end:
            break
        await asyncio.sleep(max(0,min(interval,end-time.monotonic())))
        if time.monotonic()>=end:
            break
    return incomplete


async def upbit(focus,end):
    source="UpbitAnnouncements"
    try:
        connect=client_type()
        headers=authentication()
        async with connect(STREAM,additional_headers=headers,open_timeout=8,close_timeout=3,
                     max_size=100000,max_queue=32,compression=None,logger=SILENT,
                     proxy=None,ping_interval=16,ping_timeout=12) as ws:
            del headers
            await ws.send(ticket())
            count=0
            next_beat=0
            while time.monotonic()<end:
                if time.monotonic()>=next_beat:
                    send(dict(source=source,state="OBSERVED" if count else "WAITING_FOR_FIRST_EVENT",
                              priority=0 if count else 1,total=count,backfill=False))
                    next_beat=time.monotonic()+20
                try:
                    async with asyncio.timeout(max(0.01,min(end,next_beat)-time.monotonic())):
                        packet=await ws.recv()
                except TimeoutError:
                    continue
                item=korean_packet(packet,ms(),focus)
                count+=1
                send(dict(source=source,state="NOTICE",**item))
        return False
    except Unavailable as exc:
        unavailable(source,exc.label)
    except Exception as exc:
        unavailable(source,"PERMISSION_OR_REGIONAL" if type(exc).__name__=="InvalidStatus" else "STREAM_LOST")
    return True


async def monitor(focus,duration,authenticated):
    until=time.monotonic()+duration if duration else None
    jobs=[poll(v,focus,until,20 if v==FEED else 180) for v in REQUESTS]
    if authenticated:
        jobs.append(upbit(focus,until))
    results=await asyncio.gather(*jobs)
    send(dict(source="Korea",state="SAMPLE_FINISHED",gaps=any(results),priority=2 if any(results) else 0,
         upbit_private_requested=authenticated,announcement_delivery_proven=False))
    return 2 if any(results) else 0


def demo():
    first=ms()-1600
    z=notice("Upbit","신규 거래지원 (TEST)","101",first,first,ms(),{"TEST"},"EXAMPLE",ms())
    send(dict(source="OFFLINE_FIXTURE",state="DEMO",**z))


def main(argv=None):
    parser=argparse.ArgumentParser(description="韩元交易对变化和上线、暂停、维护公告，只读风险观察")
    parser.add_argument("--focus",nargs="+",default=["BTC","ETH","SOL"],type=code)
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--demo",action="store_true")
    group.add_argument("--public",action="store_true")
    parser.add_argument("--seconds",type=int,default=0)
    parser.add_argument("--upbit-news",action="store_true")
    args=parser.parse_args(argv)
    if not 0<=args.seconds<=86400 or len(args.focus)>60:
        parser.error("监看时长 0 至 86400 秒，最多 60 个币种")
    if args.upbit_news and (not args.public or args.seconds<30):
        parser.error("公告流需同时指定 --public 和至少 30 秒")
    if args.demo:
        demo()
        return 0
    try:
        return asyncio.run(monitor(set(args.focus),args.seconds,args.upbit_news))
    except KeyboardInterrupt:
        return 130


if __name__=="__main__":
    raise SystemExit(main())
