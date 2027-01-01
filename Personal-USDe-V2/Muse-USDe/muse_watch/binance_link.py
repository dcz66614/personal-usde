"""A narrowly matched, in-memory observation on the owner's VM. Never issue account commands."""
from __future__ import annotations
import argparse
from datetime import datetime
import time
from .account import Tracker
from .account_risk import BOUNDS
from .binance_mark import AGE,CLOCK,VALID,timestamp
from .config import positive,ms,dumps,iso


def identity(venue,s):
    if venue in ("Binance","Bybit"):
        return bool(VALID.fullmatch(s))
    if venue=="OKX":
        return s.endswith("-USDT-SWAP") and bool(VALID.fullmatch(s[:-10]+"USDT"))
    return False


def exposure(view,venue="Binance"):
    """Only information for one-way comparison. No balance, order or credential material."""
    if view.venue!=venue or venue not in ("Binance","Bybit","OKX"):
        raise ValueError("unexpected market")
    active={}
    outside=[]
    for key,p in sorted(view.contracts.items()):
        if p["side"]!="short":
            continue
        s=p["symbol"]
        if (p["kind"]!="linear" or s!=p["coin"]+("-USDT-SWAP" if venue=="OKX" else "USDT")
                or not identity(venue,s)
                or p["venue_state"]!="NORMAL"):
            outside.append(key)
            continue
        if key!=s+"/short/"+p["mode"] or s in active:
            raise ValueError("ambiguous position")
        active[s]=[p["mark"],p["liq"]]
    return dict(active=active,outside=outside,unmapped=bool(set(view.flags)&{"UNMAPPED_CONTRACT","NOT_TRADING"}))


def run_reader(args):
    # Reuse the ordinary Binance GET reader. This module is selected instead of that reader.
    args.focus=[]
    args.reserve=.02
    args.products=("UM","CM")
    args.limit=.03
    args.debit_low=.05
    args.payments=1
    t=Tracker("Binance",args)
    finish=time.monotonic()+args.seconds
    failed=False
    while time.monotonic()<finish:
        begin=time.monotonic()
        row=t.once()
        if row["state"]!="DATA_GAP":
            row["mark_ref"]=exposure(t.last)
        else:
            failed=True
        print(dumps(dict(row,phase="SNAPSHOT")),flush=True)
        if t.disabled:
            break
        time.sleep(max(0,min(finish,begin+30)-time.monotonic()))
    return 2 if failed else 0


def check_reference(x,venue="Binance"):
    if not isinstance(x,dict) or set(x)!={"active","outside","unmapped"}:
        raise ValueError("reference")
    if not isinstance(x["outside"],list) or type(x["unmapped"]) is not bool:
        raise ValueError("scope")
    entries={}
    for s,(price,liq) in x["active"].items():
        if not identity(venue,s):
            raise ValueError("non-linear or missing asset")
        entries[s]=(positive(price),None if liq is None else positive(liq))
    return entries


