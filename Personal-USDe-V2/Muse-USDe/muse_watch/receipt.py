"""Small local-only shift record. A terminal result or a short heartbeat never proves market coverage."""
from __future__ import annotations
import argparse
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime,timedelta
from pathlib import Path
import json
from .config import ms,iso,reject_dup,dumps

SINK=ContextVar("receipt",default=None)
MODE=dict(paper_only=True,live=False,broker_submission=False,orders_allowed=False)
CHANNELS=frozenset(("session","marks","korea","depth","watch","survey","Binance","Bybit","OKX",
                   "Coinbase","Robinhood","Hyperliquid","Local","scout_Bybit","scout_OKX",
                   "Binance_vs_mark","Bybit_vs_mark","OKX_vs_mark"))
KINDS=frozenset(("START","ROW","LOCAL_COMPARISON","STALE","RECEIVING_AGAIN","ENDED",
                 "HEARTBEAT","FINISHED","FAILED","INTERRUPTED"))
SOURCES=frozenset(("MARKS","DEPTH","SURVEY","JOURNAL","SNAPSHOT","BithumbNotices","Bithumb",
                   "Upbit","UpbitAnnouncements"))
ORIGINS=frozenset(("ACCOUNT_READER","ACCOUNT_SNAPSHOT","ACCOUNT_PUSH","LOCAL_MIRROR",
                  "PUBLIC_MARKET","PUBLIC_MARK","SESSION","SNAPSHOT_COMPARISON","UNKNOWN"))
LABELS=frozenset("""
CHECK_DATA_GAP OBSERVATION_ENDED RECEIVING_ONLY OLD_ESTIMATE_ONLY RECHECK_ACCOUNT
ESTIMATE_REACHED NEAR_ESTIMATE UPWARD_MARK UNKNOWN_THRESHOLD UNOBSERVED_MARK
VENUE_RISK_EVENT RECHECK_BOTH_LEGS MARGIN_OR_ADL CHECK_REMAINING_LONG CHECK_REMAINING_SHORT
CHECK_MARGIN CHECK_COLLATERAL CHECK_ADL ACCOUNT_VISIBILITY_UNCERTAIN MARK_ABOVE_INDEX
MARK_BELOW_INDEX UNKNOWN_SPREAD VERIFY_ANNOUNCEMENT REVIEW_LIQUIDITY LABEL_UNAVAILABLE
""".split())
TERMINAL=frozenset(("FINISHED","FAILED","INTERRUPTED"))
STAMPS=frozenset(("seq","utc","channel","kind","priority","origin","tags","missing",
                  "receiving","lanes","exit_code","gaps","lines"))
FORMAT=1
LIMIT=8192


def utc_ms(t):
    if not isinstance(t,str):
        raise ValueError("not UTC")
    dt=datetime.fromisoformat(t)
    if dt.utcoffset()!=timedelta(0):
        raise ValueError("UTC required")
    n=round(dt.timestamp()*1000)
    if t!=iso(n):
        raise ValueError("precision")
    return n


def checked_keys(x,allowed):
    if not isinstance(x,list) or len(x)>len(allowed) or len(set(x))!=len(x) or not set(x)<=allowed:
        raise ValueError("non-canonical labels")
    return x


def validate(r):
    if not isinstance(r,dict) or set(r)!=STAMPS or r["channel"] not in CHANNELS or r["kind"] not in KINDS:
        raise ValueError("unexpected shape")
    if (type(r["seq"]) is not int or r["seq"]<1 or type(r["priority"]) is not int or
        r["priority"] not in range(4) or r["origin"] not in ORIGINS):
        raise ValueError("wrong identity")
    checked_keys(r["tags"],LABELS)
    checked_keys(r["lanes"],CHANNELS-{"session","Binance_vs_mark","Bybit_vs_mark","OKX_vs_mark"})
    checked_keys(r["missing"],SOURCES)
    checked_keys(r["receiving"],SOURCES)
    for field in ("gaps","lines"):
        if type(r[field]) is not int or not 0<=r[field]<10**12:
            raise ValueError("counter")
    code=r["exit_code"]
    if code is not None and (type(code) is not int or abs(code)>2**32):
        raise ValueError("exit")
    if r["kind"]=="FINISHED" and code not in (0,2):
        raise ValueError("unrecognized result")
    if r["kind"] in TERMINAL|{"HEARTBEAT"} and r["channel"]!="session":
        raise ValueError("supervisor expected")
    if bool(r["missing"])!=(r["kind"]=="STALE") or bool(r["receiving"])!=(r["kind"]=="RECEIVING_AGAIN"):
        raise ValueError("inconsistent stale/recover")
    return utc_ms(r["utc"])


