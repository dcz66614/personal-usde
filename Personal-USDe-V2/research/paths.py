"""Timed spot / perpetual / mark proxies for the fixed panel, never simulated live fills."""
import argparse
import asyncio
from pathlib import Path
from lab.public import DATA, PANEL, Client, read, save, DAY


async def collect(dest):
    start, end = (read(DATA / "panel/period.json")[k] for k in ("start", "end"))
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    api = Client()
    for c in PANEL:
        originals = read(DATA / "panel" / f"Binance-{c}.json.gz")["rates"]
        if not originals:
            print("Missing", c)
            continue
        p = dict(symbol=c + "USDT", startTime=start, endTime=end-1)
        series = {}
        for k in ("n_sc", "n_fc", "n_mc"):
            rows, m = await api.get(k, **p, interval="4h", limit=600)
            if [x[0] for x in rows] != list(range(start, end, DAY // 6)):
                raise ValueError((c, k, "incomplete four-hour grid"))
            series[k] = dict(meta=m, ohlc=[x[:5] for x in rows])
        rates, m = await api.get("n_hist", **p, limit=1000)
        if [[x["fundingTime"], x["fundingRate"]] for x in rates] != originals:
            raise ValueError((c, "settlement mismatch"))
        series["rates"] = dict(meta=m, data=[[x["fundingTime"], x["fundingRate"], x["markPrice"]]
                                             for x in rates])
        save(dest / (c + ".json.gz"), series)
        print(c, len(rates), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("dest")
    asyncio.run(collect(p.parse_args().dest))
