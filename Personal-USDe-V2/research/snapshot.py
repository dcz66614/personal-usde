"""Capture product definitions, public margin tables and a dated event, without keys."""
import argparse
import asyncio
from datetime import datetime, timezone
from pathlib import Path
from lab.instruments import instruments
from lab.public import BASKET, Client, VENUES, save


async def products(api, dest, v):
    catalog = await instruments(api, v)
    print(v, len(catalog["pairs"]), sorted(set(BASKET) - catalog["pairs"].keys()), flush=True)
    save(dest / (v + ".json.gz"), catalog)
    if v == "Binance":
        return
    tables = {}
    for c in BASKET:
        if v == "OKX":
            mm, m = await api.get("o_mm", instType="SWAP", tdMode="cross", instFamily=c + "-USDT")
            tier, t = await api.get("o_tier", ccy=c)
        else:
            mm, m = await api.get("b_mm", category="linear", symbol=c + "USDT")
            mm, tier, t = mm["list"], [], None
        tables[c] = dict(mm=mm, meta=m, collateral=tier, tier_meta=t)
    save(dest / (v + "-margin.json.gz"), tables)


async def event(api, dest):
    start = int(datetime(2025, 10, 10, 21, tzinfo=timezone.utc).timestamp() * 1000)
    for c in ["USDE", "SOL", "ENA", "DOGE", "ARB", "BTC"]:
        rows = {}
        for k in (["n_sc"] if c == "USDE" else ["n_sc", "n_mc", "n_fc"]):
            candles, m = await api.get(k, symbol=c + "USDT", interval="1m", startTime=start,
                                       endTime=start + 7200000 - 1, limit=120)
            rows[k] = dict(meta=m, ohlc=[x[:5] for x in candles])
            print(c, k, len(candles), min((float(x[3]) for x in candles), default=None), flush=True)
        save(dest / ("event-" + c + ".json.gz"), rows)


async def main(dest):
    api = Client()
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    await asyncio.gather(event(api, dest), *(products(api, dest, v) for v in VENUES))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("dest")
    asyncio.run(main(p.parse_args().dest))
