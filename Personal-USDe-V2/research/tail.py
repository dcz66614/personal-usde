"""Selection-conditioned study. Separate future-window prices from today's liquidity."""
import argparse
import asyncio
from pathlib import Path
from lab.public import DATA, DAY, Client, VENUES, read, save, asset
from lab.history import bins, complete
from lab.pricing import FEES

HOUR = DAY // 24
WEEK = DAY * 7


def selected(v):
    period = read(DATA / "wide/period.json")
    leaders = {}
    for row in read(DATA / "wide" / (v + ".json.gz")):
        if not complete(row.get("rates", []), **period):
            continue
        weeks = bins(row["rates"], **period, span=WEEK)
        idx = [i+1 for i, x in enumerate(weeks) if x > FEES[v].taker_floor]
        if idx:
            leaders[row["coin"]] = idx
    return leaders


async def hour_bars(api, v, c, k, a, b):
    meta, rows = [], []
    sym = asset(c) + "USDT"
    if v == "Binance":
        r, m = await api.get("n_" + k, symbol=sym, interval="1h", limit=200, startTime=a, endTime=b-1)
        meta.append(m)
        rows = [i[:5] for i in r]
    elif v == "Bybit":
        r, m = await api.get("b_m" if k == "mc" else "b_c",
                             category="spot" if k == "sc" else "linear", symbol=sym,
                             interval=60, start=a, end=b-1, limit=200)
        meta.append(m)
        if r["symbol"] != sym:
            raise ValueError("symbol mismatch")
        rows = [[int(i[0]), *i[1:5]] for i in r["list"]]
    else:
        cursor = b
        for _ in range(3):
            r, m = await api.get("o_m" if k == "mc" else "o_c",
                                 instId=c + ("-USDT" if k == "sc" else "-USDT-SWAP"),
                                 bar="1H", after=cursor, limit=100)
            meta.append(m)
            if not r:
                break
            rows.extend([int(i[0]), *i[1:5]] for i in r if i[-1] == "1" and a <= int(i[0]) < b)
            cursor = min(int(i[0]) for i in r)
            if cursor <= a:
                break
    rows.sort()
    if [x[0] for x in rows] != list(range(a, b, HOUR)):
        raise ValueError(f"incomplete hourly {k}: {len(rows)}")
    return dict(ohlc=rows, meta=meta)


async def collect(dest):
    api = Client()
    start = read(DATA / "wide/period.json")["start"]
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)

    async def venue(v):
        names = selected(v)
        print(v, "selected", len(names), flush=True)
        for c, idx in names.items():
            result = dict(venue=v, coin=c, weeks=idx, forward={}, books=[])
            for j in idx:
                if j == 4:
                    continue
                t = start + WEEK * j
                try:
                    result["forward"][j] = {k: await hour_bars(api, v, c, k, t, t + WEEK)
                                             for k in ("sc", "fc", "mc")}
                except Exception as exc:
                    print(v, c, j, str(exc)[:100], flush=True)
                    result["forward"][j] = {"error": str(exc)}
            save(dest / f"{v}-{c}.json.gz", result)
            if api.stop_hosts:
                raise ValueError("access/rate limit")
        for i in range(4):
            for c in names:
                p = dest / f"{v}-{c}.json.gz"
                r = read(p)
                try:
                    pair = await api.pair(v, c, 100)
                except Exception as exc:
                    pair = {"error": str(exc)}
                r["books"].append(pair)
                save(p, r)
                if api.stop_hosts:
                    raise ValueError("access/rate limit")
            print(v, "observations", i+1, flush=True)
            if i < 3:
                await asyncio.sleep(25)

    await asyncio.gather(*(venue(v) for v in VENUES))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("dest")
    asyncio.run(collect(p.parse_args().dest))
