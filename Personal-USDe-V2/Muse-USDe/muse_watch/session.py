"""One bounded, foreground observation on the owner's VM. No daemon, restart, trading or delivery."""
from __future__ import annotations
import argparse
from contextlib import ExitStack
import asyncio
from dataclasses import dataclass,field
import json
import os
import re
from pathlib import Path
import signal
import sys
import time
from .config import BASE,CONFIG,code,dumps,iso,ms,reject_dup,load
from .journal import read_only
from .attention import describe
from .receipt import record,capture,SINK


FEEDS=("watch","survey","korea","depth","marks")
VENUES=("Bybit","OKX","Binance","Coinbase","Robinhood","Hyperliquid")
PRIVATE=("Bybit","OKX")
ACCOUNTS=VENUES+("Local",)
WEB=("Bybit","OKX","Binance")
MODULES=("muse_watch","muse_watch.depth","muse_watch.listing","muse_watch.account",
         "muse_watch.account_stream","muse_watch.binance_mark","muse_watch.binance_link",
         "muse_watch.scout","muse_watch.scout_link","muse_watch.basis")
# No passthrough of custom Python paths, proxies, auth values of other readers or external commands.
SYSTEM=("SYSTEMROOT","SystemRoot","WINDIR","COMSPEC","TEMP","TMP","TMPDIR","LANG","LC_ALL","TZ")
MASK=dict(paper_only=True,live=False,broker_submission=False,orders_allowed=False)
MAX_ROW=2**21


def emit(channel,kind,priority,**extra):
    try:
        focus=describe(channel,kind,extra.get("data",{}),ACCOUNTS)
    except (AttributeError,TypeError,ValueError,KeyError):
        # Do not lose an alert because a supplemental label cannot be derived.
        focus=dict(origin="UNKNOWN",tags=["LABEL_UNAVAILABLE"],clears_nothing=True,
                   liquidation_confirmed=False)
    event=record(dict(utc=iso(ms()),channel=channel,kind=kind,priority=priority,
                      focus=focus,**MASK,**extra))
    if event.get("receipt_gap") and kind=="FINISHED":
        event["exit_code"]=2
    print(dumps(event),flush=True)


@dataclass(frozen=True)
class Job:
    name:str
    module:str
    args:tuple
    owner:str=""
    live_for:int=0
    rounds:int=0
    survey_step:int=0

    def command(self):
        if self.module not in MODULES:
            raise ValueError("no route")
        return (sys.executable,"-E","-s","-X","utf8","-u","-m",self.module,*self.args)


def environment(owner,env=None):
    env=os.environ if env is None else env
    keys=list(SYSTEM)
    if owner:
        if owner not in (*VENUES,"Upbit"):
            raise ValueError("unknown owner")
        prefix="MUSE_"+owner.upper()+"_"
        fields={"OKX":("KEY","SECRET","PASSPHRASE"),"Hyperliquid":("ADDRESS",),
                "Coinbase":("KEY","SECRET","GLOBAL","PORTFOLIO")}.get(owner,("KEY","SECRET"))
        keys.extend(prefix+t for t in fields)
    return {k:env[k] for k in keys if k in env}


def parser():
    p=argparse.ArgumentParser(description="在当前私有终端合并有限时长的只读观察。输出不代替账户复核。")
    how=p.add_mutually_exclusive_group(required=True)
    how.add_argument("--demo",action="store_true",help="四个子模块的离线演练")
    how.add_argument("--plan",action="store_true",help="只列要观察的来源，不启动")
    how.add_argument("--observe",action="store_true",help="启动一次前台观察")
    p.add_argument("--split-basis",action="store_true",help="同时拆分线性期现报价中本地折价与合约升水")
    p.add_argument("--feeds",nargs="*",choices=FEEDS,default=["watch","survey"])
    p.add_argument("--scout",nargs="+",choices=PRIVATE,default=[],
                   help="另看 Bybit 或 OKX 的线性标记")
    p.add_argument("--scout-coins",help="默认 BTC,ETH,SOL，可选 ALL")
    p.add_argument("--accounts",nargs="+",choices=VENUES,default=[])
    p.add_argument("--mirror",type=Path,help="VM 上已有的标准化 JSON 快照")
    p.add_argument("--seconds",type=int,default=86400)
    p.add_argument("--root",type=Path,default=Path("local/day"))
    p.add_argument("--config",type=Path,default=CONFIG)
    p.add_argument("--news-coins",type=code,nargs="+",default=["BTC","ETH","SOL"])
    p.add_argument("--upbit-news",action="store_true")
    p.add_argument("--depth-coins",default="ALL")
    p.add_argument("--depth-face",type=int,default=100)
    p.add_argument("--record-id",help="仅用于本轮的新日志子目录，例如 day01。保留原数据库路径")
    p.add_argument("--receipt",action="store_true",help="新建本轮的本地摘要 receipt.jsonl，不含金额与币名")
    p.add_argument("--save-depth",action="store_true",help="仅新建公开盘口样本 depth.jsonl")
    p.add_argument("--survey-venues",choices=WEB,nargs="+",default=list(WEB))
    p.add_argument("--minutes",type=int,default=15)
    p.add_argument("--binance-pm",action="store_true")
    p.add_argument("--poll-only",action="store_true")
    p.add_argument("--details",action="store_true",help="仅在私有终端显示更多账户信息")
    return p


