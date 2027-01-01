"""Anonymous global inventory snapshots. No account access or arbitrary URL inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request
from lab.public import NoRedirect, now, read, save, utc

# Public indicators and product metadata only. Instrument names are not custody identities.
URLS={
    "cg_derivatives":"https://api.coingecko.com/api/v3/derivatives",
    "dl_interest":"https://api.llama.fi/overview/open-interest?excludeTotalDataChart=true&excludeTotalDataChartBreakdown=true",
    "dl_perps":"https://api.llama.fi/overview/derivatives?excludeTotalDataChart=true&excludeTotalDataChartBreakdown=true",
    "dl_dex":"https://api.llama.fi/overview/dexs?excludeTotalDataChart=true&excludeTotalDataChartBreakdown=true",
    "bn_spot":"https://api.binance.com/api/v3/ticker/bookTicker",
    "bn_linear":"https://fapi.binance.com/fapi/v1/ticker/bookTicker",
    "bn_mark":"https://fapi.binance.com/fapi/v1/premiumIndex",
    "bn_catalog":"https://fapi.binance.com/fapi/v1/exchangeInfo",
    "bn_spotspec":"https://api.binance.com/api/v3/exchangeInfo",
    "bn_inverse":"https://dapi.binance.com/dapi/v1/ticker/bookTicker",
    "bn_cmmark":"https://dapi.binance.com/dapi/v1/premiumIndex",
    "bn_coinspec":"https://dapi.binance.com/dapi/v1/exchangeInfo",
    "bn_option":"https://eapi.binance.com/eapi/v1/ticker",
    "ok_spot":"https://www.okx.com/api/v5/market/tickers?instType=SPOT",
    "ok_swap":"https://www.okx.com/api/v5/market/tickers?instType=SWAP",
    "ok_futures":"https://www.okx.com/api/v5/market/tickers?instType=FUTURES",
    "ok_spotspec":"https://www.okx.com/api/v5/public/instruments?instType=SPOT",
    "ok_swapspec":"https://www.okx.com/api/v5/public/instruments?instType=SWAP",
    "ok_datespec":"https://www.okx.com/api/v5/public/instruments?instType=FUTURES",
    "ok_mark":"https://www.okx.com/api/v5/public/mark-price?instType=SWAP",
    "by_spot":"https://api.bybit.com/v5/market/tickers?category=spot",
    "by_linear":"https://api.bybit.com/v5/market/tickers?category=linear",
    "by_inverse":"https://api.bybit.com/v5/market/tickers?category=inverse",
    "by_invspec":"https://api.bybit.com/v5/market/instruments-info?category=inverse&limit=1000",
    "by_spotspec":"https://api.bybit.com/v5/market/instruments-info?category=spot",
    "by_linspec":"https://api.bybit.com/v5/market/instruments-info?category=linear&limit=1000",
    "gt_spot":"https://api.gateio.ws/api/v4/spot/tickers",
    "gt_swap":"https://api.gateio.ws/api/v4/futures/usdt/tickers",
    "gt_swapspec":"https://api.gateio.ws/api/v4/futures/usdt/contracts",
    "gt_spotspec":"https://api.gateio.ws/api/v4/spot/currency_pairs",
    "bg_spot":"https://api.bitget.com/api/v2/spot/market/tickers",
    "bg_linear":"https://api.bitget.com/api/v2/mix/market/tickers?productType=USDT-FUTURES",
    "bg_swapspec":"https://api.bitget.com/api/v2/mix/market/contracts?productType=USDT-FUTURES",
    "bg_spotspec":"https://api.bitget.com/api/v2/spot/public/symbols",
    "bg_inverse":"https://api.bitget.com/api/v2/mix/market/tickers?productType=COIN-FUTURES",
    "kc_spot":"https://api.kucoin.com/api/v1/market/allTickers",
    "kc_swap":"https://api-futures.kucoin.com/api/v1/contracts/active",
    "kc_l1":"https://api-futures.kucoin.com/api/v1/allTickers",
    "mx_spot":"https://api.mexc.com/api/v3/ticker/bookTicker",
    "mx_swap":"https://contract.mexc.com/api/v1/contract/ticker",
    "mx_swapspec":"https://contract.mexc.com/api/v1/contract/detail",
    "kr_spot":"https://api.kraken.com/0/public/Ticker",
    "kr_spotspec":"https://api.kraken.com/0/public/AssetPairs",
    "kr_swap":"https://futures.kraken.com/derivatives/api/v3/tickers",
    "kr_swapspec":"https://futures.kraken.com/derivatives/api/v3/instruments",
    "cb_spotspec":"https://api.exchange.coinbase.com/products",
    "cb_intx":"https://api.international.coinbase.com/api/v1/instruments",
    "bm_active":"https://www.bitmex.com/api/v1/instrument/active",
    "hl_perps":"https://api.hyperliquid.xyz/info",
    "hl_spot":"https://api.hyperliquid.xyz/info",
    "hl_dex":"https://api.hyperliquid.xyz/info",
    "dy_markets":"https://indexer.dydx.trade/v4/perpetualMarkets",
}
POST={"hl_perps":"metaAndAssetCtxs","hl_spot":"spotMetaAndAssetCtxs","hl_dex":"perpDexs"}
for base in ("BTC","ETH","SOL","XRP","DOGE","BNB"):
    URLS["by_options_"+base]=f"https://api.bybit.com/v5/market/tickers?category=option&baseCoin={base}"
    URLS["by_optspec_"+base]=f"https://api.bybit.com/v5/market/instruments-info?category=option&baseCoin={base}&limit=1000"
for base in ("BTC","ETH","USDC"):
    for kind in ("future","option","spot"):
        URLS[f"de_{kind}_{base}"]=("https://www.deribit.com/api/v2/public/"
                f"get_book_summary_by_currency?currency={base}&kind={kind}")
    URLS["de_spec_"+base]=("https://www.deribit.com/api/v2/public/"
                          f"get_instruments?currency={base}&kind=future&expired=false")
for base in ("BTC","ETH"):
    URLS["ok_option_"+base]=f"https://www.okx.com/api/v5/market/tickers?instType=OPTION&instFamily={base}-USD"


def fetch(key):
    url=URLS[key]
    body={"type":POST[key]} if key in POST else None
    hdr={"User-Agent":"PersonalCarryResearch/2.0","Accept":"application/json"}
    if body:
        hdr["Content-Type"]="application/json"
    req=urllib.request.Request(url,data=json.dumps(body).encode() if body else None,headers=hdr,
                               method="POST" if body else "GET")
    start=now()
    with urllib.request.build_opener(NoRedirect).open(req,timeout=25) as res:
        b=res.read(32000001)
        stamp=res.headers.get("Date")
    if len(b)>32000000:
        raise ValueError("oversized response")
    obj=json.loads(b)
    if isinstance(obj,dict):
        if (obj.get("error") or obj.get("errors") or obj.get("success") is False
             or obj.get("retCode",0)!=0 or str(obj.get("code",0)) not in ("0","200000","00000","200")
             or "message" in obj and len(obj)<4):
            raise ValueError("unavailable "+str(obj)[:140])
    return dict(meta=dict(key=key,start=start,end=now(),url=url,payload=body,
                          response_date=stamp,sha256=hashlib.sha256(b).hexdigest()),rows=obj)


def capture(dest,keys):
    dest.mkdir(exist_ok=True,parents=True)
    failed,stopped=[],set()
    previous=""
    for key in keys:
        out=dest/(key+".json.gz")
        if out.exists():
            continue
        host=urllib.parse.urlsplit(URLS[key]).hostname
        try:
            if host in stopped:
                raise ValueError("stopped after access restriction or rate limit")
            if host==previous:
                time.sleep(1.1)
            previous=host
            r=fetch(key)
            save(out,r)
            print(key,"ok",len(r["rows"]),utc(r["meta"]["end"]),flush=True)
        except Exception as exc:
            if getattr(exc,"code",0) in (401,403,418,429,451):
                stopped.add(host)
            failed.append(dict(key=key,url=URLS[key],error=repr(exc)[:200],at=now()))
            save(dest/("gaps-"+str(failed[0]["at"])+".json"),failed)
            print(key,repr(exc)[:140],flush=True)
    print("scope",len(keys),"incomplete",len(failed),flush=True)
    if failed:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("dest",type=Path)
    cli.add_argument("--only",nargs="+",choices=sorted(URLS))
    args=cli.parse_args()
    capture(args.dest,args.only or list(URLS))
