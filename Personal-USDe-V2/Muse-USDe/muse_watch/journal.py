"""Single-writer local SQLite journal. No network transport and no external notification."""
from __future__ import annotations
from contextlib import contextmanager
from pathlib import Path
import json
import sqlite3
import uuid
from .config import iso, ms, dumps, FROZEN, VERSION

TTLS=20000
DBNAME="observations.sqlite"
MARKER=723512
SCHEMA="""
CREATE TABLE IF NOT EXISTS meta (field TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, utc_ms INTEGER NOT NULL,
                                    run TEXT NOT NULL, details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS minutes (minute INTEGER PRIMARY KEY, utc_ms INTEGER NOT NULL, details TEXT NOT NULL);
"""


def update(active,report):
    """Escalation is immediate. Recovery needs three newer valid frames and 10s."""
    events=[]
    now=report.at
    missing=set(active)-report.alerts.keys()
    for key,r in sorted(report.alerts.items()):
        old=active.get(key)
        phase=None
        if old is None:
            phase="OPEN"
            old=dict(began=now,sent=now,peak=0)
        elif r["grade"]>old["peak"]:
            phase="ESCALATE"
        elif now-old["sent"]>=3600000 and r["grade"]>=2 and not key.startswith("NEWS."):
            phase="REMIND"
        state=dict(began=old["began"],sent=now if phase else old["sent"],
                   peak=max(old["peak"],r["grade"]),resolving=0,first_good=None,
                   seen=now,last_good=report.valid.get(r["scope"]),item=r)
        active[key]=state
        if phase:
            events.append(dict(phase=phase,**r))
    for key in sorted(missing):
        state=active[key]
        r=state["item"]
        signal=report.valid.get(r["scope"])
        if signal is None or now-state["seen"]<0:
            state.update(resolving=0,first_good=None)
            continue
        if state.get("last_good") is not None and signal<=state["last_good"]:
            continue
        state["resolving"]+=1
        state["last_good"]=signal
        if state["first_good"] is None:
            state["first_good"]=now
        if state["resolving"]>=3 and now-state["first_good"]>=10000:
            phase="REVIEWED" if key.startswith("NEWS.") else "CLEARED_SIGNAL"
            events.append(dict(phase=phase,grade=0,key=key,scope=r["scope"],
                   text="已记录人工复核" if phase=="REVIEWED" else "该信号已消失，账户状态仍未知",
                   facts=dict(duration_ms=now-state["began"],peak=state["peak"])))
            del active[key]
    return events


