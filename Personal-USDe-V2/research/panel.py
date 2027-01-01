"""Collect public funding and collateral evidence into a new directory."""
import argparse
import asyncio
from datetime import date
from pathlib import Path
from lab.history import complete, panel
from lab.public import Client, DAY, save, utc


async def main(dest, until):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    end = (date.fromisoformat(until) - date(1970, 1, 1)).days * DAY
    start = end - 84 * DAY
    save(dest / "period.json", dict(start=start, end=end))
    print(utc(start), utc(end))

    def record(entry):
        label = entry["venue"] + "-" + entry["coin"]
        save(dest / (label + ".json.gz"), entry)
        rates = entry.get("rates", [])
        print(label, len(rates), complete(rates, start, end), entry.get("error", ""), flush=True)

    api = Client()
    for v, key in [("OKX", "o_tier"), ("Bybit", "b_tier")]:
        result, meta = await api.get(key)
        save(dest / (v + "-tiers.json.gz"), dict(result=result, meta=meta))
    await panel(start, end, record)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("dest")
    p.add_argument("until", help="UTC exclusive YYYY-MM-DD")
    a = p.parse_args()
    asyncio.run(main(a.dest, a.until))
