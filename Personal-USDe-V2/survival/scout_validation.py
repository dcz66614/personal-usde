"""Verification of preselected, finite, public-only mark runs. Never searches for accounts or logs."""
from __future__ import annotations
import argparse
from collections import Counter
from datetime import datetime
import json
import re
from .common import CAPTURE,ROOT,read,save

APP=ROOT/"Muse-USDe"
OUTPUT=ROOT/"output"
PUB=CAPTURE/"muse"
PERMISSIONS=dict(paper_only=True,live=False,broker_submission=False,orders_allowed=False)
PUBLIC=dict(PERMISSIONS,account_known=False,permission="PUBLIC_READ_ONLY")
GROUPS={
    "scout":[("s51ok","scout_okx_pilot","OKX",75),("s51by","scout_bybit_pilot","Bybit",75),
             ("s51two","scout_combined","session",380)],
    "binance_mark":[("bn49test","binance_mark_pilot","Binance",70),
                    ("bn49long","binance_mark_interrupted","Binance",4500),
                    ("bn49repair","binance_mark","Binance",4500)]
}
REPORT="counters current frames issues max_ahead_ms max_clock_ahead_ms max_interval_ms max_lag_ms max_positive_lag_ms max_updates min_updates prices ready stale symbols unrelated_frames"
EXTRA={
 "BEGIN":"available catalog_utc level_rules mark_only max_age_ms missing_coins seconds symbols with_index",
 "SAMPLE":"awaiting_ack "+REPORT,
 "END":"attempts by_symbol close_ms complete coverage_proven running sampled_through seconds selected_stream_check shutdown_clean "+REPORT,
 "REVIEW":"asof continuous_ms criteria index last_change mark mark_index previous_ms reference_ms rise simulation symbol",
 "MISSING_UPDATES":"account_cleared affected counts interval_ms returned stale symbol symbols",
 "GAP":"reason symbols symbol attempt status error category",
 "DATA_RESUMED":"account_cleared symbols",
 "CATALOG_REVIEW":"new_listing_proven not_in_starting_directory symbols",
}
ALLOWED_FIELDS={k:set(PUBLIC)|{"priority","utc","phase","source","venue"}|set(v.split()) for k,v in EXTRA.items()}
LANES={"scout_OKX","scout_Bybit"}


def ensure(condition,detail):
    if not condition:
        raise ValueError(detail)


def stamp(x):
    t=datetime.fromisoformat(x)
    ensure(t.tzinfo is not None and t.utcoffset().total_seconds()==0,"UTC evidence")
    return t.timestamp()


def read_public(key):
    if key not in {r[0] for records in GROUPS.values() for r in records}:
        raise ValueError("unknown public test")
    raw=(OUTPUT/(key+".jsonl")).read_bytes()
    s=raw.decode("utf-16" if raw[:2] in (b"\xff\xfe",b"\xfe\xff") else "utf-8-sig")
    return [json.loads(z) for z in s.splitlines() if z.strip()]


def check_text(x):
    s=json.dumps(x,ensure_ascii=False,allow_nan=False)
    if re.search(r"credential|bearer |password|email|/users/|api[-_]key|@|\\|mark_ref|passphrase|\btoken\b|balances?|positions?|api[-_]secret",s,re.I):
        raise ValueError("non-market fields")