def plan(a):
    if a.record_id is not None:
        if not (a.receipt or a.save_depth) or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,47}",a.record_id):
            raise ValueError("use a new short log label with receipt or save-depth")
    if a.split_basis and (a.demo or "survey" not in a.feeds):
        raise ValueError("--split-basis requires survey in an observation or plan")
    if a.demo:
        if a.receipt or a.scout or a.scout_coins is not None or a.accounts or a.mirror or a.upbit_news or a.save_depth or a.details or a.binance_pm:
            raise ValueError("demo does not read accounts or create logs")
        return [Job("demo_"+name,"muse_watch."+name,("--demo",))
                for name in ("account","account_stream","listing","depth")]
    if not a.feeds and not a.scout and not a.accounts and not a.mirror:
        raise ValueError("no feeds or accounts selected")
    if not 30<=a.seconds<=86400 or not 5<=a.minutes<=60:
        raise ValueError("30–86400 seconds, survey 5–60 minutes")
    if a.scout_coins is not None and not a.scout:
        raise ValueError("select scout venue")
    if a.binance_pm and "Binance" not in a.accounts:
        raise ValueError("--binance-pm requires Binance account")
    if a.upbit_news and "korea" not in a.feeds:
        raise ValueError("--upbit-news requires korea")
    if (a.save_depth and "depth" not in a.feeds) or (a.details and not (a.accounts or a.mirror)):
        raise ValueError("selection incomplete")
    if any(len(set(x))!=len(x) for x in (a.feeds,a.accounts,a.scout,a.survey_venues,a.news_coins)):
        raise ValueError("duplicate observation source")
    if len(a.news_coins)>60:
        raise ValueError("at most 60 news symbols")
    jobs=[]
    seconds=("--seconds",str(a.seconds))
    root=("--root",str(a.root.resolve()))
    if "watch" in a.feeds:
        load(a.config)
        jobs.append(Job("watch","muse_watch",("watch",*root,"--config",str(a.config.resolve()),*seconds),
                        live_for=a.seconds))
    if "survey" in a.feeds:
        step=a.minutes*60
        rounds=(a.seconds+step-1)//step
        module="muse_watch.basis" if a.split_basis else "muse_watch"
        jobs.append(Job("survey",module,("survey",*root,"--rounds",str(rounds),
                        "--minutes",str(a.minutes),"--venues",*a.survey_venues),
                        rounds=rounds,survey_step=step))
    if "korea" in a.feeds:
        extra=("--upbit-news",) if a.upbit_news else ()
        jobs.append(Job("korea","muse_watch.listing",
                        ("--public",*extra,*seconds,"--focus",*a.news_coins),
                        "Upbit" if a.upbit_news else "",a.seconds))
    if "depth" in a.feeds:
        from .depth import coins,Assumptions
        coins(a.depth_coins)
        Assumptions(a.depth_face,5.,65.,None)
        jobs.append(Job("depth","muse_watch.depth",
                   ("--coins",a.depth_coins,"--face",str(a.depth_face),*seconds),live_for=a.seconds))
    paired="marks" in a.feeds and "Binance" in a.accounts
    if "marks" in a.feeds:
        extra=("--relay",) if paired else ()
        jobs.append(Job("marks","muse_watch.binance_mark",("--public",*seconds,*extra),
                        live_for=a.seconds))
    if a.scout:
        from .scout import select,DEFAULT
        choice=a.scout_coins if a.scout_coins is not None else DEFAULT
        select(choice)
        for venue in a.scout:
            extra=("--relay",) if venue in a.accounts else ()
            jobs.append(Job("scout_"+venue,"muse_watch.scout",
                          ("--venue",venue,"--coins",choice,*seconds,*extra),live_for=a.seconds))
    for venue in a.accounts:
        stream=venue in PRIVATE and not a.poll_only
        mod="muse_watch.account_stream" if stream else "muse_watch.account"
        extra=("--details",) if a.details else ()
        if stream and venue=="Bybit" and "watch" in a.feeds:
            extra+=("--public-root",str(a.root.resolve()))
        if venue in a.scout:
            mod="muse_watch.scout_link"
            if not stream:
                extra+=("--poll-only",)
        if venue=="Binance" and a.binance_pm:
            extra+=("--binance-pm",)
        if venue=="Binance" and paired:
            jobs.append(Job(venue,"muse_watch.binance_link",("--observe",*seconds,*extra),venue,a.seconds))
        else:
            jobs.append(Job(venue,mod,("--venues",venue,*seconds,*extra),venue,a.seconds))
    if a.mirror:
        # The CLI accepts only a caller-selected local JSON snapshot, never remote URLs.
        if a.mirror.suffix.lower()!=".json" or a.mirror.drive.startswith(("\\\\","//")):
            raise ValueError("local normalized JSON only")
        extra=("--details",) if a.details else ()
        jobs.append(Job("Local","muse_watch.account",("--mirror",str(a.mirror.resolve()),
                        *seconds,*extra),live_for=a.seconds))
    return jobs


