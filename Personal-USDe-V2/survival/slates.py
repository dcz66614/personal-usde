"""A chronological replay of bid/ask capacity with delayed decisions on BOTH legs.

Each calendar group is independent. One conditional pair at a time, no capital
pooling across markets, no credit assigned to an interrupted exit.
"""
from __future__ import annotations
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from .collect_slates import LAG, RESOLUTION, plan, file
from .common import CAPTURE, HOUR, START, DAY, utc, timestamp, day, read, metrics, export_csv, artifact
from .hourly import series
from .sync import price, walk, premium


@dataclass(frozen=True)
class Rule:
    name:str="base"
    face:float=100.
    threshold:float=65.
    confirm:int=2
    wait:int=1
    age:int=5
    slip:float=.0005
    target:float=10.
    limit:int=960
    narrow:bool=False

    def __post_init__(self):
        if not (0<self.face<=5000 and 0<self.threshold<=500 and 1<=self.confirm<=20 and
                1<=self.wait<=20 and 0<self.age<=300 and 0<=self.slip<=.01 and
                0<=self.target<500 and 2<=self.limit<=1440):
            raise ValueError("replay parameters")


def variants():
    r=Rule()
    yield r
    for name,kwargs in (("small",dict(face=25.)),("large",dict(face=1000.)),
                        ("low",dict(threshold=30.)),("high",dict(threshold=100.)),
                        ("narrow",dict(narrow=True)),("single",dict(confirm=1)),
                        ("five",dict(confirm=5)),("minute",dict(wait=4)),
                        ("aged",dict(age=60)),("slip20",dict(slip=.002)),
                        ("one_hour",dict(limit=240)),("no_extra",dict(slip=0.))):
        yield replace(r,name=name,**kwargs)


def actual_events(coin,bars):
    rates=read(CAPTURE/"core"/(coin+"-inverse-fund.json.gz"))["rows"]
    payments=[]
    for t,r in rates:
        i=(t-START)//HOUR
        z=bars[i]
        if z is None:
            payments.append((t,None))
        elif float(r)!=z.rate:
            raise ValueError("funding identity")
        else:
            payments.append((t,z.coin_payment))
    return payments


def combine(a,b):
    periods=[]
    if a.get("missing") or b.get("missing"):
        return None
    n=DAY//RESOLUTION
    if (len(a["rows"])!=n or len(b["rows"])!=n or a["start"]!=b["start"] or
            a["cadence"]!=b["cadence"] or a["cadence"]!=RESOLUTION):
        raise ValueError("grid drift")
    for j,(s,f) in enumerate(zip(a["rows"],b["rows"])):
        t=a["start"]+j*RESOLUTION
        if s[0]!="OK" or f[0]!="OK":
            periods.append((t,None,None))
            continue
        if max(s[1],f[1],s[2] or 0,f[2] or 0)>t:
            raise ValueError("future quote")
        age=max((t-min(u[1],u[2] or u[1]))/1000 for u in [s,f])
        pair=tuple(dict(b=u[4],a=u[5]) for u in (s,f))
        periods.append((t,age,pair))
    return periods


def opening(books,rule):
    s,f=books
    if rule.narrow and (premium(f["b"][0][0],f["a"][0][0])>100 or
                        premium(s["b"][0][0],s["a"][0][0])>25):
        return None
    short=walk(f["b"],rule.face,True)
    if short is None:
        return None
    spot=walk(s["a"],rule.face/short*(1.03+.00055)/.999)
    if spot is None:
        return None
    return premium(spot,short)


def checks(bars,entry,exit_time,short,debits):
    # The complete hour's range is deliberately a POST-TRADE sensitivity,
    # including moments outside the holding period. No influence on future fills.
    first=(entry-START)//HOUR
    final=(exit_time-START)//HOUR
    coverage=bars[first:final+1]
    if not coverage or not all(coverage):
        return dict(envelope="UNKNOWN",cushion=None)
    spare=.03/short+debits
    least=spare*(min(x.ml for x in coverage) if spare>=0 else max(x.mh for x in coverage))
    state=("MODEL_FLOOR" if least+1<=.05055 else "COIN_SHORT" if spare<0 else
           "LOW_BUFFER" if least<=.02 else "ABOVE")
    return dict(envelope=state,cushion=least)


