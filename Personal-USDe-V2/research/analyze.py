"""Rebuild the published empirical numbers exclusively from local captures."""
import csv
from collections import Counter
from decimal import Decimal as D
from math import ceil
from pathlib import Path
from statistics import median

from lab.history import bins, complete
from lab.pricing import FEES, BP, price, positive
from lab.public import BASKET, DATA, DAY, PANEL, VENUES, read, save, utc
from lab.risk import tables, credit, maintenance, STRESS, stress, distance

ROOT = DATA.parent


def sheet(dest, name, rows):
    if not rows:
        raise ValueError("no rows: " + name)
    with (dest / (name + ".csv")).open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def pct(xs, p):
    return sorted(xs)[max(0, ceil(len(xs) * p) - 1)] if xs else None


def summary(xs, threshold=0):
    if not xs:
        raise ValueError("empty observations")
    return dict(n=len(xs), positive=sum(x > 0 for x in xs), beat=sum(x > threshold for x in xs),
                median=median(xs), p05=pct(xs, .05), p95=pct(xs, .95), low=min(xs), high=max(xs))


def study(wide, dest):
    name = "wide" if wide else "panel"
    folder = DATA / name
    period = read(folder / "period.json")
    start, end = period["start"], period["end"]
    n = (end - start) // (7 * DAY)
    out, sheet_rows, tests = {}, [], []
    for v in VENUES:
        observations = (read(folder / (v + ".json.gz")) if wide else
                        [read(folder / f"{v}-{c}.json.gz") for c in PANEL])
        if wide and {x["coin"] for x in observations} != set(read(DATA / "catalog" / (v + ".json.gz"))["pairs"]):
            raise ValueError("incomplete cross-section")
        universe, gaps, count = {}, [], 0
        for r in observations:
            rows = r.get("rates", [])
            good = complete(rows, start, end)
            if any(t < start or t >= end for t, _ in rows):
                raise ValueError("outside window")
            c = r["coin"]
            if good:
                universe[c] = bins(rows, start, end, 7 * DAY)
                count += len(rows)
            else:
                gaps.append(c)
            sheet_rows.append(dict(venue=v, coin=c, observations=len(rows),
                                   reason="OK" if good else r.get("error", "EMPTY_OR_GAP"),
                                   **{f"W{i+1}_bp": x for i, x in enumerate(universe.get(c, [None]*n))},
                                   total_bp=sum(universe[c]) if good else None))
        flat = [x for vals in universe.values() for x in vals]
        floor = FEES[v].taker_floor
        leaders, active, following, same, switched = [], [], [], [], 0
        prior = None
        for j in range(1, n):
            coin = min(universe, key=lambda c: (-universe[c][j-1], c))
            previous, realized = universe[coin][j-1:j+1]
            leaders.append(realized)
            if previous > floor:
                active.append(realized)
            if prior is not None and prior != coin:
                switched += 1
            prior = coin
            for c, x in universe.items():
                if x[j-1] > floor:
                    following.append(x[j])
                    same.append(x[j-1])
            tests.append(dict(venue=v, week=j+1, selection=coin, prior_bp=previous,
                              following_bp=realized, fresh_trip_net_bp=realized-floor))
        totals = [sum(x) for x in universe.values()]
        winners = sorted(((c, sum(x)) for c, x in universe.items()), key=lambda i: -i[1])
        out[v] = dict(requested=len(observations), included=len(universe), missing=gaps,
                      count=count, weekly=summary(flat, floor), full=summary(totals, floor),
                      leaders=summary(leaders, floor), follow=summary(following, floor) if following else None,
                      conditioned_prior=median(same) if same else None, switches=switched,
                      leader_net=sum(leaders)-len(leaders)*floor,
                      selective=summary(active, floor) if active else None,
                      best=winners[:5], worst=winners[-3:], min_week=min(
                          (x, c, i+1) for c, seq in universe.items() for i, x in enumerate(seq)))
    sheet(dest, name + "_weekly", sheet_rows)
    sheet(dest, name + "_lookback", tests)
    return dict(start=utc(start), end=utc(end), venues=out)