def decode(line):
    if not line or len(line)>MAX_ROW:
        raise ValueError("missing line")
    item=json.loads(line.decode("utf-8"),object_pairs_hook=reject_dup)
    if not isinstance(item,dict) or not item:
        raise ValueError("unknown row")
    if any(k in item and item[k] is not v for k,v in MASK.items()):
        raise ValueError("scope mismatch")
    dumps(item)  # Reject non-finite fields.
    return item

def pack_depth(x):
    if x.get("phase")!="SAMPLE":
        return x
    rows=x["observations"]
    return dict(phase=x["phase"],utc=x["utc"],state=x["state"],review=x["review"],
                unverified={r["coin"]:r["issues"] for r in rows if r["stage"]=="UNVERIFIED"},
                candidates=[{k:r.get(k) for k in ("coin","stage","entry_fx_bp","round_fx_bp",
                        "flat_fx_scenario_bp","estimated_rate","unhedged_cost_at_risk","issues")}
                            for r in rows if r["coin"] in x["review"]],account_linked=False)


@dataclass
class Health:
    job:Job
    opened:float
    rows:int=0
    gap_rows:int=0
    urgent_rows:int=0
    last:float=0.
    good:dict=field(default_factory=dict)
    stale:set=field(default_factory=set)
    ever_stale:set=field(default_factory=set)
    failed:str|None=None
    run:str|None=None
    stop_report:bool=False
    agenda:int=0
    status:str="STARTING"
    exit_code:int|None=None

    def limits(self):
        if self.job.name in ACCOUNTS:
            return {"SNAPSHOT":60}
        if self.job.name=="watch":
            return {"JOURNAL":20}
        if self.job.name=="marks" or self.job.name.startswith("scout_"):
            return {"MARKS":30}
        if self.job.name=="korea":
            return {"BithumbNotices":60,"Bithumb":221,"Upbit":221} | (
                   {"UpbitAnnouncements":50} if self.job.owner else {})
        if self.job.name=="depth":
            return {"DEPTH":32}
        if self.job.name=="survey":
            return {"SURVEY":self.job.survey_step+90 if self.agenda else 120}
        return {}

    def tick(self,t):
        fresh={key for key,limit in self.limits().items() if t-self.good.get(key,self.opened)>limit}
        new=fresh-self.stale
        back=self.stale-fresh
        self.stale=fresh
        self.ever_stale.update(new)
        return sorted(new),sorted(back)

    def handle(self,item,t):
        j=self.job
        name=j.name
        self.rows+=1
        self.last=t
        phase=item.get("phase")
        state=item.get("state")
        rank=item.get("priority",item.get("grade",0))
        if type(rank) is not int or rank not in range(4):
            raise ValueError("priority")
        gap=state in ("DATA_GAP","GAP","UNAVAILABLE") or bool(item.get("gaps"))
        if name=="demo_account_stream" and item.get("source")=="SIMULATED":
            for event in item.get("messages",()):
                value=event["priority"]
                if type(value) is not int or value not in range(4):
                    raise ValueError("demo notice priority")
                rank=max(rank,value)
        if state=="URGENT":
            rank=3
        if name in ACCOUNTS:
            if item.get("venue",name)!=name:
                raise ValueError("wrong reader")
            if (not gap and state in ("OBSERVATION","URGENT","REVIEW") and
                    ((name=="Local" and item.get("source")=="LOCAL") or
                     (name!="Local" and item.get("account_observed") is True and
                      item.get("source") in ("GET","PUBLIC_ADDRESS")))
                    and (j.module.endswith(".account") or phase=="SNAPSHOT")):
                self.good["SNAPSHOT"]=t
            if item.get("had_gap"):
                gap=True
        elif name=="watch":
            if phase=="BEGIN":
                self.run=item["run"]
                if not self.run:
                    raise ValueError("missing journal id")
            if "shutdown_clean" in item:
                self.stop_report=phase=="STOPPED" and item["shutdown_clean"] is True
                gap=bool(gap or item.get("gap_after_warmup"))
        elif name=="depth":
            if phase=="SAMPLE":
                self.good["DEPTH"]=t
                if item["review"]:
                    rank=max(2,rank)
                gap=bool(gap or item["state"].get("UNVERIFIED"))
                item=pack_depth(item)
            elif phase=="END":
                self.stop_report=item["shutdown_clean"] is True and not item.get("failure")
        elif name=="marks" or name.startswith("scout_"):
            if ((name=="marks" and item.get("source")!="BINANCE_MARK") or
                  (name!="marks" and (item.get("source")!="SCOUT" or name!="scout_"+str(item.get("venue"))))):
                raise ValueError("unexpected origin")
            if phase=="SAMPLE" and item.get("current",0)>0:
                self.good["MARKS"]=t
                gap=bool(item.get("stale"))
            if phase in ("MISSING_UPDATES","GAP"):
                gap=True
            if phase=="END":
                self.stop_report=item.get("shutdown_clean") is True
                item={k:v for k,v in item.items() if k!="by_symbol"}
                gap=not item.get("selected_stream_check",False)
        elif name=="korea":
            if state=="SAMPLE_FINISHED":
                self.stop_report=True
            elif not gap:
                if item["source"] not in self.limits():
                    raise ValueError("unplanned news source")
                self.good[item["source"]]=t
        elif name=="survey":
            if item["round"]!=self.agenda+1:
                raise ValueError("round gap")
            self.agenda=item["round"]
            self.good["SURVEY"]=t
            if not item["sources"] or any(r["status"]!="PUBLIC_SAMPLE" for r in item["sources"].values()):
                gap=True
        if gap:
            self.gap_rows+=1
            rank=max(rank,3 if name in ACCOUNTS else 2)
        if rank==3:
            self.urgent_rows+=1
        self.status=(state if isinstance(state,str) else phase) or "RECEIVED"
        return rank,item

    def end(self,t,rc):
        self.exit_code=rc
        if self.failed is None:
            if rc!=0:
                self.failed="NONZERO"
            elif not self.rows:
                self.failed="NO_OBSERVATIONS"
            elif self.job.live_for and t-self.opened<self.job.live_for-2:
                self.failed="EARLY_STOP"
            elif (self.job.name in ("korea","depth","watch","marks") or
                  self.job.name.startswith("scout_")) and not self.stop_report:
                self.failed="NO_CLEAN_END"
            elif self.agenda!=self.job.rounds:
                self.failed="INCOMPLETE_SURVEY"
            elif set(self.limits())-self.good.keys():
                self.failed="UNOBSERVED_CHANNEL"
        self.status="ENDED"

    def snapshot(self,t):
        return dict(rows=self.rows,status=self.status,last_age_s=round(t-self.last,1) if self.rows else None,
                    evidence_age_s={k:round(t-x,1) for k,x in self.good.items()},
                    stale=sorted(self.stale),ever_stale=sorted(self.ever_stale),
                    gap_rows=self.gap_rows,urgent_rows=self.urgent_rows,reason=self.failed,
                    exit_code=self.exit_code)


