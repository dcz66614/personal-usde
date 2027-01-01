"""Second read on the same Monday blocks, current historical unstake setting only."""
import time
from pathlib import Path
from .weekly import context,join
from .holders import durations
from .collect_capital import FIELDS,eth_read
from .common import CAPTURE,day,save,read


def todo():
    x=context()
    done=durations(x)
    anchor=join(x)
    start=min(anchor)
    rows=[dict(date=day(t),block=r["block"],timestamp=r["ts"]) for t,r in anchor.items() if t>start and t not in done]
    if not 1<=len(rows)<=146:
        raise ValueError("missing observation set")
    return rows


def collect(out):
    if out.resolve()!=CAPTURE/"wwait":
        raise ValueError("dedicated path")
    out.mkdir(exist_ok=True)
    wanted=todo()
    p=out/"plan.json"
    if not p.exists():
        save(p,wanted)
    if read(p)!=wanted:
        raise ValueError("changed block plan")
    address,data=FIELDS["cooldown"]
    n=0
    begun=time.monotonic()
    for row in wanted:
        z=out/(row["date"]+".json.gz")
        if z.exists():
            continue
        if n:
            time.sleep(90)
        v,source=eth_read(row["block"],"cooldown")
        if not 0<=int(v)<=90*86400:
            raise ValueError("unsupported cooldown")
        save(z,dict(**row,address=address,call=data,seconds=int(v),source=source))
        n+=1
        if n==1 or not n%10:
            print(n,len(wanted),row["date"],v,flush=True)
    print("observations",n,"elapsed_s",round(time.monotonic()-begun,2),flush=True)


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    collect(p.parse_args().out)
