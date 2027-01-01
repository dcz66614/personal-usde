"""Independent arithmetic checks for the two public index attribution tests."""
from __future__ import annotations
from collections import Counter
from contextlib import closing
import argparse
import gzip
import json
import math
import sqlite3
from .common import ROOT,CAPTURE,read,save,utc
from .session_validation import APP,inspect_console,require,MARKET
from muse_watch.survey import APP as DB_ID, DB
from muse_watch.config import FROZEN
from muse_watch.basis import review
from muse_watch.room import review as room_review

RUNS={"single":("split61.jsonl","splitBasis61",("survey",),1),
      "integrated":("session_all.jsonl","allPublic48",MARKET+("depth","survey","watch"),2)}
BASE=CAPTURE/"muse"


def check_value(x):
    result=x["basis_review"]
    require(result["eligible"] is False,"review only")
    if x["kind"]!="linear":
        require(result["state"]=="SEPARATE_UNITS","unit")
        return
    b,a=x["spot_book"][:2]
    f,c=x["perp_book"][:2]
    near=lambda a,b:math.isclose(a,b,abs_tol=1.e-7)
    require(near(result["entry_bp"],(f/a-1.)*10000),"edge")
    fees=(a+b)*.001+(f+c)*.00055
    require(near(result["immediate_roundtrip_bp"],((f-a)+(b-c)-fees)*1.e4/a),"taker cost")
    require(result["settled"] is False and result["executable"] is False,"only a quote")
    if result["index_price"] is None:
        require(result["state"]=="INDEX_UNKNOWN" and result["spot_discount_bp"] is None and
                result["swap_premium_bp"] is None,"unknown index treatment")
    else:
        i=result["index_price"]
        require(i>0 and x["venue"] in ("Binance","Bybit") and
                near(result["spot_discount_bp"],(i/a-1)*1.e4) and
                near(result["swap_premium_bp"],(f-i)*1.e4/a),"index accounting")
        require((result["state"]=="LOCAL_DISCOUNT_ONLY")==(a<f<=i),"attribution")


def extract(run):
    file,folder,channels,count=RUNS[run]
    local=ROOT/"output"/folder
    console=ROOT/"output"/file
    log=local/"run-public" if run=="integrated" else local
    inspect_console(console,log/"receipt.jsonl",channels)
    out=[]
    with console.open(encoding="utf-8-sig") as stream:
        for line in stream:
            z=json.loads(line)
            if z["kind"]=="ROW" and z["channel"]=="survey":
                d=z["data"]
                require(all(d.get(k) is v if isinstance(v,bool) else d.get(k)==v for k,v in FROZEN.items()),
                        "nonpublic survey")
                item=dict(i=d["round"],start=d["start"],summary=d["basis_review"])
                if run=="integrated":
                    item.update(room=d["room_review"])
                out.append(item)
    require(len(out)==count,"rounds")
    with closing(sqlite3.connect((local/DB).as_uri()+"?mode=ro",uri=True)) as db:
        require(db.execute("PRAGMA application_id").fetchone()[0]==DB_ID and
                db.execute("PRAGMA quick_check").fetchone()==("ok",),"input")
        scans=list(db.execute("SELECT t,period,details,volume FROM scans ORDER BY t"))
        require(len(scans)==len(out),"source count")
        for row,(t,p,details,raw) in zip(out,scans):
            row.update(t=t,p=p,details=json.loads(details),rows=json.loads(gzip.decompress(raw)))
    return out


def analyze(run,scans):
    recent=[]
    statuses=[]
    records=0
    require(len(scans)==RUNS[run][3],"length")
    for i,row in enumerate(scans):
        require(utc(row["t"])==row["start"] and row["i"]==i+1 and row["p"]==300000,"timing")
        entries=row["rows"]
        require(sum(q.get("matched",0) for q in row["details"].values())==len(entries),"match count")
        for x in entries:
            check_value(x)
        recent.append((row["t"],row["p"],entries))
        note=review(recent)
        require(note==row["summary"] and not note["execution_allowed"],"display disagreement")
        extra={}
        if run=="integrated":
            room=room_review(recent)
            require(room==row["room"] and not room["executable"],"incorrect room display")
            linear=[r for r in entries if r["kind"]=="linear"]
            if linear:
                hard=0
                for q in linear:
                    sb,sa,bs,az=q["spot_book"]
                    fb,fa,bf,af=q["perp_book"]
                    target=100./sa
                    if fb/sa-1>.0031+1.e-12 and min(bs,az*.999,min(bf,af)*q["unit"])*.2>=target:
                        hard+=1
                require(room["stressed"]==hard,"four-side amount check")
            extra["room"]=room
        statuses.append(dict(**extra,start=row["start"],states=note["states"],matched=note["rows"],
                      candidates=note["above_31bp_size_100"],sources=row["details"]))
        records+=len(entries)
    return dict(rounds=len(scans),checks=records,results=statuses)


def build(op):
    results={}
    for run in RUNS:
        if op=="pilot" and run!="single":
            continue
        path=BASE/("basis_"+run+".json.gz")
        if op!="check":
            data=extract(run)
            analyze(run,data)
            if not path.exists():
                save(path,data)
            require(read(path)==data,"earlier readings drifted")
        results[run]=analyze(run,read(path))
    report=dict(public_only=True,authenticated_accounts=False,execution_permitted=False,runs=results)
    if op!="pilot":
        for p in (APP/"basis_validation.json",ROOT/"v2evidence/basis_validation.json"):
            if op=="publish":
                save(p,report)
            require(read(p)==report,"published mismatch")
    return results


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("action",choices=["check","pilot","publish"])
    data=build(cli.parse_args().action)
    for key,r in data.items():
        print(key,r["rounds"],r["checks"],[x["states"] for x in r["results"]])
