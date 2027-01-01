"""Counterfactual execution sensitivity, never an entry signal or fill forecast."""
from decimal import Decimal as D

from .paper import Paper, slices
from .pricing import BP, FEES, ONE, ZERO, book, floor_step, fraction, positive, price
from .public import DATA, asset, read, utc, VENUES


def replay(v="OKX", c="SOL", budget=200, retained=D(".2"), child_budget=100,
           delay=35, move_bp=0, folder=DATA / "tape"):
    """Force maker fills at first/last displayed price, use each unit of L2 once.
    All times inside a snapshot are virtual, not estimates of exchange latency.
    """
    if v not in VENUES or not 0 <= delay <= 10000 or not 0 <= move_bp < 10000:
        raise ValueError("invalid scenario")
    budget, retained = positive(budget), fraction(retained)
    files = sorted(folder.glob("r*.json.gz"))
    if len(files) < 2:
        raise ValueError("need at least two observations")
    spec = read(DATA / "catalog" / (v+".json.gz"))["pairs"][asset(c)]
    def load(path):
        records = [x for x in read(path) if x["venue"] == v and x["coin"] == c]
        if len(records) != 1 or "error" in records[0]:
            raise ValueError("unavailable pair")
        return records[0]
    a, b = load(files[0]), load(files[-1])
    row = price(a, spec, budget)
    now, later = a["read_ms"], b["read_ms"]
    if later <= now:
        raise ValueError("reversed tape")
    flags = list(row["flags"])
    try:
        flags += price(b, spec, budget)["flags"]
    except ValueError:
        flags.append("EXIT_UNPRICED")
    fee = FEES[v]
    tick = positive(spec["perp"]["tick"])
    step = positive(spec["perp"]["step"])
    engine = Paper(step, fee, positive(spec["perp"]["minimum"]), D(spec["perp"]["notional"]))
    notes = dict(mode="FORCED_FILL_SENSITIVITY", signal=False, venue=v, coin=c,
                 begin=utc(now), end=utc(later), budget=budget, retained=retained,
                 delay_ms=delay, adverse_bp=move_bp, observed_flags=sorted(set(flags)),
                 target=row["q"], no_fill_pnl=0, funding_included=False)
    for opening, pair, start in [(True,a,0), (False,b,later-now)]:
        sb, sa = book(pair["spot"],spec["spot"])
        legs = book(pair["perp"],spec["perp"])[0 if opening else 1]
        ref = legs[0][0]
        factor = ONE + (-1 if opening else 1) * D(move_bp)/BP
        px = sb[0][0] if opening else sa[0][0]
        min_child = max(positive(spec[k]["minimum"]) for k in spec)
        min_child = max(min_child, D(spec["spot"]["notional"])/px, D(spec["perp"]["notional"])/ref)
        try:
            children = slices(row["q"], row["step"], min_child, row["depth_x"]*row["q"],
                              px, child_budget)
        except ValueError:
            engine.stop(start,"NO_CHILD")
            break
        depth = []
        for p, z in legs:
            adverse = floor_step(p*factor,tick) if opening else -floor_step(-p*factor,tick)
            remain = floor_step(z*fraction(retained),step)
            if remain:
                depth.append([adverse,remain])
        for j, qty in enumerate(children):
            t = start+j*(delay+15)
            if opening and t+delay+10 >= later-now:
                engine.stop(t,"WINDOW_OVERLAP")
                break
            engine.quote(t,qty,px,sb[0][0],sa[0][0],opening)
            engine.maker_fill(t+5,engine.seq+1,f"{opening}-{j}",qty)
            before = engine.short
            engine.hedge(t+5+delay,depth,ref,t+5)
            consumed = abs(before-engine.short)
            while consumed and depth:
                take = min(consumed,depth[0][1])
                consumed -= take
                depth[0][1] -= take
                if not depth[0][1]:
                    depth.pop(0)
            if engine.halted:
                break
        if engine.halted:
            break
    result = engine.result()
    if result["net"] is not None and engine.seq == 0:
        result["net"] = None
    notes["ledger"] = result
    return notes
