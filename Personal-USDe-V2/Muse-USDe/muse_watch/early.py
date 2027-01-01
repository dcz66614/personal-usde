"""Bybit linear review priority from already closed hourly observations. Public GET only."""
from __future__ import annotations
import argparse
from bisect import bisect_right
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from .config import FROZEN,BASE,code,iso,ms,dumps,number,positive,reject_dup,load
from .stream import PublicOnly

H=3600000
KEYS=["hour","six","span","gap","turnover","oi","last_peak"]
PAGES={"mark":"mark-price-kline","spot":"kline","oi":"open-interest"}


def model():
    data=json.loads((BASE/"early.json").read_text(encoding="utf-8-sig"),object_pairs_hook=reject_dup)
    if (data["version"]!=1 or data["trained_on"]!=2024 or data["venue"]!="Bybit" or
        data["kind"]!="linear" or data["categories"]!=KEYS or
        len(data["weights"])!=len(KEYS) or len(data["cuts"])!=len(KEYS)
        or positive(data["watch"])>=positive(data["review"])):
        raise ValueError("inconsistent ranking model")
    for cuts,weights in zip(data["cuts"],data["weights"]):
        if cuts!=sorted(set(cuts)) or not cuts or set(weights)!={str(x) for x in range(-1,len(cuts)+1)}:
            raise ValueError("invalid model")
        for y in weights.values():
            number(y,-3,3)
    return data


