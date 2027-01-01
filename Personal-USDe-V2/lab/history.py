"""Settled funding observations, not quoted/predicted rates."""
import asyncio
from decimal import Decimal as D
from .public import Client, DAY, PANEL, VENUES, asset, now


def history_page(v, c, rows):
    sym = asset(c) + "USDT"
    if v == "Bybit":
        rows = rows["list"]
    out = []
    for r in rows:
        if v == "OKX":
            if r["instId"] != c + "-USDT-SWAP":
                raise ValueError("instrument mismatch")
            t, f = int(r["fundingTime"]), r["realizedRate"]
        else:
            if r["symbol"] != sym:
                raise ValueError("symbol mismatch")
            t = int(r["fundingRateTimestamp" if v == "Bybit" else "fundingTime"])
            f = r["fundingRate"]
        if not D(f).is_finite() or abs(D(f)) > 1:
            raise ValueError("invalid rate")
        out.append((t, f))
    return out


async def settled(api, v, c, start, end):
    """UTC [start,end), bounded to a 90 day research horizon."""
    if v not in VENUES or not 0 < end - start <= 90 * DAY or end > now():
        raise ValueError("invalid historical window")
    sym = asset(c) + "USDT"
    cursor = end
    results, pages = {}, []
    for _ in range(24):
        if v == "OKX":
            r, meta = await api.get("o_hist", instId=c + "-USDT-SWAP", after=cursor, limit=100)
        elif v == "Bybit":
            r, meta = await api.get("b_hist", symbol=sym, category="linear",
                                    endTime=cursor - 1, limit=200)
        else:
            r, meta = await api.get("n_hist", symbol=sym, startTime=start,
                                    endTime=end - 1, limit=1000)
        pages.append(meta)
        a = history_page(v, c, r)
        if not a:
            break
        for t, f in a:
            if start <= t < end:
                if t in results and D(results[t]) != D(f):
                    raise ValueError("revised duplicate")
                results[t] = f
        if v == "Binance":
            if len(a) < 1000:
                break
            new_start = max(t for t, _ in a) + 1
            if new_start <= start:
                raise ValueError("pagination stalled")
            start = new_start
            if start >= end:
                break
        else:
            new_end = min(t for t, _ in a)
            if new_end >= cursor:
                raise ValueError("pagination stalled")
            cursor = new_end
            if cursor <= start:
                break
    else:
        raise ValueError("page cap")
    return dict(venue=v, coin=c, rates=sorted(results.items()), pages=pages)


def complete(rows, start, end):
    # Discard suspect coverage instead of filling missing receipts with zero.
    times = [t for t, _ in rows if start <= t < end]
    return bool(times and times[0] - start < DAY // 3 + 60000 and
                end - times[-1] <= DAY // 3 + 60000 and
                all(0 < b - a <= DAY // 3 + 60000 for a, b in zip(times, times[1:])))


def bins(rows, start, end, span=DAY):
    if (end - start) % span:
        raise ValueError("partial period")
    data = [D(0)] * ((end - start) // span)
    for t, f in rows:
        if start <= t < end:
            data[(t - start) // span] += D(f) * 10000
    return data


async def panel(start, end, callback):
    api = Client()

    async def collect(v):
        for c in PANEL:
            try:
                entry = await settled(api, v, c, start, end)
            except Exception as exc:
                entry = dict(venue=v, coin=c, error=str(exc))
            callback(entry)

    await asyncio.gather(*(collect(v) for v in VENUES))
