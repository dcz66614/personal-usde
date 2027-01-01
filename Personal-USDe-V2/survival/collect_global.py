"""Additional direct venue observations of coin-margined listings and historic funding."""
import argparse
from pathlib import Path
import time
from urllib.parse import urlencode
from .collect_atlas import fetch, URLS, capture
from .common import save, read, START, END, DAY, HOUR, day, utc

KRAKEN=("PI_XBTUSD","PI_ETHUSD","PI_XRPUSD","PI_LTCUSD")
BASE="https://www.deribit.com/api/v2/public/get_funding_rate_history?"


def other(dest):
    urls=dict(gate_btc="https://api.gateio.ws/api/v4/futures/btc/contracts",
              bitget_uta="https://api.bitget.com/api/v3/market/instruments?category=COIN-FUTURES")
    for s in KRAKEN:
        urls[s]="https://futures.kraken.com/derivatives/api/v3/historicalfundingrates?symbol="+s
    URLS.update(urls)
    capture(dest,list(urls))


def bitget(dest):
    symbols=read(dest/"bitget_uta.json.gz")["rows"]["data"]
    for x in symbols:
        if x["type"]!="perpetual" or x["status"]!="online" or x["category"]!="COIN-FUTURES":
            continue
        from lab.public import asset
        c=asset(x["baseCoin"])
        if x["symbol"]!=c+"USD_CM":
            raise ValueError("unverified CM market")
        n=0
        prev=None
        for cursor in range(1,7):
            key=f"bitget_{c}_{cursor}"
            params=dict(category="COIN-FUTURES",symbol=x["symbol"],cursor=cursor,limit=100)
            URLS[key]="https://api.bitget.com/api/v3/market/history-fund-rate?"+urlencode(params)
            path=dest/(key+".json.gz")
            if not path.exists():
                time.sleep(1.45)
                page=fetch(key)
                save(path,page)
            else:
                page=read(path)
            records=page["rows"]["data"]["resultList"]
            for r in records:
                stamp=int(r["fundingRateTimestamp"])
                if r["symbol"]!=x["symbol"] or prev is not None and prev<=stamp:
                    raise ValueError("non-chronological or ambiguous instrument")
                n+=1
                prev=stamp
            if len(records)<100 or prev<=END-84*DAY:
                break
        print(c,n,utc(prev) if prev else None,flush=True)


def deribit(dest):
    for c in ("BTC","ETH"):
        symbol=c+"-PERPETUAL"
        n=0
        rows=[]
        for t in range(START,END,30*DAY):
            end=min(t+30*DAY,END)
            key="der_"+c+"_"+day(t)
            URLS[key]=BASE+urlencode(dict(instrument_name=symbol,start_timestamp=t,end_timestamp=end))
            path=dest/(key+".json.gz")
            if not path.exists():
                time.sleep(1.6)
                result=fetch(key)
                save(path,result)
            else:
                result=read(path)
            data=result["rows"]["result"]
            for x in data:
                stamp=int(x["timestamp"])
                if not t<stamp<=end or stamp%HOUR or abs(float(x["interest_1h"]))>1:
                    raise ValueError("invalid funding hour")
                rows.append(stamp)
            n+=len(data)
        print(symbol,n,len(set(rows)),(END-START)//HOUR,utc(min(rows)),utc(max(rows)))
        if n!=len(set(rows)):
            raise ValueError("duplicate contract-hour")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("task",choices=("other","deribit","bitget"))
    p.add_argument("dest",type=Path)
    a=p.parse_args()
    {"deribit":deribit,"other":other,"bitget":bitget}[a.task](a.dest)
