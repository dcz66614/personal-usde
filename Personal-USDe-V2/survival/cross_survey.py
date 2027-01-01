"""Cross-venue diagnostic, never a claim of equivalence, cross-margin credit or simultaneous liquidity."""
from __future__ import annotations
import argparse
from collections import defaultdict
from pathlib import Path
from .collect_after import VENUES
from .common import CAPTURE, read, export_csv, artifact
from .receipt_audit import observed_contracts, pages, pairs
from .forward import frames, scenarios, batches, episode, describe


def link(a,b,tolerance):
    """A provides spot, B provides the short. Do not use futures prices from the spot venue."""
    if (a["venue"]==b["venue"] or a["coin"]!=b["coin"] or
        a["kind"]!=b["kind"] or a["kind"]!="linear" or a["assumption"]!=b["assumption"]
        or a["assumption"]!="USDT" or tolerance not in (5000,20000)):
        raise ValueError("not a comparable pair")
    t=max(a["asof"],b["asof"])
    times=[a["clocks"][0],*b["clocks"][1:]]
    skew=max(times)-min(times)
    if skew>tolerance or max(times)>t+2000 or t-min(times)>20000:
        return None
    sb,sa,bs,as_=a["spot_book"]
    fb,fa,bf,af=b["perp_book"]
    return dict(venue=b["venue"],spot_venue=a["venue"],coin=b["coin"],
                asof=t,spot_book=a["spot_book"],perp_book=b["perp_book"],mark=b["mark"],unit=b["unit"],
                edge=fb/sa-1,reverse_edge=fa/sb-1,mark_edge=b["mark"]/sa-1,
                quality=a["quality"]+"+"+b["quality"],skew=skew,
                spot_rules=a["spot_rules"],contract_rules=b["contract_rules"])


def replay(dates,by,verified,cap=5000):
    modes=[x for x in scenarios() if x.name=="primary" or x.name=="single"]
    groups=defaultdict(list)
    tally=defaultdict(int)
    summary=[]
    names=[]
    choices=[]
    all_stats=[]
    for src in VENUES:
        for dst in VENUES:
            if src==dst:
                continue
            common=sorted({c for a,c in by if a==src}&{c for a,c in by if a==dst})
            active=joined=0
            for c in common:
                a,b=by[src,c],by[dst,c]
                z={}
                for i in sorted(a.keys()&b.keys()):
                    active+=1
                    x=link(a[i],b[i],cap)
                    if x is not None:
                        z[i]=x
                        joined+=1
                if not z:
                    continue
                values=[x["edge"] for x in z.values()]
                counters={n:sum(e>n/10000.+1.e-12 for e in values) for n in (10,31,72)}
                names.append(dict(cap_ms=cap,spot=src,swap=dst,coin=c,n=len(values),
                              time_quality=next(iter(z.values()))["quality"],
                              above10=counters[10],above31=counters[31],above72=counters[72],
                              max_edge=max(values),max_abs_mark=max(abs(x["mark_edge"]) for x in z.values())))
                for mode in modes:
                    n=counters[mode.threshold]
                    if not n:
                        continue
                    tally[mode]+=n
                    if n<mode.consecutive:
                        continue
                    for i in batches(z,mode):
                        r=episode(dates,(dst,c),z,i,mode,verified.get((dst,c)))
                        r.update(cap_ms=cap,signal_skew_ms=z[i]["skew"],
                                  identity_verified=False,cross_credit=0,
                                  review_extreme=abs(r["marked_bp"])>=200)
                        groups[mode].append(r)
                        choices.append(r)
            all_stats.append(dict(cap_ms=cap,spot=src,swap=dst,common_codes=len(common),
                                  simultaneous_rounds=active,aligned=joined,skipped=active-joined))
    for mode in modes:
        summary.append(dict(cap_ms=cap,**describe(mode,"cross",tally[mode],groups[mode])))
    return summary,choices,all_stats,names


def build(out):
    scans=read(CAPTURE/"muse/night_survey.json.gz")["scans"]
    raw,_,gaps=pages()
    valid,_,_=pairs(observed_contracts(scans),raw,gaps)
    dates,by=frames(scans)
    reports=[[] for _ in range(4)]
    for cap in (5000,20000):
        for part,result in zip(reports,replay(dates,by,valid,cap)):
            part.extend(result)
    for title,rows in zip(("cross_summary","cross_trials","cross_pairs","cross_names"),reports):
        export_csv(out/(title+".csv"),rows,keys=None if rows else ["cap_ms","spot","swap","coin","state"])
    return artifact(out,"cross_survey",dict(summary=reports[0],inputs=reports[2],
            limits="Same code only. Asynchronous snapshots. No proven custody identity, delivery, order or margin credit."))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    print(build(cli.parse_args().out)["inputs"])
