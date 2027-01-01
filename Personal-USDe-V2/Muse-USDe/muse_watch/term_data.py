"""Public BTC/ETH inverse-quarter catalogue and market pages. All hosts and paths fixed."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
import hashlib
import json
import re
import time
import urllib.request
import urllib.error
from urllib.parse import urlencode
from .config import ms,iso,positive,number,reject_dup
from .stream import PublicOnly
from .feed import stamp

DAY=86400000
VENUES=("Binance","OKX","Bybit","Deribit")
COINS=("BTC","ETH")
ROOTS={"Binance":"https://dapi.binance.com/dapi/v1/",
       "Spot":"https://api.binance.com/api/v3/",
       "Bybit":"https://api.bybit.com/v5/market/",
       "OKX":"https://www.okx.com/api/v5/",
       "Deribit":"https://www.deribit.com/api/v2/public/"}
PATTERNS={"Binance":r"(BTC|ETH)USD_[0-9]{6}","Bybit":r"(BTC|ETH)USD[HMUZ][0-9]{2}",
          "Deribit":r"(BTC|ETH)-[1-9][0-9]?(MAR|JUN|SEP|DEC)[0-9]{2}",
          "OKX":r"(BTC|ETH)-USD-[0-9]{6}"}
ERRORS=(ValueError,TypeError,KeyError,IndexError,ArithmeticError,OSError)


def valid(v,c):
    if v not in VENUES or c not in COINS:
        raise ValueError("unsupported pair")


def dates(v,c,sym,expiry):
    valid(v,c)
    d=datetime.fromtimestamp(stamp(expiry)/1000,timezone.utc)
    if d.month%3 or d.hour!=8 or d.minute or d.second or d.microsecond or d.weekday()!=4:
        raise ValueError("not a quarterly clock")
    mon={3:"MAR",6:"JUN",9:"SEP",12:"DEC"}[d.month]
    nam={"Binance":c+"USD_"+d.strftime("%y%m%d"),
         "Bybit":c+"USD"+"HMUZ"[d.month//3-1]+d.strftime("%y"),
         "OKX":c+"-USD-"+d.strftime("%y%m%d"),
         "Deribit":c+"-"+str(d.day)+mon+d.strftime("%y")}
    if sym!=nam[v] or not re.fullmatch(PATTERNS[v],sym):
        raise ValueError("contract and expiration mismatch")
    if d.day+7<=(30 if d.month in (6,9) else 31):
        raise ValueError("not last Friday")
    return stamp(expiry)


def spot_name(v,c):
    valid(v,c)
    return c+{"Binance":"USDT","Bybit":"USDT","OKX":"-USDT","Deribit":"_USDC"}[v]


def catalog_routes(v,coins):
    if not coins or len(set(coins))!=len(coins) or len(coins)>2:
        raise ValueError("coins")
    for c in coins:
        valid(v,c)
    if v=="Deribit":
        paths={}
        for c in coins:
            paths["s"+c]=ROOTS[v]+"get_instrument?instrument_name="+spot_name(v,c)
            paths["f"+c]=ROOTS[v]+"get_instruments?currency="+c+"&kind=future&expired=false"
        return paths
    if v=="Binance":
        syms=[spot_name(v,c) for c in coins]+["USDCUSDT"]
        query=urlencode(dict(symbols=json.dumps(syms,separators=(",",":")),showPermissionSets="false"))
        return dict(s=ROOTS["Spot"]+"exchangeInfo?"+query,f=ROOTS[v]+"exchangeInfo")
    if v=="Bybit":
        return dict(s=ROOTS[v]+"instruments-info?category=spot",
                    f=ROOTS[v]+"instruments-info?category=inverse&limit=1000")
    return dict(s=ROOTS[v]+"public/instruments?instType=SPOT",
                f=ROOTS[v]+"public/instruments?instType=FUTURES")


def quote_routes(v,c,sym):
    valid(v,c)
    if not re.fullmatch(PATTERNS[v],sym) or not sym.startswith(c):
        raise ValueError("quarter only")
    s=spot_name(v,c)
    if v=="Deribit":
        path=ROOTS[v]+"get_order_book?depth=20&instrument_name="
        return dict(spot=path+s,future=path+sym)
    if v=="Binance":
        book=ROOTS["Spot"]+"depth?limit=20&symbol="
        return dict(spot=book+s,fx=book+"USDCUSDT",
                    future=ROOTS[v]+"depth?limit=20&symbol="+sym,
                    mark=ROOTS[v]+"premiumIndex?symbol="+sym)
    if v=="OKX":
        path=ROOTS[v]+"market/books?sz=20&instId="
        return dict(spot=path+s,fx=path+"USDC-USDT",future=path+sym,
                    mark=ROOTS[v]+"public/mark-price?instType=FUTURES&instId="+sym,
                    index=ROOTS[v]+"market/index-tickers?instId="+c+"-USD")
    path=ROOTS[v]+"orderbook?category=spot&limit=20&symbol="
    return dict(spot=path+s,fx=path+"USDCUSDT",
                future=ROOTS[v]+"orderbook?category=inverse&limit=20&symbol="+sym,
                mark=ROOTS[v]+"tickers?category=inverse&symbol="+sym)


def read_page(url):
    if not any(url.startswith(r) for r in ROOTS.values()):
        raise ValueError("public host only")
    t=ms()
    try:
        req=urllib.request.Request(url,method="GET",headers={"User-Agent":"MuseCarryResearch/2.1"})
        with urllib.request.build_opener(PublicOnly).open(req,timeout=12) as res:
            if res.status!=200 or res.url!=url:
                raise ValueError("public response status")
            raw=res.read(24000001)
        b=ms()
        if len(raw)>24000000 or not 0<=b-t<=15000:
            raise ValueError("size or time")
        data=json.loads(raw,object_pairs_hook=reject_dup)
        if url.startswith(ROOTS["Bybit"]) and data["retCode"]!=0:
            raise ValueError("Bybit rejected")
        if url.startswith(ROOTS["OKX"]) and data["code"]!="0":
            raise ValueError("OKX rejected")
        if url.startswith(ROOTS["Deribit"]) and ("error" in data or "result" not in data):
            raise ValueError("Deribit rejected")
        return dict(url=url,begin=t,end=b,length=len(raw),sha256=hashlib.sha256(raw).hexdigest(),rows=data)
    except urllib.error.HTTPError as e:
        return dict(url=url,begin=t,end=ms(),failure="HTTP_"+str(e.code))
    except ERRORS as e:
        return dict(url=url,begin=t,end=ms(),failure=type(e).__name__)


def fetch(paths,fast):
    if fast:
        with ThreadPoolExecutor(max_workers=5) as pool:
            rows=dict(zip(paths,pool.map(read_page,paths.values())))
        return rows
    rows={}
    for k,v in paths.items():
        if rows:
            time.sleep(.6)
        rows[k]=read_page(v)
        if "failure" in rows[k]:
            break
    return rows


def unwrap(paths,pages):
    if set(paths)!=set(pages):
        raise ValueError("incomplete pages")
    for name,url in paths.items():
        p=pages[name]
        if (p["url"]!=url or "failure" in p or not 0<=stamp(p["end"])-stamp(p["begin"])<=15000
                or not re.fullmatch("[0-9a-f]{64}",p["sha256"]) or not 1<=p["length"]<=24000000):
            raise ValueError("page identity")
    return {k:pages[k]["rows"] for k in paths}


def single(rows,name,value):
    a=[r for r in rows if r[name]==value]
    if len(a)!=1:
        raise ValueError("missing or duplicate record")
    return a[0]


def lot(x):
    return single(x["filters"],"filterType","LOT_SIZE")


def spot_spec(v,c,page):
    s=spot_name(v,c)
    if v=="Binance":
        r=single(page["symbols"],"symbol",s)
        if (r["status"],r["baseAsset"],r["quoteAsset"])!=("TRADING",c,"USDT") or not r["isSpotTradingAllowed"]:
            raise ValueError("spot")
        step,qty=lot(r)["stepSize"],lot(r)["minQty"]
        value=next((f["minNotional"] for f in r["filters"] if f["filterType"] in ("NOTIONAL","MIN_NOTIONAL")),None)
    elif v=="Bybit":
        r=single(page["result"]["list"],"symbol",s)
        if (r["status"],r["baseCoin"],r["quoteCoin"])!=("Trading",c,"USDT"):
            raise ValueError("spot")
        z=r["lotSizeFilter"]
        step,qty,value=z["basePrecision"],z["minOrderQty"],z["minOrderAmt"]
    elif v=="OKX":
        r=single(page["data"],"instId",s)
        if (r["state"],r["instType"],r["baseCcy"],r["quoteCcy"])!=("live","SPOT",c,"USDT"):
            raise ValueError("spot")
        step,qty,value=r["lotSz"],r["minSz"],0
    else:
        r=page["result"]
        if (r["instrument_name"],r["kind"],r["base_currency"],r["quote_currency"],r["is_active"],
            r["state"])!=(s,"spot",c,"USDC",True,"open"):
            raise ValueError("spot")
        step=qty=r["min_trade_amount"]
        value=0
    return dict(spot=s,step_coin=positive(step),min_coin=positive(qty),min_spot_value=number(value,0),
                spot_grid_assumed=v=="Deribit")


def futures(v,c,page,now):
    valid(v,c)
    field={"Binance":"symbol","OKX":"instId","Bybit":"symbol","Deribit":"instrument_name"}[v]
    if v=="Bybit":
        if page["result"].get("nextPageCursor") or page["result"]["category"]!="inverse":
            raise ValueError("partial directory")
        rows=page["result"]["list"]
    else:
        rows=page[{"Binance":"symbols","OKX":"data","Deribit":"result"}[v]]
    kept={}
    for r in rows:
        sym=r[field]
        if not re.fullmatch(PATTERNS[v],sym) or not sym.startswith(c):
            continue
        if v=="Binance":
            if (r["contractStatus"],r["baseAsset"],r["marginAsset"],r["quoteAsset"],r["pair"])!=(
                    "TRADING",c,c,"USD",c+"USD") or r["contractType"] not in ("CURRENT_QUARTER","NEXT_QUARTER"):
                continue
            size=positive(r["contractSize"])
            step,qty=lot(r)["stepSize"],lot(r)["minQty"]
            t,df=r["deliveryDate"],.0005
        elif v=="Bybit":
            if (r["status"],r["contractType"],r["baseCoin"],r["quoteCoin"],r["settleCoin"])!=(
                    "Trading","InverseFutures",c,"USD",c):
                continue
            size=1.
            z=r["lotSizeFilter"]
            step,qty=z["qtyStep"],z["minOrderQty"]
            t,df=r["deliveryTime"],r["deliveryFeeRate"]
        elif v=="OKX":
            if (r["instType"],r["state"],r["ctType"],r["ctValCcy"],r["settleCcy"])!=(
                    "FUTURES","live","inverse","USD",c):
                continue
            if positive(r["ctMult"])!=1:
                raise ValueError("unexpected multiplier")
            size=positive(r["ctVal"])
            step,qty=r["lotSz"],r["minSz"]
            t,df=r["expTime"],.0005
        else:
            if (r["kind"],r["instrument_type"],r["base_currency"],r["quote_currency"],
                r["settlement_currency"],r["is_active"],r["state"])!=(
                    "future","reversed",c,"USD",c,True,"open"):
                continue
            # Deribit quotes the depth amount of inverse futures in USD.
            size=1.
            step,qty=r["contract_size"],r["min_trade_amount"]
            t,df=r["expiration_timestamp"],.00025
        if not 14<=(stamp(t)-now)/DAY<=210:
            continue
        day=datetime.fromtimestamp(stamp(t)/1000,timezone.utc)
        if day.month%3 or day.day+7<=(30 if day.month in (6,9) else 31):
            continue
        expiry=dates(v,c,sym,t)
        if expiry in kept:
            raise ValueError("duplicate date")
        kept[expiry]=dict(venue=v,coin=c,contract=sym,expiry=expiry,delivery_utc=iso(expiry),
                  multiplier=size,minimum=size*positive(qty),step=size*positive(step),
                  delivery_fee=number(df,0,.01),delivery_source="contract" if v=="Bybit" else "assumption")
    return [kept[t] for t in sorted(kept)[:2]]


def catalogue(v,coins,entries):
    pages=unwrap(catalog_routes(v,coins),entries)
    now=max(p["end"] for p in entries.values())
    if now-min(p["begin"] for p in entries.values())>60000:
        raise ValueError("directory time")
    results=[]
    for c in coins:
        suffix=c if v=="Deribit" else ""
        spec=spot_spec(v,c,pages["s"+suffix])
        for f in futures(v,c,pages["f"+suffix],now):
            results.append(dict(**spec,**f,asof=now))
    return results


def levels(raw,sign,mult):
    previous=None
    out=[]
    for r in raw:
        p,q=positive(r[0]),positive(r[1])*mult
        if previous is not None and sign*(p-previous)<=0:
            raise ValueError("unordered levels")
        previous=p
        out.append((p,q))
    if not 1<=len(out)<=100:
        raise ValueError("missing depth")
    return out[:20]


def parse_book(v,name,raw,k,mult):
    if v=="Binance":
        r=raw
        if k=="future":
            t=min(stamp(r["T"]),stamp(r["E"]))
            if r["T"]>r["E"]+750:
                raise ValueError("clock order")
        else:
            # Spot depth replies have a sequence but no exchange timestamp.
            t=None
        if number(r["lastUpdateId"])<=0:
            raise ValueError("update id")
    elif v=="OKX":
        r=single(raw["data"],"instId",name) if "instId" in raw["data"][0] else raw["data"][0]
        if len(raw["data"])!=1:
            raise ValueError("ambiguous depth")
        t=stamp(r["ts"])
    elif v=="Deribit":
        r=raw["result"]
        if r["instrument_name"]!=name or r["state"]!="open":
            raise ValueError("wrong or closed book")
        t=stamp(r["timestamp"])
    else:
        b=raw["result"]
        if b["s"]!=name:
            raise ValueError("book name")
        t=min(stamp(b["ts"]),stamp(b["cts"]))
        r=dict(bids=b["b"],asks=b["a"])
    a,b=levels(r["asks"],1,mult),levels(r["bids"],-1,mult)
    if a[0][0]<=b[0][0]:
        raise ValueError("crossed book")
    return dict(b=b,a=a,t=t)


def decode(spec,replies):
    v,c,sym=spec["venue"],spec["coin"],spec["contract"]
    pages=unwrap(quote_routes(v,c,sym),replies)
    start=min(p["begin"] for p in replies.values())
    end=max(p["end"] for p in replies.values())
    if start<spec["asof"] or end-spec["asof"]>180000:
        raise ValueError("directory not current")
    future=parse_book(v,sym,pages["future"],"future",spec["multiplier"])
    spot=parse_book(v,spec["spot"],pages["spot"],"spot",1.)
    fx=None
    if v!="Deribit":
        fx=parse_book(v,"USDC-USDT" if v=="OKX" else "USDCUSDT",pages["fx"],"fx",1.)
    if v=="Deribit":
        r=pages["future"]["result"]
        index,mark=r["index_price"],r["mark_price"]
        ti=tm=future["t"]
    elif v=="Binance":
        r=pages["mark"]
        r=single(r if isinstance(r,list) else [r],"symbol",sym)
        index,mark=r["indexPrice"],r["markPrice"]
        ti=tm=stamp(r["time"])
    elif v=="Bybit":
        r=single(pages["mark"]["result"]["list"],"symbol",sym)
        index,mark=r["indexPrice"],r["markPrice"]
        ti=tm=stamp(pages["mark"]["time"])
    else:
        r=single(pages["mark"]["data"],"instId",sym)
        z=single(pages["index"]["data"],"instId",c+"-USD")
        index,mark=z["idxPx"],r["markPx"]
        ti,tm=stamp(z["ts"]),stamp(r["ts"])
    times=dict(index=ti,mark=tm,spot=spot["t"],future=future["t"])
    if fx:
        times["fx"]=fx["t"]
    stamps=[x for x in times.values() if x is not None]
    return dict(spot=spot,future=future,fx=fx,mark=positive(mark),index=positive(index),
                quote_start=start,quote_end=end,times=times,span=max(stamps)-min(stamps),
                max_age=end-min(stamps),clock_lead=max(stamps)-end)


def scan(v,coins,delay=3.5):
    """One finite, public pass. A failed request stops this venue. No alternate hosts."""
    cats=fetch(catalog_routes(v,coins),False)
    yield dict(kind="DIRECTORY",venue=v,coins=coins,pages=cats)
    try:
        if any("failure" in r for r in cats.values()):
            return
        specs=catalogue(v,coins,cats)
    except ERRORS:
        return
    for spec in specs:
        time.sleep(delay)
        pages=fetch(quote_routes(v,spec["coin"],spec["contract"]),True)
        yield dict(kind="BOOKS",venue=v,contract=spec["contract"],pages=pages)
        if any("failure" in p for p in pages.values()):
            return