def proof(path,run):
    row=read_only(path)
    if row.get("run")!=run or not row["fresh"]:
        return None
    return dict(age=row["age_ms"]/1000.,state=row["effective"],priority=row.get("peak_unresolved",0),
                gaps=row.get("current_gaps",[]))


async def end_child(child):
    if child is None or child.returncode is not None:
        return
    # Only this session's own direct child. None of the supported readers spawn other processes.
    for delay,stop in ((3,child.terminate),(4,child.kill)):
        try:
            stop()
        except ProcessLookupError:
            pass
        try:
            async with asyncio.timeout(delay):
                await child.wait()
            return
        except TimeoutError:
            if child.returncode is not None:
                return
    raise RuntimeError("child termination unconfirmed")

def link_report(link):
    if link is not None:
        data=link.update(ms())
        if data:
            emit(link.venue+"_vs_mark","LOCAL_COMPARISON",data["priority"],data=data)


def route_internal(h,row,link):
    if link is not None:
        if h.job.name==link.venue:
            if row.get("phase")=="SNAPSHOT":
                link.account(row,ms())
                link_report(link)
            elif row.get("source")=="ACCOUNT_CHANNEL" and row.get("pending_recheck"):
                link.pending=True
                link_report(link)
        elif h.job.name==link.channel and row.get("phase")=="BEGIN":
            link.directory(row)
    if "mark_ref" in row:
        raise ValueError("unintended reference")
    if row.get("phase")=="PUBLIC_MARKS":
        if link is None or h.job.name!=link.channel:
            raise ValueError("unexpected internal relay")
        link.feed(row,ms())
        link_report(link)
        return True
    return False