def price_path(series, start, days):
    end = start + DAY * days
    rows = {k: [r for r in series[k]["ohlc"] if start <= r[0] < end]
            for k in ["n_sc", "n_fc", "n_mc"]}
    for x in rows.values():
        if [r[0] for r in x] != list(range(start, end, DAY // 6)):
            raise ValueError("gap in proxy prices")
    s, f, m = rows.values()
    s0, f0, s1, f1 = [positive(x) for x in (s[0][1], f[0][1], s[-1][4], f[-1][4])]
    # Enter just after the boundary settlement. Do not claim the first payment.
    credits = [D(rate)*positive(mark) for t, rate, mark in series["rates"]["data"]
               if start + 60000 <= t < end]
    if not credits:
        raise ValueError("no funding observations")
    funding = sum(credits) * BP / s0
    convergence = (f0 - s0 - (f1 - s1)) * BP / s0
    fees = ((s0+s1)*10 + (f0+f1)*5) / s0
    peak = max(positive(row[2]) for row in m)
    case = STRESS[1]
    # Zero spot credit; observed high plus fixed stress costs, not a fill claim.
    need = max(D(0), (peak * (1 + case.close + case.mm*case.multiple)
                      - f0*(1-case.debit)) / case.cash_factor)
    return dict(spot_entry=s0, perp_entry=f0, spot_exit=s1, perp_exit=f1, events=len(credits),
                funding_bp=funding, basis_pnl_bp=convergence, fee_bp=fees,
                net_bp=funding+convergence-fees, peak_mark=peak, need_cash_over_spot=need/s0)


def paths(dest):
    period = read(DATA / "panel/period.json")
    out, raw = {}, []
    for days in (7, 28, 84):
        subset = []
        for p in sorted((DATA / "paths").glob("*.json.gz")):
            data = read(p)
            for t in range(period["start"], period["end"], days*DAY):
                row = dict(coin=p.name.split(".")[0], days=days, start=utc(t), **price_path(data, t, days))
                subset.append(row)
                raw.append(row)
        if len(subset) != 25 * (84 // days):
            raise ValueError("paths incomplete")
        net = [x["net_bp"] for x in subset]
        extreme = max(subset, key=lambda x: x["need_cash_over_spot"])
        out[days] = dict(net=summary(net), minus_10=sum(x > 10 for x in net),
                         minus_30=sum(x > 30 for x in net), funding=median(x["funding_bp"] for x in subset),
                         basis=median(x["basis_pnl_bp"] for x in subset), peak=extreme)
    sheet(dest, "binance_hold", raw)
    return out

def liquidity(dest, samples, prefix):
    rows, overview = [], {}
    specs = {v: read(DATA / "catalog" / (v + ".json.gz"))["pairs"] for v in VENUES}
    for v, c, books in samples:
        for amount in (50, 200, 500, 2000):
            ok, verified, flags = [], [], Counter()
            for pair in books:
                try:
                    if "error" in pair:
                        raise ValueError(pair["error"])
                    r = price(pair, specs[v][c], amount)
                    ok.append(r)
                    if not r["flags"]:
                        verified.append(r)
                    flags.update(r["flags"])
                except (ValueError, KeyError) as exc:
                    flags.update([str(exc)])
            def med(key):
                x = [r[key] for r in ok if r[key] is not None]
                return median(x) if x else None
            summary_row = dict(venue=v, coin=c, target=amount, n=len(books), priced=len(ok),
                               clear=len(verified), median_used=med("used"), basis_bp=med("entry_basis_bp"),
                               median_bp=med("cost_bp"), p95_bp=pct([r["cost_bp"] for r in ok], .95),
                               impact_bp=med("impact_bp"), stress_bp=med("stress_bp"),
                               no_stress=sum(r["stress_bp"] is None for r in ok),
                               depth_x=med("depth_x"), flags=str(dict(flags)))
            rows.append(summary_row)
            overview.setdefault(amount, []).append(summary_row)
    sheet(dest, prefix + "_depth", rows)
    return overview


def tape(dest, required):
    batches = [read(p) for p in sorted((DATA / "tape").glob("r*.json.gz"))]
    if len(batches) < required:
        raise ValueError("capture pending")
    for batch in batches:
        if len(batch) != 24 or {(r["venue"], r["coin"]) for r in batch} != {
                (v, c) for v in VENUES for c in BASKET}:
            raise ValueError("unmatched snapshot")
    depth = liquidity(dest, [(v, c, [x for rows in batches for x in rows
                                      if x["coin"] == c and x["venue"] == v])
                             for v in VENUES for c in BASKET], "core")
    return dict(rounds=len(batches), start=utc(batches[0][0]["read_ms"]),
                end=utc(batches[-1][-1]["read_ms"]), depth=depth)


def tail_study(dest):
    from .tail import selected, WEEK, HOUR
    start = read(DATA / "wide/period.json")["start"]
    cells, samples = [], []
    for v in VENUES:
        records = {r["coin"]: r["rates"] for r in read(DATA / "wide" / (v + ".json.gz")) if "rates" in r}
        for c, idx in selected(v).items():
            r = read(DATA / "tail" / (v + "-" + c + ".json.gz"))
            if idx != r["weeks"] or len(r["books"]) != 4:
                raise ValueError("tail sampling pending")
            samples.append((v, c, r["books"]))
            for j in idx:
                if j == 4:
                    continue
                following = r["forward"][str(j)]
                if "error" in following:
                    raise ValueError((v, c, following["error"]))
                s, f, m = [following[k]["ohlc"] for k in ("sc", "fc", "mc")]
                t = start + j * WEEK
                for bars in (s, f, m):
                    if [x[0] for x in bars] != list(range(t, t+WEEK, HOUR)):
                        raise ValueError("missing hour")
                s0, s1, f0, f1 = map(positive, (s[0][1], s[-1][4], f[0][1], f[-1][4]))
                receipts = [(ts, D(y)) for ts, y in records[c] if t+60000 <= ts < t+WEEK]
                if not receipts or any(min(ts % HOUR, HOUR - ts % HOUR) > 60000 for ts, _ in receipts):
                    raise ValueError((v, c, "unmatched settlement"))
                funding = sum(y * positive(m[(ts-t+60000)//HOUR - 1][4])
                              for ts, y in receipts) / s0 * BP
                basis = (f0 - s0 - f1 + s1) / s0 * BP
                fees = ((s0+s1)*FEES[v].spot_taker + (f0+f1)*FEES[v].perp_taker) / s0
                cells.append(dict(venue=v, coin=c, week=j+1, funding_bp=funding, basis_bp=basis,
                                  fees_bp=fees, net_bp=funding+basis-fees,
                                  peak_mark_ratio=max(positive(x[2]) for x in m) / f0))
    sheet(dest, "tail_forward", cells)
    dep = liquidity(dest, samples, "tail")
    return dict(net=summary([x["net_bp"] for x in cells]), above_10=sum(x["net_bp"] > 10 for x in cells),
                above_30=sum(x["net_bp"] > 30 for x in cells), rows=cells, depth=dep,
                peak=max(cells, key=lambda x: x["peak_mark_ratio"]))


def collateral(dest):
    rows, compact, counts = [], [], {}
    for v in VENUES[:2]:
        raw = read(DATA / "panel" / (v + "-tiers.json.gz"))
        tier_map = tables(v, raw["result"])
        first = read(DATA / "catalog" / (v + "-margin.json.gz"))
        specs = read(DATA / "catalog" / (v + ".json.gz"))["pairs"]
        counts[v] = dict(utc=utc(raw["meta"]["end"]), records=len(tier_map),
                         positive=sum(credit(1, b, True) > 0 for b in tier_map.values()))
        for c, bands in tier_map.items():
            for i, (lo, hi, r) in enumerate(bands):
                rows.append(dict(venue=v, coin=c, tier=i+1, min_coin=lo, max_coin=hi, ratio=r,
                                 haircut=1-r, asof=counts[v]["utc"], eligibility="UNVERIFIED"))
        for c in BASKET:
            b = tier_map.get(c, [])
            mm = first[c]["mm"]
            compact.append(dict(venue=v, coin=c, scale=specs[c]["perp"]["scale"],
                                mm=maintenance(v, D(".01"), D(10), specs[c], mm),
                                first_max=mm[0]["maxSz" if v == "OKX" else "riskLimitValue"],
                                weight=b[0][2] if b else None, upper=b[0][1] if b else None,
                                second=b[1][2] if len(b)>1 else None,
                                upper2=b[1][1] if len(b)>1 else None))
    sheet(dest, "collateral_bands", rows)
    sheet(dest, "margin_examples", compact)
    return dict(counts=counts, examples=compact)


def incident(dest):
    rows, out = [], {}
    for p in sorted((DATA / "catalog").glob("event-*.json.gz")):
        c = p.name.split(".")[0].split("-")[1]
        r = read(p)
        spot = r["n_sc"]["ohlc"]
        if len(spot) != 120:
            raise ValueError("incomplete incident")
        low = min(spot, key=lambda x: D(x[3]))
        values = dict(spot_low=low[3], time=utc(low[0]), end=spot[-1][4])
        if c != "USDE":
            m, f = r["n_mc"]["ohlc"], r["n_fc"]["ohlc"]
            if not ([i[0] for i in spot] == [i[0] for i in m] == [i[0] for i in f]):
                raise ValueError("incident clock")
            gaps = [BP * (positive(y[4])/positive(x[4])-1) for x, y in zip(spot, m)]
            values.update(mark_low=min(positive(i[3]) for i in m),
                          last_low=min(positive(i[3]) for i in f), gap_bp=max(gaps,key=abs),
                          rebound=max(positive(m[i+5][4])/positive(x[4])-1 for i,x in enumerate(m[:-5])))
        for i, x in enumerate(spot):
            rows.append(dict(coin=c, utc=utc(x[0]), spot_low=x[3], spot_close=x[4],
                             mark_close=m[i][4] if c != "USDE" else None,
                             last_close=f[i][4] if c != "USDE" else None))
        out[c] = values
    sheet(dest, "incident_minutes", rows)
    return out


def capital(dest):
    rows = []
    for sh in STRESS:
        for cash in (D(50), D(100), D(150), D(300)):
            x = stress(1, 100, 100, 100, cash, sh)
            rows.append(dict(cash=cash, **x, distance=distance(D(1), D(100), D(100), cash, sh)))
    sheet(dest, "stress", rows)
    return rows


def rebuild(dest, rounds=24):
    dest = Path(dest)
    dest.mkdir(exist_ok=True, parents=True)
    result = dict(panel=study(False, dest), wide=study(True, dest), paths=paths(dest),
                  tiers=collateral(dest), event=incident(dest), stress=capital(dest),
                  tape=tape(dest, rounds), tail=tail_study(dest))
    save(dest / "results.json", result)
    return result


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("dest", nargs="?", default="output/rebuild")
    p.add_argument("--rounds", type=int, default=24)
    a = p.parse_args()
    report = rebuild(a.dest, a.rounds)
    print("Rebuilt:", a.dest, "rounds:", report["tape"]["rounds"], "tail:", report["tail"]["net"])
