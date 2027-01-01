"""Post-diagnostic 15-minute paired exits on causal calendar tickets.

Signals and symbol sets are fixed by collect_quarterhour before intraday tape acquisition.
Independent tickets pay a round trip each time, even when the next name is unchanged.
"""
from collections import defaultdict, Counter
from dataclasses import dataclass, replace
from pathlib import Path
import argparse
from .collect_quarterhour import STEP, FEEDS, RULES, name, schedule, pages
from .common import (CAPTURE,START,END,DAY,read,day,utc,metrics,avg,
                     rates,accrue,ann,export_csv,artifact,ratio)
from .rotation import Scenario, load, signals, N
from .panel import aggregate
from .macro import fund_series


@dataclass(frozen=True,slots=True)
class Rule:
    alarm:str="rise30"
    lag:int=1
    margin:float=1.55
    slip:float=.0005
    idle:bool=True
    positive_credit:bool=False
    surprise:float=0.

    def __post_init__(self):
        if self.alarm not in ("none","rise10","rise30","distance20","pace","combined"):
            raise ValueError("unknown defense")
        if (self.lag not in (0,1,4,16) or not .1<=self.margin<=5. or
            not 0<=self.slip<=.01 or not 0<=self.surprise<=5):
            raise ValueError("guard configuration")

    @property
    def label(self):
        return (self.alarm+f"_{self.lag*15}m_margin{self.margin:g}_slip{self.slip*1e4:g}"+
                ("_idle" if self.idle else "_flat")+("_credit" if self.positive_credit else "")+
                (f"_shock{self.surprise:g}" if self.surprise else ""))

    @property
    def group(self):
        return self.margin,self.slip,self.positive_credit,self.surprise


BASE=Rule()
NONE=Rule("none",0)


def variants():
    specs=[NONE]
    for alarm in ("rise10","rise30","distance20","pace","combined"):
        for lag in (0,1,4,16):
            specs.append(Rule(alarm,lag))
    for r in (NONE,BASE,Rule("rise10"),Rule("combined")):
        for m in (.5,1.,3.15):
            specs.append(replace(r,margin=m))
        specs.extend([replace(r,slip=.002),replace(r,idle=False),replace(r,positive_credit=True)])
    if len({x.label for x in specs})!=len(specs):
        raise ValueError("duplicate rules")
    return specs


@dataclass(frozen=True,slots=True)
class Print:
    time:int
    spot:float
    fut:float
    mark:float
    high:float
    mark_close:float
    spot_close:float
    fut_close:float
    funding:float
    thin:bool