def audit(rows,venue,secs,expanded=True,old=False,aborted=False):
    ensure(venue in ("OKX","Bybit","Binance"),"venue")
    ensure(rows and rows[0].get("phase")=="BEGIN" and rows[-1].get("phase")=="END","missing boundary")
    begin,end=rows[0],rows[-1]
    names=begin["symbols"]
    ensure(isinstance(names,list) and 1<=len(names)==len(set(names))<=4000,"directory")
    suffix="-USDT-SWAP" if venue=="OKX" else "USDT"
    ensure(all(re.fullmatch(r"[A-Z0-9\u3400-\u9fff]{1,24}"+suffix,s) for s in names),"symbol")
    ensure(begin["seconds"]==secs,"duration")
    phases,alerts,priorities=Counter(),Counter(),Counter()
    clock=0
    counts=[]
    samples=[]
    for row in rows:
        phase=row["phase"]
        ensure(all(row.get(k)==v and type(row[k])==type(v) for k,v in PUBLIC.items()),"public rows only")
        ensure(phase in ALLOWED_FIELDS and set(row)<=ALLOWED_FIELDS[phase],"schema "+str(phase))
        ensure(row.get("venue","Binance")==venue,"mixed markets")
        ensure(row["source"]==("BINANCE_MARK" if venue=="Binance" else "SCOUT"),"source")
        ensure(row.get("simulation",False) is False,"fixture")
        t=stamp(row["utc"])
        ensure(t>=clock,"reordered")
        clock=t
        phases[phase]+=1
        if phase=="REVIEW":
            ensure(row["symbol"] in names,"alert scope")
            alerts[row["symbol"]]+=1
            priorities[str(row["priority"])]+=1
            ensure(row["priority"] in (2,3),"alert severity")
        if phase in ("SAMPLE","END"):
            ensure(row["symbols"]==len(names) and set(row["stale"])<=set(names) and
                   row["current"]==len(names)-len(row["stale"]),"coverage")
            counts.append(row["prices"])
            if phase=="SAMPLE":
                samples.append(row["current"])
    ensure(phases["BEGIN"]==phases["END"]==1 and len(samples)>0,"boundary or sample")
    ensure(counts==sorted(counts) and counts[-1]>0,"update count")
    legacy_end=old and venue=="Binance" and secs==70 and "complete" in end and "running" not in end
    ensure(legacy_end or end.get("running") is False,"no end")
    if aborted:
        ensure(old and venue=="Binance" and secs==4500 and end["seconds"]<secs-1
               and end["shutdown_clean"] is False and not end["selected_stream_check"]
               and end["issues"].get("schema_or_clock")==1,"unexpected interruption")
    else:
        ensure(end["seconds"]>=secs-1,"partial run")
    passed=end.get("selected_stream_check",end.get("complete"))
    ensure(isinstance(passed,bool),"no stream assessment")
    if passed:
        ensure(end["shutdown_clean"] is True and not end["stale"] and not sum(end["issues"].values()),"false pass")
    counters=end["counters"]
    for n in ("2","3"):
        ensure(priorities[n]==counters.get("alert_"+n,0),"alert count")
    by=end.get("by_symbol")
    if expanded:
        ensure(set(by)==set(names),"no terminal detail")
        nums=[x["n"] for x in by.values()]
        ensure(sum(nums)==counts[-1] and min(nums)==end["min_updates"] and
               max(nums)==end["max_updates"],"symbol totals")
        ensure(all(v["alerts"]==alerts[s] for s,v in by.items()),"alert totals")
    check_text(rows)
    return dict(venue=venue,earlier_build=old,planned_seconds=secs,ended_early=aborted,start=begin["utc"],end=end["utc"],
                sampled_through=end.get("sampled_through"),seconds=end["seconds"],
                selected=len(names),at_end=end["current"],min_sample_current=min(samples),
                covered_samples=sum(i==len(names) for i in samples),samples=len(samples),ready=end["ready"],
                prices=counts[-1],min_updates=end["min_updates"],max_updates=end["max_updates"],
                alert_symbols=len(alerts),review=priorities["2"],urgent=priorities["3"],
                counters=counters,issues=end["issues"],max_interval_ms=end.get("max_interval_ms"),
                max_lag_ms=end.get("max_lag_ms",end.get("max_positive_lag_ms")),
                payload_bytes_per_24h_estimate=(round(counters["payload_bytes"]*86400/end["seconds"])
                    if "payload_bytes" in counters else None),
                shutdown_clean=end["shutdown_clean"],stream_check=passed)
def merged(rows,secs):
    ensure(rows[0]["kind"]=="START" and rows[-1]["kind"]=="FINISHED","session markers")
    first,end=rows[0],rows[-1]
    ensure(first["accounts"]==[] and first["private_output"] is False and
           first["delivery"] is False and set(first["channels"])==LANES,"public only")
    ensure(end["binance_link"] is None and not end["comparisons"] and not end["demo"]
          and end["running"] is False and set(end["lanes"])==LANES,"public end")
    for x in rows:
        ensure(x["channel"] in LANES|{"session"} and
               all(x.get(k) is v for k,v in PERMISSIONS.items()),"unexpected scope")
        ensure(x["kind"] in {"START","ROW","HEARTBEAT","STALE","RECEIVING_AGAIN","ENDED","FINISHED"},
               "unrecognized session output")
        if x["kind"]=="ROW":
            ensure(x["channel"] in LANES,"row source")
    result=[]
    for name in sorted(LANES):
        venue=name.split("_")[1]
        data=[x["data"] for x in rows if x["kind"]=="ROW" and x["channel"]==name]
        r=audit(data,venue,secs,False)
        ensure(len(data)==end["lanes"][name]["rows"],"missing rows")
        result.append(dict(r,session_rc=end["exit_code"],reader_rc=end["lanes"][name]["exit_code"]))
    check_text(rows)
    return result


def digest(key,tag,venue,secs,export):
    path=PUB/(tag+".json.gz")
    data=read_public(key) if export else read(path)
    report=merged(data,secs) if venue=="session" else [audit(data,venue,secs,True,"pilot" in tag or "_interrupted" in tag,tag.endswith("_interrupted"))]
    if export:
        if path.exists() and read(path)!=data:
            raise ValueError("changed evidence")
        if not path.exists():
            save(path,data)
        ensure(read(path)==data,"write verification")
    return [dict(case=tag,**r) for r in report]


def build(group,op):
    result=[]
    for key,tag,venue,secs in GROUPS[group]:
        if op=="pilot" and "pilot" not in tag and "_interrupted" not in tag:
            continue
        result.extend(digest(key,tag,venue,secs,op!="check"))
    if op!="pilot":
        report=dict(public_only=True,vm_deployment=False,account_used=False,
                    uptime_24h_established=False,observations=result)
        for path in (APP/(group+"_probe.json"),ROOT/"v2evidence"/(group+".json")):
            if op=="publish":
                save(path,report)
            ensure(read(path)==report,"reference mismatch")
    return result


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("group",choices=list(GROUPS))
    p.add_argument("op",choices=("pilot","publish","check"))
    a=p.parse_args()
    for r in build(a.group,a.op):
        print(r["case"],r["venue"],r["prices"],r["at_end"],r["selected"],r["stream_check"])