@contextmanager
def transaction(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def metadata(conn,field,default=None):
    row=conn.execute("SELECT value FROM meta WHERE field=?",(field,)).fetchone()
    return json.loads(row[0]) if row else default


def put(conn,key,obj):
    conn.execute("INSERT OR REPLACE INTO meta(field,value) VALUES (?,?)",(key,dumps(obj)))


class Journal:
    def __init__(self,root,mode,start=None):
        self.root=Path(root)
        self.root.mkdir(parents=True,exist_ok=True)
        self.path=self.root/DBNAME
        self.mode=mode
        self.run=uuid.uuid4().hex
        self.started=ms() if start is None else start
        self.last=self.started
        self.written=None
        self.minute=None
        self.ended=False
        prior=self.path.exists() and self.path.stat().st_size>0
        self.db=sqlite3.connect(self.path,timeout=4,isolation_level=None)
        try:
            if prior and self.db.execute("PRAGMA application_id").fetchone()[0]!=MARKER:
                raise ValueError("not a Muse USDe database")
            self.db.execute("PRAGMA application_id="+str(MARKER))
            self.db.executescript(SCHEMA)
            with transaction(self.db):
                old=metadata(self.db,"writer",{})
                if old.get("mode",mode)!=mode:
                    raise ValueError("separate test and public directories required")
                if old.get("open") and self.started-old["time"]<=30000:
                    raise RuntimeError("existing or stale-clock writer; no takeover")
                if self.started<old.get("time",0):
                    raise RuntimeError("regressive start time")
                self.active=metadata(self.db,"active",{})
                self.prior_active=len(self.active)
                for state in self.active.values():
                    state.update(resolving=0,first_good=None)
                self.claim(self.started)
                self.event(self.started,dict(phase="RESTART_AFTER_GAP" if old.get("open") else "START",
                           grade=2 if old.get("open") else 0,key="SYSTEM/SESSION",
                           text="开启独立观察，等待全新快照",facts=dict(pending=self.prior_active)))
                self.status=dict(version=VERSION,run=self.run,mode=self.mode,at=self.started,
                                 utc=iso(self.started),state="STARTING",valid_until=self.started,**FROZEN)
                put(self.db,"status",self.status)
        except BaseException:
            self.db.close()
            raise

    def claim(self,t,opened=True):
        put(self.db,"writer",dict(run=self.run,time=t,open=opened,mode=self.mode))

    def verify(self):
        state=metadata(self.db,"writer")
        if not state or state["run"]!=self.run or not state["open"]:
            raise RuntimeError("writer lost")

    def event(self,t,item):
        return self.db.execute("INSERT INTO events(utc_ms,run,details) VALUES(?,?,?)",
                               (t,self.run,dumps(item))).lastrowid

    def record(self,report,feed,force=False):
        if self.ended or report.at<self.last:
            raise RuntimeError("clock regressed or inactive")
        self.last=report.at
        events=update(self.active,report)
        if not force and not events and self.written and report.at-self.written<5000:
            return []
        minute=report.at//60000
        alerts=sorted(self.active)
        level=max((x["peak"] for x in self.active.values()),default=0)
        health="DATA_GAP" if report.gaps else ("REVIEW" if self.active else "OBSERVING")
        if any(key.startswith("DATA.") for key in alerts):
            health="DATA_GAP"
        self.status=dict(version=VERSION,run=self.run,state=health,mode=self.mode,at=self.last,
                 utc=iso(self.last),valid_until=self.last+TTLS,since=self.started,active=alerts,
                 peak_unresolved=level,current_gaps=sorted(set(report.gaps)),counts=dict(feed.count),
                 sources=dict(feed.status),observations=report.quotes,**FROZEN)
        self.status["pools"]=dict(sources=feed.pool_modes,rest_ms=feed.rest_at,rest_status=feed.pool_status,
                 stream_time=feed.adl_time,balance_caveat="Shared balances may be T+1; no account position.")
        result=[]
        with transaction(self.db):
            self.verify()
            self.claim(report.at)
            for e in events:
                seq=self.event(report.at,e)
                result.append(dict(seq=seq,utc=iso(report.at),**e))
            put(self.db,"active",self.active)
            put(self.db,"status",self.status)
            if minute!=self.minute:
                self.db.execute("INSERT OR IGNORE INTO minutes VALUES(?,?,?)",
                         (minute,self.last,dumps(dict(health=health,quotes=report.quotes))))
        self.written=self.last
        self.minute=minute
        return result

    def close(self,why="STOPPED",at=None):
        if self.ended:
            return
        try:
            with transaction(self.db):
                self.verify()
                t=max(self.last,at if at is not None else ms())
                self.claim(t,False)
                self.status.update(at=t,utc=iso(t),valid_until=t,state=why)
                put(self.db,"active",self.active)
                put(self.db,"status",self.status)
                self.event(t,dict(phase=why,key="SYSTEM/SESSION",grade=2 if why!="STOPPED" else 0,
                                   text="观察已停止，没有行情保护",facts={}))
        finally:
            self.db.close()
            self.ended=True


def read_only(root,after=None,limit=80,at=None):
    path=(Path(root)/DBNAME).resolve()
    db=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)
    try:
        if db.execute("PRAGMA application_id").fetchone()[0]!=MARKER:
            raise ValueError("not a monitoring database")
        db.execute("BEGIN")
        if after is not None:
            if not (0<=after<2**63 and 1<=limit<=500):
                raise ValueError("cursor or limit")
            rows=db.execute("SELECT seq,utc_ms,run,details FROM events WHERE seq>? ORDER BY seq LIMIT ?",
                            (after,limit)).fetchall()
            return dict(after=after,next=rows[-1][0] if rows else after,
              items=[dict(seq=n,utc=iso(t),run=run,**json.loads(d)) for n,t,run,d in rows],**FROZEN)
        result=metadata(db,"status")
        if not result:
            raise ValueError("no heartbeat")
        current=ms() if at is None else at
        result["age_ms"]=current-result["at"]
        valid=(0<=result["age_ms"]<TTLS and current<result["valid_until"])
        result["fresh"]=bool(valid and result["mode"]=="PUBLIC")
        result["effective"]=result["state"] if result["fresh"] else "UNAVAILABLE"
        result["details"]=metadata(db,"active",{})
        return result
    finally:
        db.close()
