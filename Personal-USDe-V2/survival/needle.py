"""Conditioned timing audit for the entire 2x daily-mark census, including disappeared spot legs."""
from __future__ import annotations
import argparse
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from .collect_needle import cohort,local,jobs,PATHS,MIN,HOST,path
from .common import DAY,CAPTURE,read,export_csv,artifact,day,utc,metrics,ratio

BARRIERS={"margin_100":(1+.97-.01)/(1+.05+.015),
          "two":2., "margin_155":(1+1.55*.97-.01)/(1+.05+.015),"five":5.}
TRIGGERS=("height","pace","joint","fast")
LAGS=(1,5,15)


@dataclass(frozen=True,slots=True)
class Bar:
    o:float
    h:float
    l:float
    c:float
    volume:float
    count:int


def archive(folder,s,t,k,full):
    file=local(folder,s,t,k)
    if not file.exists():
        return {},"ABSENT"
    record=read(file)
    if ((record["symbol"],record["day_ms"],record["k"])!=(s,t,k)
        or (full and not record["full"]) or record["archive"]["url"]!="https://"+HOST+path(s,t,k)):
        raise ValueError("identity")
    if record["status"]!="OK":
        if record["rows"] or record["status"] not in {"NO_CHECKSUM","NO_ARCHIVE"}:
            raise ValueError("unknown missing")
        return {},record["status"]
    check,name=record["checksum_text"].split()
    if (record["checksum"]["status"]!=200 or record["archive"]["status"]!=200
        or check.lower()!=record["archive"]["sha256"]
        or name.lstrip("*")!=path(s,t,k).split("/")[-1]):
        raise ValueError("checksum record mismatch")
    prior=-1
    out={}
    for tr,*points,n in record["rows"]:
        j=(tr-t)//MIN
        if j<=prior or not 0<=j<1440 or (tr-t)%MIN or len(points)!=5:
            raise ValueError("minute clock mismatch")
        prior=j
        b=Bar(*map(float,points),int(n))
        if not 0<b.l<=min(b.c,b.o)<=max(b.c,b.o)<=b.h or b.volume<0:
            raise ValueError("minute values")
        if full or j>=1380:
            out[j if full else j-1440]=b
    return out,"OK"


def load(folder,r):
    books={}
    meta={}
    for k in PATHS:
        win,tag=archive(folder,r["symbol"],r["at"],k,True)
        before,prior=archive(folder,r["symbol"],r["at"]-DAY,k,False)
        meta[k+"_status"]=tag
        meta[k+"_prev"]=prior
        meta[k+"_day_n"]=len(win)
        meta[k+"_past_n"]=len(before)
        books[k]=before|win
    return books,meta


def contiguous(b,start,end):
    return all(j in b for j in range(start,end))


def first(m,ref,target):
    return next((i for i in range(1440) if i in m and m[i].h/ref>=target-1.e-12),None)


def alerts(b,ref,until=1440):
    mark=b["mark"]
    out={k:[] for k in TRIGGERS}
    for j in range(until):
        if j not in mark:
            continue
        last=mark[j]
        if last.h>=1.5*ref-1.e-12*ref:
            out["height"].append(j)
        f=last.c/mark[j-5].c-1 if j-5 in mark else None
        h=last.c/mark[j-60].c-1 if j-60 in mark else None
        jump=last.h/mark[j-1].c-1 if j-1 in mark else None
        deviations=[abs(last.c/b[k][j].c-1) for k in ("spot","index")
                    if j in b[k] and (k=="index" or b[k][j].count>0)]
        gap=max(deviations,default=0.)
        quick=f is not None and f>=.03-1.e-12
        hour=h is not None and h>=.10-1.e-12
        if quick or hour:
            out["pace"].append(j)
        if sum((quick,hour,gap>=.01-1.e-12))>=2:
            out["joint"].append(j)
        if ((jump is not None and jump>=.10-1.e-12) or (f is not None and f>=.10-1.e-12)
                or gap>=.02-1.e-12):
            out["fast"].append(j)
    return out


