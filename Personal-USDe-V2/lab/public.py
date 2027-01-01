"""Unauthenticated GET only. No configurable hosts, private endpoints or redirects."""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

VENUES = ("OKX", "Bybit", "Binance")
PANEL = "BTC ETH SOL XRP DOGE ADA SUI LINK AVAX APT OP ARB NEAR INJ DOT LTC BCH TON TRX AAVE ENA FIL ETC HBAR UNI BNB".split()
BASKET = "BTC SOL DOGE SUI ENA ARB APT LINK".split()
DATA = Path(__file__).resolve().parents[1] / "data"
DAY = 86400000
OK = "https://www.okx.com/api/v5/"
BY = "https://api.bybit.com/v5/"
BN = "https://fapi.binance.com/fapi/v1/"
BS = "https://api.binance.com/api/v3/"
ROUTES = {
    "o_book": OK + "market/books", "b_book": BY + "market/orderbook",
    "n_spot": BS + "depth", "n_perp": BN + "depth",
    "o_hist": OK + "public/funding-rate-history", "b_hist": BY + "market/funding/history",
    "n_hist": BN + "fundingRate",
    "o_mark": OK + "public/mark-price", "b_tick": BY + "market/tickers",
    "n_mark": BN + "premiumIndex", "o_rate": OK + "public/funding-rate",
    "o_list": OK + "public/instruments", "b_list": BY + "market/instruments-info",
    "n_sl": BS + "exchangeInfo", "n_pl": BN + "exchangeInfo",
    "o_tier": OK + "public/discount-rate-interest-free-quota",
    "b_tier": BY + "spot-margin-trade/collateral",
    "n_sc": BS + "klines", "n_mc": BN + "markPriceKlines",
    "n_fc": BN + "klines", "o_mm": OK + "public/position-tiers",
    "b_mm": BY + "market/risk-limit",
    "o_c": OK + "market/history-candles", "o_m": OK + "market/history-mark-price-candles",
    "b_c": BY + "market/kline", "b_m": BY + "market/mark-price-kline",
}


def now():
    return time.time_ns() // 1000000


def utc(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds")


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"), default=str)


def save(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (dump(obj) + "\n").encode()
    if path.suffix == ".gz":
        raw = gzip.compress(raw, mtime=0)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)


def read(path):
    path = Path(path)
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)


def asset(s):
    if not re.fullmatch("[A-Z0-9]{1,18}", s):
        raise ValueError("only uppercase ASCII asset codes")
    return s


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(route, params):
    url = ROUTES[route] + ("?" + urllib.parse.urlencode(params) if params else "")
    start = now()
    with urllib.request.build_opener(NoRedirect).open(
        urllib.request.Request(url, method="GET", headers={"User-Agent": "PersonalCarryResearch/1.0"}),
        timeout=10
    ) as res:
        body = res.read(32000001)
    end = now()
    if len(body) > 32000000:
        raise ValueError("oversized response")
    r = json.loads(body)
    if route.startswith("o_"):
        if r["code"] != "0":
            raise ValueError("OKX " + str(r["code"]))
        data = r["data"]
    elif route.startswith("b_"):
        if r["retCode"] != 0:
            raise ValueError("Bybit " + str(r["retCode"]))
        data = r["result"]
    else:
        if isinstance(r, dict) and "code" in r:
            raise ValueError("Binance " + str(r["code"]))
        data = r
    meta = dict(url=url, start=start, end=end, sha256=hashlib.sha256(body).hexdigest())
    if route.startswith("b_"):
        meta["server"] = int(r["time"])
    return data, meta


class Client:
    def __init__(self):
        self.locks = {}
        self.ticks = {}
        self.stop_hosts = set()
        self.sem = asyncio.Semaphore(8)

    async def get(self, route, **params):
        host = urllib.parse.urlsplit(ROUTES[route]).hostname
        async with self.sem:
            async with self.locks.setdefault(host, asyncio.Lock()):
                gap = 1.1 if route in ("o_tier", "o_mm") else 0.22
                await asyncio.sleep(max(0, self.ticks.get(host, 0) + gap - time.monotonic()))
                if host in self.stop_hosts:
                    raise ValueError("host stopped after HTTP limit/access error")
                self.ticks[host] = time.monotonic()
            try:
                return await asyncio.to_thread(fetch, route, params)
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403, 418, 429, 451):
                    self.stop_hosts.add(host)
                raise

    async def book(self, v, c, spot, depth=50):
        symbol = asset(c) + "USDT"
        if v == "OKX":
            name = c + ("-USDT" if spot else "-USDT-SWAP")
            rows, meta = await self.get("o_book", instId=name, sz=depth)
            row = rows[0]
            b, a, stamp = row["bids"], row["asks"], int(row["ts"])
        elif v == "Bybit":
            row, meta = await self.get("b_book", category="spot" if spot else "linear",
                                       symbol=symbol, limit=depth)
            if row["s"] != symbol:
                raise ValueError("wrong symbol")
            b, a, stamp = row["b"], row["a"], int(row["ts"])
        elif v == "Binance":
            row, meta = await self.get("n_spot" if spot else "n_perp", symbol=symbol, limit=depth)
            b, a = row["bids"], row["asks"]
            # Binance spot REST depth lacks an exchange timestamp.
            stamp = None if spot else int(row["T"])
        else:
            raise ValueError(v)
        return dict(b=[i[:2] for i in b], a=[i[:2] for i in a], ts=stamp, meta=meta)

    async def pair(self, v, c, depth=50):
        a, b = await asyncio.gather(self.book(v, c, True, depth), self.book(v, c, False, depth))
        return dict(venue=v, coin=c, spot=a, perp=b, read_ms=now())

    async def market(self, v, c):
        sym = asset(c) + "USDT"
        if v == "Bybit":
            r, m = await self.get("b_tick", category="linear", symbol=sym)
            x = r["list"][0]
            if x["symbol"] != sym:
                raise ValueError("wrong ticker")
            return dict(mark=x["markPrice"], index=x["indexPrice"], rate=x["fundingRate"],
                        next=int(x["nextFundingTime"]), ts=m["server"], meta=[m])
        if v == "Binance":
            x, m = await self.get("n_mark", symbol=sym)
            if x["symbol"] != sym:
                raise ValueError("wrong ticker")
            return dict(mark=x["markPrice"], index=x["indexPrice"], rate=x["lastFundingRate"],
                        next=int(x["nextFundingTime"]), ts=int(x["time"]), meta=[m])
        if v != "OKX":
            raise ValueError(v)
        name = c + "-USDT-SWAP"
        (x, m), (y, n) = await asyncio.gather(
            self.get("o_mark", instType="SWAP", instId=name), self.get("o_rate", instId=name))
        if x[0]["instId"] != name or y[0]["instId"] != name:
            raise ValueError("wrong instrument")
        return dict(mark=x[0]["markPx"], index=None, rate=y[0]["fundingRate"],
                    next=int(y[0]["fundingTime"]), ts=int(x[0]["ts"]),
                    funding_ts=int(y[0]["ts"]), meta=[m, n])
