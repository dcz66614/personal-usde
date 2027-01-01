"""Optional snapshots for monitoring the persistence of *quoted* basis. Public GETs only."""
from __future__ import annotations
from collections import Counter,defaultdict
from contextlib import closing
from pathlib import Path
import json
import gzip
import re
import sqlite3
import time
import urllib.request
from .stream import PublicOnly
from .config import FROZEN,ms,dumps,number,positive,iso
from .feed import stamp,bbo

URL={
    "Bybit":{
      "s":"https://api.bybit.com/v5/market/instruments-info?category=spot",
      "l":"https://api.bybit.com/v5/market/instruments-info?category=linear&limit=1000",
      "i":"https://api.bybit.com/v5/market/instruments-info?category=inverse&limit=1000",
      "linear":"https://api.bybit.com/v5/market/tickers?category=linear",
      "spot":"https://api.bybit.com/v5/market/tickers?category=spot",
      "inverse":"https://api.bybit.com/v5/market/tickers?category=inverse"},
    "OKX":{
      "s":"https://www.okx.com/api/v5/public/instruments?instType=SPOT",
      "l":"https://www.okx.com/api/v5/public/instruments?instType=SWAP",
      "linear":"https://www.okx.com/api/v5/market/tickers?instType=SWAP",
      "spot":"https://www.okx.com/api/v5/market/tickers?instType=SPOT",
      "mark":"https://www.okx.com/api/v5/public/mark-price?instType=SWAP"},
    "Binance":{
      "s":"https://api.binance.com/api/v3/exchangeInfo?showPermissionSets=false",
      "l":"https://fapi.binance.com/fapi/v1/exchangeInfo",
      "i":"https://dapi.binance.com/dapi/v1/exchangeInfo",
      "linear_mark":"https://fapi.binance.com/fapi/v1/premiumIndex",
      "linear":"https://fapi.binance.com/fapi/v1/ticker/bookTicker",
      "spot":"https://api.binance.com/api/v3/ticker/bookTicker",
      "inverse":"https://dapi.binance.com/dapi/v1/ticker/bookTicker",
      "inverse_mark":"https://dapi.binance.com/dapi/v1/premiumIndex"}}
VALID=re.compile(r"[A-Z0-9]{1,16}")
APP=723514
DB="basis_observations.sqlite"
HOUR=3600000


def request(venue,key):
    url=URL[venue][key]
    req=urllib.request.Request(url,method="GET",headers={"User-Agent":"MuseCarryResearch/2.1"})
    t=ms()
    with urllib.request.build_opener(PublicOnly).open(req,timeout=20) as r:
        buf=r.read(30000001)
    now=ms()
    if len(buf)>30000000 or not 0<=now-t<=15000:
        raise ValueError("page discarded")
    x=json.loads(buf)
    if venue=="Bybit":
        if x["retCode"]==10006:
            raise PermissionError("quota")
        if x["retCode"] or x["result"].get("nextPageCursor"):
            raise ValueError("source error or catalogue exceeds a page")
        ts=stamp(x["time"])
        if not -2000<=now-ts<=20000:
            raise ValueError("page stale")
        data=x["result"]["list"]
    elif venue=="OKX":
        if x["code"]=="50011":
            raise PermissionError("quota")
        if x["code"]!="0":
            raise ValueError("bad page")
        data,ts=x["data"],None
    else:
        data,ts=x["symbols"] if key in ("s","l","i") else x,None
    if not data or not isinstance(data,list):
        raise ValueError("no quotes")
    return dict(rows=data,begin=t,received=now,ts=ts)


