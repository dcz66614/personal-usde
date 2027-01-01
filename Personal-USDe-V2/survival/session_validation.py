"""Compare public session receipts and their source console rows. Do not accept private sessions."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from .common import ROOT,CAPTURE,read,save
APP=ROOT/"Muse-USDe"
sys.path.insert(0,str(APP))
from muse_watch.receipt import slim,read_shift,lines,utc_ms,MODE
from muse_watch.config import dumps,reject_dup
from muse_watch.handover import handover

MARKET=("korea","marks","scout_Bybit","scout_OKX")
PROBES={
 "marks":("session_marks48.jsonl","mark_only_48",MARKET,95),
 "all":("session_all.jsonl","allPublic48/run-public",MARKET+("depth","survey","watch"),330)
}


def require(ok,why):
    if not ok:
        raise ValueError(why)


def public(first,channels):
    require(first.get("channel")=="session" and first.get("kind")=="START","session")
    require(first.get("accounts")==[] and first.get("private_output") is False
            and first.get("delivery") is False,"not public")
    require(sorted(first["channels"])==sorted(channels),"scope")
    require(all(first.get(k) is v for k,v in MODE.items()),"boundaries")


def inspect_console(path,receipt,channels):
    tape=[]
    with path.open("r",encoding="utf-8-sig") as f:
        for n,line in enumerate(f,1):
            item=json.loads(line,object_pairs_hook=reject_dup)
            if n==1:
                public(item,channels)
            require(item["channel"] in {*channels,"session"} and not item.get("receipt_gap"),"unplanned")
            require(item["receipt_seq"]==n and item["receipt_format"]==1,"clock")
            require(item["focus"]["clears_nothing"] and item["focus"]["liquidation_confirmed"] is False,
                    "wrong interpretation")
            tape.append(slim(item,n))
    normalized=[r for r,_ in lines(receipt)]
    require(tape and tape==normalized,"receipt mismatch")
    return tape


def evaluate(rows,channels,planned):
    require(rows and sorted(rows[0]["lanes"])==sorted(channels),"start lanes")
    require(all(r["channel"] in {*channels,"session"} for r in rows),"unexpected channel")
    require(rows[-1]["kind"]=="FINISHED","missing terminal")
    with TemporaryDirectory(prefix="usde-session-") as p:
        receipt=Path(p)/"receipt.jsonl"
        receipt.write_bytes(("".join(dumps(r)+"\n" for r in rows)).encode())
        result=read_shift(receipt,now=utc_ms(rows[-1]["utc"]),limit=1)
        digest=handover(receipt,now=utc_ms(rows[-1]["utc"]),hours=planned/3600.,expected=channels)
        require(not digest["missing_requested"] and not digest["account_lanes"] and
                digest["records"]==len(rows) and digest["stale_union_ms"]<=digest["source_sum_ms"] and
                digest["level3_rows"]==sum(r["priority"]==3 for r in rows),"handover")
        result["handover"]=digest
    require(set(result["ended"])==set(channels),"missing end proof")
    require(result["elapsed_s"]>=planned-2 or result["session_exit"]!=0,"short without notice")
    require(all(d["observed_rows"]==d["reported_rows"] for d in result["ended"].values()),
            "row count mismatch")
    require(result["session_exit"]==2 or not result["issues"],"unreported check failure")
    return {k:v for k,v in result.items() if k not in
            ("records_after_cursor","review_page","next_after","more","read_age_ms")}


def build(op):
    ans={}
    for key,(console,folder,channels,planned) in PROBES.items():
        if op=="pilot" and key!="marks":
            continue
        dest=CAPTURE/"muse"/("session_"+key+".json.gz")
        if op!="check":
            source=ROOT/"output"
            rows=inspect_console(source/console,source/folder/"receipt.jsonl",channels)
            evaluate(rows,channels,planned)
            if not dest.exists():
                save(dest,rows)
            require(read(dest)==rows,"source drift")
        ans[key]=dict(planned_s=planned,**evaluate(read(dest),channels,planned))
    report=dict(public=True,accounts_read=False,no_delivery=True,vm_installed=False,
                inputs="Fixed metadata derived from public sessions. No balances or account information.",
                sessions=ans)
    if op!="pilot":
        for f in (ROOT/"v2evidence/session_validation.json",APP/"session_validation.json"):
            if op=="publish":
                save(f,report)
            require(read(f)==report,"summary mismatch")
    return ans


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("op",choices=["pilot","publish","check"])
    for key,d in build(parser.parse_args().op).items():
        print(key,d["session_exit"],d["records"],d["heartbeats"],d["issues"])
