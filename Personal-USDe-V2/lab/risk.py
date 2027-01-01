"""Stress bounds for segregated research buckets, NOT an exchange liquidation engine."""
from dataclasses import dataclass
from decimal import Decimal as D

from .pricing import ZERO, ONE, positive, fraction, num, floor_step


def tables(v, raw):
    out = {}
    if v == "OKX":
        fields = ("ccy", "details", "minAmt", "maxAmt", "discountRate")
    elif v == "Bybit":
        raw = raw["list"]
        fields = ("currency", "collateralRatioList", "minQty", "maxQty", "collateralRatio")
    else:
        return out
    code, detail, low, high, ratio = fields
    for row in raw:
        bands = []
        for r in row[detail]:
            bands.append((num(r[low]), num(r[high]) if r[high] != "" else None, fraction(r[ratio])))
        if row[code] in out:
            raise ValueError("ambiguous collateral")
        out[row[code]] = bands
    return out


def credit(q, tiers, authorized=False):
    """Progressive tiers in base units. Missing, disabled and excess have zero credit."""
    q = positive(q)
    if not authorized:
        return ZERO
    amount = previous = ZERO
    for i, (low, high, rate) in enumerate(tiers):
        if low != previous or (high is not None and high <= low) or (
                high is None and i != len(tiers) - 1):
            raise ValueError("broken collateral schedule")
        amount += max(ZERO, min(q, q if high is None else high) - low) * fraction(rate)
        previous = high
    return amount


def maintenance(v, q, mark, spec, rows):
    """Conservative full-tier proxy. Ignore Bybit deduction. No private brackets guessed."""
    q, mark = positive(q), positive(mark)
    if v == "OKX":
        exposure = q / positive(spec["perp"]["scale"])
        cap, rate = "maxSz", "mmr"
    elif v == "Bybit":
        exposure = q * mark
        cap, rate = "riskLimitValue", "maintenanceMargin"
    else:
        return None
    prev = worst = ZERO
    for r in sorted(rows, key=lambda x: positive(x[cap])):
        upper = positive(r[cap])
        if upper <= prev or (v == "OKX" and num(r["minSz"]) != prev):
            raise ValueError("broken maintenance schedule")
        worst = max(worst, positive(r[rate]))
        if worst >= 1:
            raise ValueError("invalid maintenance rate")
        if exposure <= upper:
            return worst
        prev = upper
    return None


@dataclass(frozen=True)
class Shock:
    name: str
    spot_factor: D
    mark_factor: D
    collateral: D = ZERO
    cash_factor: D = D(".97")
    mm: D = D(".03")
    multiple: D = D("2")
    close: D = D(".015")
    debit: D = D(".01")

    def __post_init__(self):
        positive(self.spot_factor)
        positive(self.mark_factor)
        if self.multiple < 1 or not positive(self.mm) < 1 or not positive(self.cash_factor) <= 1:
            raise ValueError("invalid stress inputs")
        for v in (self.collateral, self.close, self.debit):
            fraction(v)


STRESS = (
    Shock("wick_50", D("1.5"), D("1.575")),
    Shock("wick_100", D(2), D("2.2")),
    Shock("perp_only", ONE, D("2.2")),
    Shock("tail_200", D(3), D("3.6"), mm=D(".05")),
    Shock("crash", D(".3"), D(".6")),
)


def stress(q, spot, entry, mark, cash, shock, debt=ZERO):
    """cash is free quote collateral AFTER buying spot, net of entry fees.
    debt is other fixed liabilities. No implicit transfer of profits.
    """
    q, spot, entry, mark = map(positive, (q, spot, entry, mark))
    cash, debt = num(cash), num(debt)
    if min(cash, debt) < 0:
        raise ValueError("negative collateral or liabilities")
    s, m = spot * shock.spot_factor, mark * shock.mark_factor
    loss = q * (m - entry)
    collateral = q * s * shock.collateral
    margin = q * m * shock.mm
    reserve = q * (m * shock.close + entry * shock.debit) + debt
    equity = cash * shock.cash_factor + collateral - loss - reserve
    need = max(ZERO, (loss + reserve + shock.multiple * margin - collateral) / shock.cash_factor)
    return dict(name=shock.name, marked=m, spot=s, loss=loss, collateral=collateral,
                equity=equity, mm=margin, coverage=equity / margin,
                headroom=equity - shock.multiple * margin, cash_required=need,
                survive=equity > shock.multiple * margin)


def distance(q, entry, current, cash, shock, debt=ZERO):
    """Distance to model buffer boundary at ZERO spot credit, fixed tier; not liquidation price."""
    q, entry, current = map(positive, (q, entry, current))
    if min(num(cash), num(debt)) < 0:
        raise ValueError("negative value")
    bound = (cash * shock.cash_factor - debt + q * entry * (1 - shock.debit)) / (
        q * (1 + shock.close + shock.multiple * shock.mm))
    return bound / current - 1


def size_cap(equity, spot, entry, mark, step, depth_base, shock=STRESS[1],
             concentration=D(".15"), cash_reserve=D(".1"), entry_fee=D(".002")):
    equity, spot, depth_base = positive(equity), positive(spot), num(depth_base)
    if depth_base < 0 or shock.collateral != 0:
        raise ValueError("size only with zero alt collateral credit")
    need = stress(ONE, spot, entry, mark, ZERO, shock)["cash_required"]
    unit_cost = spot * (ONE + fraction(entry_fee)) + need
    raw = min(equity * (1 - fraction(cash_reserve)) / unit_cost,
              equity * fraction(concentration) / spot, depth_base / 10)
    return floor_step(raw, step)


def joint_cash(legs, free_cash, debt=ZERO):
    """Worst simultaneous deficits. No reuse of cash or gains from other buckets."""
    if not legs or min(num(free_cash), num(debt)) < 0:
        raise ValueError("invalid basket")
    need = sum(max(positive_or_zero(x["cash_required"]) for x in scenarios) for scenarios in legs)
    return dict(need=need + debt, surplus=free_cash - debt - need, pass_joint=free_cash > need + debt)


def positive_or_zero(x):
    if num(x) < 0:
        raise ValueError("negative requirement")
    return num(x)


def inverse(face, entry, mark, deposit, debit_coin=ZERO, mm=D(".02")):
    """USD-face inverse short; coin collateral IS the long leg. No duplicate spot."""
    face, entry, mark, deposit = map(positive, (face, entry, mark, deposit))
    pnl_coin = face * (ONE / mark - ONE / entry)
    equity_coin = deposit + pnl_coin - positive_or_zero(debit_coin)
    return dict(pnl_coin=pnl_coin, equity_usd=equity_coin * mark, delta=deposit - face / entry - debit_coin,
                headroom_coin=equity_coin - face / mark * fraction(mm))