def receipts(events,start,end):
    total=negative=0.
    n=0
    for t,amount in events:
        if start<t<=end:
            if amount is None:
                return None
            total+=amount
            negative+=min(amount,0.)
            n+=1
    return total,negative,n


def simulate(grid,bars,events,rule):
    counter=Counter()
    trades=[]
    run=0
    pending=open_leg=exit_due=None
    blocked=longest=0
    issue=None
    status="COMPLETE"
    for j,(t,age,pair) in enumerate(grid):
        current=pair is not None and age is not None and age<=rule.age
        if current:
            counter["fresh"]+=1
        if open_leg is not None:
            begin,ts,entry,origin,signal,at_entry,initial_age=open_leg
            funding=receipts(events,ts,t)
            if funding is None:
                status,issue="RECEIPT_UNVERIFIED",utc(t)
                break
            credit,negative,n=funding
            out=price((entry,pair),rule.face,credit,rule.slip) if current else {}
            visible=out.get("result")=="PRICED"
            if exit_due:
                at,why,signal_net=exit_due
                if j>=at:
                    if not visible:
                        status,issue="EXIT_UNVERIFIED",utc(t)
                        break
                    stress=checks(bars,ts,t,out["future_short"],negative)
                    trades.append(dict(signal=utc(origin),entered=utc(ts),closed=utc(t),
                         holding_seconds=(t-ts)/1000,entry_age=initial_age,exit_age=age,
                         signal_edge=signal,entry_gross=at_entry,reason=why,at_signal=signal_net,
                         settlements=n,funding_coin_per_usd=credit,
                         longest_blind_s=longest*RESOLUTION/1000,**out,**stress))
                    if stress["envelope"] in ("UNKNOWN","MODEL_FLOOR"):
                        status,issue="SOLVENCY_UNVERIFIED",utc(t)
                        break
                    open_leg=exit_due=None
                    run=blocked=longest=0
                continue
            if not visible:
                blocked+=1
                longest=max(longest,blocked)
            else:
                blocked=0
            if blocked>=4:
                exit_due=(j+rule.wait,"blind",None)
            elif visible and out["net_face_bp"]>=rule.target:
                exit_due=(j+rule.wait,"target",out["net_face_bp"])
            elif j-begin>=rule.limit:
                exit_due=(j+rule.wait,"timeout",out.get("net_face_bp"))
            continue

        # No new entry if the delayed timeout would lie beyond the selected dates.
        if j+rule.limit+rule.wait>=len(grid):
            pending=None
            continue
        edge=opening(pair,rule) if current else None
        ok=edge is not None and edge+1e-7>=rule.threshold
        if ok:
            counter["over_threshold"]+=1
        if pending:
            at,origin,signal=pending
            if j>=at:
                if ok:
                    open_leg=(j,t,pair,origin,signal,edge,age)
                    counter["confirmed"]+=1
                else:
                    counter["vanished"]+=1
                pending=None
                run=0
            continue
        run=run+1 if ok else 0
        if run>=rule.confirm and j+rule.limit+2*rule.wait<len(grid):
            counter["signals"]+=1
            pending=(j+rule.wait,t,edge)
            run=0
    if open_leg and status=="COMPLETE":
        status,issue="CENSORED",utc(grid[-1][0])
    if open_leg:
        counter["unfinished"]=1
    base=dict(case=rule.name,face=rule.face,total=len(grid),observed=j+1 if grid else 0,
              state=status,issue=issue,closed=len(trades),positive=sum(x["net"]>0 for x in trades),
              entry_time=utc(open_leg[1]) if open_leg else None,net_closed=sum(x["net"] for x in trades),
              comparable=sum(x["net"] for x in trades) if status=="COMPLETE" else None,
              **{k:counter[k] for k in ("signals","confirmed","vanished","over_threshold","fresh","unfinished")})
    return base,trades

def selections():
    return [("case","XLM","2026-05-31","2026-05-31"),
            ("case","HYPE","2026-07-07","2026-07-08"),
            ("case","HYPE","2026-12-25","2026-12-26"),
            ("case","UNI","2025-10-10","2025-10-11")]+[
            ("calendar",x["asset"],x["day"],x["day"]) for x in plan()
            if x["group"]=="calendar" and x["kind"]=="book_inverse"]