async def run_one(h,root,depth_file=None,link=None):
    job=h.job
    child=None
    rc=None
    try:
        child=await asyncio.create_subprocess_exec(*job.command(),cwd=BASE,
             env=environment(job.owner),stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.PIPE,
             stderr=asyncio.subprocess.DEVNULL,limit=MAX_ROW)
        emit(job.name,"START",0,mode=job.module)
        budget=job.live_for+70 if job.live_for else (
                    max(0,job.rounds-1)*job.survey_step+150 if job.rounds else 35)
        async with asyncio.timeout(budget):
            while raw:=await child.stdout.readline():
                row=decode(raw)
                if route_internal(h,row,link):
                    continue
                priority,data=h.handle(row,time.monotonic())
                if depth_file is not None and job.name=="depth":
                    depth_file.write(dumps(row)+"\n")
                    depth_file.flush()
                emit(job.name,"ROW",priority,data=data)
            rc=await child.wait()
    except TimeoutError:
        h.failed="TIME_LIMIT"
    except asyncio.CancelledError:
        h.failed="INTERRUPTED"
        raise
    except Exception as exc:
        # Do not mirror arbitrary child stderr, environment, API packets or exception text.
        h.failed="READER_"+type(exc).__name__
    finally:
        try:
            await end_child(child)
        except Exception:
            h.failed="STOP_UNCONFIRMED"
        h.end(time.monotonic(),rc if rc is not None else getattr(child,"returncode",None))
        emit(job.name,"ENDED",3 if h.failed else 2 if h.ever_stale or h.gap_rows else 0,
             result=h.snapshot(time.monotonic()))


async def heartbeat(observers,root,done,links=None):
    clock=time.monotonic
    last=0.
    while not done.is_set():
        for link in (links or {}).values():
            if any(observers[x].status!="ENDED" for x in (link.channel,link.venue)):
                link_report(link)
        main=observers.get("watch")
        if main and main.status!="ENDED" and main.run:
            try:
                current=await asyncio.to_thread(proof,root,main.run)
            except Exception:
                current=None
            if current and main.status!="ENDED":
                main.good["JOURNAL"]=clock()-current["age"]
        now=clock()
        risk=0
        for key,h in observers.items():
            if h.status=="ENDED":
                if h.failed:
                    risk=3
                continue
            stale,back=h.tick(now)
            if stale:
                emit(key,"STALE",3,missing=stale)
            if back:
                emit(key,"RECEIVING_AGAIN",1,receiving=back,account_cleared=False)
            if h.stale:
                risk=3
        if now-last>=15.:
            emit("session","HEARTBEAT",risk,lanes={k:h.snapshot(now) for k,h in observers.items()},
                 transport_only=True)
            last=now
        try:
            async with asyncio.timeout(4.):
                await done.wait()
        except TimeoutError:
            pass