def lead(series,hit):
    # Alert arrives after a complete minute. Same-minute high earns no advance detection.
    if not series or hit is None or series[0]>=hit:
        return None
    return hit-(series[0]+1)


def left(series,until,offset):
    return any(j+1+offset<=until for j in series)


def capacity(b,at):
    pair=(b["spot"],b["swap"])
    if not all(contiguous(rows,at-60,at) for rows in pair):
        return None
    return .001*min(sum(rows[j].volume for j in range(at-60,at)) for rows in pair)


def tradable(b,at):
    return all(at in b[k] and b[k][at].count>0 and b[k][at].volume>0 for k in ("spot","swap"))


def timing(b,ref,hit):
    m=b["mark"]
    v=m[hit]
    d=dict(when=hit,mark_open=v.o/ref,mark_high=v.h/ref,mark_close=v.c/ref,
           previous_close=m[hit-1].c/ref if hit-1 in m else None,
           turnover_capacity=capacity(b,hit),both_traded=tradable(b,hit))
    for k in ("index","spot","swap"):
        z=b[k].get(hit)
        if not z or k!="index" and z.count==0:
            continue
        d[k+"_high"]=z.h/ref
        d[k+"_close_gap"]=v.c/z.c-1
        # Conservative simultaneous lower bound. The actual simultaneous spot bid could be lower.
        d[k+"_peak_gap_floor"]=v.h/z.h-1
    for t in (1,5,15,60):
        d[f"after_{t}"]=m[hit+t].c/ref if hit+t in m else None
    return d


def latency(b,triggers,hit):
    out=[]
    for label,series in triggers.items():
        d=lead(series,hit)
        row=dict(rule=label,lead=d,first_closed=series[0]+1 if series else None,
                 same_bar_first=bool(series and series[0]==hit),any_before=d is not None,
                 prior_60=any(hit-61<=i<=hit-2 for i in series))
        for lag in LAGS:
            space=d is not None and d>=lag
            # The crossing bar is off limits, even at its open.
            exit_possible=space and d>lag
            row[f"room_{lag}"]=space
            row[f"strict_{lag}"]=exit_possible
            if exit_possible:
                at=series[0]+1+lag
                cap=capacity(b,at)
                row[f"prior_capacity_{lag}"]=cap
                row[f"both_printed_{lag}"]=tradable(b,at)
                if tradable(b,at):
                    row[f"exit_open_gap_{lag}"]=b["swap"][at].o/b["spot"][at].o-1
        out.append(row)
    return out


def inspect(folder,r):
    tag=dict(symbol=r["symbol"],event=r["event"],group=r["group"],session=day(r["at"]))
    if not r["eligible"]:
        return dict(tag,eligible=False,accepted=False,why="NO_DAY"),[],None
    b,meta=load(folder,r)
    ref=float(r["ref"])
    m=b["mark"]
    day_marks=[x for i,x in m.items() if i>=0]
    h=max((x.h for x in day_marks),default=None)
    df=list(map(float,r["daily"]))
    prior_ok=-1 in m and m[-1].c==ref
    ohlc=bool(day_marks and [day_marks[0].o,h,min(x.l for x in day_marks),day_marks[-1].c]==df)
    clock_ok=contiguous(m,0,1440)
    observed=h/ref if h else None
    cap=capacity(b,0)
    dual=tradable(b,-1) and tradable(b,0)
    d=dict(**tag,eligible=True,**meta,ref=ref,prior_ok=prior_ok,complete_clock=clock_ok,
        daily_equal=ohlc,max_mark=observed,initial_both=dual,initial_capacity=cap,
        sized=bool(dual and cap is not None and cap>=100))
    jumps=[(z.h/m[i-1].c-1,i) for i,z in m.items() if i>=0 and i-1 in m]
    if jumps:
        peak,i=max(jumps)
        d.update(largest_jump=peak,largest_jump_at=i,largest_jump_close=m[i].c/m[i-1].c-1)
    d["accepted"]=bool(prior_ok and ohlc and clock_ok and meta["mark_past_n"]==60)
    d["why"]=("NO_MARK" if not day_marks else "PREV" if not prior_ok or meta["mark_past_n"]!=60
              else "CLOCK" if not clock_ok else "DAILY" if not ohlc else "OK")
    return d,[],b