def observe_at(t,mark,spot,oi,data):
    if t%H:
        raise ValueError("only whole hours")
    m=[mark[t-j*H] for j in range(1,25)]
    s=[spot[t-j*H] for j in range(1,26)]
    x=m[0][2]
    total=sum(z[1] for z in s[1:])
    if total<=0 or s[0][0]<=0:
        raise ValueError("no valid turnover history")
    anchor=(t//(4*H)-1)*4*H
    one=x/m[1][2]-1
    six=x/m[6][2]-1
    band=max(z[0] for z in m)/min(z[1] for z in m)
    gap=x/s[0][0]-1
    vol=24*s[0][1]/total
    prior=oi.get(anchor-4*H)
    delta=oi[anchor]/prior-1 if prior and oi.get(anchor) else None
    peak=m[0][0]/m[1][2]-1
    values=[one,six,band,gap,vol,delta,peak]
    index=[-1 if val is None else bisect_right(cuts,val) for val,cuts in zip(values,data["cuts"])]
    weights=[group[str(i)] for i,group in zip(index,data["weights"])]
    score=math.fsum(weights)
    triggered=[k for k,passed in zip(KEYS,(one>=.05,six>=.10,band>=1.25,abs(gap)>=.01,vol>=5.,
               delta is not None and delta>=.20,False)) if passed]
    label=("HIGHER_REVIEW_PRIORITY" if score>=data["review"] else
           "WATCH" if score>=data["watch"] else "NO_SCORE_TRIGGER")
    return dict(reference_cutoff=iso(t),mark_close=x,observed=dict(zip(KEYS,values)),
                triggers=triggered,two_or_more=len(triggered)>=2,oi_missing=delta is None,
                score=score,priority=label,review=bool(label!="NO_SCORE_TRIGGER" or len(triggered)>=2),
                contribution=dict(zip(KEYS,weights)),probability=None)


def convert(t,kind,rows):
    if not rows or len(rows)>80:
        raise ValueError("invalid history")
    out={}
    for z in rows:
        if kind=="oi":
            at=int(z["timestamp"])
            both=number(z["openInterest"],0)
            single=number(z["singleOpenInterest"],0) if z.get("singleOpenInterest") not in (None,"") else both/2
            if abs(single*2-both)>max(.0001,both*.0005) or at%(4*H):
                raise ValueError("open interest units")
            v=single
        else:
            at=int(z[0])
            o,hi,lo,c=map(positive,z[1:5])
            if not lo<=min(c,o)<=max(c,o)<=hi:
                raise ValueError("bad candle")
            v=(c,number(z[6],0)) if kind=="spot" else (hi,lo,c)
        if at>=t or at<=0 or at in out or at%H:
            raise ValueError("invalid history clock")
        out[at]=v
    return out


def page(coin,kind,t):
    sym=code(coin)+"USDT"
    cat="spot" if kind=="spot" else "linear"
    query=dict(symbol=sym,category=cat,limit=28 if kind!="oi" else 4)
    if kind=="oi":
        query.update(intervalTime="4h",endTime=t-1)
    else:
        query.update(interval="60",end=t-1)
    uri="https://api.bybit.com/v5/market/"+PAGES[kind]+"?"+urllib.parse.urlencode(query)
    start=ms()
    req=urllib.request.Request(uri,method="GET",headers={"User-Agent":"MuseCarryResearch/2.1"})
    try:
        with urllib.request.build_opener(PublicOnly).open(req,timeout=10) as r:
            payload=r.read(250001)
    except urllib.error.HTTPError as e:
        if e.code in (401,403,418,429,451):
            raise PermissionError("not available") from None
        raise
    got=ms()
    if not 0<=got-start<=15000 or len(payload)>250000:
        raise ValueError("page timing")
    x=json.loads(payload)
    if x["retCode"] in (10006,10003,10009,10010):
        raise PermissionError("quota or region")
    v=x.get("result") or {}
    if (x["retCode"]!=0 or v.get("symbol")!=sym or v.get("category")!=cat
        or abs(int(x["time"])-got)>10000 or int(x["time"])<t):
        raise ValueError("bad page")
    return convert(t,kind,v["list"])


def sample(coins):
    data=model()
    t=((ms()-60000)//H)*H
    rows=[]
    blocked=False
    last=None
    for c in coins:
        info=dict(asset=c,contract=c+"USDT",market="Bybit linear",held_account_unknown=True)
        if blocked:
            rows.append(dict(info,state="DATA_GAP",issue="VENUE_PAUSED"))
            continue
        try:
            views={}
            for k in PAGES:
                if last is not None:
                    time.sleep(max(0,3-(time.monotonic()-last)))
                last=time.monotonic()
                views[k]=page(c,k,t)
            result=observe_at(t,**views,data=data)
            rows.append(dict(info,state="PARTIAL" if result["oi_missing"] else "OBSERVED",**result))
        except PermissionError:
            rows.append(dict(info,state="DATA_GAP",issue="SOURCE_LIMIT"))
            blocked=True
        except Exception:
            rows.append(dict(info,state="DATA_GAP",issue="MISSING_OR_INCOMPLETE"))
    end=ms()
    age=end-t
    if not 0<=age<=H+60000:
        rows=[dict(asset=c,state="DATA_GAP",issue="ROLLED_CLOCK") for c in coins]
    return dict(observed=iso(end),reference_cutoff=iso(t),time_since_close_seconds=round(age/1000,2),
                training="2024/33 selected Bybit linear contracts",only_review=True,
                note="Do not mute account or market alerts. Scores are not calibrated probabilities.",
                rows=sorted(rows,key=lambda r:(r["state"]=="OBSERVED",-r.get("score",-1.e4),r["asset"])),
                **FROZEN)


def main(argv=None):
    ap=argparse.ArgumentParser(description="Bybit 线性永续辅助排序。只查一次已结束的小时。")
    ap.add_argument("--coins",nargs="+",help="1–12 个现货代码。默认使用 watch.json 的 linear 列表。")
    a=ap.parse_args(argv)
    symbols=a.coins or list(load().linear)
    if not 1<=len(symbols)<=12 or len(set(symbols))!=len(symbols):
        ap.error("one to twelve different coin symbols")
    try:
        symbols=[code(c) for c in symbols]
    except ValueError:
        ap.error("invalid symbol")
    data=sample(symbols)
    print(dumps(data),flush=True)
    return 0 if all(r["state"]=="OBSERVED" for r in data["rows"]) else 2


if __name__=="__main__":
    raise SystemExit(main())
