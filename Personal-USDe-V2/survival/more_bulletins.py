"""Sequential, deliberately in-sample stress test of a partial bulletin archive."""
from __future__ import annotations
from .bulletins import blocks
from .common import read,ROOT,CAPTURE,artifact,rates,export_csv,timestamp
from .rotation import load, signals, Scenario, POLICIES, run
from .collect_history import products


def chained(seed,expansion):
    if not 1<=len(expansion)<=4:
        raise ValueError("scope")
    seen={r["ref"] for r in seed}
    full=list(seed)
    for add in expansion:
        if not add:
            raise ValueError("empty wave")
        for item in add:
            if (item["ref"] in seen or item["focus"] not in item["symbols"] or
                 timestamp(item["published"][:10])>=timestamp(item["one_leg_utc"])):
                raise ValueError("announcement selection")
            seen.add(item["ref"])
            full.append(item)
        yield list(full)


def build(out):
    market,_=load("Binance","linear")
    daily=signals(market)
    focus=set(products(read(CAPTURE/"pulse"/"spec.json.gz"))[0])
    cfg=Scenario(venue="Binance",fee_future=.0005)
    groups=read(ROOT/"v2evidence/binance_expansion.json")
    original=read(ROOT/"v2evidence/binance_bulletins.json")
    q=rates()
    result=[]
    exits=[]
    for i,history in enumerate(chained(original,groups),1):
        for lag in (2,5):
            forbidden=blocks(history,lag)
            for rule in POLICIES:
                if rule.label in ("cash","BTC","ETH"):
                    continue
                row,ledger,_=run(market,daily,q,cfg,rule,focus,exclusions=forbidden)
                hit=[d for d in ledger if d["exit_reason"]=="notice"]
                exits.extend(dict(wave=i,delay=lag,rule=rule.label,**d) for d in hit)
                result.append(dict(wave=i,delay=lag,records=len(history),forced=len(hit),**row))
    export_csv(out/"more_bulletins_paths.csv",result)
    export_csv(out/"more_bulletins_exits.csv",exits,keys=None if exits else ["wave","delay"])
    return artifact(out,"more_bulletins",dict(cases=result,
             limitation="After-the-fact archive expansion, never full historical coverage."))


if __name__=="__main__":
    import argparse
    from pathlib import Path
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    build(p.parse_args().out)