def process(folder,h,c):
    d,_,b=inspect(folder,h)
    ctrl,_,other=inspect(folder,c)
    extra=[]
    timing_rows=[]
    alerts_cases=[]
    if b is None:
        raise ValueError("hit with missing day")
    base=["symbol","event","group","session","sized","initial_both","accepted"]
    trg=alerts(b,d["ref"])
    base_control=alerts(other,ctrl["ref"]) if ctrl["accepted"] else None
    for label,ratio_ in BARRIERS.items():
        hit=first(b["mark"],d["ref"],ratio_)
        if hit is None:
            continue
        key={k:d[k] for k in base}
        key.update(barrier=label,multiple=ratio_)
        when=timing(b,d["ref"],hit)
        observations=latency(b,trg,hit)
        row=dict(**key,**when,utc=utc(h["at"]+hit*MIN),
                 first_150=first(b["mark"],d["ref"],1.5),
                 prefix_clean=bool(d["prior_ok"] and contiguous(b["mark"],-60,hit+1)),
                 same_minute=observations[0]["same_bar_first"],height_lead=observations[0]["lead"])
        timing_rows.append(row)
        for x in observations:
            matched=bool(d["accepted"] and ctrl["accepted"])
            r=x["rule"]
            alerts_cases.append(dict(**key,**x,when=hit,paired_day=matched,
                ctrl_any=left(base_control[r],hit,1) if matched else None,
                ctrl_60=(any(hit-61<=i<=hit-2 for i in base_control[r]) if matched else None)))
    for item,book in ((d,b),(ctrl,other)):
        if book is None:
            continue
        k=first(book["mark"],item["ref"],2)
        item["hit_2"]=k
        if k is not None:
            item["complete_to_2"]=item["prior_ok"] and contiguous(book["mark"],-60,k+1)
        for j in (-1,0,5,30):
            if "largest_jump_at" not in item:
                continue
            i=item["largest_jump_at"]+j
            if i not in book["mark"]:
                continue
            y=timing(book,item["ref"],i)
            extra.append(dict(symbol=item["symbol"],event=item["event"],group=item["group"],
                              session=item["session"],offset=j,**y))
    return (d,ctrl),timing_rows,alerts_cases,extra


def metric_block(a):
    n=len(a)
    after={}
    for t in (1,5,15,60):
        b=[r for r in a if r.get("after_"+str(t)) is not None]
        after[t]=dict(known=len(b),under=sum(r["after_"+str(t)]<r["multiple"] for r in b))
    return dict(n=n,coins=len({r["symbol"] for r in a}),same_minute=sum(r["same_minute"] for r in a),
                lead=metrics([r["height_lead"] for r in a]),initial_trade=sum(r["initial_both"] for r in a),
                dual_at_hit=sum(r["both_traded"] for r in a),post_close=after,
                remains_1=sum((r["height_lead"] or 0)>=1 for r in a),
                remains_5=sum((r["height_lead"] or 0)>=5 for r in a),
                remains_15=sum((r["height_lead"] or 0)>=15 for r in a),
                before_under_15=sum(r["previous_close"]<1.5 for r in a),
                close_under=sum(r["mark_close"]<r["multiple"] for r in a),
                spot_high=metrics([r.get("spot_high") for r in a]),
                index_high=metrics([r.get("index_high") for r in a]),
                mark_more_than_spot_high_5=sum(r.get("spot_peak_gap_floor",0)>=.05 for r in a),
                mark_more_than_index_high_5=sum(r.get("index_peak_gap_floor",0)>=.05 for r in a),
                lower_spot_bound=metrics([r.get("spot_peak_gap_floor") for r in a]),
                spot_at_close=metrics([r.get("spot_close_gap") for r in a]))


