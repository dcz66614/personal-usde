"""Preselected synchronized times for the first 60 minutes and the first paired reduction."""
from __future__ import annotations
import argparse
from pathlib import Path
from .gate_book import ENTRY
from .collect_l2 import read_book


def entry_clocks(t):
    return sorted(set(range(t,t+60_001,100))|set(range(t+60_000,t+900_001,1000))
                  |set(range(t+900_000,t+3595001,5000)))


def fetch(dest):
    dest.mkdir(parents=True,exist_ok=True)
    for c,t in ENTRY.items():
        target=dest/(c+"-ok-entry.json.gz")
        if not target.exists():
            read_book(c,target,anchor=t,clocks=entry_clocks(t),bid_levels=40)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("dest",type=Path)
    args=cli.parse_args()
    fetch(args.dest)
