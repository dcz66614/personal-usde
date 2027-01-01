"""Offline reproducibility. Fixed inputs only. Never update the reference outputs in place."""
from __future__ import annotations
import argparse
from contextlib import contextmanager
import csv
import gc
from hashlib import sha256
from importlib import import_module
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from .common import ROOT, RESULTS

STAGES={
    "base":("macro","distribution","atlas","depth","events","rotation","bulletins","more_bulletins",
            "cashflow","attribution","failure","warning","scale","quarter","ladder","dated_ticks","ladder_ticks","slices","shift","shift_review",
            "expiry","deribit","alternatives","call_cover","onchain","spreads","regime","stress",
            "hourly","prepaid","negative","mix","transit","international","pairing","choice_cost"),
    "hold":("holders",),
    "premium":("premium","sync"),
    "micro":("corebook","rebudget","slates","stagger","fxslates"),
    "weekly":("weekly",),
    "wwait":("wwait",),
    "ptsize":("ptsize",),
    "venues":("split","trim","delay","pair_minutes","entry_lag"),
    "windows":("pulse","radar","resize","reversion","terms","budget"),
    "curves":("curve",),  # needs both weeks.csv and terms_primary.csv
    "triage":("triage","compare_early"),
    "needle":("needle","rebound","korea","unwind_loss","unwind_seconds","collateral_path"),
    "krw":("krw","dayrisk"),
    "queue":("queue_study","orphan"),
    "intraday":("intraday","alert15"),
    "reprice":("reprice",),  # needs m15_trades and m15_summary
    "capacity":("capacity",),  # needs orphan_decisions and frozen joint survey
    "forward":("receipt_audit","forward","cross_survey"),
    "exitcheck":("exitcheck",),  # needs forward_trials and confirmed rate events
    "sentinel":("sentinel",),  # needs rebound
}


@contextmanager
def offline():
    def reject(*args,**kwargs):
        raise RuntimeError("network not permitted during offline verification")
    with patch("socket.getaddrinfo",reject),patch("socket.create_connection",reject), \
         patch("socket.socket.connect",reject),patch("socket.socket.connect_ex",reject):
        yield


def files(out):
    return {p.name:p for p in out.iterdir() if p.is_file()}


def stamp(p):
    state=p.stat()
    return state.st_size,state.st_mtime_ns,state.st_ino


def build(out,stages=tuple(STAGES)):
    out=Path(out).resolve()
    out.mkdir(parents=True,exist_ok=True)
    with offline():
        for stage in stages:
            for name in STAGES[stage]:
                print("building",name,flush=True)
                before={k:stamp(p) for k,p in files(out).items()}
                import_module("survival."+name).build(out)
                after=files(out)
                changed=sorted(k for k,v in before.items() if k not in after or stamp(after[k])!=v)
                if changed:
                    raise ValueError(f"{name} changed earlier results: {changed[:10]}")
                if not set(after)-set(before):
                    raise ValueError("no output from "+name)
                gc.collect()
    found=files(out)
    print("offline research outputs",len(found),flush=True)
    return found


def compare(left,right):
    current,ref=files(Path(left)),files(Path(right))
    if current.keys()!=ref.keys():
        raise ValueError("coverage mismatch "+repr(sorted(current.keys()^ref.keys())[:15]))
    errors=[]
    for k in sorted(current):
        if sha256(current[k].read_bytes()).digest()!=sha256(ref[k].read_bytes()).digest():
            errors.append(k)
    if errors:
        raise ValueError("byte mismatch "+repr(errors[:40]))
    print("byte-identical rebuild",len(ref),"files",flush=True)


def reproduce():
    with TemporaryDirectory(prefix="usde-offline-") as folder:
        build(folder)
        compare(folder,RESULTS)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--new",type=Path,help="create a new, empty calculation folder")
    p.add_argument("--stages",nargs="+",choices=list(STAGES))
    a=p.parse_args()
    if a.new:
        if a.new.exists() and (not a.new.is_dir() or any(a.new.iterdir())):
            p.error("new folder must be empty")
        build(a.new,a.stages or tuple(STAGES))
    elif a.stages:
        p.error("partial build requires a fresh folder")
    else:
        reproduce()
