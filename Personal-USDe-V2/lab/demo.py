"""Deterministic replay with explicit synthetic maker fills; no order placement."""
from decimal import Decimal as D

from .paper import Paper, slices, veto
from .pricing import FEES


async def demo():
    out = {}
    p = Paper(D(".1"))
    warning = await veto(dict(coin="DEMO", venue="OKX", at=1, expires=5000,
                              flags=["DELISTING"], evidence="synthetic bulletin"), "OKX", "DEMO", 5)
    p.quote(5, 1, 100, 100, 101, True, [warning])
    out["veto"] = p.result()
    p = Paper(D(".1"))
    chunks = slices(D("2"), D(".1"), D(".2"), D("40"), D(100), D(100))
    for j, q in enumerate(chunks):
        t = 1000 * j
        p.quote(t, q, 100, 100, 101, True)
        for i, z in enumerate((D(".4"), D(".6"))):
            p.maker_fill(t+10+i*50, p.seq+1, f"open-{j}-{i}", z)
            p.hedge(t+20+i*50, [(D("100.1"), 3)], D("100.1"), t+15+i*50)
    p.settle(28800000, 100, ".0001", "F1")
    p.settle(57600000, 101, "-.0002", "F2")
    for j, q in enumerate(chunks):
        t = 57601000 + j*1000
        p.quote(t, q, 101, 100, 101, False)
        p.maker_fill(t+10, p.seq+1, f"close-{j}", q)
        p.hedge(t+30, [(D("101.05"), 3)], D("101.05"), t+20)
    out["roundtrip"] = p.result()

    def start():
        p = Paper(D(".1"), FEES["Bybit"])
        p.quote(0, 1, 100, 100, 101, True)
        p.maker_fill(10, 1, "A", 1)
        return p

    p = start()
    p.hedge(35, [(100, ".4"), (95, 5)], D(100), 32)
    p.snapshot(50, 1, 1, D(".4"), True)
    p.reduce_mismatch(55, [(99, 3)], D(100), 54, D(".1"))
    out["vacuum"] = p.result()
    p = start()
    p.tick(260)
    out["timeout"] = p.result()
    p = start()
    p.hedge(30, [(100, 1)], D(100), 29)
    p.snapshot(500, 2, 1, D(".4"), True, "ADL")
    p.reduce_mismatch(510, [(D("99.99"), 1)], D(100), 505, D(".1"))
    out["adl"] = p.result()
    p = start()
    p.maker_fill(15, 1, "A", 1)
    p.hedge(18, [(100, 1)], D(100), 16)
    p.maker_fill(50, 3, "unexpected", 1)
    out["gap"] = p.result()
    p = Paper(D(".01"))
    p.quote(0, 1, 100, 100, 101, True)
    p.tick(1500)
    p.maker_fill(1502, 1, "cancel-race", ".5")
    p.hedge(1510, [(100, 1)], D(100), 1508)
    p.cancel_ack(1515)
    out["cancel_race"] = p.result()
    return out
