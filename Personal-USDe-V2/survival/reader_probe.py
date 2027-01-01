"""Generate an entirely local playwright-cli check for the static Chinese reader."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from .reader import ROOT,RESULTS,PAGES,read_csv,collateral_grid,collateral_vectors
from .budget import Scenario,report

IN_KEYS="capital loss_pct already_at_risk free_reserve_pct spot_cost_per_face buffer_bp all_in_bp convergence_bp cash_pct gross_pct days face_step min_face shock".split()
OUT_KEYS="face cash_per_face_with_pad occupied required_gross_pct gross_funding all_in_cost cash_on_occupied hedge_pnl extra_over_cash".split()


def vectors(base):
    rows=read_csv(base,"budget_sensitivity")
    if len(rows)!=6480:
        raise ValueError("unexpected calibration")
    checks=[[float(r[k]) for k in IN_KEYS+OUT_KEYS] for r in rows]
    for n in range(60):
        cfg=Scenario(capital=f"{200+n*13.87:.2f}",loss_pct=str(1+n%7),already_at_risk=str(n%15),
                     free_reserve_pct=str(15+n),spot_cost_per_face=f"{1+(n%9)/10000:.4f}",
                     buffer_bp=str(50+n),all_in_bp=str(27+n),convergence_bp=str(-20+n),cash_pct="3.23",
                     gross_pct=str(24-n),days=n+1,face_step=str((n%20+1)/100),min_face=str((n%11)))
        shock=f"{1+n*.03:.2f}"
        r=report(cfg,(shock,))
        merged={**vars(cfg),**r["rows"][0]}
        checks.append([float(merged[k]) for k in IN_KEYS+OUT_KEYS])
    return checks


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--results",type=Path,default=RESULTS)
    p.add_argument("--out",type=Path,default=ROOT/"output/ui55/check.js")
    a=p.parse_args()
    payload=json.dumps(vectors(a.results),allow_nan=False,separators=(",",":"))
    source=(PAGES/"check.js").read_text(encoding="utf-8").replace('"@@VECTORS@@"',payload)
    refs=collateral_vectors(a.results,collateral_grid(a.results))
    source=source.replace('"@@CREDIT@@"',json.dumps(refs,separators=(",",":")))
    a.out.parent.mkdir(parents=True,exist_ok=True)
    a.out.write_text(source,encoding="utf-8")
    print("playwright-cli local probe",a.out.name,len(payload))


if __name__=="__main__":
    main()
