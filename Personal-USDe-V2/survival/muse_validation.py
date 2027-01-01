"""Export only the predeclared public observation tests, without machine or session identifiers."""
from __future__ import annotations
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
import gzip
import json
from pathlib import Path
import sqlite3
import sys
from .common import CAPTURE,ROOT,save,read,utc,metrics

OUT=ROOT/"output"
MUSE=ROOT/"Muse-USDe"
sys.path.insert(0,str(MUSE))
from muse_watch.__main__ import audit
from muse_watch.journal import read_only
from muse_watch.survey import history,DB,APP

WATCHES={"pilot":("watchproof","museproof",5400),
         "retest":("retest","retest",720),
         "overnight":("nightWatch","nightWatch",30000)}
SURVEYS={"initial":"surveySmoke","check":"limitSurvey","night":"nightSurvey"}


def public(data):
    if isinstance(data,dict):
        return {k:public(v) for k,v in data.items() if k not in ("run","owner","pid","db","database_id")}
    if isinstance(data,list):
        return [public(x) for x in data]
    return data


def watch(key):
    folder,log,requested=WATCHES[key]
    local=OUT/folder
    rows=[json.loads(x) for x in (OUT/(log+".jsonl")).read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    begin=rows[0]
    if (begin["duration_s"]!=requested or begin["permission"]!="PUBLIC_READ_ONLY"
        or begin["account_known"] or begin["live"]):
        raise ValueError("not a public observation")
    end=rows[-1] if "phase" in rows[-1] else None
    if key!="pilot" and not end:
        raise ValueError("not finished")
    st=read_only(local)
    if st["mode"]!="PUBLIC" or st["run"]!=begin["run"]:
        raise ValueError("unexpected run")
    t=st["at"]
    st=read_only(local,at=t+120000)
    diag=audit(local,24,at=t)
    minutes=[]
    with closing(sqlite3.connect((local/"observations.sqlite").as_uri()+"?mode=ro",uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone()!=("ok",):
            raise ValueError("bad database")
        for stamp,raw in db.execute("SELECT utc_ms,details FROM minutes ORDER BY utc_ms"):
            minutes.append(dict(t=stamp,**json.loads(raw)))
    events=[]
    n=0
    while True:
        response=read_only(local,n,500)
        events.extend(response["items"])
        if n==response["next"]:
            break
        n=response["next"]
    if len(events)!=sum(diag["event_counts"].values()) or len(minutes)!=diag["samples"]:
        raise ValueError("audit mismatch")
    data=public(dict(begin=begin,end=end,beats=rows[1:-1] if end else rows[1:],
                minutes=minutes,events=events,status_plus_120s=st,diagnostic=diag))
    save(CAPTURE/"muse"/(key+".json.gz"),data)
    return data


def survey(key):
    local=OUT/SURVEYS[key]
    scans=[]
    with closing(sqlite3.connect((local/DB).as_uri()+"?mode=ro",uri=True)) as db:
        if db.execute("PRAGMA application_id").fetchone()!=(APP,) or db.execute(
                "PRAGMA quick_check").fetchone()!=("ok",):
            raise ValueError("wrong archive")
        for t,period,raw,blob in db.execute("SELECT t,period,details,volume FROM scans ORDER BY t"):
            data=dict(t=t,period=period,details=json.loads(raw),entries=json.loads(gzip.decompress(blob)))
            if len(data["entries"])!=sum(x.get("matched",0) for x in data["details"].values()):
                raise ValueError("event totals")
            scans.append(data)
    end=scans[-1]["t"]+30000
    r=history(local,24,100.,72.,at=end)
    if r["snapshots"]!=len(scans):
        raise ValueError("survey mismatch")
    z=dict(scans=scans,summary=r)
    save(CAPTURE/"muse"/(key+"_survey.json.gz"),z)
    return z


def review_watch(key):
    x=read(CAPTURE/"muse"/(key+".json.gz"))
    s=x["status_plus_120s"]
    last=x["end"] or x["beats"][-1]
    return dict(test=key,version=x["begin"]["version"],first=utc(s["since"]),last=s["utc"],
         elapsed_s=(s["at"]-s["since"])/1e3,requested_s=x["begin"]["duration_s"],
         shutdown_clean=bool(x["end"] and x["end"].get("shutdown_clean")),after120=s["effective"],
         final=x["end"],last_report_valid=last.get("valid_frames"),last_report_complete=last.get("ready_frames"),
         pulses=len(x["beats"]),minute_states=x["diagnostic"]["states"],counts=x["diagnostic"]["event_counts"],
         longest_sample_interval=x["diagnostic"]["within_max_gap_s"],
         open_scopes=dict(Counter(r["key"].split("/")[0] for r in x["events"] if r["phase"]=="OPEN"
                                    and not r["key"].startswith("NEWS."))),
         note="End heartbeat expired. Test process stopped manually, exit -1." if key=="pilot" else None)


def review_survey(key):
    data=read(CAPTURE/"muse"/(key+"_survey.json.gz"))
    scans=data["scans"]
    total=Counter()
    ok=Counter()
    missing=Counter()
    faults=Counter()
    for scan in scans:
        for venue,x in scan["details"].items():
            if x["status"]!="PUBLIC_SAMPLE":
                faults[venue]+=1
            total[venue]+=x.get("requested",0)
            ok[venue]+=x.get("matched",0)
            missing.update(x.get("gaps",{}))
    return dict(test=key,rounds=len(scans),first=utc(scans[0]["t"]),last=utc(scans[-1]["t"]),
           matched=dict(ok),requested_when_available=dict(total),rejections=dict(missing),
           venue_failures=dict(faults),last_consecutive_72bp_100=data["summary"]["count"])


def digest(night):
    return dict(only_public_data=True,live=False,private_accounts_verified=False,vm_installed=False,
                test_system="Windows CPython 3.11.15 (watch), websockets 17.4",claimed_24h=False,
                watch=[review_watch(k) for k in WATCHES if k!="overnight" or night],
                survey=[review_survey(k) for k in SURVEYS if k!="night" or night],
                note="A previous 90-minute observation did not exit autonomously. The public subscriber was revised. Per-minute summaries do not establish uninterrupted connectivity.")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("phase",choices=("initial","night","check"))
    a=p.parse_args()
    if a.phase!="check":
        later=a.phase=="night"
        for k in WATCHES:
            if (k=="overnight")==later:
                watch(k)
        for k in SURVEYS:
            if (k=="night")==later:
                survey(k)
        result=digest(later)
        slot=ROOT/"v2evidence"/"muse_soak.json" if later else OUT/"early_muse.json"
        save(slot,result)
        if later:
            save(MUSE/"validation.json",result)
    else:
        result=digest(True)
        if result!=read(MUSE/"validation.json") or result!=read(ROOT/"v2evidence"/"muse_soak.json"):
            raise ValueError("unverified diagnostics")
    print([(r["test"],r["elapsed_s"],r["shutdown_clean"]) for r in result["watch"]])
    print([(r["test"],r["rounds"],sum(r["matched"].values())) for r in result["survey"]])
