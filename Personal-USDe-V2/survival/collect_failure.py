"""Post-selection diagnostic. Retrieve prior and event day for every observed failed linear path."""
import argparse
import asyncio
from pathlib import Path
from .common import timestamp, read, save, DAY
from .collect_history import History, load_range, now


def cases(result):
    return sorted({(r["failed"]["date"],r["failed"]["coin"])
                   for category in ("portfolio","sensitivity")
                   for r in result[category]
                   if r["status"]=="MODEL_FLOOR_BREACH" and r["venue"]=="Bybit"})


async def collect(report,dest):
    dest.mkdir(parents=True,exist_ok=True)
    api=History(1.8)
    summary=[]
    for date,c in cases(read(report)):
        start=timestamp(date)-DAY
        for category,kind in (("linear","mark"),("linear","trade"),("spot","trade")):
            name=f"{date}_{c}_{category}_{kind}.json.gz"
            path=dest/name
            if path.exists():
                continue
            try:
                data=await load_range(api,category,c,kind,60000,start,start+2*DAY)
                save(path,data)
                print(name,len(data["rows"]),flush=True)
            except Exception as exc:
                summary.append(dict(name=name,t=now(),error=repr(exc)[:180]))
                save(dest/f"gaps-{summary[0]['t']}.json",summary)
                if api.client.stop_hosts or "Bybit 10006" in str(exc) or len(summary)>2:
                    raise
    print("requests",api.requests,"gaps",len(summary))
    if summary:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("report",type=Path)
    cli.add_argument("dest",type=Path)
    p=cli.parse_args()
    asyncio.run(collect(p.report,p.dest))
