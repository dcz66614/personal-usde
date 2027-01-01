"""One-off tier lookup. The account view and the current product rules still have to agree."""
from __future__ import annotations
import argparse
from http.client import HTTPSConnection
import ssl
from .account_api import Credentials,MAX_BYTES,Reader,Unavailable,unpack
from .account_risk import BOUNDS
from .account_views import token,unique
from .config import ms,iso,dumps,number,positive

OPEN={"Bybit":("api.bybit.com","/v5/spot-margin-trade/collateral"),
      "OKX":("www.okx.com","/api/v5/public/discount-rate-interest-free-quota")}
FIELDS={"Bybit":("currency","collateralRatioList","minQty","maxQty","collateralRatio"),
        "OKX":("ccy","details","minAmt","maxAmt","discountRate"),
        "BinancePro":("asset","collateralInfo","tierFloor","tierCap","collateralRate")}


def get_table(venue):
    if venue=="BinancePro":
        raw=Reader(Credentials.environment("Binance")).get("pro_tiers")
        return [raw] if isinstance(raw,dict) and "asset" in raw else raw
    host,path=OPEN[venue]
    con=HTTPSConnection(host,443,context=ssl.create_default_context(),timeout=8)
    before=ms()
    try:
        con.request("GET",path,headers={"Accept-Encoding":"identity","Accept":"application/json"})
        response=con.getresponse()
        data=unpack(venue,response.status,response.read(MAX_BYTES+1),ms())
    finally:
        con.close()
    if not 0<=ms()-before<=10000:
        raise Unavailable("STALE")
    return data["list"] if venue=="Bybit" else data


def normalize(venue,x,amount=None):
    key,detail,a,b,rate=FIELDS[venue]
    if x is None:
        return None
    if venue=="OKX" and x.get("collateralRestrict") is not False:
        return None
    levels=x[detail]
    if not levels:
        return None
    if not isinstance(levels,list) or len(levels)>512:
        raise Unavailable("FORMAT")
    tiers=[]
    weighted=0.
    top=0.
    prev=1.
    for j,step in enumerate(levels):
        lo=number(step[a],0.)
        hi=positive(step[b]) if step[b]!="" else None
        k=number(step[rate],0.,1.)
        if lo!=top or (hi is not None and hi<=lo) or (hi is None and j!=len(levels)-1) or k>prev:
            raise Unavailable("BAD_VIEW")
        if amount is not None and venue!="BinancePro":
            q=positive(amount)
            weighted+=max(0.,min(q,hi or q)-lo)*k
        tiers.append(dict(lower=lo,upper=hi,ratio=k))
        top,prev=hi,k
    valid=venue!="BinancePro" and amount is not None and (top is None or top>=amount)
    return dict(levels=tiers,ratio_for_input=min(1.,weighted/amount) if valid else None,
                  rule_units="REVIEW_PRO_TABLE" if venue=="BinancePro" else "COIN")


def lookup(venue,coins,amount=None):
    if amount is not None and (len(coins)!=1 or venue=="BinancePro"):
        raise Unavailable("UNSUPPORTED")
    names=[token(c) for c in coins]
    if not 1<=len(set(names))==len(names)<=40:
        raise Unavailable("BAD_VIEW")
    table=unique(get_table(venue),FIELDS[venue][0])
    values={c:normalize(venue,table.get(c),amount) for c in names}
    complete=all(v is not None and (amount is None or v["ratio_for_input"] is not None)
                 for v in values.values())
    return dict(venue=venue,requested=names,at=iso(ms()),table=values,
                state="MANUAL_REVIEW" if complete else "PARTIAL_OR_UNKNOWN",
                account_switch_verified=False,margin_credit=None,**BOUNDS)


def main(argv=None):
    p=argparse.ArgumentParser(description="仅复核折算档。Bybit、OKX 公开。BinancePro 专用已鉴权读取。")
    p.add_argument("venue",choices=list(FIELDS))
    p.add_argument("coins",nargs="+")
    p.add_argument("--amount",type=positive,help="单一币种的假设数量，只用于 Bybit 和 OKX")
    a=p.parse_args(argv)
    try:
        value=lookup(a.venue,a.coins,a.amount)
        print(dumps(value))
        return 0 if value["state"]=="MANUAL_REVIEW" else 2
    except Exception as e:
        print(dumps(dict(venue=a.venue,state="UNAVAILABLE",
                 issue=e.label if isinstance(e,Unavailable) else "FORMAT_OR_TRANSPORT",**BOUNDS)))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
