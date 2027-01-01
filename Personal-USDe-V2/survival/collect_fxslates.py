"""Collect one supplementary public spot book, exactly the dates in the 15s study."""
from urllib.error import HTTPError
from pathlib import Path
import time
from .collect_slates import plan, file, save, read, urls, download, CAPTURE, now, utc


def terms():
    days=sorted({x["day"] for x in plan()})
    if len(days)!=9:
        raise ValueError("unexpected calendar")
    return [dict(asset="USDC",day=d,kind="book_spot",group="conversion") for d in days]


def fetch(root):
    if root.resolve()!=CAPTURE/"fxslates":
        raise ValueError("designated destination")
    root.mkdir(parents=True,exist_ok=True)
    balance=1_000_000_000
    for term in terms():
        p=file(root,term)
        if p.exists():
            data=read(p)
            if data["plan"]!=term:
                raise ValueError("moved capture")
        else:
            try:
                data=download(term,root,balance)
            except HTTPError as e:
                if e.code!=404:
                    raise
                data=dict(plan=term,missing="HTTP_404",source=urls(term,"book_spot")[0],captured=utc(now()))
            save(p,data)
            time.sleep(3.)
        balance-=data.get("nbytes",0)
        print(p.name,balance,data.get("counts",data.get("missing")),flush=True)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("dest",type=Path)
    fetch(parser.parse_args().dest)