def symbols(venue,pages):
    """Yield exact-code USDT pairs. Reject futures, leveraged wrappers and known non-crypto contracts."""
    spot=pages["s"]["rows"]
    linear=pages["l"]["rows"]
    inverse=pages["i"]["rows"] if "i" in pages else []
    if venue=="Bybit":
        valid={x["baseCoin"]:x["symbol"] for x in spot if x["status"]=="Trading"
               and x["quoteCoin"]=="USDT" and x["symbol"]==x["baseCoin"]+"USDT"
               and x.get("stTag")!="1" and x.get("innovation")!="1"}
        for x in linear+inverse:
            c=x["baseCoin"]
            inv=x["contractType"]=="InversePerpetual"
            if (x["status"]!="Trading" or c not in valid or x.get("stTag")=="1" or x.get("isPreListing")
                    or x.get("symbolType","") not in ("","innovation") or x.get("innovation")=="1"):
                continue
            if inv and x["quoteCoin"]=="USD" and x["settleCoin"]==c and x["symbol"]==c+"USD":
                yield c,valid[c],x["symbol"],True,1.
            elif (x["contractType"]=="LinearPerpetual" and x["settleCoin"]==x["quoteCoin"]=="USDT"
                  and x["symbol"]==c+"USDT"):
                yield c,valid[c],x["symbol"],False,1.
    elif venue=="OKX":
        valid={x["baseCcy"]:x["instId"] for x in spot if x["state"]=="live" and not x.get("expTime")
               and x["quoteCcy"]=="USDT" and x["instId"]==x["baseCcy"]+"-USDT"}
        for x in linear:
            if (x["state"]!="live" or x["instCategory"]!="1" or x["ruleType"]!="normal"
                    or x["ctMult"]!="1" or x.get("expTime")):
                continue
            inv=x["ctType"]=="inverse"
            c=x["settleCcy"] if inv else x["ctValCcy"]
            if c not in valid:
                continue
            if ((inv and x["ctValCcy"]=="USD" and x["instId"]==c+"-USD-SWAP") or
                (x["ctType"]=="linear" and x["settleCcy"]=="USDT" and x["instId"]==c+"-USDT-SWAP")):
                yield c,valid[c],x["instId"],inv,positive(x["ctVal"])
    elif venue=="Binance":
        valid={x["baseAsset"]:x["symbol"] for x in spot if x["status"]=="TRADING"
               and x["isSpotTradingAllowed"] and x["quoteAsset"]=="USDT" and x["symbol"]==x["baseAsset"]+"USDT"}
        for x in linear+inverse:
            c=x["baseAsset"]
            if c not in valid or x["contractType"]!="PERPETUAL" or x.get("underlyingType")!="COIN":
                continue
            if x.get("contractStatus")=="TRADING" and x["quoteAsset"]=="USD" and x["marginAsset"]==c:
                if x["symbol"]==c+"USD_PERP":
                    yield c,valid[c],x["symbol"],True,positive(x["contractSize"])
            elif (x.get("status")=="TRADING" and x["quoteAsset"]==x["marginAsset"]=="USDT"
                  and x["symbol"]==c+"USDT"):
                yield c,valid[c],x["symbol"],False,1.
    else:
        raise ValueError("unexpected venue")


def index(rows,key):
    d={}
    for x in rows:
        k=x[key]
        if k in d:
            raise ValueError("duplicate instruments")
        d[k]=x
    return d


def leg(venue,x):
    a,b,c,d={"Bybit":("bid1Price","ask1Price","bid1Size","ask1Size"),
             "OKX":("bidPx","askPx","bidSz","askSz"),
             "Binance":("bidPrice","askPrice","bidQty","askQty")}[venue]
    return bbo(x[a],x[b],x[c],x[d])


