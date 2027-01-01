"""Inventory reconciliation. Top quotes are asynchronous research hints, never executable prices."""
import argparse
from collections import Counter
from pathlib import Path
import re
from .common import CAPTURE, artifact, atlas, avg, metrics, export_csv, price, read, utc

QUOTES={"USD","USDC","USDT"}
CODE=re.compile("[A-Z][A-Z0-9]{0,18}")
EXCLUDE={"XAU","XAG","XPT","XPD","USOIL","XCU","CL","NG","BZ","H100","DXY","EUR","GBP","JPY","HKD","KRW","CNH"}


def top(row,bid,ask):
    if not row:
        return None
    b,a=price(row.get(bid)),price(row.get(ask))
    if not b or not a or b>=a:
        return None
    return b,a


def index(rows,key):
    out={}
    for x in rows:
        k=x[key]
        if k in out:
            raise ValueError("duplicate product "+str(k))
        out[k]=x
    return out


def identify(s):
    return s=="XBT" and "BTC" or s


def name(c):
    return bool(CODE.fullmatch(c) and c not in EXCLUDE)


class Inventory:
    def __init__(self):
        self.venues=[]
        self.detail=[]

    def add(self,venue,unit,spot,perp,spot_feed,perp_feed,note="",quality="public"):
        spots={c:q for c,q in spot.items() if name(c)}
        swaps={c:q for c,q in perp.items() if name(c)}
        matched=sorted(spots.keys() & swaps.keys())
        sm,pm=(read(CAPTURE/"atlas"/f"{k}.json.gz")["meta"] for k in [spot_feed,perp_feed])
        lag=abs(sm["end"]-pm["end"])
        current=[]
        for c in matched:
            s,p=spots[c],swaps[c]
            entry=(p[0]/s[1]-1) if s and p else None
            exit0=(p[1]/s[0]-1) if s and p else None
            row=dict(venue=venue,code=c,unit=unit,spot_bid=s[0] if s else None,spot_ask=s[1] if s else None,
                     perp_bid=p[0] if p else None,perp_ask=p[1] if p else None,
                     asynchronous_raw_entry=entry,asynchronous_raw_exit=exit0,
                     receive_gap_ms=lag,quality=quality,execution="UNVERIFIED")
            current.append(row)
        self.detail.extend(current)
        self.venues.append(dict(venue=venue,unit=unit,spot_codes=len(spots),perp_codes=len(swaps),
                        same_name=len(current),two_sided=sum(q["asynchronous_raw_entry"] is not None for q in current),
                        receive_gap_ms=lag,spot_end=utc(sm["end"]),perp_end=utc(pm["end"]),
                        notes=note,quality=quality))


