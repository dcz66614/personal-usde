"""Verify independent VM signal implementation from the exact labelled research inputs."""
import argparse
from collections import Counter
from contextlib import contextmanager
from math import fsum
from pathlib import Path
import sys
from .collect_history import products
from .common import CAPTURE,ROOT,read,artifact,HOUR
from .warning import BINS,load
from .triage import features


def build(out):
    root=ROOT/"Muse-USDe"
    if (root/"early.json").read_bytes()!=(out/"triage_model.json").read_bytes():
        raise ValueError("watch parameters mismatch")
    sys.path.insert(0,str(root))
    try:
        from muse_watch import early
        if Path(early.__file__).resolve().parent!=root/"muse_watch":
            raise RuntimeError("wrong handoff")
    finally:
        sys.path.pop(0)
    fit=early.model()
    coins=products(read(CAPTURE/"pulse"/"spec.json.gz"))[0]
    counts=Counter()
    for coin in coins:
        m,s,o=load(coin)
        for y,(start,end) in BINS.items():
            for t in range(start,end-5*HOUR,HOUR):
                row=features(t,m,s,o)
                if row is None:
                    continue
                _,bins,flags=row
                score=fsum(w[str(x)] for w,x in zip(fit["weights"],bins))
                live=early.observe_at(t,m,s,o,fit)
                if score!=live["score"] or flags[2]!=live["two_or_more"]:
                    raise ValueError("replay disagreement "+coin+" "+str(t))
                counts[y]+=1
    return artifact(out,"triage_check",dict(matches=counts,assets=coins,
               check="Numerical ranking and flag on training/evaluation clocks only. No network."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    print(build(p.parse_args().out)["matches"])
