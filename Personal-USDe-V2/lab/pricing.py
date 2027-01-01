"""Exact-decimal book walking, round-trip costs and hurdle tests."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal as D, ROUND_FLOOR
from math import lcm

BP = D(10000)
ZERO = D(0)
ONE = D(1)


def num(x):
    v = D(str(x))
    if not v.is_finite():
        raise ValueError("non-finite value")
    return v


def positive(x):
    v = num(x)
    if v <= 0:
        raise ValueError("non-positive amount or price")
    return v


def fraction(x):
    x = num(x)
    if not ZERO <= x <= ONE:
        raise ValueError("invalid fraction")
    return x


@dataclass(frozen=True)
class Fees:
    spot_maker: D
    spot_taker: D
    perp_maker: D
    perp_taker: D

    def __post_init__(self):
        for f in vars(self).values():
            if not ZERO <= num(f) <= 1000:
                raise ValueError("invalid fee assumption")

    @property
    def taker_floor(self):
        return 2 * (self.spot_taker + self.perp_taker)


# Scenario inputs in bp. Never assumed to be account-authorized rates.
FEES = {"OKX": Fees(D(8), D(10), D(2), D(5)), "Bybit": Fees(D(10), D(10), D(2), D("5.5")),
        "Binance": Fees(D(10), D(10), D(2), D(5))}


def grid(a, b):
    a, b = positive(a), positive(b)
    m = 10 ** max(0, -a.as_tuple().exponent, -b.as_tuple().exponent)
    return D(lcm(int(a * m), int(b * m))) / m


def floor_step(x, step):
    step = positive(step)
    return (num(x) / step).to_integral_value(rounding=ROUND_FLOOR) * step


def book(raw, leg):
    sides = []
    scale, tick = positive(leg["scale"]), positive(leg["tick"])
    for key in ("b", "a"):
        levels = [(positive(x), positive(y) * scale) for x, y in raw[key]]
        if not levels or any(p % tick for p, _ in levels):
            raise ValueError("missing book or off-tick level")
        if any((a <= b if key == "b" else a >= b)
               for (a, _), (b, _) in zip(levels, levels[1:])):
            raise ValueError("out of order or duplicate price")
        sides.append(levels)
    if sides[0][0][0] >= sides[1][0][0]:
        raise ValueError("crossed book")
    return sides


def sweep(levels, q, retain=ONE, limit=None, buy=True):
    """Partial IOC: (filled base units, quote value). Never extrapolate depth."""
    q, retain = positive(q), fraction(retain)
    done = value = ZERO
    for p, size in levels:
        p, size = positive(p), positive(size)
        if limit is not None and (p > limit if buy else p < limit):
            break
        fill = min(q - done, size * retain)
        done += fill
        value += fill * p
        if done == q:
            break
    return done, value


def vwap(levels, q, retain=ONE):
    amount, value = sweep(levels, q, retain)
    if amount != q:
        raise ValueError("insufficient visible depth")
    return value / amount


def mid(sides):
    return (sides[0][0][0] + sides[1][0][0]) / 2


def time_flags(pair, at, age=2000, skew=750):
    flags, times = [], []
    for side in ("spot", "perp"):
        r = pair[side]
        m = r["meta"]
        if m["end"] < m["start"] or m["end"] - m["start"] > age:
            flags.append("SLOW_FEED")
        if r["ts"] is None:
            flags.append("NO_EXCHANGE_TIME")
        t = r["ts"] if r["ts"] is not None else m["end"]
        if t > at + 100 or at - t > age:
            flags.append("STALE_OR_CLOCK")
        times.append(t)
    if abs(times[0] - times[1]) > skew:
        flags.append("SKEW")
    return sorted(set(flags))


def price(pair, spec, budget, fees=None, retain=D("0.2"), at=None):
    """Budget is target pre-fee spot principal, rounded down to both grids."""
    fees = fees or FEES[pair["venue"]]
    flags = time_flags(pair, pair["read_ms"] if at is None else at)
    s, p = (book(pair[k], spec[k]) for k in ("spot", "perp"))
    sm, pm = mid(s), mid(p)
    step = grid(spec["spot"]["step"], spec["perp"]["step"])
    # Determine the affordable quantity from asks including multi-level impact.
    left, amount = positive(budget), ZERO
    for px, avail in s[1]:
        take = min(avail, left / px)
        amount += take
        left -= take * px
        if left <= 0:
            break
    if left > D("1e-12") and left >= step * s[1][-1][0]:
        raise ValueError("spot book cannot size requested budget")
    q = floor_step(amount, step)
    for k, sides in (("spot", s), ("perp", p)):
        leg = spec[k]
        if q <= 0 or q < positive(leg["minimum"]) or q * sides[0][0][0] < num(leg["notional"]):
            raise ValueError("below lot or notional minimum")
    levels = (s[1], p[0], s[0], p[1])
    depth = min(sum(z for x, z in side if abs(x / m - 1) <= D("0.002"))
                for side, m in zip(levels, (sm, pm, sm, pm))) / q
    spread = BP * sum((a[0][0] - b[0][0]) / m for (b, a), m in ((s, sm), (p, pm)))
    if depth < 10:
        flags.append("SHALLOW")
    if spread > 8:
        flags.append("WIDE")
    a, b, x, y = [vwap(l, q) for l in levels]
    costs = ((a + x) * fees.spot_taker + (b + y) * fees.perp_taker) / a
    cross = BP * ((a - x) + (y - b)) / a
    basis = BP * (b - a) / a
    impact = BP * ((a - s[1][0][0]) + (s[0][0][0] - x) +
                   (p[0][0][0] - b) + (y - p[1][0][0])) / a
    if abs(pm / sm - 1) > D(".02"):
        flags.append("BASIS_DISLOCATION")
    try:
        sa, sb, sx, sy = [vwap(l, q, retain) for l in levels]
        stressed = (BP * (sa - sx + sy - sb) + (sa + sx) * fees.spot_taker +
                    (sb + sy) * fees.perp_taker) / a
        if stressed > costs + cross + 15:
            flags.append("DEPTH_SHOCK")
    except ValueError:
        stressed = None
        flags.append("NO_STRESSED_EXIT")
    return dict(q=q, step=step, used=a * q, spot_buy=a, perp_sell=b, spot_sell=x, perp_buy=y,
                entry_basis_bp=basis, exit_basis_bp=BP * (y - x) / a,
                spread_bp=spread, depth_x=depth, impact_bp=max(ZERO, impact),
                fee_bp=costs, cross_bp=cross, cost_bp=costs + cross,
                stress_bp=stressed, flags=sorted(set(flags)))


def hurdle(row, funding_bp, exit_basis_move_bp=ZERO, carry_bp=D(3), reserve_bp=D(5)):
    """Future change of *mid* basis. Unchanged basis is the default.
    Compare one complete round trip; a positive basis alone is not realized PnL.
    """
    if row["stress_bp"] is None:
        return None
    stress = max(row["stress_bp"], row["cost_bp"])
    if num(carry_bp) < 0 or num(reserve_bp) < 0:
        raise ValueError("negative reserve")
    return num(funding_bp) - num(exit_basis_move_bp) - stress - carry_bp - reserve_bp


def rotate(keep_gross, new_gross, old_exit_now, new_entry, new_exit_later,
           old_exit_later, hysteresis=D(8)):
    """All values in bp of the same budget, for equal forward horizons."""
    costs = [num(x) for x in (old_exit_now, new_entry, new_exit_later, old_exit_later, hysteresis)]
    if min(costs) < 0:
        raise ValueError("invalid rotation cost")
    return (num(new_gross) - sum(costs[:3]) - (num(keep_gross) - costs[3])) > costs[4]
