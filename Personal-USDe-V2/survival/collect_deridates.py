"""Explicit pagination of the Deribit public delivery history.

Observed first page requested 1,000 but stopped at 100. Keep the first receipt unchanged.
"""
import argparse
from pathlib import Path
from .collect_deribit import get
from .common import read,save,CAPTURE,day,START,END,DAY


def additional(folder,c):
    first=read(folder/(c+"_delivery.json.gz"))
    rows={}
    sources=[]
    offset=0
    earliest="9999-12-31"
    for _ in range(24):
        if earliest<=day(START):
            break
        query=dict(index_name=c.lower()+"_usd",count=100,offset=offset)
        y,m=get("get_delivery_prices",query)
        data=y["data"]
        sources.append(m)
        if not data:
            raise ValueError("empty historical page")
        offset+=len(data)
        for x in data:
            k=x["date"]
            if k in rows and rows[k]!=x["delivery_price"]:
                raise ValueError("conflicting price")
            if day(START)<=k<day(END):
                rows[k]=x["delivery_price"]
        cursor=min(x["date"] for x in data)
        if cursor>=earliest:
            raise ValueError("stalled delivery page")
        earliest=cursor
    if any(rows.get(k)!=v for k,v in first["rows"].items()):
        raise ValueError("overlap disagrees")
    expected={day(t) for t in range(START,END,DAY)}
    miss=sorted(expected-rows.keys())
    return dict(coin=c,rows=rows,sources=sources,first_page=c+"_delivery.json.gz",missing=miss)


def main(folder):
    for c in ["BTC","ETH"]:
        target=folder/(c+"_all_dates.json.gz")
        if not target.is_file():
            data=additional(folder,c)
            save(target,data)
            print(c,len(data["rows"]),len(data["missing"]),len(data["sources"]),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("folder",type=Path)
    main(p.parse_args().folder)