def lot_data(venue,raw,spot):
    """Selected public limits in venue-native units. Unknown rules are never made zero."""
    if venue=="Bybit":
        f=raw.get("lotSizeFilter",{})
        result=dict(step=f.get("basePrecision" if spot else "qtyStep"),minimum=f.get("minOrderQty"),
                maximum=f.get("maxMarketOrderQty" if spot else "maxMktOrderQty"),
                min_value=f.get("minOrderAmt" if spot else "minNotionalValue"),
                max_value=f.get("maxOrderAmt") if spot else None)
    elif venue=="OKX":
        result=dict(step=raw.get("lotSz"),minimum=raw.get("minSz"),maximum=raw.get("maxMktSz"),
                    min_value=None,max_value=raw.get("maxMktAmt") or None)
    else:
        rules={x["filterType"]:x for x in raw.get("filters",[])}
        normal=rules.get("LOT_SIZE",{})
        market=rules.get("MARKET_LOT_SIZE",{})
        amount=rules.get("NOTIONAL") or rules.get("MIN_NOTIONAL") or {}
        result=dict(step=normal.get("stepSize"),minimum=normal.get("minQty"),maximum=normal.get("maxQty"),
             market_step=market.get("stepSize"),market_min=market.get("minQty"),market_max=market.get("maxQty"),
             min_value=amount.get("minNotional",amount.get("notional")),max_value=amount.get("maxNotional"))
    return {k:(v if v not in (None,"") and number(v,0.)>=0 else None) for k,v in result.items()}


def matched(venue,pages,now):
    field="instId" if venue=="OKX" else "symbol"
    books={k:index(v["rows"],field) for k,v in pages.items() if k not in ("s","l","i")}
    products={key:index(pages[key]["rows"],field) for key in ("s","l","i") if key in pages}
    gaps=Counter()
    rows=[]
    total=0
    for c,spot,contract,inv,unit in symbols(venue,pages):
        total+=1
        if not VALID.fullmatch(c):
            gaps["UNSUPPORTED_CODE"]+=1
            continue
        kind="inverse" if inv else "linear"
        k="linear" if venue=="OKX" else kind
        try:
            r=books["spot"][spot]
            y=books[k][contract]
            a=leg(venue,r)
            b=leg(venue,y)
            if venue=="Bybit":
                mark=positive(y["markPrice"])
                estimate=number(y["fundingRate"],-1,1)
                next_at=stamp(y["nextFundingTime"])
                clocks=[pages["spot"]["ts"],pages[k]["ts"]]
                quality="PAGE_ONLY"
            elif venue=="OKX":
                ref=books["mark"][contract]
                mark=positive(ref["markPx"])
                clocks=[stamp(r["ts"]),stamp(y["ts"]),stamp(ref["ts"])]
                quality="EXCHANGE_STAMPS"
                estimate=next_at=None
            else:
                ref=books[k+"_mark"][contract]
                mark=positive(ref["markPrice"])
                clocks=[pages["spot"]["received"],stamp(y["time"]),stamp(ref["time"])]
                quality="NO_SPOT_CLOCK"
                estimate=number(ref["lastFundingRate"],-1,1)
                next_at=stamp(ref["nextFundingTime"])
            if max(clocks)>now+2000 or min(clocks)<now-20000 or max(clocks)-min(clocks)>5000:
                gaps["STALE_OR_SKEWED"]+=1
                continue
            if next_at is not None and next_at<now-30000:
                gaps["SETTLEMENT_CLOCK"]+=1
                continue
            basis=b["bid"]/a["ask"]-1
            liquidity=min(a["ask_qty"]*a["ask"],b["bid_qty"]*unit*(1. if inv else b["bid"]))
            product=products["l" if k=="linear" else "i"][contract]
            crossed=(a["ask"]-a["bid"])/a["ask"]+(b["ask"]-b["bid"])/b["bid"]
            rows.append(dict(venue=venue,kind=kind,coin=c,instrument=contract,spot=spot,
                    edge=basis,mark_edge=mark/a["ask"]-1,top_face=liquidity,spread_bp=crossed*10000,
                    assumption="USD~USDT" if inv else "USDT",quality=quality,
                    reverse_edge=b["ask"]/a["bid"]-1,
                    exit_face=min(a["bid_qty"]*a["bid"],b["ask_qty"]*unit*(1. if inv else b["ask"])),
                    spot_book=[a["bid"],a["ask"],a["bid_qty"],a["ask_qty"]],
                    perp_book=[b["bid"],b["ask"],b["bid_qty"],b["ask_qty"]],
                    asof=now,clocks=clocks,mark=mark,unit=unit,
                    spot_rules=lot_data(venue,products["s"][spot],True),
                    contract_rules=lot_data(venue,product,False),
                    interval_min=product.get("fundingInterval") if venue=="Bybit" else None,
                    visible_rate=estimate,settlement=next_at,min_time=min(clocks),skew=max(clocks)-min(clocks)))
        except (KeyError,ValueError,TypeError,ArithmeticError):
            gaps["NOT_VERIFIED"]+=1
    if not rows or len(rows)+sum(gaps.values())!=total:
        raise ValueError("no pairs")
    return dict(utc=iso(now),matched=len(rows),requested=total,gaps=dict(gaps),
                with_venue_timestamp=sum(x["quality"]=="EXCHANGE_STAMPS" for x in rows)),rows


