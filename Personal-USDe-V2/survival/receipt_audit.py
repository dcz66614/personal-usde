"""Reconcile archived rates against the later public confirmation pages, without filling gaps."""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from pathlib import Path
from .common import CAPTURE, END, HOUR, DAY, read, num, metrics, utc, export_csv, artifact
from .collect_after import (VENUES, START, LAST, STOP, CAP, parse, catalogue, instrument, files)


def pages(probe=False,source="night"):
    """Exact captures. Every page's intended URL and as-of time are checked."""
    codes=catalogue(source) if not probe else None
    base=CAPTURE/"after"/("probe" if probe else "final")
    end=START+120000 if probe else STOP
    fee=defaultdict(list)
    loaded=set()
    facts=[]
    missing=[]
    for v in VENUES:
        for k,f in files(base,v,codes,probe):
            if not f.exists():
                missing.append((v,k))
                continue
            x=read(f)
            data=parse(x,v,k,end)
            if v=="Binance":
                raw=len(x["rows"])
            else:
                raw=len(data)
            facts.append(dict(venue=v,key=k,end=utc(end),read_time=utc(x["meta"]["end"]),
                              rows=raw,kept=len(data),cap=CAP[v],sha256=x["meta"]["sha256"]))
            loaded.add((v,k))
            for sym,t,r,q,m in data:
                c=sym[:-10] if v=="OKX" else sym[:-4]
                if sym!=instrument(v,c):
                    raise ValueError("contract code")
                if not probe and c not in codes[v]:
                    continue
                fee[v,c].append((t,r,q,m))
    if not probe:
        for v,coins in codes.items():
            for c in coins:
                fee[v,c].sort()
    return dict(fee),facts,missing


def keep_window(z,final,begin=START):
    """Only compare actual reports. Missing zero rates are never synthesized."""
    return [(t,r,q,m) for t,r,q,m in z if begin<=t<=final]


def compare_one(v,c,z,past):
    a=Counter()
    differences=[]
    for t,r,q,m in z:
        k=(v,c,t)
        if k not in past:
            continue
        a["same_time"]+=1
        old=past[k]
        if r is None or old is None:
            a["null"]+=1
            continue
        a["numeric"]+=1
        if q is not None and abs(q-r)>1.e-12:
            a["advertised_different"]+=1
        if abs(old-r)>1.e-12:
            a["different"]+=1
            differences.append(dict(venue=v,coin=c,at=utc(t),historical=old,later=r,
                                    quoted=q,bp=1.e4*(r-old)))
        else:
            a["agree"]+=1
    return a,differences


def crosscheck(fee):
    older={}
    for v,c in fee:
        if v!="Bybit":
            continue
        for pocket,name in (("wide",c+"-linear-fund"),("core",c+"-linear-fund"),("receipts","linear-"+c)):
            f=CAPTURE/pocket/(name+".json.gz")
            if f.exists():
                a=read(f)
                if a["coin"]!=c or a["category"]!="linear" or a["kind"]!="fund":
                    raise ValueError("funding history")
                for t,r in a["rows"]:
                    if t>=END-100*DAY:
                        key=(v,c,t)
                        if key in older and older[key]!=num(r):
                            raise ValueError("prior overlap")
                        older[key]=num(r)
    for f in sorted((CAPTURE/"okarchive/days").glob("*.json.gz"))[-104:]:
        for t,sym,r in read(f)["rows"]:
            if sym.endswith("-USDT-SWAP") and ("OKX",sym[:-10]) in fee:
                k=("OKX",sym[:-10],t)
                if k in older:
                    raise ValueError("duplicate archive")
                older[k]=num(r)
    first,_,absent=pages(probe=True)
    if absent:
        raise ValueError("missing baseline probe")
    for (v,c),z in first.items():
        if v=="Binance" and (v,c) in fee:
            for t,r,q,m in z:
                older[v,c,t]=r
    out=[]
    diff=[]
    aggregate=defaultdict(Counter)
    for (v,c),z in sorted(fee.items()):
        a,b=compare_one(v,c,z,older)
        out.append(dict(venue=v,coin=c,observed=len(z),**{k:a[k] for k in
                    ("same_time","numeric","null","agree","different","advertised_different")}))
        diff.extend(b)
        aggregate[v].update(a)
    return out,diff,{v:dict(a) for v,a in aggregate.items()}


def observed_contracts(scans):
    aligned=defaultdict(list)
    for z in scans:
        for item in z["entries"]:
            if item["kind"]=="linear":
                key=item["venue"],item["coin"]
                if item["instrument"]!=instrument(*key):
                    raise ValueError("wrong instrument")
                aligned[key].append(item)
    return aligned