def large(out):
    a=index(atlas("bn_spot"),"symbol")
    b=index(atlas("bn_linear"),"symbol")
    spot={x["baseAsset"]:top(a.get(x["symbol"]),"bidPrice","askPrice")
          for x in atlas("bn_spotspec")["symbols"] if x["status"]=="TRADING" and x["isSpotTradingAllowed"]
          and x["quoteAsset"]=="USDT" and x["baseAsset"]+"USDT"==x["symbol"]}
    swap={x["baseAsset"]:top(b.get(x["symbol"]),"bidPrice","askPrice")
          for x in atlas("bn_catalog")["symbols"] if x["status"]=="TRADING" and x["contractType"]=="PERPETUAL"
          and x["quoteAsset"]==x["marginAsset"]=="USDT" and x["underlyingType"]=="COIN"
          and x["baseAsset"]+"USDT"==x["symbol"]}
    out.add("Binance","USDT",spot,swap,"bn_spot","bn_linear","只取 COIN 类 USDT 永续，排除股票与到期合约")
    a=index(atlas("ok_spot")["data"],"instId")
    b=index(atlas("ok_swap")["data"],"instId")
    spot={x["baseCcy"]:top(a.get(x["instId"]),"bidPx","askPx")
          for x in atlas("ok_spotspec")["data"] if x["quoteCcy"]=="USDT" and x["state"]=="live"
          and x["baseCcy"]+"-USDT"==x["instId"] and not x.get("expTime")}
    swap={x["ctValCcy"]:top(b.get(x["instId"]),"bidPx","askPx")
          for x in atlas("ok_swapspec")["data"] if x["state"]=="live" and x["ctType"]=="linear"
          and x["settleCcy"]=="USDT" and x["instCategory"]=="1" and x["ruleType"]=="normal"
          and x["ctValCcy"]+"-USDT-SWAP"==x["instId"] and x["ctMult"]=="1" and not x.get("expTime")}
    out.add("OKX","USDT",spot,swap,"ok_spot","ok_swap","永续主分类 1，实际数量另按合约面值换算")
    a=index(atlas("by_spot")["result"]["list"],"symbol")
    b=index(atlas("by_linear")["result"]["list"],"symbol")
    spot={x["baseCoin"]:top(a.get(x["symbol"]),"bid1Price","ask1Price")
          for x in atlas("by_spotspec")["result"]["list"] if x["status"]=="Trading"
          and x["quoteCoin"]=="USDT" and x["baseCoin"]+"USDT"==x["symbol"]
          and x.get("stTag")!="1" and x.get("innovation")!="1"}
    swap={x["baseCoin"]:top(b.get(x["symbol"]),"bid1Price","ask1Price")
          for x in atlas("by_linspec")["result"]["list"] if x["status"]=="Trading"
          and x["quoteCoin"]==x["settleCoin"]=="USDT" and x["baseCoin"]+"USDT"==x["symbol"]
          and x["contractType"]=="LinearPerpetual" and x.get("symbolType","") in ("","innovation")
          and x.get("stTag")!="1" and not x.get("isPreListing") and x.get("innovation")!="1"}
    out.add("Bybit","USDT",spot,swap,"by_spot","by_linear","保留同名创新类永续，剔除特别处理现货及非加密产品")