def alarm_block(rows):
    pairs=[r for r in rows if r["paired_day"]]
    row=dict(n=len(rows),lead=metrics([r["lead"] for r in rows]),
             recent=sum(r["prior_60"] for r in rows),paired=len(pairs),
             same_length_before=sum(r["room_1"] for r in pairs),
             matched_ctrl=sum(r["ctrl_any"] for r in pairs),
             matched_hit_60=sum(r["prior_60"] for r in pairs),
             matched_ctrl_60=sum(r["ctrl_60"] for r in pairs),
             recent_only_hit=sum(r["prior_60"] and not r["ctrl_60"] for r in pairs),
             recent_only_control=sum(r["ctrl_60"] and not r["prior_60"] for r in pairs))
    for z in LAGS:
        label=str(z)
        strict=[r for r in rows if r["strict_"+label]]
        ok=[r for r in strict if r["both_printed_"+label] and (r["prior_capacity_"+label] or 0)>=100]
        row["lag_"+label]=dict(minutes=z,room=sum(r["room_"+label] for r in rows),
                         strict=len(strict),volume_ok=len(ok),
                         open_gap=metrics([r["exit_open_gap_"+label] for r in ok]),
                         wide_1pct=sum(abs(r["exit_open_gap_"+label])>=.01 for r in ok))
    return row


def summary(days,timing_rows,calls):
    hist=[]
    tabs=[]
    rates=[]
    for label in ("hit","prior"):
        sub=[r for r in days if r["group"]==label]
        taken=[r for r in sub if r["accepted"]]
        moves=[r for r in taken if r.get("largest_jump") is not None]
        hist.append(dict(group=label,total=len(sub),accepted=len(taken),status=dict(Counter(r["why"] for r in sub)),
                         coins=len({r["symbol"] for r in taken}),
                         initial_dual=sum(r["initial_both"] for r in taken),
                         initial_100=sum(r["sized"] for r in taken),
                         crossed_two=sum(r.get("hit_2") is not None for r in taken),
                         prefix_2=sum(bool(r.get("complete_to_2")) for r in sub),
                         highest=metrics([r["max_mark"] for r in taken]),
                         largest_jump=metrics([r["largest_jump"] for r in moves]),
                         tails={x:sum(r["largest_jump"]>=x for r in moves) for x in (.1,.2,.5,1.,2.)}))
    for name in BARRIERS:
        for scope in ("accepted","sized"):
            sel=[r for r in timing_rows if r["barrier"]==name and r["accepted"] and r[scope]]
            tabs.append(dict(barrier=name,scope=scope,**metric_block(sel)))
            for rule in TRIGGERS:
                cp=[r for r in calls if r["barrier"]==name and r["accepted"] and r[scope] and r["rule"]==rule]
                rates.append(dict(barrier=name,scope=scope,rule=rule,**alarm_block(cp)))
    return dict(cohort=hist,timing=tabs,alerts=rates)


def build(out,pilot=None):
    cases=cohort()
    folder=CAPTURE/"needle"
    if read(folder/"cases.json.gz")!=cases:
        raise ValueError("census mismatch")
    plan=jobs(cases)
    missing=[(s,t,k) for (s,t,k) in plan if not local(folder,s,t,k).exists()]
    if missing and not pilot:
        raise ValueError("missing archive capture, count "+str(len(missing)))
    days=[]
    times=[]
    warnings=[]
    extra=[]
    for h,c in zip(cases[::2],cases[1::2]):
        if pilot and h["symbol"] not in pilot:
            continue
        d,v,w,e=process(folder,h,c)
        days.extend(d)
        times.extend(v)
        warnings.extend(w)
        extra.extend(e)
    export_csv(out/"needle_days.csv",days)
    export_csv(out/"needle_minutes.csv",times)
    export_csv(out/"needle_warnings.csv",warnings)
    export_csv(out/"needle_peaks.csv",extra)
    z=summary(days,times,warnings)
    z.update(archives=len(plan),missing=len(missing),pilot=bool(pilot),
             note="Conditioned cases, no account or exchange fills. Nominal reference is prior UTC mark close.")
    return artifact(out,"needle",z)


if __name__=="__main__":
    a=argparse.ArgumentParser()
    a.add_argument("out",type=Path)
    a.add_argument("--pilot",nargs="+")
    args=a.parse_args()
    print(build(args.out,args.pilot)["cohort"])