async def monitor(jobs,root,demo,depth_file=None):
    t=time.monotonic()
    states={j.name:Health(j,t) for j in jobs}
    if len(states)!=len(jobs):
        raise ValueError("duplicate lane")
    from .binance_link import Comparison
    links={}
    by_job={}
    for venue in ("Binance",*PRIVATE):
        channel="marks" if venue=="Binance" else "scout_"+venue
        if {venue,channel}<=states.keys():
            links[venue]=by_job[channel]=by_job[venue]=Comparison(venue)
    done=asyncio.Event()
    group=asyncio.current_task()
    loop=asyncio.get_running_loop()
    signals=[]
    if os.name=="posix":
        for sig in (signal.SIGTERM,signal.SIGHUP):
            try:
                loop.add_signal_handler(sig,group.cancel)
                signals.append(sig)
            except (NotImplementedError,RuntimeError):
                pass
    try:
        emit("session","DEMO" if demo else "START",0,channels=list(states),
                  accounts=[j.name for j in jobs if j.name in ACCOUNTS],
                  private_output=any(j.owner or j.name=="Local" for j in jobs),delivery=False)
        async with asyncio.TaskGroup() as tg:
            beat=tg.create_task(heartbeat(states,root,done,links))
            children=[tg.create_task(run_one(h,root,depth_file,by_job.get(h.job.name))) for h in states.values()]
            try:
                await asyncio.gather(*children)
            finally:
                done.set()
            await beat
    finally:
        for s in signals:
            loop.remove_signal_handler(s)
    now=time.monotonic()
    failed=any(h.failed or h.ever_stale or (h.gap_rows and not demo) for h in states.values())
    reviews={k:dict(gap_rows=v.gaps,urgent_rows=v.escalations) for k,v in links.items()}
    sink=SINK.get()
    failed=bool(failed or any(link.gaps for link in links.values()) or sink and sink.error)
    emit("session","FINISHED",2 if failed else 0,binance_link=reviews.get("Binance"),
         comparisons=reviews,
         lanes={k:h.snapshot(now) for k,h in states.items()},seconds=round(now-t,3),
         demo=demo,running=False,exit_code=2 if failed else 0,coverage_proven=False)
    return 2 if failed or sink and sink.error else 0


def main(argv=None):
    p=parser()
    a=p.parse_args(argv)
    try:
        jobs=plan(a)
        if a.plan:
            emit("session","PLAN",0,started=False,
                 lanes=[dict(name=j.name,reader=j.module,seconds=j.live_for,rounds=j.rounds,
                           minutes=j.survey_step//60,needs_vm_config=bool(j.owner or j.name=="Local")) for j in jobs],
                 depth_file=bool(a.save_depth),receipt_file=bool(a.receipt),private_details=bool(a.details))
            return 0
        if a.save_depth or a.receipt:
            a.root.mkdir(parents=True,exist_ok=True)
            log=a.root
            if a.record_id is not None:
                log=a.root/("run-"+a.record_id)
                log.mkdir(mode=0o700,exist_ok=False)
            with ExitStack() as stack:
                if a.receipt:
                    stack.enter_context(capture(log/"receipt.jsonl"))
                f=None
                if a.save_depth:
                    f=stack.enter_context((log/"depth.jsonl").open("x",encoding="utf-8",newline="\n"))
                return asyncio.run(monitor(jobs,a.root,a.demo,f))
        return asyncio.run(monitor(jobs,a.root,a.demo))
    except (KeyboardInterrupt,asyncio.CancelledError):
        emit("session","INTERRUPTED",3,running=False)
        return 130
    except Exception as exc:
        emit("session","FAILED",3,reason=type(exc).__name__,running=False)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