def slim(event,index):
    # Allowlist only. Never include raw data, balances, positions, symbols, account IDs or arbitrary text.
    if any(event.get(k) is not v for k,v in MODE.items()):
        raise ValueError("scope drift")
    result=event.get("result",{})
    focus=event["focus"]
    meta=dict(seq=index,utc=event["utc"],channel=event["channel"],kind=event["kind"],
              priority=event["priority"],origin=focus["origin"],tags=focus["tags"],
              missing=event.get("missing",[]),receiving=event.get("receiving",[]),
              lanes=event.get("channels",[]),exit_code=result.get("exit_code",event.get("exit_code")),
              gaps=result.get("gap_rows",0),lines=result.get("rows",0))
    validate(meta)
    return meta


class Record:
    def __init__(self,f):
        self.file=f
        self.count=0
        self.error=False

    def append(self,event):
        if self.error:
            return
        try:
            meta=slim(event,self.count+1)
            line=dumps(meta)
            if len(line.encode("utf-8"))>=LIMIT:
                raise ValueError("oversized metadata")
            if self.file.write(line+"\n")!=len(line)+1:
                raise OSError("short write")
            self.file.flush()
            self.count+=1
            event["receipt_seq"]=self.count
            event["receipt_format"]=FORMAT
        except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):
            self.error=True


def record(event):
    sink=SINK.get()
    if sink is not None:
        sink.append(event)
        if sink.error:
            event["receipt_gap"]=True
            event["priority"]=3
    return event


@contextmanager
def capture(path):
    with path.open("x",encoding="utf-8",newline="\n") as output:
        sink=Record(output)
        lease=SINK.set(sink)
        try:
            yield sink
        finally:
            SINK.reset(lease)


def lines(path):
    with path.open("rb") as f:
        while line:=f.readline(LIMIT+1):
            if len(line)>LIMIT or not line.endswith(b"\n"):
                raise ValueError("truncated receipt")
            r=json.loads(line.decode("utf-8"),object_pairs_hook=reject_dup)
            yield r,validate(r)


