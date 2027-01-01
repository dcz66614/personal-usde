"""Boros rate market catalogue. No addresses or user inputs requested."""
from pathlib import Path
import argparse
import urllib.parse
import time
from .collect_atlas import URLS,fetch
from .common import save,read

ROOT="https://api-boros.pendle.finance/apis/v1/markets"


def capture(dest):
    dest.mkdir(parents=True,exist_ok=True)
    resume=None
    seen=set()
    for page in range(20):
        key=f"rates_{page:02d}"
        p=dest/(key+".json.gz")
        args={"limit":100}
        if resume is not None:
            args.update(resumeToken=resume)
        URLS[key]=ROOT+"?"+urllib.parse.urlencode(args)
        if not p.exists():
            if page:
                time.sleep(1.75)
            q=fetch(key)
            save(p,q)
        data=read(p)["rows"]
        if any(x["marketId"] in seen for x in data["results"]):
            raise ValueError("repeat page")
        seen.update(x["marketId"] for x in data["results"])
        print(page+1,len(seen),bool(data.get("resumeToken")),flush=True)
        resume=data.get("resumeToken")
        if not resume:
            return
    raise ValueError("page cap")


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("folder",type=Path)
    capture(cli.parse_args().folder)