def obtain(venue):
    pages={}
    for k in URL[venue]:
        if pages:
            time.sleep(.45)
        pages[k]=request(venue,k)
    return matched(venue,pages,ms())


def run_length(snapshots,min_face=100.,friction=.0072):
    """Crossings in consecutive observations only. Gaps always break continuity."""
    active={}
    for t,interval,lines in snapshots:
        next_active={}
        for x in lines:
            if x["edge"]<=friction or x["top_face"]<min_face:
                continue
            k=x["venue"],x["instrument"]
            old=active.get(k)
            if not old or not .8*interval<=t-old["t"]<=1.35*interval or interval!=old["period"]:
                old=dict(first=t,n=0,lowest=x["edge"],smallest=x["top_face"])
            next_active[k]=dict(first=old["first"],t=t,period=interval,n=old["n"]+1,
                       lowest=min(old["lowest"],x["edge"]),smallest=min(old["smallest"],x["top_face"]),
                       latest=x,observed_span_s=(t-old["first"])/1000)
        active=next_active
    return sorted(active.values(),key=lambda x:(-x["n"],-x["lowest"],x["latest"]["instrument"]))


def writer(root,t):
    path=Path(root)/DB
    path.parent.mkdir(parents=True,exist_ok=True)
    existing=path.exists() and path.stat().st_size>0
    db=sqlite3.connect(path,timeout=3)
    try:
        if existing and db.execute("PRAGMA application_id").fetchone()[0]!=APP:
            raise ValueError("not a quote archive")
        db.execute("PRAGMA application_id="+str(APP))
        db.execute("CREATE TABLE IF NOT EXISTS scans(t INTEGER PRIMARY KEY, period INTEGER NOT NULL, "
                   "details TEXT NOT NULL, volume BLOB NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY, t INTEGER NOT NULL)")
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT t FROM attempts WHERE id=1").fetchone()
        if row and t-row[0]<270000:
            raise RuntimeError("an observation has already started within the last 270 seconds")
        db.execute("INSERT OR REPLACE INTO attempts VALUES(1,?)",(t,))
        db.commit()
        return db
    except BaseException:
        db.close()
        raise


def commit(db,t,period,pages,quotes):
    db.execute("BEGIN IMMEDIATE")
    if db.execute("SELECT t FROM attempts WHERE id=1").fetchone()[0]!=t:
        db.rollback()
        raise RuntimeError("superseded survey")
    db.execute("INSERT INTO scans VALUES(?,?,?,?)",(t,period,dumps(pages),
               gzip.compress(dumps(quotes).encode("utf-8"),compresslevel=3,mtime=0)))
    db.commit()


