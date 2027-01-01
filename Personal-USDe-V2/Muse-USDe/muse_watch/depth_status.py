"""Read one public depth JSONL in a single pass. No account or network access."""
from __future__ import annotations
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from statistics import median
from .config import FROZEN,ms,iso,dumps,number,reject_dup
from .depth import coins

STATES=("UNVERIFIED","OBSERVE","CHECK_AGAIN","MANUAL_REVIEW")


def when(raw):
    t=datetime.fromisoformat(raw)
    if t.utcoffset() is None or t.utcoffset().total_seconds()!=0:
        raise ValueError("expected UTC")
    return round(t.timestamp()*1000)


def records(path,active=False):
    with Path(path).open("rb") as f:
        prefix=f.read(2)
        f.seek(0)
        import io
        encoding="utf-16" if prefix in (b"\xff\xfe",b"\xfe\xff") else "utf-8-sig"
        with io.TextIOWrapper(f,encoding=encoding) as text:
            for i,line in enumerate(text):
                if i>41000 or len(line)>90000:
                    raise ValueError("unexpected data size")
                if active and not line.endswith("\n"):
                    break
                yield json.loads(line,object_pairs_hook=reject_dup)


def inspect(rows,at=None):
    start=last=end=prev=None
    status=None
    max_step=0
    counts=Counter()
    span=Counter()
    longest=Counter()
    missed=0
    per={}
    points={}
    review=[]
    totals=Counter()
    now_alerts=[]
    changes=0
    previous_rev=None
    last_states={}
    clean=False
    early=False
    n=0
    for row in rows:
        if not isinstance(row,dict) or any(type(row.get(k))!=type(v) or row.get(k)!=v for k,v in FROZEN.items()):
            raise ValueError("not a public observation")
        if row.get("synthetic") or row.get("account_linked") not in (None,False):
            raise ValueError("expected public stream")
        t=when(row["utc"])
        if end is not None or (prev is not None and t<prev):
            raise ValueError("reversed or multiple runs")
        prev=t
        phase=row["phase"]
        if phase=="START" and start is None:
            start=t
            if row["cadence_s"]!=15 or row["account_linked"] is not False:
                raise ValueError("clock")
            duration=number(row["seconds"],20,604800)
            names=coins(",".join(row["symbols"]))
            if tuple(row["symbols"])!=names:
                raise ValueError("membership")
            per={c:Counter() for c in names}
            points={c:[] for c in names}
            continue
        if start is None:
            raise ValueError("no start")
        if phase=="END":
            end=t
            if n!=row["samples"] or set(row["missing"])!={c for c in names if not points[c]}:
                raise ValueError("end counts disagree")
            for c in names:
                if (row["verified"].get(c,0)!=len(points[c]) or
                        row["review_clocks"].get(c,0)!=per[c]["MANUAL_REVIEW"]):
                    raise ValueError("per-market totals disagree")
            early=(end-start)<(duration-.75)*1000
            clean=row["shutdown_clean"] is True and row["failure"] is None
            continue
        if phase!="SAMPLE":
            raise ValueError("unexpected message")
        if last is not None:
            if t<=last:
                raise ValueError("duplicate time")
            max_step=max(max_step,t-last)
            if t-last>22500:
                missed+=max(1,round((t-last)/15000)-1)
        if previous_rev is not None and row["revision"]!=previous_rev:
            changes+=1
        previous_rev=row["revision"]
        batch=row["observations"]
        if [x["coin"] for x in batch]!=list(names):
            raise ValueError("incomplete roster")
        n+=1
        current=[]
        dist=Counter()
        now_alerts=[]
        for x in batch:
            c=x["coin"]
            state=x["stage"]
            if state not in STATES:
                raise ValueError("stage")
            per[c][state]+=1
            totals[state]+=1
            dist[state]+=1
            span[c]=span[c]+1 if state=="UNVERIFIED" else 0
            longest[c]=max(longest[c],span[c])
            prior=last_states.get(c,0)
            if last is None or not 13500<=t-last<=16500:
                prior=0
            power=x["consecutive"]
            if type(power)!=int or power<0:
                raise ValueError("streak type")
            if state in ("CHECK_AGAIN","MANUAL_REVIEW"):
                if not 1<=power<=prior+1 or x["issues"] or (power>=3)!=(state=="MANUAL_REVIEW"):
                    raise ValueError("streak mismatch")
            elif power:
                raise ValueError("streak should reset")
            last_states[c]=power
            if state!="UNVERIFIED":
                points[c].append(number(x["entry_bp"]))
            for label in x["issues"]:
                if not isinstance(label,str) or not label.replace("_","").isalpha() or not label.isupper() or len(label)>40:
                    raise ValueError("invalid group")
                counts[label]+=1
            if state=="MANUAL_REVIEW":
                current.append(c)
                item=dict(utc=iso(t),coin=c,streak=power,entry_bp=x["entry_bp"],
                          fx_entry_bp=x["entry_fx_bp"],unhedged_usdt=x["unhedged_cost_at_risk"])
                now_alerts.append(item)
                if power==3:
                    review.append(item)
        if dict(dist)!=row["state"] or current!=row["review"]:
            raise ValueError("clock summary disagree")
        last=t
    if start is None:
        raise ValueError("no run")
    if end is not None:
        status="STOPPED_CLEAN" if clean and not early and n else "STOPPED_INCOMPLETE"
    elif at is None or not last:
        status="NO_END"
    else:
        status="RECENT" if -750<=at-last<=30000 else "STALE"
    assets=[]
    for c in names:
        values=points[c]
        assets.append(dict(coin=c,verified=len(values),unverified=per[c]["UNVERIFIED"],
            longest_unverified_samples=longest[c],review_samples=per[c]["MANUAL_REVIEW"],
            median_bp=median(values) if values else None,max_bp=max(values,default=None)))
    return dict(phase=status,started=iso(start),last=iso(last) if last is not None else None,
                ended=iso(end) if end is not None else None,duration_s=(end-start)/1000 if end else None,
                expected_s=duration,samples=n,all_observations=n*len(names),states=dict(totals),
                largest_interval_ms=max_step,estimated_missed_samples=missed,revision_changes=changes,
                issues=dict(counts),assets=assets,review_events=len(review),last_events=review[-10:],
                current_reviews=now_alerts if status=="RECENT" else [],**FROZEN)


def main():
    parser=argparse.ArgumentParser(description="Read one public depth session; no account data")
    parser.add_argument("file",type=Path)
    parser.add_argument("--running",action="store_true")
    a=parser.parse_args()
    try:
        report=inspect(records(a.file,a.running),at=ms() if a.running else None)
    except (KeyError,TypeError,ValueError,ArithmeticError,OSError):
        print(dumps(dict(phase="UNVERIFIED_PUBLIC_LOG",current_reviews=[],**FROZEN)))
        return 2
    print(dumps(report))
    return 0 if report["phase"]==("RECENT" if a.running else "STOPPED_CLEAN") else 2


if __name__=="__main__":
    raise SystemExit(main())