def load_group(root,coin,begin,end):
    a=[]
    files=[]
    issues=[]
    for dt in range(timestamp(begin),timestamp(end)+DAY,DAY):
        ds=day(dt)
        zs=[]
        for k in ("book_spot","book_inverse"):
            item=dict(asset=coin,day=ds,kind=k)
            p=file(root,item)
            r=read(p)
            if not all(r["plan"][k]==v for k,v in item.items()):
                raise ValueError("incorrect product")
            files.append(dict(**item,status=r.get("missing","OK"),nbytes=r.get("nbytes"),
                              source=r["source"],sha256=r.get("sha256"),grid_counts=r.get("counts"),
                              activity=r.get("frame_count")))
            if "missing" in r:
                issues.append([ds,k,r["missing"]])
            zs.append(r)
        seen=combine(*zs)
        if seen is not None:
            if seen[0][0]!=dt+LAG:
                raise ValueError("misdated slate")
            a.extend(seen)
    if issues:
        return files,None,issues
    return files,a,issues


def evaluate(root,group,c,begin,end):
    stamps=dict(group=group,coin=c,begin=begin,end=end)
    inventory,periods,issues=load_group(root,c,begin,end)
    sets=list(variants())
    if periods is None:
        return inventory,[dict(**stamps,case=r.name,state="ARCHIVE_UNAVAILABLE",issue=issues)
                          for r in sets],[]
    hours=series(c,"Bybit")
    pay=actual_events(c,hours)
    limit=timestamp(end)+DAY
    p=[(t,n) for t,n in pay if timestamp(begin)<=t<limit]
    summary=[]
    history=[]
    for r in sets:
        base,deals=simulate(periods,hours,p,r)
        summary.append(dict(**stamps,**base))
        history.extend(dict(**stamps,case=r.name,face=r.face,**x) for x in deals)
    return inventory,summary,history


def combine_groups(summary,ledger):
    rows=[]
    for g in ("case","calendar"):
        for r in variants():
            def same(x):
                return x["group"]==g and x["case"]==r.name
            matches=[x for x in summary if same(x)]
            good=[x for x in matches if x["state"]=="COMPLETE"]
            closed=[x for x in ledger if same(x)]
            def count(field):
                return sum(x.get(field,0) for x in matches)
            rows.append(dict(group=g,case=r.name,total=len(matches),complete=len(good),
                             archive_missing=sum(x["state"]=="ARCHIVE_UNAVAILABLE" for x in matches),
                             negative_status=Counter(x["state"] for x in matches if x["state"]!="COMPLETE"),
                             samples=count("total"),observed=count("observed"),fresh=count("fresh"),
                             signals=count("signals"),entered=count("confirmed"),vanished=count("vanished"),
                             unfinished=count("unfinished"),closed=len(closed),
                             winners=sum(x["net"]>0 for x in closed),pnl=sum(x["net"] for x in closed),
                             target=sum(x["reason"]=="target" for x in closed),
                             blind=sum(x["reason"]=="blind" for x in closed),
                             net_if_all=sum(x["comparable"] for x in good) if len(good)==len(matches) else None,
                             median_bp=metrics(x["net_face_bp"] for x in closed)["median"],
                             reasons=dict(Counter(x["envelope"] for x in closed))))
    return rows


def build(out):
    root=CAPTURE/"slates"
    if read(root/"plan.json")!=plan():
        raise ValueError("slate identity")
    inventory,summary,ledger=[],[],[]
    for group,c,begin,end in selections():
        files,rows,history=evaluate(root,group,c,begin,end)
        inventory.extend(files)
        summary.extend(rows)
        ledger.extend(history)
    if len(inventory)!=len(plan()):
        raise ValueError("selection coverage")
    aggregation=combine_groups(summary,ledger)
    for tag,table in (("files",inventory),("paths",summary),("trades",ledger),("summary",aggregation)):
        export_csv(out/("slates_"+tag+".csv"),table,keys=None if table else ["group","coin"])
    return artifact(out,"slates",dict(inputs=len(inventory),processed=sum(x["nbytes"] or 0 for x in inventory),
                 status=dict(Counter(x["status"] for x in inventory)),cases=aggregation,
                 note="Each group separate, event dates identified afterwards, 15-second snapshots, no annualization."))


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("out",type=Path)
    build(parser.parse_args().out)
