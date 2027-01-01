"""Finite Bybit public snapshots, no account calls, no private stream, no execution."""
import argparse
import asyncio
import time
from pathlib import Path
from lab.public import Client, utc, now, save, read, asset
from lab.instruments import instruments

COLUMNS = ("bid1Price","bid1Size","ask1Price","ask1Size")
SWAP = COLUMNS + ("markPrice","indexPrice","fundingRate","nextFundingTime","fundingIntervalHour")


async def setup(client):
    cat, (r, meta) = await asyncio.gather(instruments(client, "Bybit"),
                                           client.get("b_list",category="inverse",limit=1000))
    if r.get("nextPageCursor"):
        raise ValueError("partial inverse universe")
    inv = {asset(x["baseCoin"]): x for x in r["list"]
           if x["contractType"] == "InversePerpetual" and x["status"] == "Trading" and
           x["quoteCoin"] == "USD" and x["baseCoin"] == x["settleCoin"] and
           x["symbol"] == x["baseCoin"]+"USD" and x["baseCoin"] in cat["pairs"]}
    return dict(linear=cat, inverse=inv, meta=meta, spot_cols=COLUMNS, swap_cols=SWAP)


async def capture(client, config):
    names = ["linear","spot","inverse"]
    responses = await asyncio.gather(*(client.get("b_tick",category=k) for k in names))
    result = dict(read_ms=now(),meta={})
    for k,(raw,meta) in zip(names,responses):
        result["meta"][k] = meta
        coins = config["inverse"] if k=="inverse" else config["linear"]["pairs"]
        quote = "USD" if k=="inverse" else "USDT"
        fields = SWAP if k!="spot" else COLUMNS
        if raw.get("category") != k:
            raise ValueError("mismatched category")
        rows = {x["symbol"]:x for x in raw["list"]}
        result[k] = {c:[rows[c+quote].get(f,"") for f in fields] for c in coins if c+quote in rows}
    return result


async def sample(dest, rounds, period):
    if not 1<=rounds<=380 or not 30<=period<=120:
        raise ValueError("bounded session required")
    path = Path(dest)
    path.mkdir(parents=True,exist_ok=False)
    api = Client()
    spec = await setup(api)
    save(path/"spec.json.gz",spec)
    print("paired products",len(spec["linear"]["pairs"]), len(spec["inverse"]),flush=True)
    start = time.monotonic()
    errors = 0
    for i in range(rounds):
        due = start+i*period
        if time.monotonic()>due+period:
            raise RuntimeError("session interrupted, no catchup burst")
        await asyncio.sleep(max(0,due-time.monotonic()))
        try:
            row = await capture(api,spec)
            errors = 0
        except Exception as exc:
            errors += 1
            row = dict(read_ms=now(),error=str(exc))
        save(path/f"sample{i:03}.json.gz",row)
        if i%20==0 or errors or i==rounds-1:
            print(i+1,utc(row["read_ms"]),len(row.get("spot",{})),row.get("error",""),flush=True)
        if api.stop_hosts or errors>=3:
            raise RuntimeError("public request limit or repeated outage, no retry")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("directory")
    p.add_argument("--rounds",type=int,default=1)
    p.add_argument("--period",type=int,default=60)
    args=p.parse_args()
    asyncio.run(sample(args.directory,args.rounds,args.period))