def survey(root,venues,rounds,minutes):
    if (not venues or len(venues)!=len(set(venues)) or not set(venues)<=set(URL)
            or not 5<=minutes<=60 or not 1<=rounds<=288 or rounds*minutes>10080):
        raise ValueError("check interval, count or venues")
    blocked=set()
    for i in range(rounds):
        start=time.monotonic()
        t=ms()
        rows=[]
        statuses={}
        with closing(writer(root,t)) as db:
            for venue in venues:
                try:
                    if venue in blocked:
                        statuses[venue]=dict(status="RESTRICTED")
                        continue
                    info,x=obtain(venue)
                    rows+=x
                    statuses[venue]=dict(status="PUBLIC_SAMPLE",**info)
                except (OSError,ValueError,TypeError,ArithmeticError,KeyError,IndexError) as exc:
                    if isinstance(exc,PermissionError) or getattr(exc,"code",0) in (401,403,418,429,451):
                        blocked.add(venue)
                    statuses[venue]=dict(status="RESTRICTED" if venue in blocked else "MISSING",
                                         cause=type(exc).__name__)
            if not -3000<=ms()-t-(time.monotonic()-start)*1000<=3000:
                raise RuntimeError("clock changed")
            commit(db,t,minutes*60000,statuses,rows)
        print(dumps(dict(round=i+1,start=iso(t),sources=statuses,**FROZEN)),flush=True)
        if len(blocked)==len(venues):
            return 2
        if i+1<rounds:
            time.sleep(max(0.,minutes*60-(time.monotonic()-start)))
    return 0 if all(z["status"]=="PUBLIC_SAMPLE" for z in statuses.values()) else 2


def notice_review(entry):
    """Manual review prompts from dated disclosures, never a live listing decision."""
    venue=entry["venue"]
    c=entry.get("coin")
    warnings=[]
    if venue=="Bybit" and c in ("INIT","CORE","MOVR","SLX","SONIC"):
        warnings.append("R27_BYBIT_COLLATERAL" if c=="SONIC" else "R26_BYBIT_COLLATERAL")
    if c=="INIT":
        if venue=="Binance":
            warnings.append("B28_BINANCE_MARGIN")
        warnings.append("B29_B30_CHECK_NETWORK_AND_TRANSFERS")
    return dict(entry,review="MANUAL_CHECK",notice_as_of="2026-12-27",historical_flags=warnings)


def history(root,hours=24,face=100.,cost_bp=72.,at=None):
    if not 1<=hours<=168 or not 0<face<=1.e7 or not 0<=cost_bp<=1000:
        raise ValueError("research bounds")
    path=(Path(root)/DB).resolve()
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        if db.execute("PRAGMA application_id").fetchone()[0]!=APP:
            raise ValueError("not a quote archive")
        now=ms() if at is None else at
        seen=Counter()
        failures=Counter()
        def iterate():
            nonlocal statuses,latest,period,last_symbols,snapshots
            for t,p,raw,compressed in db.execute(
                "SELECT * FROM scans WHERE t BETWEEN ? AND ? ORDER BY t",(now-hours*HOUR,now)):
                entries=json.loads(gzip.decompress(compressed))
                latest,period,last_symbols,statuses=t,p,entries,json.loads(raw)
                for k,s in statuses.items():
                    if s["status"]!="PUBLIC_SAMPLE":
                        failures[k]+=1
                seen.update(x["venue"] for x in entries)
                snapshots+=1
                yield t,p,entries
        statuses={}
        last_symbols=[]
        latest=period=None
        snapshots=0
        runs=run_length(iterate(),face,cost_bp/10000)
    age=now-latest if latest else None
    is_recent=age is not None and 0<=age<=1.35*period
    valid=[x for x in last_symbols if x["top_face"]>=face]
    review=[x for x in runs if x["n"]>=3]
    review=[dict(x,latest=notice_review(x["latest"])) for x in review]
    top=[notice_review(x) for x in sorted(valid,key=lambda x:-x["edge"])[:5]]
    return dict(hours=hours,snapshots=snapshots,last_start=iso(latest) if latest else None,age_ms=age,
            sampling_recent=is_recent,latest_status=statuses,total_by_venue=dict(seen),lost_rounds=dict(failures),
            face=face,all_in_budget_bp=cost_bp,above_budget_last_sample=len(runs) if is_recent else None,
            successive_crossings=review[:25] if is_recent else [],count=len(review) if is_recent else None,
            historical_top=top,execution_price_valid=False,public_bbo_only=True,
            caveat="Separate samples, estimated fees, no fills, no assurance of basis convergence.",**FROZEN)
