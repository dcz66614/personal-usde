"""Read-only public continuation audit, independent of the two receipt sequence spaces."""
from __future__ import annotations
import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from .common import ROOT, CAPTURE, read, save, utc
from .session_validation import require, inspect_console, evaluate, APP, utc_ms

FINGERPRINT="179b5a9bca7b811cc53be34702cf2f990b602f0fa3a4041860b151cf96bc7107"
GAP="DATA.PAIR_SYNC/UNVERIFIED"
SOURCE=CAPTURE/"muse/session_recovery.json.gz"


def selected(folder):
    old=folder/"run-public/receipt.jsonl"
    next_file=folder/"run-recovery/receipt.jsonl"
    require(hashlib.sha256(old.read_bytes()).hexdigest()==FINGERPRINT,"previous receipt changed")
    follow=inspect_console(ROOT/"output/session_recovery.jsonl",next_file,("watch",))
    entries=[]
    run_ids=[]
    with closing(sqlite3.connect((folder/"observations.sqlite").absolute().as_uri()+"?mode=ro",uri=True)) as db:
        for i,t,run,row in db.execute("select seq,utc_ms,run,details from events order by seq"):
            d=json.loads(row)
            if run not in run_ids:
                run_ids.append(run)
            phase=d["phase"]
            key=d["key"]
            label="SESSION" if key=="SYSTEM/SESSION" else "PAIR_SYNC" if key==GAP else (
                    "NEWS" if key.startswith("NEWS.") else "OTHER_PUBLIC")
            entries.append(dict(seq=i,ms=t,run=run_ids.index(run),phase=phase,scope=label))
    require(len(run_ids)==2,"unexpected jobs")
    return dict(old_sha256=FINGERPRINT,receipt=follow,events=entries)


def continuity(rows):
    require([r["seq"] for r in rows]==list(range(1,len(rows)+1)),"event cursor gap")
    require(all(x["ms"]<=y["ms"] and x["run"]<=y["run"] for x,y in zip(rows,rows[1:])),"time or run order")
    require({r["run"] for r in rows}=={0,1},"run IDs")
    a,b=([x for x in rows if x["run"]==i] for i in (0,1))
    for run in (a,b):
        require([r["phase"] for r in run if r["scope"]=="SESSION"]==["START","STOPPED"]
                and run[0]["phase"]=="START" and run[-1]["phase"]=="STOPPED","missing endpoints")
    old=[r for r in a if r["scope"]=="PAIR_SYNC" and r["phase"]=="OPEN"]
    new=[r for r in b if r["scope"]=="PAIR_SYNC" and r["phase"]=="CLEARED_SIGNAL"]
    require(old and not any(r["scope"]=="PAIR_SYNC" and r["ms"]>old[-1]["ms"] for r in a),
            "original did not end with gap")
    return dict(prior_last=a[-1]["seq"],next_start=b[0]["seq"],last_seq=b[-1]["seq"],
          prior_end=utc(a[-1]["ms"]),next_begin=utc(b[0]["ms"]),
          unobserved_ms=b[0]["ms"]-a[-1]["ms"],original_signal=old[-1]["seq"],
          first_clear_after_ms=new[0]["ms"]-b[0]["ms"] if new else None,
          first_clear_seq=new[0]["seq"] if new else None,account_state="UNKNOWN")


def build(action):
    if action=="publish":
        raw=selected(ROOT/"output/allPublic48")
        if not SOURCE.exists():
            save(SOURCE,raw)
        require(read(SOURCE)==raw,"restart capture drift")
    evidence=read(SOURCE)
    require(evidence["old_sha256"]==FINGERPRINT,"wrong source")
    previous=read(ROOT/"v2evidence/session_validation.json")["sessions"]["all"]
    require(previous["session_exit"]==2 and previous["ended"]["watch"]["exit_code"]==2,"lost original failure")
    result=evaluate(evidence["receipt"],("watch",),120)
    markers=continuity(evidence["events"])
    require(utc_ms(previous["last"])<utc_ms(result["first"]),"overlap")
    report=dict(first_technical=previous["technical_check"],public_only=True,
                observation_continuous=False,original_failure_replaced=False,**markers,
                new_session=result)
    for f in (APP/"restart_validation.json",ROOT/"v2evidence/restart_validation.json"):
        if action=="publish":
            save(f,report)
        require(read(f)==report,"report drift")
    print(markers,result["session_exit"],result["elapsed_s"],result["records"],result["issues"])


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("action",choices=("publish","check"))
    build(cli.parse_args().action)
