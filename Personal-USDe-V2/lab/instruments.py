"""Intersection of trading spot and linear USDT perpetuals. Never infer multipliers."""
import asyncio
import re
from decimal import Decimal as D
from .public import asset


def ok_leg(r, spot):
    if r["state"] != "live" or r.get("expTime"):
        return
    c = r["baseCcy"] if spot else r["ctValCcy"]
    if not spot and (r["ctType"] != "linear" or r["settleCcy"] != "USDT"
                     or r["ctMult"] != "1" or r["instType"] != "SWAP"):
        return
    if spot and (r["instType"] != "SPOT" or r["quoteCcy"] != "USDT"):
        return
    if r["instId"] != c + ("-USDT" if spot else "-USDT-SWAP"):
        return
    scale = D(1) if spot else D(r["ctVal"])
    return c, dict(step=str(D(r["lotSz"]) * scale), minimum=str(D(r["minSz"]) * scale),
                   notional="0", tick=r["tickSz"], scale=str(scale), id=r["instId"])


def by_leg(r, spot):
    c = r["baseCoin"]
    if (r["status"] != "Trading" or r["quoteCoin"] != "USDT" or r["symbol"] != c + "USDT"
            or r.get("stTag") == "1" or r.get("isPreListing") or r.get("innovation") == "1"):
        return
    if not spot and (r["contractType"] != "LinearPerpetual" or r["settleCoin"] != "USDT"
                     or r.get("deliveryTime", "0") not in ("", "0")):
        return
    f = r["lotSizeFilter"]
    return c, dict(step=f["basePrecision" if spot else "qtyStep"], minimum=f["minOrderQty"],
                   notional=f["minOrderAmt" if spot else "minNotionalValue"],
                   tick=r["priceFilter"]["tickSize"], scale="1", id=r["symbol"])


def bn_leg(r, spot):
    c = r["baseAsset"]
    if r["status"] != "TRADING" or r["quoteAsset"] != "USDT" or r["symbol"] != c + "USDT":
        return
    if spot and not r["isSpotTradingAllowed"]:
        return
    if not spot and (r["contractType"] != "PERPETUAL" or r["marginAsset"] != "USDT"):
        return
    f = {x["filterType"]: x for x in r["filters"]}
    floor = f["NOTIONAL"]["minNotional"] if "NOTIONAL" in f else (
        f["MIN_NOTIONAL"]["minNotional" if spot else "notional"])
    return c, dict(step=f["LOT_SIZE"]["stepSize"], minimum=f["LOT_SIZE"]["minQty"],
                   notional=floor, tick=f["PRICE_FILTER"]["tickSize"], scale="1", id=r["symbol"])


async def instruments(api, v):
    meta = []

    async def side(spot):
        if v == "OKX":
            rows, m = await api.get("o_list", instType="SPOT" if spot else "SWAP")
            meta.append(m)
            parse = ok_leg
        elif v == "Binance":
            obj, m = await api.get("n_sl" if spot else "n_pl")
            meta.append(m)
            rows, parse = obj["symbols"], bn_leg
        elif v == "Bybit":
            rows, parse = [], by_leg
            kw = {"category": "spot"} if spot else {"category": "linear", "limit": 1000}
            for _ in range(8):
                obj, m = await api.get("b_list", **kw)
                meta.append(m)
                rows.extend(obj["list"])
                if not obj.get("nextPageCursor"):
                    break
                kw["cursor"] = obj["nextPageCursor"]
            else:
                raise ValueError("unbounded cursor")
        else:
            raise ValueError(v)
        out = {}
        for r in rows:
            parsed = parse(r, spot)
            if parsed and re.fullmatch("[A-Z][A-Z0-9]{0,17}", parsed[0]):
                c, leg = parsed
                if asset(c) in out:
                    raise ValueError("ambiguous instrument " + c)
                out[c] = leg
        return out

    spot, perp = await asyncio.gather(side(True), side(False))
    return dict(venue=v, pairs={c: dict(spot=spot[c], perp=perp[c])
                                 for c in sorted(spot.keys() & perp.keys())}, meta=meta)
