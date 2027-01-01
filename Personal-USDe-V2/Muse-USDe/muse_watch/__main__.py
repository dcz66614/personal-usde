"""Usage: python -m muse_watch --help. Default actions never contact an account."""
from __future__ import annotations
import argparse
import asyncio
from collections import Counter
import importlib.metadata
from pathlib import Path
import sqlite3
import sys
import json
from .config import BASE, CONFIG, VERSION, FROZEN, ms, iso, dumps, load
from .engine import Report
from .journal import DBNAME, MARKER, read_only, update

DEFAULT=BASE/"local-observations"


def demo():
    """Canned event transitions, no network, database or system clock required."""
    when=1704067200000
    active={}
    rows=[]
    for seconds,state in ((0,2),(1,2),(2,3),(3,None),(6,0),(11,0),(16,0)):
        t=when+seconds*1000
        r=Report(t)
        if state is not None:
            r.verified("demo",t)
        if state:
            r.add("demo","PAPER_MARGIN",state,"虚构的压力事件",remaining=.1 if state==2 else -.1)
        for item in update(active,r):
            rows.append(dict(phase=item["phase"],at=iso(t),key=item["key"],grade=item["grade"]))
    if active or [x["phase"] for x in rows]!=["OPEN","ESCALATE","CLEARED_SIGNAL"]:
        raise RuntimeError("unexpected incident lifecycle")
    return dict(mode="SYNTHETIC_SELF_CHECK",output=rows,**FROZEN)


def audit(root,hours=24,at=None):
    if not 0<hours<=168:
        raise ValueError("expected 1 to 168 hours")
    t=ms() if at is None else at
    cutoff=t-int(3600000*hours)
    path=(Path(root)/DBNAME).resolve()
    db=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)
    try:
        if db.execute("PRAGMA application_id").fetchone()[0]!=MARKER:
            raise ValueError("wrong database")
        db.execute("BEGIN")
        states=Counter()
        rows=[]
        seen=Counter()
        history={}
        for minute,stamp,raw in db.execute(
               "SELECT minute,utc_ms,details FROM minutes WHERE utc_ms>=? AND utc_ms<=? ORDER BY minute",
               (cutoff,t)):
            payload=json.loads(raw)
            rows.append(stamp)
            states[payload["health"]]+=1
            for q in payload["quotes"]:
                symbol=q["symbol"]
                seen[symbol]+=1
                if "edge" in q:
                    z=history.setdefault(symbol,dict(n=0,max_abs_basis=0.,max_cross_bp=0.,
                                                       negative_displayed=0,contract=symbol))
                    z["n"]+=1
                    z["max_abs_basis"]=max(z["max_abs_basis"],abs(q["edge"]))
                    z["max_cross_bp"]=max(z["max_cross_bp"],q["cross_bp"])
                    z["negative_displayed"]+=int(q["estimate"]<0)
        evt=Counter()
        top=Counter()
        for raw, in db.execute("SELECT details FROM events WHERE utc_ms>=? AND utc_ms<=?",(cutoff,t)):
            x=json.loads(raw)
            evt[x["phase"]]+=1
            if x["phase"] in ("OPEN","ESCALATE"):
                top[x["key"]]+=1
        return dict(hours=hours,samples=len(rows),first=iso(min(rows)) if rows else None,
                 last=iso(max(rows)) if rows else None,within_max_gap_s=max(
                 ((b-a)/1000 for a,b in zip(rows,rows[1:])),default=None),
                 states=dict(states),headlines=top.most_common(20),event_counts=dict(evt),
                 observations=dict(seen),snapshot_metrics=list(history.values()),
                 caveat="Minute samples only. No inferred continuous protection or executed funding.",
                 **FROZEN)
    finally:
        db.close()


def main(argv=None):
    p=argparse.ArgumentParser(prog="python -m muse_watch",description="Muse · 永续风险观察，禁止下单",
        epilog="账户核对独立运行，见 python -m muse_watch.account --help")
    sub=p.add_subparsers(dest="action",required=True)
    sub.add_parser("demo",help="离线模拟告警和恢复")
    for cmd in ("doctor","watch","status","events","audit","survey","history","brief"):
        s=sub.add_parser(cmd)
        if cmd in ("doctor","watch"):
            s.add_argument("--config",type=Path,default=CONFIG)
        if cmd!="doctor":
            s.add_argument("--root",type=Path,default=DEFAULT,help="专用本地状态目录")
        if cmd=="events":
            s.add_argument("--after",type=int,default=0,help="上一次成功处理的事件编号")
            s.add_argument("--limit",type=int,default=80)
        if cmd=="survey":
            s.add_argument("--venues",nargs="+",choices=["Bybit","OKX","Binance"],default=["Bybit","OKX","Binance"])
            s.add_argument("--rounds",type=int,default=1)
            s.add_argument("--minutes",type=int,default=15)
        if cmd=="history":
            s.add_argument("--face",type=float,default=100.)
            s.add_argument("--cost-bp",type=float,default=72.)
        if cmd in ("audit","history"):
            s.add_argument("--hours",type=int,default=24)
        if cmd=="watch":
            s.add_argument("--seconds",type=int,default=86400,help="前台运行时长，10 至 604800 秒")
            s.add_argument("--quiet",action="store_true",help="终端只输出心跳，事件仍保存在本地")
            s.add_argument("--no-news",action="store_true",help="不查公告，保留缺失标记")
    a=p.parse_args(argv)
    try:
        rc=0
        if a.action=="demo":
            result=demo()
        elif a.action in ("watch","doctor"):
            cfg=load(a.config)
            try:
                version=importlib.metadata.version("websockets")
            except importlib.metadata.PackageNotFoundError:
                version=None
            supported=sys.version_info>=(3,11) and version=="17.4"
            if a.action=="doctor":
                result=dict(release=VERSION,ready=supported,websockets=version,
                            python=sys.version.split()[0],symbols=len(cfg.coins),paper_examples=len(cfg.paper),
                            channels={k:len(cfg.topics(k)) for k in cfg.sources},**FROZEN)
                rc=0 if supported else 2
            else:
                from .stream import observe
                if not supported:
                    raise ValueError("use Python 3.11+ with the packaged requirements")
                return asyncio.run(observe(cfg,a.root,a.seconds,not a.no_news,a.quiet))
        elif a.action=="brief":
            from .brief import brief
            result=brief(a.root)
            rc=0 if result["stage"] not in ("UNAVAILABLE","DATA_GAP") else 2
        elif a.action=="survey":
            from .survey import survey
            return survey(a.root,a.venues,a.rounds,a.minutes)
        elif a.action=="history":
            from .survey import history
            result=history(a.root,a.hours,a.face,a.cost_bp)
            rc=0 if result["sampling_recent"] and all(r["status"]=="PUBLIC_SAMPLE"
                                  for r in result["latest_status"].values()) else 2
        elif a.action=="audit":
            result=audit(a.root,a.hours)
        elif a.action=="events":
            result=read_only(a.root,a.after,a.limit)
        else:
            result=read_only(a.root)
            rc=0 if result["fresh"] and result["effective"] in ("OBSERVING","REVIEW") else 2
        print(dumps(result))
        return rc
    except KeyboardInterrupt:
        return 130
    except (OSError,ValueError,RuntimeError,TypeError,ImportError,KeyError,sqlite3.Error) as exc:
        print(dumps(dict(state="UNAVAILABLE",error=type(exc).__name__,**FROZEN)),file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
