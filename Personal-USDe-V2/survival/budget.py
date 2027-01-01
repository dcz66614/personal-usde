"""Offline catalogue of illustrative loss budgets. The private account reader is never invoked."""
from pathlib import Path
import argparse
import sys
from .common import ROOT,artifact,export_csv

sys.path.insert(0,str(ROOT/"Muse-USDe"))
from muse_watch.budget import Scenario,SHOCKS,report


def build(out):
    rows=[]
    for capital in (200,1000,5000,10000):
        for limit in (1,2,5,10,90):
            for expense in ("31","72","131"):
                for duration in (7,28,84):
                    for cash in ("0","4"):
                        for rate in ("5","13","25"):
                            z=report(Scenario(capital=str(capital),loss_pct=str(limit),all_in_bp=expense,
                                            days=duration,cash_pct=cash,gross_pct=rate))
                            for r in z["rows"]:
                                rows.append(dict(**z["scenario"],**r))
    export_csv(out/"budget_sensitivity.csv",rows)
    return artifact(out,"budget",dict(n=len(rows),base=report(Scenario()),
        note="Same isolated risk budget across venues. No authenticated account or trading. "
             "Cash and gross returns are annualized scenario assumptions, not predictions."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    x=build(p.parse_args().out)
    print(x["n"])
