"""Preselect every interval without looking at any intraday outcomes, then fetch just those bars."""
import argparse
import asyncio
from collections import defaultdict, Counter
from pathlib import Path
from .common import CAPTURE, read, save, START, END, DAY, HOUR, day, rates
from .collect_history import History, parse, now, utc, asset
from .rotation import load, signals, N, Scenario, POLICY, choose, Policy

STEP=HOUR//4
RULES=("rate1","rate7","rate28","basis1","mix7","safe28","safe7","basis7","BTC","ETH")
FEEDS=(("linear","mark"),("linear","trade"),("spot","trade"))


def schedule(daily,quotes,cfg=None):
    cfg=cfg or Scenario()
    tickets=[]
    for name in RULES:
        policy=POLICY[name]
        if policy.signal=="passive":
            policy=Policy(name,"passive",28)
        for i in range(0,N,policy.interval):
            t=START+i*DAY
            c=choose(policy,daily[i],None,cfg,quotes[t],N-i,set())
            term=min(i+policy.interval,N)
            tickets.append(dict(policy=name,idx=i,end=term,coin=c,
                                median_usdt=daily[i][c].volume if c else None))
    return tickets


def pages(tickets):
    """Combine nearby requested days. At most 10 calendar days (=960 candles) per page."""
    req=defaultdict(set)
    for row in tickets:
        c=row["coin"]
        if c:
            req[c].update(range(row["idx"],min(row["end"]+1,N)))
    for c in sorted(req,key=lambda v:(v in ("BTC","ETH"),v)):
        a=None
        last=None
        for i in sorted(req[c]):
            if a is None or i>=a+10:
                if a is not None:
                    yield c,a,last+1
                a=i
            last=i
        if a is not None:
            yield c,a,last+1


def name(c,i,j,cat,kind):
    return f"{asset(c)}_{i:04d}_{j:04d}_{cat}_{kind}.json.gz"


def setup(dest):
    m,info=load("Bybit","linear")
    ticket=schedule(signals(m),rates())
    plan=list(pages(ticket))
    print("calculated",len(plan),"sets",3*len(plan),"reads",len(set(x[0] for x in plan)),"assets")
    print("selected",Counter(x["policy"] for x in ticket if x["coin"]))
    dest.mkdir(parents=True,exist_ok=True)
    path=dest/"plan.json.gz"
    obj=dict(tickets=ticket,pages=[list(k) for k in plan])
    if path.is_file() and read(path)!=obj:
        raise ValueError("do not change the sample in place")
    if not path.exists():
        save(path,obj)


async def page(client,c,i,j,cat,kind):
    t,u=START+i*DAY,START+j*DAY
    if not (0<=i<j<=N and j-i<=10 and (cat,kind) in FEEDS):
        raise ValueError("invalid page")
    sym=asset(c)+"USDT"
    k="b_m" if kind=="mark" else "b_c"
    data,meta=await client.get(k,symbol=sym,category=cat,interval="15",start=t,end=u-1,limit=1000)
    rows=sorted(parse(cat,sym,kind,data))
    if len(rows)!=(len(set(r[0] for r in rows))) or any(not t<=r[0]<u or r[0]%STEP for r in rows):
        raise ValueError("invalid minute grid")
    return dict(venue="Bybit",category=cat,coin=c,kind=kind,ms=STEP,start=t,end=u,rows=rows,
                missing=(u-t)//STEP-len(rows),sources=[meta])


def time_off(t):
    # A low-impact schedule for historical REST work. End five minutes before every hour.
    within=t%HOUR
    return (5*60000-within)%HOUR if within>=55*60000 or within<5*60000 else 0


async def collect(dest, pace=6., quiet_hour=None,avoid_hourly=False):
    if not (2.8<=pace<=20) or quiet_hour is not None and not 0<=quiet_hour<=23:
        raise ValueError("invalid pacing or quiet period")
    plan=read(dest/"plan.json.gz")
    if plan["pages"]!=[list(t) for t in pages(plan["tickets"])] or len(plan["pages"])>2000:
        raise ValueError("plan integrity")
    client=History(pace)
    errors=[]
    missing=0
    sent=0
    for c,i,j in plan["pages"]:
        for cat,kind in FEEDS:
            p=dest/name(c,i,j,cat,kind)
            if p.is_file():
                continue
            # Keep the predeclared second funding window free for the clock observations.
            if quiet_hour is not None:
                target=END+quiet_hour*HOUR
                current=now()
                if target-15*60000<=current<target+20*60000:
                    print("quiet period",utc(current),flush=True)
                    await asyncio.sleep((target+20*60000-current)/1000)
            if avoid_hourly:
                delay=time_off(now())
                if delay:
                    print("resting around the hour",utc(now()),delay,flush=True)
                    await asyncio.sleep(delay/1000)
            try:
                d=await page(client,c,i,j,cat,kind)
                sent+=1
                save(p,d)
                missing+=d["missing"]
                if sent%100==1:
                    print(utc(now()),sent,len(plan["pages"])*3,c,i,j,"missing",missing,flush=True)
            except Exception as exc:
                errors.append(dict(file=p.name,t=now(),error=repr(exc)[:160]))
                print(errors[-1],flush=True)
                save(dest/("gaps-"+str(errors[0]["t"])+".json"),errors)
                if (len(errors)>=5 or client.client.stop_hosts or "Bybit 10006" in str(exc)
                    or isinstance(exc,ValueError) and "10016" not in str(exc)):
                    raise
    print("new",sent,"missing",missing,"errors",len(errors))
    if errors:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("operation",choices=("plan","collect"))
    cli.add_argument("dest",type=Path)
    cli.add_argument("--pace",type=float,default=6.)
    cli.add_argument("--quiet-hour",type=int)
    cli.add_argument('--avoid-hourly',action='store_true')
    a=cli.parse_args()
    if a.operation=="plan":
        setup(a.dest)
    else:
        asyncio.run(collect(a.dest,a.pace,a.quiet_hour,a.avoid_hourly))