class Comparison:
    def __init__(self,venue="Binance"):
        if venue not in ("Binance","Bybit","OKX"):
            raise ValueError("unknown venue")
        self.venue=venue
        self.source="BINANCE_MARK" if venue=="Binance" else "SCOUT"
        self.channel="marks" if venue=="Binance" else "scout_"+venue
        self.age=AGE
        if self.source=="SCOUT":
            from .scout import LIMIT
            self.age=LIMIT
        self.allowed=None
        self.pending=False
        self.last_report=0
        self.current=self.began=0
        self.high={}
        self.marks={}
        self.selected=None
        self.outside=None
        self.partial=None
        self.blind=False
        self.previous=None
        self.gaps=0
        self.escalations=0

    def directory(self,row):
        names=row["symbols"]
        if (row.get("source")!=self.source or row.get("phase")!="BEGIN"
                or row.get("account_known") is not False or row.get("permission")!="PUBLIC_READ_ONLY"
                or (self.source=="SCOUT" and row.get("venue")!=self.venue)
                or not isinstance(names,list) or not 1<=len(names)<=4000
                or len(names)!=len(set(names)) or not all(identity(self.venue,s) for s in names)):
            raise ValueError("invalid public directory")
        self.allowed=set(names)
        self.previous=None

    def account(self,item,now):
        self.current=self.began=0
        self.selected=None
        self.high.clear()
        self.marks.clear()
        self.previous=None
        r=item.pop("mark_ref",None)
        if (item.get("venue")!=self.venue or item.get("source")!="GET"
                or item.get("phase")!="SNAPSHOT" or item.get("state")=="DATA_GAP"
                or item.get("origin_authenticated") is not True or item.get("account_observed") is not True):
            self.blind=True
            return
        self.blind=True
        t=datetime.fromisoformat(item["utc"])
        if t.tzinfo is None:
            raise ValueError("missing timezone")
        end=round(t.timestamp()*1000)
        elapsed=item["span_ms"]
        if type(elapsed) is not int or not 0<=elapsed<=18000 or not 0<=now-end<=5000:
            return
        latest=check_reference(r,self.venue)
        self.pending=bool(item.get("pending_recheck") or item.get("raced_update"))
        self.outside=len(r["outside"])
        self.partial=r["unmapped"]
        self.current=end
        self.began=end-elapsed
        self.selected=latest
        self.blind=False

    def feed(self,item,now):
        if (item.get("source")!=self.source or (self.source=="SCOUT" and item.get("venue")!=self.venue) or item.get("phase")!="PUBLIC_MARKS"
            or item.get("account_known") is not False or item.get("permission")!="PUBLIC_READ_ONLY"):
            raise ValueError("not a public mark")
        ticks=item["ticks"]
        if not isinstance(ticks,list) or not 0<len(ticks)<=4000:
            raise ValueError("ticker batch")
        if self.blind or not self.selected:
            return
        seen=set()
        for s,t,p in ticks:
            if s not in self.selected:
                continue
            if self.allowed is not None and s not in self.allowed:
                raise ValueError("out of directory")
            if self.source=="BINANCE_MARK" and s in seen:
                raise ValueError("repeated symbol")
            seen.add(s)
            if timestamp(t)<self.current:
                continue
            if not -CLOCK<=now-t<=self.age:
                self.marks.pop(s,None)
                continue
            prev=self.marks.get(s)
            if prev and prev[0]>=t:
                raise ValueError("time reversal")
            price=positive(p)
            self.marks[s]=(t,price)
            hi=self.high.get(s)
            if not hi or hi[1]<price:
                self.high[s]=(t,price)

    def assess(self,now):
        result=dict(source="LOCAL_COMPARISON",venue=self.venue,historical_estimate=True,
                    coverage_proven=False,utc=iso(now),pending_account_confirmation=True,
                    liquidation_model_verified=False,push_pending=self.pending,**BOUNDS)
        if self.blind or (self.selected is not None and not 0<=now-self.began<=60000):
            return dict(result,state="DATA_GAP",priority=3,issue="NO_CURRENT_SNAPSHOT")
        if self.selected is None:
            return None
        rows={}
        gap=False
        rank=2 if self.outside or self.partial or self.pending else 0
        for s,(old,liq) in self.selected.items():
            if self.allowed is not None and s not in self.allowed:
                rows[s]=dict(state="NOT_SUBSCRIBED")
                rank=max(rank,2)
                continue
            last=self.marks.get(s)
            if not last or not -CLOCK<=now-last[0]<=self.age:
                if not last and now-self.current<=self.age:
                    rows[s]=dict(state="WAITING")
                    rank=max(rank,1)
                    continue
                gap=True
                rank=3
                rows[s]=dict(state="MISSING_MARK")
                continue
            when,peak=self.high[s]
            rise=peak/old-1.
            remaining=liq/peak-1. if liq is not None else None
            alerts=[]
            if now-last[0]>AGE:
                alerts.append("QUIET_OVER_3_5S")
                rank=max(rank,2)
            if rise>=.05-1.e-12:
                alerts.append("PEAK_ABOVE_SNAPSHOT")
                rank=max(rank,3 if rise>=.1-1.e-12 else 2)
            if remaining is None:
                alerts.append("LIQ_ESTIMATE_UNKNOWN")
                rank=max(rank,2)
            elif remaining<=.25+1.e-12:
                alerts.append("REPORTED_LEVEL_REACHED" if remaining<=0 else "NEAR_REPORTED_LEVEL")
                rank=max(rank,3 if remaining<=.1+1.e-12 else 2)
            rows[s]=dict(state="OBSERVED",alerts=alerts,peak_asof=iso(when),asof=iso(last[0]),
                         mark_age_ms=now-last[0],peak_change=rise,peak_room=remaining,
                         recent_room=liq/last[1]-1 if liq is not None else None)
        status="DATA_GAP" if gap else "URGENT" if rank==3 else "REVIEW" if rank else "OBSERVATION"
        return dict(result,priority=rank,state=status,snapshot_end=iso(self.current),
                 age_since_request_ms=now-self.began,rows=rows,other_shorts=self.outside,
                 unmapped=self.partial)

    def update(self,now):
        data=self.assess(now)
        if data is None:
            return
        fingerprint=(data["state"],data["priority"],data.get("issue"),self.pending,
            tuple((s,x["state"],tuple(x.get("alerts",()))) for s,x in data.get("rows",{}).items()))
        if fingerprint==self.previous and 0<=now-self.last_report<15000:
            return
        self.previous=fingerprint
        self.last_report=now
        self.gaps+=int(data["state"]=="DATA_GAP")
        self.escalations+=int(data["priority"]==3)
        return data


def main(argv=None):
    parser=argparse.ArgumentParser(description="专供会话合并的 Binance 只读快照，在私有 VM 内使用")
    parser.add_argument("--observe",action="store_true",required=True)
    parser.add_argument("--seconds",required=True,type=int)
    parser.add_argument("--binance-pm",action="store_true")
    parser.add_argument("--details",action="store_true")
    args=parser.parse_args(argv)
    if not 30<=args.seconds<=86400:
        parser.error("duration 30 to 86400 seconds")
    try:
        return run_reader(args)
    except KeyboardInterrupt:
        return 130
    except Exception:
        print(dumps(dict(phase="SNAPSHOT",source="GET",venue="Binance",state="DATA_GAP",priority=3,
                    issue="READER_UNAVAILABLE",**BOUNDS)),flush=True)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