def pairs(views,fee,missing):
    """No assumed 8-hour clock. A quote needs a reported settlement on either side of the interval."""
    ok={}
    events=[]
    summaries=[]
    for (v,c),entries in sorted(views.items()):
        z=fee.get((v,c),[])
        all_times=[r[0] for r in z if r[0]<=STOP]
        rows=keep_window(z,STOP)
        issues=[]
        if not rows or not all_times or min(all_times)>START+60000 or max(all_times)<LAST:
            issues.append("INCOMPLETE_BOUNDARIES")
        if any(r is None or t%HOUR>=60000 for t,r,_,_ in rows):
            issues.append("MISSING_OR_OFF_CLOCK")
        if any(k==v and (v=="Binance" or key==c) for k,key in missing):
            issues.append("NO_RECEIPT_PAGE")
        hours={t//HOUR for t,_,_,_ in rows}
        if len(hours)!=len(rows):
            issues.append("DUPLICATE_HOUR")
        promised={x["settlement"]//HOUR for x in entries if x["settlement"] is not None
                  and START<x["settlement"]<=STOP and x["asof"]<x["settlement"]-60000}
        if promised-hours:
            issues.append("CLOCK_CHANGED_OR_MISSING")
        if v=="OKX":
            # Candidate official cycles. Changes within this window remain uncertain.
            pattern=sorted(h-START//HOUR for h in hours)
            if not (any(pattern==list(range(0,9,step)) for step in (1,2,4,8)) or
                    pattern==[2,8] and any(t//HOUR==START//HOUR-4 for t in all_times)):
                issues.append("VARIABLE_OR_INCOMPLETE_CLOCK")
        if v=="Bybit":
            minutes={x.get("interval_min") for x in entries if x.get("interval_min")}
            if len(minutes)==1:
                size=int(next(iter(minutes)))
                if size<=0 or sorted(h-START//HOUR for h in hours)!=[i for i in range(9) if i*60%size==0]:
                    issues.append("INTERVAL_CHANGED_OR_MISSING")
            else:
                issues.append("INTERVAL_NOT_UNIQUE")
        if not issues:
            ok[v,c]=rows
        summaries.append(dict(venue=v,coin=c,seen=len(entries),receipts=len(rows),review=issues,
                 printable="UNVERIFIED" if issues else "CONFIRMED_WINDOW",
                 scheduled_missing=sorted(promised-hours),first=utc(rows[0][0]) if rows else None,
                 last=utc(rows[-1][0]) if rows else None))
        for t,r,quoted,m in rows:
            if t<START+HOUR:
                continue
            w=t//HOUR*HOUR
            prev=[x for x in entries if w-22*60000<=x["asof"]<=w-15*60000
                  and x["settlement"]==w and x["visible_rate"] is not None]
            nearest=[x for x in entries if w-6*60000<=x["asof"]<w]
            signal=prev[-1] if prev else None
            prior=nearest[-1] if nearest else None
            display=signal["visible_rate"] if signal else None
            has=display is not None and r is not None
            events.append(dict(venue=v,coin=c,t=t,utc=utc(t),confirmed_clock=not issues,
                    actual=r,quoted_in_receipt=quoted,displayed=display,
                    observed=utc(signal["asof"]) if signal else None,
                    difference_bp=(r-display)*1.e4 if has else None,
                    reversed=display*r<0 if has else None,mark_in_receipt=m,
                    mark_prior=prior["mark"] if prior else None,
                    mark_age_ms=w-prior["asof"] if prior else None))
    return ok,events,summaries


def build(out):
    data=read(CAPTURE/"muse/night_survey.json.gz")
    fee,papers,missing=pages()
    verified,events,summary=pairs(observed_contracts(data["scans"]),fee,missing)
    comparisons,exceptions,sums=crosscheck(fee)
    export_csv(out/"receipt_pages.csv",papers)
    export_csv(out/"rate_clock.csv",summary)
    export_csv(out/"rate_events.csv",events)
    export_csv(out/"rate_revisions.csv",exceptions,keys=["venue","coin","at","historical","later","quoted","bp"])
    export_csv(out/"rate_comparisons.csv",comparisons)
    descriptive=[]
    for v in VENUES:
        for which in ("all","settlement_00"):
            z=[x for x in events if x["venue"]==v and (which=="all" or x["t"]>=LAST)]
            watch=[x for x in z if x["difference_bp"] is not None]
            confirmed=[x for x in z if x["confirmed_clock"] and x["actual"] is not None]
            descriptive.append(dict(venue=v,subset=which,events=len(z),clock_and_value=len(confirmed),
                     values=metrics(x["actual"] for x in confirmed),
                     positive=sum(x["actual"]>0 for x in confirmed),
                     above31=sum(x["actual"]>.0031 for x in confirmed),
                     displayed=len(watch),flips=sum(x["reversed"] for x in watch),
                     absolute_diff_bp=metrics(abs(x["difference_bp"]) for x in watch),
                     marks_in_receipts=sum(x["mark_in_receipt"] is not None for x in confirmed)))
    return artifact(out,"receipt_audit",dict(pages=len(papers),missing=missing,
            tolerance=1.e-12,contracts=len(fee),reconciled=dict(Counter(v for v,k in verified)),
            crosscheck=sums,exceptions=len(exceptions),descriptive=descriptive,
            note="Displayed rates are comparison data, not fixed forecasts. Multiplication by a prior mark is a proxy."))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    print(build(cli.parse_args().out)["crosscheck"])
