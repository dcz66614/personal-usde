"""Asynchronous public-only screening. No signal can authorize an order."""
import asyncio
from dataclasses import replace
from decimal import Decimal as D
from .public import Client, DAY, VENUES, asset, now, utc
from .instruments import instruments
from .history import bins, complete, settled
from .pricing import FEES, book, hurdle, positive, num, price, mid
from .risk import STRESS, credit, maintenance, size_cap, stress, tables, distance
from .paper import veto


async def margin_tables(api, v, c):
    if v == "OKX":
        (r, m), (brackets, b) = await asyncio.gather(
            api.get("o_tier", ccy=c),
            api.get("o_mm", instType="SWAP", tdMode="cross", instFamily=c + "-USDT"))
        if not r or r[0]["ccy"] != c or any(x["instFamily"] != c + "-USDT" for x in brackets):
            raise ValueError("margin identifiers")
        restricted = r[0]["colRes"] != "0" or r[0]["collateralRestrict"] is not False
    elif v == "Bybit":
        (r, m), (res, b) = await asyncio.gather(
            api.get("b_tier", currency=c), api.get("b_mm", category="linear", symbol=c + "USDT"))
        brackets = res["list"]
        if any(x["symbol"] != c + "USDT" for x in brackets):
            raise ValueError("risk identifiers")
        restricted = None
    else:
        return [], [], None, []
    return tables(v, r).get(c, []), brackets, restricted, [m, b]


def assess(pair, spec, market, history, start, end, margin, budget, equity, review, at, fees=None):
    v = pair["venue"]
    costs = price(pair, spec, budget, fees, at=at)
    flags = list(costs["flags"])
    if review:
        flags.append(review)
    q = costs["q"]
    mark = positive(market["mark"])
    s = mid(book(pair["spot"], spec["spot"]))
    p = mid(book(pair["perp"], spec["perp"]))
    if not -100 <= at - market["ts"] <= 3000 or market["next"] <= at:
        flags.append("STALE_MARK_OR_FUNDING")
    if market.get("funding_ts") and not -100 <= at - market["funding_ts"] <= 60000:
        flags.append("STALE_RATE")
    if abs(mark / p - 1) > D(".005") or abs(mark / s - 1) > D(".02"):
        flags.append("MARK_GAP")
    if market.get("index") and abs(mark / positive(market["index"]) - 1) > D(".01"):
        flags.append("INDEX_GAP")
    if abs(num(market["rate"])) > D(".001"):
        flags.append("EXTREME_RATE_REVIEW")
    tiers, brackets, restricted, metas = margin
    if not tiers or restricted:
        flags.append("COLLATERAL_UNKNOWN_OR_RESTRICTED")
    if any(not 0 <= at - m["end"] <= 60000 for m in metas):
        flags.append("STALE_RULES")
    # No proof of account eligibility. Always stress to zero credit.
    exhibit = credit(q, tiers, True) / q if tiers else None
    available = positive(equity) * D(".90") - costs["used"] * D("1.002")
    if available < 0:
        flags.append("INSUFFICIENT_CAPITAL")
    scenarios = []
    caps = []
    for case in STRESS:
        mm = maintenance(v, q, mark * case.mark_factor, spec, brackets)
        if mm is None:
            flags.append("UNVERIFIED_MAINTENANCE")
        case = replace(case, mm=max(case.mm, mm or D(0)))
        outcome = stress(q, s, costs["perp_sell"], mark, max(D(0), available), case)
        outcome["venue_tier_proxy"] = mm
        outcome["distance"] = distance(q, costs["perp_sell"], mark, max(D(0), available), case)
        if not outcome["survive"]:
            flags.append("BUFFER_" + case.name.upper())
        scenarios.append(outcome)
        caps.append(size_cap(equity, costs["spot_buy"], costs["perp_sell"], mark,
                             costs["step"], q * costs["depth_x"], case))
    if q > min(caps):
        flags.append("SIZE_LIMIT")
    weekly = None
    if complete(history, start, end):
        weekly = bins(history, start, end, DAY * 7)
    else:
        flags.append("HISTORY_GAP")
    # Four trailing complete weeks: lower empirical quartile (nearest rank = minimum).
    edge = hurdle(costs, min(weekly)) if weekly else None
    if edge is None or edge <= 0:
        flags.append("NET_HURDLE")
    return dict(venue=v, coin=pair["coin"], utc=utc(at), mode="RESEARCH_ONLY",
                direction="BLOCK" if flags else "REVIEW_ONLY", flags=sorted(set(flags)),
                weekly_bp=weekly, edge_bp=edge, price=costs, mark=mark, display_rate=market["rate"],
                next_funding_utc=utc(market["next"]), public_weight=exhibit,
                credited_weight=0, quantity_ceiling=min(caps), stresses=scenarios,
                account="UNVERIFIED", orders_enabled=False)


async def scan(currencies, venues, budget, equity, notes=None, fee_override=None):
    api = Client()
    end = now() // DAY * DAY
    start = end - 28 * DAY
    notes = notes or {}

    async def one_venue(v):
        results = []
        try:
            catalog = await instruments(api, v)
        except Exception as exc:
            return [dict(venue=v, coin="*", direction="BLOCK", error=str(exc), flags=["CATALOG"])]
        for c in currencies:
            try:
                spec = catalog["pairs"].get(asset(c))
                if not spec:
                    raise ValueError("no exact active USDT spot/linear match")
                h, margins = await asyncio.gather(settled(api, v, c, start, end),
                                                  margin_tables(api, v, c))
                market, pair = await asyncio.gather(api.market(v, c), api.pair(v, c, 100))
                at = now()
                review = await veto(notes.get(v + ":" + c), v, c, at)
                result = assess(pair, spec, market, h["rates"], start, end, margins,
                                budget, equity, review, at, fee_override)
                result["inputs"] = dict(pair=pair, spec=spec, market=market,
                                        funding=h, margin=margins, catalog=catalog["meta"])
            except Exception as exc:
                result = dict(venue=v, coin=c, direction="BLOCK", flags=["DATA_ERROR"], error=str(exc))
            results.append(result)
        return results

    rows = await asyncio.gather(*(one_venue(v) for v in venues))
    return dict(finished=utc(now()), budget=budget, equity=equity, paper_only=True, live=False,
                broker_submission=False, fees=vars(fee_override) if fee_override else
                {v: vars(FEES[v]) for v in venues}, rows=sum(rows, []))


async def discover(limit=10):
    """All Bybit matched pairs. Displayed funding is for triage only."""
    api = Client()
    catalog = await instruments(api, "Bybit")
    data, m = await api.get("b_tick", category="linear")
    rows = []
    for x in data["list"]:
        c = x["symbol"].removesuffix("USDT")
        if c not in catalog["pairs"] or x["symbol"] != c + "USDT" or not x.get("fundingRate"):
            continue
        h = x.get("fundingIntervalHour")
        # No cross-frequency ranking without confirmed interval.
        if not h or not 0 < num(h) <= 24:
            continue
        rows.append(dict(coin=c, interval_h=h, screen_bp_day=num(x["fundingRate"]) * 240000 / num(h)))
    if not rows or not -100 <= now() - m["server"] < 10000:
        raise ValueError("unavailable current universe")
    rows.sort(key=lambda x: (-x["screen_bp_day"], x["coin"]))
    return dict(meta=m, matched=len(catalog["pairs"]), ranked=len(rows), rows=rows[:limit])
