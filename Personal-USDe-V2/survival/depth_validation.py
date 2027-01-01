"""Freeze the two named public-only depth sessions. No account files are read."""
import argparse
import hashlib
import json
import re
import sys
from .common import ROOT,CAPTURE,read,save

APP=ROOT/"Muse-USDe"
sys.path.insert(0,str(APP))
from muse_watch.depth_status import records,inspect
from muse_watch.config import FROZEN

PUB=CAPTURE/"muse"
MARKERS={
    "START":"symbols seconds assumptions holdback spot_fee future_fee cadence_s account_linked",
    "SAMPLE":"modes revision state review observations",
    "END":"seconds samples verified review_clocks counts missing failure shutdown_clean modes"
}
FIELDS=set(("ages_ms coin consecutive engine_clocks entry_bp entry_fx_bp estimated_rate flat_fx_scenario_bp "
    "flat_usdt_scenario_bp fx_paid_usdc inverse_width_bp issues mark_index_bp round_fx_bp round_trip_bp "
    "skew_ms spot_index_bp spot_minus30_loss_before_exit_cost spot_paid_usdt spot_width_bp stage "
    "to_reported_funding_s unhedged_cost_at_risk").split())


def verify():
    pins=read(ROOT/"v2evidence/depth_versions.json")["sha256"]
    if len(pins)!=13:
        raise ValueError("unexpected version count")
    for rel,checksum in pins.items():
        if ((rel not in {"requirements.txt","watch.json"} and not re.fullmatch(r"muse_watch/[a-z_]+\.py",rel))
             or hashlib.sha256((APP/rel).read_bytes()).hexdigest()!=checksum):
            raise ValueError("producer differs")


def screen(rows):
    for msg in rows:
        if set(msg)!=(set(MARKERS[msg["phase"]].split())|set(FROZEN)|{"phase","utc"}):
            raise ValueError("unexpected record")
        if "assumptions" in msg and msg["assumptions"]!=dict(face=100,slip_bp=5.,edge_bp=65.,loss_limit=None):
            raise ValueError("changed assumptions")
        for x in msg.get("observations",[]):
            if set(x)-FIELDS:
                raise ValueError("unexpected fields")
        if re.search("credential|bearer |password|email|private|/users/|api[-_]key|@|\\\\",json.dumps(msg),re.I):
            raise ValueError("unrelated material")
    return inspect(rows)


def digest(name,export=False):
    path=PUB/("depth_"+name+".json.gz")
    if export:
        data=list(records(ROOT/"output"/("depth_"+name+".jsonl")))
        audit=screen(data)
        if not audit["ended"]:
            raise ValueError("unfinished public session")
        if path.exists() and read(path)!=data:
            raise ValueError("changed data")
        if not path.exists():
            save(path,data)
    data=read(path)
    audit=screen(data)
    return dict(run=name,earlier_build=name=="test",summary=audit,
                shutdown_clean=data[-1]["shutdown_clean"],counter=data[-1]["counts"])


def build(operation):
    verify()
    if operation=="pilot":
        return [digest("test",True)]
    x=[digest("test"),digest("night",operation=="publish")]
    report=dict(public_only=True,vm_deployment=False,account_used=False,uptime_24h_established=False,observations=x)
    for target in (APP/"depth_validation.json",ROOT/"v2evidence/depth_validation.json"):
        if operation=="publish":
            save(target,report)
        elif read(target)!=report:
            raise ValueError("published data differ")
    return x


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("operation",choices=("pilot","publish","check"))
    for r in build(p.parse_args().operation):
        print(r["run"],r["summary"]["samples"],r["summary"]["states"],r["summary"]["phase"])