def others(out):
    a=index(atlas("gt_spot"),"currency_pair")
    b=index(atlas("gt_swap"),"contract")
    spot={x["base"]:top(a.get(x["id"]),"highest_bid","lowest_ask") for x in atlas("gt_spotspec")
          if x["quote"]=="USDT" and x["trade_status"]=="tradable" and x["base"]+"_USDT"==x["id"]}
    swap={x["name"][:-5]:top(b.get(x["name"]),"highest_bid","lowest_ask") for x in atlas("gt_swapspec")
          if x["status"]=="trading" and not x["in_delisting"] and x["type"]=="direct"
          and x["name"].endswith("_USDT") and not x.get("contract_type")}
    out.add("Gate","USDT",spot,swap,"gt_spot","gt_swap","过滤非币类标签、下架和暂停交易状态")
    a=index(atlas("bg_spot")["data"],"symbol")
    b=index(atlas("bg_linear")["data"],"symbol")
    spot={x["baseCoin"]:top(a.get(x["symbol"]),"bidPr","askPr")
          for x in atlas("bg_spotspec")["data"] if x["status"]=="online" and x["quoteCoin"]=="USDT"
          and x["baseCoin"]+"USDT"==x["symbol"]}
    swap={x["baseCoin"]:top(b.get(x["symbol"]),"bidPr","askPr")
          for x in atlas("bg_swapspec")["data"] if x["symbolStatus"]=="normal" and x["symbolType"]=="perpetual"
          and x.get("isRwa")=="NO" and x["quoteCoin"]=="USDT" and x["baseCoin"]+"USDT"==x["symbol"]}
    out.add("Bitget","USDT",spot,swap,"bg_spot","bg_linear","永续 isRwa 为 NO")
    spot={x["symbol"][:-5]:top(x,"buy","sell") for x in atlas("kc_spot")["data"]["ticker"]
          if x["symbol"].endswith("-USDT")}
    b=index(atlas("kc_l1")["data"],"symbol")
    swap={identify(x["baseCurrency"]):top(b.get(x["symbol"]),"bestBidPrice","bestAskPrice")
          for x in atlas("kc_swap")["data"] if x.get("assetClass")=="CRYPTO"
          and x["status"]=="Open" and not x.get("expireDate") and not x.get("isInverse")
          and not x.get("isQuanto") and x["quoteCurrency"]==x["settleCurrency"]=="USDT"
          and x["symbol"]==x["baseCurrency"]+"USDTM"}
    out.add("KuCoin","USDT",spot,swap,"kc_spot","kc_l1","XBT 映射为 BTC，现货只按报价筛选","ticker")
    spot={x["symbol"][:-4]:top(x,"bidPrice","askPrice") for x in atlas("mx_spot")
          if x["symbol"].endswith("USDT")}
    b=index(atlas("mx_swap")["data"],"symbol")
    swap={x["baseCoin"]:top(b.get(x["symbol"]),"bid1","ask1")
          for x in atlas("mx_swapspec")["data"] if x["quoteCoin"]==x["settleCoin"]=="USDT"
          and x["state"]==0 and x["futureType"]==1 and x["symbol"]==x["baseCoin"]+"_USDT"
          and "tradfi" not in str(x.get("conceptPlate","")).lower() and x.get("typeLabel")==0}
    out.add("MEXC","USDT",spot,swap,"mx_spot","mx_swap","按主题标签排除 TradFi，现货状态仍需核对","ticker")
    a=atlas("kr_spot")["result"]
    spot={}
    for symbol,x in atlas("kr_spotspec")["result"].items():
        ws=x.get("wsname") or ""
        if not ws.endswith("/USD") or x.get("status")!="online":
            continue
        v=a.get(symbol,a.get(x["altname"]))
        spot[identify(ws[:-4])]=top(dict(b=v["b"][0],a=v["a"][0]),"b","a") if v else None
    swap={identify(x["pair"][:-4]):top(x,"bid","ask") for x in atlas("kr_swap")["tickers"]
          if x["tag"]=="perpetual" and x["symbol"].startswith("PF_") and x["pair"].endswith(":USD")
          and not x.get("suspended")}
    out.add("Kraken","USD",spot,swap,"kr_spot","kr_swap","PF 线性永续与 USD 现货，地区及抵押关系另核","ticker")
    a=atlas("de_spot_USDC")["result"]
    spot={x["base_currency"]:top(x,"bid_price","ask_price") for x in a
          if x["quote_currency"]=="USDC" and x["instrument_name"]==x["base_currency"]+"_USDC"}
    b=index(atlas("de_future_USDC")["result"],"instrument_name")
    swap={x["base_currency"]:top(b.get(x["instrument_name"]),"bid_price","ask_price")
          for x in atlas("de_spec_USDC")["result"] if x["underlying_type"]=="crypto"
          and x["instrument_type"]=="linear" and x["settlement_period"]=="perpetual"
          and x["state"]=="open" and x["is_active"] and x["quote_currency"]=="USDC"}
    out.add("Deribit","USDC",spot,swap,"de_spot_USDC","de_future_USDC","仅场内同名现货，Coinbase 全球永续不重复计算")
    # Market names on chain can be bridged or issuer-specific. Do not equate UBTC with BTC.
    m,c=atlas("hl_spot")
    tokens=index(m["tokens"],"index")
    spot={tokens[x["tokens"][0]]["name"]:None for x in m["universe"]
          if tokens[x["tokens"][1]]["name"]=="USDC" and x.get("isCanonical")}
    m,c=atlas("hl_perps")
    if len(m["universe"])!=len(c):
        raise ValueError("ambiguous DEX")
    swap={x["name"]:None for x,y in zip(m["universe"],c) if not x.get("isDelisted") and price(y.get("markPx"))}
    out.add("Hyperliquid","USDC",spot,swap,"hl_spot","hl_perps","仅主市场同名和规范现货，包装资产不合并，非买卖报价","name_only")


