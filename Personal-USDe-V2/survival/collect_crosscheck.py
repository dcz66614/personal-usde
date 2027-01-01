"""Independent Binance short-floor cases and USDe quote cross-checks."""
from pathlib import Path
import argparse
from .collect_binance import Throttle,prices
from .common import read,save,timestamp,DAY,START,END
from .collect_history import now
from lab.public import asset


def items(d):
    sel=sorted({(r["failed"]["date"],r["failed"]["coin"])
                for r in d["portfolio"]+d["sensitivity"]
                if r["status"]=="MODEL_FLOOR_BREACH" and r["venue"]=="Binance"})
    if len(sel)>50:
        raise ValueError("sample budget")
    for date,c in sel:
        t=timestamp(date)
        for k in ("spot","trade","mark"):
            yield f"{date}_{asset(c)}_{k}",c,k,t,t+DAY,"1m"
    yield "usde_daily","USDE","spot",START,END,"1d"


def collect(report,path):
    cases=items(read(report))
    path.mkdir(parents=True,exist_ok=True)
    api=Throttle(1.6,250)
    gaps=[]
    for label,c,k,a,b,ms in cases:
        p=path/(label+".json.gz")
        if p.exists():
            continue
        try:
            x=prices(asset(c)+"USDT",k,api,a,b,ms)
            save(p,x)
            print(label,len(x["rows"]),flush=True)
        except Exception as exc:
            gaps.append(dict(symbol=c,series=k,label=label,t=now(),error=repr(exc)[:180]))
            save(path/f"gaps-{gaps[0]['t']}.json",gaps)
            if len(gaps)>2 or getattr(exc,"code",0) in (401,403,418,429,451):
                raise
    print("requests",api.calls,"gaps",len(gaps))
    if gaps:
        raise SystemExit(2)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("report",type=Path)
    p.add_argument("folder",type=Path)
    a=p.parse_args()
    collect(a.report,a.folder)