def read_shift(path,*,now=None,running=False,after=0,limit=40,hours=0.):
    now=ms() if now is None else now
    if not 0<=hours<=48 or after<0 or not 1<=limit<=500:
        raise ValueError("bounds")
    previous=begin=beat=terminal=rc=None
    n=beats=longest=passed=0
    active={}
    stale={}
    stale_total=Counter()
    ended={}
    tags=Counter()
    origins=Counter()
    count=Counter()
    seen=Counter()
    rows=[]
    issues=set()
    cursor=after
    for r,t in lines(path):
        n+=1
        if r["seq"]!=n or terminal is not None:
            raise ValueError("missing or additional records")
        k,ch=r["kind"],r["channel"]
        if previous is not None and previous>t:
            raise ValueError("non-monotone clock")
        if n==1:
            if k!="START" or ch!="session" or not r["lanes"]:
                raise ValueError("no start")
            begin=beat=t
            lanes=set(r["lanes"])
        elif r["lanes"] or ch=="session" and k=="START":
            raise ValueError("unexpected lanes")
        elif k=="HEARTBEAT":
            longest=max(longest,t-beat)
            beat=t
            beats+=1
        elif k in TERMINAL:
            terminal=k
            rc=r["exit_code"]
            if k!="FINISHED" or rc!=0:
                issues.add("SESSION_NOT_CLEAN")
        elif k=="LOCAL_COMPARISON":
            v=ch.removesuffix("_vs_mark")
            if v==ch or v not in lanes or ("marks" if v=="Binance" else "scout_"+v) not in lanes:
                raise ValueError("unplanned comparison")
        elif ch not in lanes or ch in ended:
            raise ValueError("unexpected lane")
        elif k=="START":
            if ch in active:
                raise ValueError("second start")
            active[ch]=t
        elif k=="ENDED":
            start=active.pop(ch,None)
            if start is None:
                issues.add("LANE_START_MISSING")
            span=(t-start)/1000 if start is not None else None
            ended[ch]=dict(ended=r["utc"],duration_s=span,exit_code=r["exit_code"],
                           observed_rows=seen[ch],reported_rows=r["lines"],gap_rows=r["gaps"])
            if r["exit_code"]!=0 or r["gaps"] or seen[ch]!=r["lines"] or not seen[ch] or r["priority"]:
                issues.add("LANE_NOT_CLEAN")
        elif k=="ROW":
            if ch not in active:
                raise ValueError("inactive row")
            seen[ch]+=1
        elif k=="STALE":
            issues.add("STALE_RECORDED")
            for source in r["missing"]:
                if (ch,source) in stale:
                    raise ValueError("repeated stale transition")
                stale[(ch,source)]=t
        elif k=="RECEIVING_AGAIN":
            for source in r["receiving"]:
                key=(ch,source)
                prior=stale.pop(key)
                stale_total["/".join(key)]+=t-prior
        else:
            raise ValueError("unsupported row")
        previous=t
        count[r["priority"]]+=1
        tags.update(r["tags"])
        if r["priority"]>=2:
            origins[r["origin"]]+=1
        if "CHECK_DATA_GAP" in r["tags"] or "LABEL_UNAVAILABLE" in r["tags"]:
            issues.add("GAP_OR_INCOMPLETE_LABEL")
        if n>after and (r["priority"]>=2 or k in {"RECEIVING_AGAIN","ENDED"}|TERMINAL):
            passed+=1
            if len(rows)<limit:
                rows.append(r)
                cursor=n
    if not n or after>n:
        raise ValueError("no records or wrong cursor")
    if passed==len(rows):
        cursor=n
    duration=previous-begin
    if previous>now+2000:
        issues.add("FUTURE_CLOCK")
    if terminal:
        if running:
            issues.add("ALREADY_ENDED")
        if set(ended)!=lanes:
            issues.add("LANE_END_MISSING")
    elif not running:
        issues.add("MISSING_END")
    last_clock=previous if terminal or not running else max(now,previous)
    longest=max(longest,last_clock-beat)
    if not beats or longest>25000:
        issues.add("HEARTBEAT_GAP")
    if duration<hours*3600*1000:
        issues.add("ELAPSED_SHORT")
    pending={"/".join(k):dict(start=iso(t),until_record_end_or_read_ms=last_clock-t)
             for k,t in sorted(stale.items())}
    return dict(receipt_format=FORMAT,first=iso(begin),last=iso(previous),elapsed_s=duration/1000,records=n,
            terminal=terminal,session_exit=rc,started_lanes=sorted(set(active)|set(ended)),
            active_at_last_record=sorted(active),ended=ended,heartbeats=beats,
            last_heartbeat=iso(beat) if beats else None,read_age_ms=now-previous,
            largest_heartbeat_span_ms=longest,stale_closed_ms=dict(stale_total),
            stale_without_recovery=pending,priority_counts={str(i):count[i] for i in range(4)},
            review_by_origin=dict(origins),label_counts=dict(tags),issues=sorted(issues),
            records_after_cursor=passed,review_page=rows,next_after=cursor,more=passed>len(rows),
            technical_check="GAP" if issues else "OBSERVED_TO_LAST_RECORD" if running else "ENDED_WITH_RECORD",
            account_or_market_coverage_proven=False,owner_delivery_confirmed=False,
            existing_incidents_cleared=False,**MODE)


def main(argv=None):
    p=argparse.ArgumentParser(description="核对该次前台观察的本地元数据。不会读取交易所或发送消息。")
    p.add_argument("file",type=Path)
    p.add_argument("--running",action="store_true")
    p.add_argument("--hours",type=float,default=0.)
    p.add_argument("--after",type=int,default=0)
    p.add_argument("--limit",type=int,default=40)
    a=p.parse_args(argv)
    try:
        result=read_shift(a.file,running=a.running,hours=a.hours,after=a.after,limit=a.limit)
        print(dumps(result))
        return 2 if result["issues"] else 0
    except (OSError,ValueError,KeyError,TypeError,OverflowError,RecursionError):
        print(dumps(dict(technical_check="RECEIPT_UNVERIFIED",source="LOCAL",**MODE)))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