def counts():
    stat=[]
    for k in ("bn","by","ok","de"):
        if k=="bn":
            inv=[x for x in atlas("bn_coinspec")["symbols"] if x["contractStatus"]=="TRADING"
                 and x["baseAsset"]==x["marginAsset"] and x["quoteAsset"]=="USD"]
            perp=[x["baseAsset"] for x in inv if x["contractType"]=="PERPETUAL"]
            dated=[x["baseAsset"] for x in inv if x["contractType"] in ("CURRENT_QUARTER","NEXT_QUARTER")]
            option_names=[x["symbol"] for x in atlas("bn_option")]
        elif k=="by":
            inv=[x for x in atlas("by_invspec")["result"]["list"] if x["status"]=="Trading"
                 and x["baseCoin"]==x["settleCoin"] and x["quoteCoin"]=="USD"]
            perp=[x["baseCoin"] for x in inv if x["contractType"]=="InversePerpetual"]
            dated=[x["baseCoin"] for x in inv if x["contractType"]=="InverseFutures"]
            option_names=[x["symbol"] for base in ("BTC","ETH","SOL","XRP","DOGE")
                          for x in atlas("by_options_"+base)["result"]["list"]]
        elif k=="ok":
            perp,dated=([x["settleCcy"] for x in atlas("ok_"+kind+"spec")["data"]
                         if x["ctType"]=="inverse" and x["state"]=="live" and x["instCategory"]=="1"
                         and x["ctValCcy"]=="USD"] for kind in ("swap","date"))
            option_names=[x["instId"] for base in ("BTC","ETH") for x in atlas("ok_option_"+base)["data"]]
        else:
            inv=[x for c in ("BTC","ETH") for x in atlas("de_spec_"+c)["result"]
                 if x["instrument_type"]=="reversed" and x["underlying_type"]=="crypto" and x["is_active"]]
            perp=[x["base_currency"] for x in inv if x["settlement_period"]=="perpetual"]
            dated=[x["base_currency"] for x in inv if x["settlement_period"]!="perpetual"]
            option_names=[x["instrument_name"] for base in ("BTC","ETH","USDC")
                          for x in atlas("de_option_"+base)["result"]]
        stat.append(dict(venue={"bn":"Binance","by":"Bybit","ok":"OKX","de":"Deribit"}[k],
                         inverse_perp=sorted(set(perp)),inverse_dates=sorted(set(dated)),
                         contracts=len(dated),observed_option_rows=len(set(option_names))))
    return stat


def build(out):
    box=Inventory()
    large(box)
    others(box)
    export_csv(out/"atlas_pairs.csv",box.detail)
    export_csv(out/"atlas_venues.csv",box.venues)
    protocols=atlas("dl_interest")["protocols"]
    liq=[dict(name=x["name"],reported_interest=price(x.get("total24h")),category=x.get("category"),
              chains=x.get("chains")) for x in protocols if x.get("category")=="Derivatives"]
    liq.sort(key=lambda x:-(x["reported_interest"] or 0))
    export_csv(out/"onchain.csv",liq)
    cg=atlas("cg_derivatives")
    counts_by_code=Counter(x["code"] for x in box.detail)
    report=dict(venues=box.venues,products=counts(),matched=len(box.detail),
                codes=len(counts_by_code),two_sided=sum(x["asynchronous_raw_entry"] is not None for x in box.detail),
                codes_multi=sum(1 for v in counts_by_code.values() if v>=2),
                codes_one=sum(1 for v in counts_by_code.values() if v==1),
                coinbase_spot=sum(x.get("status")=="online" for x in atlas("cb_spotspec")),
                dydx_active=sum(x["status"]=="ACTIVE" for x in atlas("dy_markets")["markets"].values()),
                hl_namespaces=sum(x is not None for x in atlas("hl_dex")),
                coingecko_sample=len(cg),cg_venues=len({x["market"] for x in cg}),
                dl_spot_coverage=len(atlas("dl_dex")["protocols"]),
                dl_interest_coverage=len(protocols),dl_derivatives_rows=len(liq),
                dl_positive=sum(x["reported_interest"] is not None for x in liq),dl_first=liq[:8])
    return artifact(out,"atlas",report)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    a=p.parse_args()
    x=build(a.out)
    print([(r["venue"],r["same_name"],r["two_sided"]) for r in x["venues"]])
    print(x["matched"],x["codes"],x["two_sided"])