def tape(coin,windows,dest):
    """Load one name at a time. Unused gaps remain unfilled."""
    bars={}
    rates0=dict(fund_series(coin))
    if any(t%STEP for t in rates0):
        raise ValueError("funding not on an observable open")
    counts=[]
    for a,b in windows:
        t,u=START+a*DAY,START+b*DAY
        series=[]
        obs=dict(coin=coin,start=day(t),end=day(u),planned=(u-t)//STEP)
        for cat,k in FEEDS:
            src=read(dest/name(coin,a,b,cat,k))
            if ((src["start"],src["end"],src["category"],src["kind"],src["coin"],src["ms"])!=
                (t,u,cat,k,coin,STEP)):
                raise ValueError("wrong selection page")
            data={x[0]:tuple(map(float,x[1:])) for x in src["rows"]}
            if (len(data)!=len(src["rows"]) or len(data)+src["missing"]!=obs["planned"] or
                any(not t<=i<u or i%STEP or not 0<r[2]<=min(r[0],r[3])<=max(r[0],r[3])<=r[1]
                    for i,r in data.items())):
                raise ValueError("inconsistent candles")
            obs[cat+"_"+k]=len(data)
            series.append(data)
        mark,perp,spot=series
        for i in sorted(mark.keys() & perp.keys() & spot.keys()):
            m,f,s=mark[i],perp[i],spot[i]
            if i in bars:
                raise ValueError("overlapping pages")
            bars[i]=Print(i,s[0],f[0],m[0],m[1],m[3],s[3],f[3],rates0.get(i,0.),
                          s[4]<=0 or f[1]==f[2])
        obs["matched"]=len(mark.keys() & perp.keys() & spot.keys())
        counts.append(obs)
    return bars,rates0,counts


def interval(series,funding,t,u):
    outside=u==END
    times=range(t,u+(0 if outside else STEP),STEP)
    ticks=[]
    for stamp in times:
        row=series.get(stamp)
        if row is None:
            return None,"DATA_GAP"
        ticks.append(row)
    if not ticks or ticks[0].thin:
        return None,"ENTRY_PRINT_UNCERTAIN"
    # Each interval ends exactly at a UTC opening. The final archival day ends at close.
    if not outside and u not in funding:
        return None,"BOUNDARY_RATE_MISSING"
    for v in range(t,u,DAY):
        ev=[q for q in range(v,v+DAY,STEP) if q in funding]
        if (len(ev)<3 or ev[0]!=v or v+DAY-ev[-1]>8*3600000 or
                any(y-x>8*3600000 for x,y in zip(ev,ev[1:]))):
            return None,"FUNDING_CALENDAR_GAP"
    if outside:
        v=ticks[-1]
        ticks.append(Print(u,v.spot_close,v.fut_close,v.mark_close,v.mark_close,v.mark_close,
                           v.spot_close,v.fut_close,0.,v.thin))
    return ticks,"OK"


def trace(ticks,margin,slip,positive_credit=False,surprise=0.,mm=.05,ff=.00055):
    """Calendar expiry is an open after the funding timestamp. No funding on entry.
    Each high happens before that bar's closing alert. A single-candle jump can beat it.
    """
    entry=ticks[0].fut*(1-slip)
    income=debits=0.
    alerts={}
    cash=[]
    peak=[]
    worst=0.
    first=None
    phase=None
    crossing=None
    head=[]
    for j,b in enumerate(ticks):
        if j:
            income+=b.mark*b.funding
            debits+=min(b.mark*b.funding,0.)
        cash.append(income)
        credit=income if positive_credit else debits
        critical=(entry*(1+margin)+credit)/(1+mm+ff)
        head.append(critical)
        peak.append(max(worst,b.mark/entry))
        if b.mark>=critical and first is None:
            first,phase,crossing=j,"open",b.mark
        if j==len(ticks)-1:
            break
        high=b.high*(1+surprise)
        worst=max(worst,high/entry)
        if high>=critical and first is None:
            first,phase,crossing=j,"intrabar",high
        # The earliest alarm cannot cause a fill until a later open.
        prev=ticks[j-4].mark_close if j>=4 else ticks[0].mark
        pace=(b.mark_close/b.mark>=1.1 or b.mark_close/prev>=1.15 or
              abs(b.mark_close/b.spot_close-1)>.02 or abs(b.fut_close/b.mark_close-1)>.02)
        d=b.mark_close>=critical/1.20
        r=b.mark_close/entry>=1.30
        for key,yes in (("rise10",b.mark_close/entry>=1.10),("rise30",r),
                        ("distance20",d),("pace",pace),("combined",d or pace or r)):
            if yes:
                alerts.setdefault(key,j)
    return dict(alerts=alerts,first=first,phase=phase,crossing=crossing,cash=cash,peak=peak,
                threshold=head,entry=entry)


def outcome(ticks,path,rule,fs=.001,ff=.00055):
    last=len(ticks)-1
    signal=path["alerts"].get(rule.alarm)
    exit_idx=min(last,signal+1+rule.lag) if signal is not None else last
    b=ticks[exit_idx]
    first=path["first"]
    data=dict(decision_close=ticks[signal].time+STEP if signal is not None and signal+1<last else None,
              target=b.time,early=exit_idx<last,steps=exit_idx,max_mark=path["peak"][exit_idx],
              exit_thin=b.thin,alert_rule=rule.alarm,lag_bars=rule.lag,
              cutoff=path["threshold"][exit_idx]/path["entry"])
    if first is not None and (first<exit_idx or first==exit_idx and path["phase"]=="open"):
        return dict(data,state="FLOOR",failed_at=ticks[first].time,cause=path["phase"],
                    high=path["crossing"],exposure=ticks[first].time-ticks[0].time,
                    gap=path["crossing"]/path["threshold"][first]-1)
    # Exit open at the stressed bar is an ambiguous race. We refuse to claim a rescue.
    if first is not None and first==exit_idx and exit_idx<last:
        return dict(data,state="EXIT_RACE",failed_at=b.time,cause=path["phase"])
    if b.thin:
        return dict(data,state="EXIT_PRINT_UNCERTAIN",failed_at=b.time)
    si=ticks[0].spot*(1+rule.slip)
    fi=path["entry"]
    so=b.spot*(1-rule.slip)
    fo=b.fut*(1+rule.slip)
    basis=(so-si+fi-fo)/fi
    funding=path["cash"][exit_idx]/fi
    fees=((so+si)*fs+(fo+fi)*ff)/fi
    used=si*(1+fs)/fi+rule.margin+ff
    pnl=basis+funding-fees
    proceeds=(so*(1-fs)+fi-fo*(1+ff)+path["cash"][exit_idx])/fi+rule.margin
    if abs((proceeds-used)-pnl)>1e-9:
        raise ValueError("paired cash imbalance")
    return dict(data,state="COMPLETE",price_s=si,price_f=fi,end_spot=so,end_future=fo,
                basis=basis,fees=fees,funding=funding,net=pnl,used=used)


def sizing(v,ticket,capital):
    # Incomplete paths are tested at a hypothetical small notional and never ranked.
    if not v or v["state"]!="COMPLETE":
        return None
    face=min(capital*.9/v["used"],ticket["median_usdt"]*.001)
    return face if min(face,face*v["price_s"]/v["price_f"])>=10 else 0.


def portfolio(tickets,values,quotes,rule,name,capital=5000.,start=0,end=N):
    # Pre-existing calendar schedule is used. Do not import profits from prior slices.
    cash=capital
    high=cash
    max_draw=interest=gain_basis=all_fees=all_fund=active=paid=0.
    count=early=0
    failed=None
    cursor=START+start*DAY
    for k in tickets:
        a,b=k["idx"],k["end"]
        if k["policy"]!=name or a<start or b>end:
            continue
        t,u=START+a*DAY,START+b*DAY
        if t<cursor:
            raise ValueError("overlap")
        if rule.idle and t>cursor:
            increment=cash*accrue(quotes,cursor,t)
            interest+=increment
            cash+=increment
        free=cash
        earning=0.
        if k["coin"]:
            x=values[name,a,rule.label]
            face=sizing(x,k,cash)
            if face is None:
                failed=dict(name=k["coin"],time=utc(x.get("failed_at",t)),
                            state=x["state"],scheduled=day(t))
                break
            if face>0:
                used=face*x["used"]
                free=cash-used
                if free<-1e-7:
                    raise AssertionError("overdraw")
                count+=1
                paid+=face
                early+=x["early"]
                active+=(x["target"]-t)/DAY
                gain_basis+=face*x["basis"]
                all_fees+=face*x["fees"]
                all_fund+=face*x["funding"]
                closed=used+face*x["net"]
                if closed<=0:
                    raise ValueError("non-positive proceeds")
                cash+=face*x["net"]
                if rule.idle:
                    earning+=closed*accrue(quotes,x["target"],u)
        if rule.idle:
            earning+=free*accrue(quotes,t,u)
        interest+=earning
        cash+=earning
        high=max(high,cash)
        max_draw=min(max_draw,cash/high-1)
        cursor=u
    if not failed and rule.idle and cursor<START+end*DAY:
        added=cash*accrue(quotes,cursor,START+end*DAY)
        interest+=added
        cash+=added
    if not failed and abs(capital+gain_basis+all_fund-all_fees+interest-cash)>1e-6:
        raise AssertionError("inconsistent ticket equity")
    n=end-start
    state=failed["state"] if failed else "COMPLETE"
    b=accrue(quotes,START+start*DAY,START+end*DAY)
    row=dict(policy=name,setting=rule.label,first=day(START+start*DAY),last=day(START+end*DAY),
             alarm=rule.alarm,lag_minutes=rule.lag*15,margin=rule.margin,
             slip=rule.slip,idle=rule.idle,credit=rule.positive_credit,
             state=state,failure=failed,roundtrips=count,early_exits=early,capital=capital,
             benchmark=ann(1+b,n),exposure_days=active,face_sum=paid)
    for key,val in dict(cagr=ann(cash/capital,n),net_return=cash/capital-1,total=cash,
                        draw_at_rolls=max_draw,interest=interest,basis=gain_basis,
                        funding=all_fund,fees=all_fees).items():
        row[key]=None if failed else val
    return row


def summarize(tickets,values,rule,name):
    rows=[values[name,x["idx"],rule.label] for x in tickets if x["policy"]==name and x["coin"]]
    available=[x for x in rows if x["state"]=="COMPLETE"]
    base_rows=[values[name,k["idx"],NONE.label] for k in tickets if k["policy"]==name and k["coin"]]
    if rule.margin!=NONE.margin:
        base_r=replace(NONE,margin=rule.margin)
    else:
        base_r=replace(NONE,slip=rule.slip,positive_credit=rule.positive_credit,idle=rule.idle)
    if base_r!=NONE:
        base_rows=[values[name,k["idx"],base_r.label] for k in tickets if k["policy"]==name and k["coin"]]
    paired=[a["net"]-b["net"] for a,b in zip(rows,base_rows)
            if a["state"]==b["state"]=="COMPLETE" and a["early"]]
    return dict(tickets=len(rows),completed=len(available),counts=dict(Counter(r["state"] for r in rows)),
                floors=sum(r["state"]=="FLOOR" for r in rows),
                baseline_floors=sum(x["state"]=="FLOOR" for x in base_rows),
                avoided=sum(r["state"]=="COMPLETE" and b["state"]=="FLOOR" for r,b in zip(rows,base_rows)),
                early_despite_clean=sum(r.get("early",False) and b["state"]=="COMPLETE" for r,b in zip(rows,base_rows)),
                paired_other_change=metrics(paired),
                open_races=sum(r["state"]=="EXIT_RACE" for r in rows))


def evaluate(tickets,plan,rules,dest,partial=False):
    byname=defaultdict(list)
    requests=defaultdict(list)
    for row in tickets:
        if row["coin"]:
            requests[row["coin"]].append(row)
    for c,i,j in plan:
        byname[c].append((i,j))
    by_group=defaultdict(list)
    for r in rules:
        by_group[r.group].append(r)
    outputs={}
    coverage=[]
    for c,tasks in sorted(requests.items()):
        if partial and not all((dest/name(c,i,j,cat,k)).exists() for i,j in byname[c] for cat,k in FEEDS):
            continue
        bars,fund,stats=tape(c,byname[c],dest)
        coverage.extend(stats)
        for k in tasks:
            t=START+k["idx"]*DAY
            u=START+k["end"]*DAY
            ticks,state=interval(bars,fund,t,u)
            for conf,sub in by_group.items():
                path=trace(ticks,*conf) if ticks else None
                for r in sub:
                    z=outcome(ticks,path,r) if ticks else dict(state=state)
                    outputs[k["policy"],k["idx"],r.label]=z
    return outputs,coverage


def build(out,preview=False,check=True):
    root=CAPTURE/"m15"
    plan=read(root/"plan.json.gz")
    dates=plan["tickets"]
    quotes=rates()
    if check:
        markets,_=load("Bybit","linear")
        recompute=schedule(signals(markets),quotes)
        del markets
        if dates!=recompute or [list(row) for row in pages(recompute)]!=plan["pages"]:
            raise ValueError("reconstructed calendar differs")
    rules=variants()
    results,coverage=evaluate(dates,plan["pages"],rules,root,preview)
    if preview:
        return dict(keys=len(results),pages=len(coverage),
                    issues=dict(Counter(x["state"] for x in results.values())),example=next(iter(results.values()),None))
    trial=[]
    grid=[]
    for label in RULES:
        for spec in rules:
            row=portfolio(dates,results,quotes,spec,label)
            row.update(summarize(dates,results,spec,label))
            grid.append(row)
        for k in dates:
            if k["policy"]!=label or not k["coin"]:
                continue
            for rule in (NONE,BASE,Rule("rise10"),Rule("combined"),Rule("pace")):
                x=results[label,k["idx"],rule.label]
                record=dict(policy=label,coin=k["coin"],start=day(START+k["idx"]*DAY),
                            planned_end=day(START+k["end"]*DAY),name=rule.label)
                for key,v in x.items():
                    record[key]=utc(v) if v is not None and key in ("target","failed_at","decision_close") else v
                trial.append(record)
    export_csv(out/"m15_windows.csv",coverage)
    export_csv(out/"m15_trades.csv",trial)
    export_csv(out/"m15_summary.csv",grid)
    return artifact(out,"intraday",dict(markets=len(set(c[0] for c in plan["pages"])),
        windows=len(coverage),scheduled=len(dates),selected=sum(bool(k["coin"]) for k in dates),
        matched=sum(q["matched"] for q in coverage),missing=sum(q["planned"]-q["matched"] for q in coverage),
        scenarios=len(rules),grid=grid))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    cli.add_argument("--preview",action="store_true")
    args=cli.parse_args()
    result=build(args.out,args.preview,not args.preview)
    if args.preview:
        print(result)
    else:
        for r in result["grid"]:
            if r["setting"] in (BASE.label,NONE.label,Rule("rise10").label):
                print(r["policy"],r["alarm"],r["tickets"],r["counts"],r["early_despite_clean"],
                      round(r["cagr"]*100,3) if r["cagr"] is not None else r["failure"])
