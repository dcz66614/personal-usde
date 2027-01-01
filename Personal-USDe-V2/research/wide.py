"""28-day survivorship-conditioned, same-venue cross section. Bounded GETs."""
import argparse
import asyncio
from pathlib import Path
from lab.history import settled, complete
from lab.public import DATA, DAY, VENUES, Client, read, save


async def run(source, dest, end):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    start = end - 28 * DAY
    api = Client()
    save(dest / "period.json", dict(start=start, end=end))

    async def collect(v):
        catalog = read(Path(source) / (v + ".json.gz"))["pairs"]
        out = []
        for i, c in enumerate(catalog):
            if api.stop_hosts:
                raise ValueError("stopped: HTTP access or rate limit")
            try:
                row = await settled(api, v, c, start, end)
            except Exception as exc:
                row = dict(coin=c, venue=v, error=str(exc))
            out.append(row)
            if (i + 1) % 40 == 0 or i + 1 == len(catalog):
                print(v, len(out), "/", len(catalog), "coverage",
                      sum(complete(r.get("rates", []), start, end) for r in out), flush=True)
                save(dest / (v + ".json.gz"), out)
            await asyncio.sleep(0.62 if v == "Binance" else 0.16)

    await asyncio.gather(*(collect(v) for v in VENUES))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("dest")
    p.add_argument("--source", default=DATA / "catalog")
    p.add_argument("--end", type=int, default=read(DATA / "panel" / "period.json")["end"])
    a = p.parse_args()
    asyncio.run(run(a.source, a.dest, a.end))
