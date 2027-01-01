"""One bounded observation session. No scheduler or private access."""
import argparse
import asyncio
import time
from pathlib import Path
from lab.public import BASKET, VENUES, Client, now, save, utc


async def capture(dest, rounds, spacing):
    api = Client()
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    for k in range(rounds):
        start = time.monotonic()
        batch = []
        for c in BASKET:
            pairs = await asyncio.gather(*(api.pair(v, c) for v in VENUES), return_exceptions=True)
            for v, pair in zip(VENUES, pairs):
                if isinstance(pair, Exception):
                    pair = dict(venue=v, coin=c, error=str(pair), read_ms=now())
                batch.append(pair)
        save(dest / f"r{k:03}.json.gz", batch)
        print(utc(now()), k + 1, "errors", [i["error"][:90] for i in batch if "error" in i], flush=True)
        if k + 1 < rounds:
            await asyncio.sleep(max(0, start + spacing - time.monotonic()))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("dest")
    p.add_argument("--rounds", type=int, choices=range(1, 61), default=1)
    p.add_argument("--spacing", type=int, default=90)
    a = p.parse_args()
    asyncio.run(capture(a.dest, a.rounds, max(30, a.spacing)))
