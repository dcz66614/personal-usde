"""Freeze the four standalone public quarterly screen observations and recompute costs."""
from __future__ import annotations
import sys
from pathlib import Path
from collections import Counter
from .common import ROOT,CAPTURE,read,artifact,export_csv,day
sys.path.insert(0,str(ROOT/"Muse-USDe"))
from muse_watch.term import Limits,report,VENUES,COINS


def build(out):
    bill=read(CAPTURE/"macro"/"t_bill.json.gz")["rows"]
    stamp="2026-12-24"
    quote=float(bill[stamp])
    records=[]
    sources=[]
    for v in VENUES:
        raw=read(CAPTURE/"terms"/(v+".json.gz"))
        for page in raw:
            for key,item in page["pages"].items():
                if not stamp<day(item["begin"])<="2026-12-27":
                    raise ValueError("cash quote timing")
                sources.append(dict(venue=v,symbol=page.get("contract"),part=key,
                       **{k:i for k,i in item.items() if k!="rows"}))
        for face in (25,100,500,1000,5000):
            for slip in (5.,20.):
                for wire in (0.,20.):
                    c=Limits(face=face,slip_bp=slip,bill_pct=quote,wire_bp=wire)
                    for row in report(v,COINS,raw,c):
                        records.append(dict(slip_bp=slip,wire_bp=wire,reference_pct=quote,
                                     reference_day=stamp,**row))
    if len(records)!=320 or len(sources)<64:
        raise ValueError("scope")
    export_csv(out/"terms_sources.csv",sources)
    export_csv(out/"terms_grid.csv",records)
    primary=[r for r in records if r.get("face")==100 and r["slip_bp"]==5 and r["wire_bp"]==0]
    export_csv(out/"terms_primary.csv",primary)
    return artifact(out,"terms",dict(reference_day=stamp,reference_pct=quote,
           primary=primary,outputs=len(records),screens=dict(Counter(r["mode"] for r in records)),
           note="Four independently timed snapshots; calendars, costs and USD proxy differ. Not executable prices."))


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    x=build(p.parse_args().out)
    print(x["screens"])
