"""Deterministic paper execution. Virtual timestamps, no exchange side effects."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal as D, InvalidOperation

from .pricing import BP, FEES, ONE, ZERO, Fees, floor_step, num, positive, sweep


@dataclass(frozen=True)
class Review:
    venue: str
    coin: str
    at: int
    expires: int
    flags: tuple[str, ...]
    evidence: str


async def veto(raw, venue, coin, at):
    """Consume a local, expiring analyst/AI risk note. Can only block new exposure."""
    await asyncio.sleep(0)
    try:
        if not isinstance(raw, dict) or not isinstance(raw.get("flags"), list):
            return "REVIEW_MISSING"
        note = Review(**{**raw, "flags": tuple(raw["flags"])})
        if (note.venue, note.coin) != (venue, coin):
            return "REVIEW_SCOPE"
        if (type(note.at) is not int or type(note.expires) is not int
                or not note.at <= at < note.expires <= note.at + 900000):
            return "REVIEW_EXPIRED"
        if not isinstance(note.evidence, str) or not note.evidence.strip():
            return "NO_EVIDENCE"
        return "VETO" if note.flags else None
    except (TypeError, ValueError):
        return "INVALID_REVIEW"


def slices(total, step, minimum, depth, price, cash_limit, max_fraction=D(".05")):
    """Bound each child by visible opposite depth, price and unhedged budget."""
    total, step, minimum, depth, price, cash_limit = map(
        positive, (total, step, minimum, depth, price, cash_limit))
    if total % step or not ZERO < max_fraction <= ONE:
        raise ValueError("invalid child order grid")
    cap = floor_step(min(depth * max_fraction, cash_limit / price), step)
    lo = -floor_step(-minimum, step)
    if cap < lo:
        raise ValueError("no admissible child")
    n = int((total / cap).to_integral_value(rounding="ROUND_CEILING"))
    if n > 10000 or total < n * lo:
        raise ValueError("cannot split without dust")
    base = floor_step(total / n, step)
    large = int((total - n * base) / step)
    return [base + step] * large + [base] * (n - large)


def validated_levels(levels, buy):
    # The simulator also accepts injected books, separate from market adapters.
    out = []
    for px, quantity in levels:
        px, quantity = positive(px), positive(quantity)
        if out and (px <= out[-1][0] if buy else px >= out[-1][0]):
            raise ValueError("unordered execution prices")
        out.append((px, quantity))
    return out


@dataclass
class Paper:
    step: D
    fees: Fees = FEES["OKX"]
    min_hedge: D = ZERO
    min_quote: D = ZERO
    leg_ms: int = 250
    ttl_ms: int = 1500
    cap_bp: D = D(8)
    spot: D = ZERO
    short: D = ZERO
    # Cash tracks spot flows, synthetic short sale proceeds and buybacks, not margin.
    flows: D = ZERO
    funding: D = ZERO
    paid: D = ZERO
    state: str = "FLAT"
    halted: bool = False
    ts: int = 0
    seq: int = 0
    maker: dict | None = None
    pending_since: int | None = None
    seen: dict = field(default_factory=dict)
    journal: list = field(default_factory=list)
    reconciled: bool = True
    pnl_known: bool = True
    confirmed: bool = False

    def __post_init__(self):
        positive(self.step)
        if min(self.min_hedge, self.min_quote, self.spot, self.short) < 0 or not (
                0 < self.cap_bp <= 100 and 0 < self.leg_ms <= self.ttl_ms):
            raise ValueError("invalid limits")

    @property
    def delta(self):
        return self.spot - self.short

    def record(self, t, event, **detail):
        self.ts = max(t, self.ts)
        self.journal.append(dict(ms=t, kind=event, state=self.state, spot=self.spot,
                                 short=self.short, delta=self.delta, **detail))

    def stop(self, t, reason, uncertain=False):
        self.halted = True
        self.confirmed = False
        self.reconciled &= not uncertain
        self.state = "RECONCILE" if not self.reconciled else "HALTED"
        if self.maker:
            self.maker["cancel"] = True
        self.record(t, "STOP", reason=reason)

    def quote(self, t, qty, px, best_bid, best_ask, opening, blockers=()):
        qty, px, best_bid, best_ask = map(positive, (qty, px, best_bid, best_ask))
        if t < self.ts or self.halted or self.maker or self.delta or not self.reconciled:
            raise ValueError("paper state locked")
        if opening and blockers:
            self.record(t, "BLOCK", blockers=list(blockers))
            return False
        if not opening and qty > min(self.spot, self.short):
            raise ValueError("close exceeds inventory")
        if (qty % self.step or best_bid >= best_ask or
                (px >= best_ask if opening else px <= best_bid)):
            raise ValueError("invalid lot or would cross")
        self.maker = dict(left=qty, px=px, opening=opening, start=t, cancel=False)
        self.state = "MAKER"
        self.record(t, "POST_ONLY", qty=qty, px=px, opening=opening)
        return True

    def tick(self, t):
        if t < self.ts:
            return self.stop(t, "CLOCK", True)
        self.ts = t
        if self.pending_since is not None and t - self.pending_since >= self.leg_ms:
            return self.stop(t, "LEG_TIMEOUT", True)
        if self.maker and t - self.maker["start"] >= self.ttl_ms and not self.maker["cancel"]:
            self.maker["cancel"] = True
            self.state = "CANCEL_PENDING"
            self.record(t, "CANCEL_REQUEST")

    def maker_fill(self, t, seq, fill_id, qty, fee_base=ZERO):
        # An exchange fill can arrive during cancel. Only a duplicate with identical
        # economics is idempotent. A sequence gap requires an authoritative snapshot.
        qty, fee_base = positive(qty), num(fee_base)
        if fill_id in self.seen:
            if self.seen[fill_id] != (seq, qty, fee_base):
                self.stop(t, "FILL_CONFLICT", True)
            return
        m = self.maker
        if not m or t < self.ts or seq != self.seq + 1 or not fill_id:
            return self.stop(t, "FILL_GAP", True)
        if (qty > m["left"] or not ZERO <= fee_base < qty or
                (not m["opening"] and qty + fee_base > self.spot)):
            return self.stop(t, "BAD_FILL", True)
        self.confirmed = False
        self.seen[fill_id] = (seq, qty, fee_base)
        self.seq = seq
        side = 1 if m["opening"] else -1
        fee = ZERO if fee_base else qty * m["px"] * self.fees.spot_maker / BP
        self.spot += side * qty - fee_base
        self.flows -= side * qty * m["px"] + fee
        self.paid += fee + fee_base * m["px"]
        m["left"] -= qty
        if m["left"] == 0:
            self.maker = None
        if self.delta and self.pending_since is None:
            self.pending_since = t
        if not self.halted:
            self.state = "HEDGE_DUE"
        self.record(t, "MAKER_FILL", fill_id=fill_id, qty=qty, fee_base=fee_base)

    def cancel_ack(self, t):
        if t < self.ts or not self.maker or not self.maker["cancel"]:
            return self.stop(t, "CANCEL_AMBIGUOUS", True)
        self.maker = None
        if not self.halted:
            self.state = "HEDGE_DUE" if self.delta else ("PAIRED" if self.spot else "FLAT")
        self.record(t, "CANCEL_ACK")

    def hedge(self, t, levels, reference, book_ms):
        self.tick(t)
        if self.halted or not self.reconciled or not self.delta:
            return
        if not 0 <= t - book_ms <= self.leg_ms:
            return self.stop(t, "STALE_HEDGE")
        buy = self.delta < 0
        qty = floor_step(abs(self.delta), self.step)
        limit = positive(reference) * (1 + (1 if buy else -1) * self.cap_bp / BP)
        if not qty or qty < self.min_hedge or qty * limit < self.min_quote:
            return self.stop(t, "DUST")
        try:
            levels = validated_levels(levels, buy)
        except (ValueError, InvalidOperation, TypeError):
            return self.stop(t, "INVALID_HEDGE_BOOK")
        filled, value = sweep(levels, qty, limit=limit, buy=buy)
        if filled % self.step:
            filled = floor_step(filled, self.step)
            if filled:
                filled, value = sweep(levels, filled, limit=limit, buy=buy)
            else:
                value = ZERO
        sign = -1 if buy else 1
        fee = value * self.fees.perp_taker / BP
        self.paid += fee
        self.flows += sign * value - fee
        self.short += sign * filled
        self.record(t, "CAPPED_IOC", buy=buy, requested=qty, filled=filled, limit=limit)
        if self.delta:
            return self.stop(t, "IOC_RESIDUAL")
        self.pending_since = None
        self.state = ("CANCEL_PENDING" if self.maker and self.maker["cancel"] else
                      "MAKER" if self.maker else "PAIRED" if self.spot else "FLAT")
        self.record(t, "NEUTRAL")

    def settle(self, t, mark, rate, receipt):
        mark, rate = positive(mark), num(rate)
        key = ("funding", receipt)
        if key in self.seen:
            if self.seen[key] != (t, mark, rate):
                self.stop(t, "FUNDING_CONFLICT", True)
            return
        if not receipt or t < self.ts or not self.reconciled or abs(rate) > 1:
            return self.stop(t, "FUNDING_UNCERTAIN", True)
        self.seen[key] = (t, mark, rate)
        self.funding += self.short * mark * rate
        self.record(t, "SETTLED", receipt=receipt, funding=self.funding)

    def snapshot(self, t, seq, spot, short, no_open, reason="RECON"):
        if (t < self.ts or seq < self.seq or min(num(spot), num(short)) < 0 or
                no_open is not True):
            return self.stop(t, "UNCONFIRMED", True)
        changed = self.spot != spot or self.short != short or self.seq != seq
        if changed or reason == "ADL" or not self.reconciled:
            self.pnl_known = False
        self.spot, self.short, self.seq = num(spot), num(short), seq
        self.maker, self.reconciled = None, True
        self.pending_since = None
        if changed or self.delta or self.halted or reason == "ADL":
            self.stop(t, reason)
            self.confirmed = True
        else:
            self.state = "PAIRED" if self.spot else "FLAT"
            self.record(t, "MATCH")

    def reduce_mismatch(self, t, levels, reference, book_ms, step, minimum=ZERO):
        """Only shrink the larger leg after confirmation. No re-opening after ADL."""
        if not self.halted or not self.reconciled or not self.confirmed or self.maker or not self.delta:
            raise ValueError("confirmed halted imbalance required")
        if t < self.ts or not 0 <= t - book_ms <= self.leg_ms:
            return self.stop(t, "NO_FRESH_EXIT")
        sell_spot = self.delta > 0
        limit = positive(reference) * (1 + (-1 if sell_spot else 1) * self.cap_bp / BP)
        qty = floor_step(abs(self.delta), step)
        if not qty or qty < minimum:
            return self.stop(t, "DUST")
        try:
            levels = validated_levels(levels, not sell_spot)
        except (ValueError, InvalidOperation, TypeError):
            return self.stop(t, "INVALID_EXIT_BOOK")
        filled, value = sweep(levels, qty, limit=limit, buy=not sell_spot)
        filled = floor_step(filled, step)
        if filled:
            _, value = sweep(levels, filled, limit=limit, buy=not sell_spot)
            rate = self.fees.spot_taker if sell_spot else self.fees.perp_taker
            fee = value * rate / BP
            self.paid += fee
            self.flows += (value if sell_spot else -value) - fee
            if sell_spot:
                self.spot -= filled
            else:
                self.short -= filled
        self.record(t, "REDUCE_ONLY_SIM", filled=filled, sell_spot=sell_spot)
        self.stop(t, "UNRESOLVED_DELTA" if self.delta else "MANUAL_RESET_REQUIRED")

    def result(self):
        net = (self.flows + self.funding if self.pnl_known and self.reconciled and
               not self.spot and not self.short and not self.maker else None)
        return dict(state=self.state, delta=self.delta, spot=self.spot, short=self.short, net=net,
                    funding=self.funding, fees=self.paid, journal=self.journal)
