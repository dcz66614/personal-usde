"""Run with py -3 -m lab. Defaults to a completely offline demonstration."""
import argparse
import asyncio
import sys
from decimal import Decimal as D, InvalidOperation
from html import escape
from pathlib import Path
from .public import DATA, VENUES, asset, read, save
from .demo import demo
from .pricing import Fees, positive
from .risk import Shock, stress, distance
from .scan import discover, scan

OUT = DATA.parent / "output"


def fmt(x, digits=2):
    if x is None:
        return "—"
    return f"{D(str(x)):.{digits}f}"


def render(result, dest):
    hdr = ["场所", "币种", "结论", "币数", "实际本金", "四腿 bp", "压力 bp",
           "保守周净额 bp", "公开折算率", "拒绝原因或缺口"]
    rows = []
    for r in result["rows"]:
        p = r.get("price", {})
        rows.append([r["venue"], r["coin"], r["direction"], str(p.get("q", "—")),
                     fmt(p.get("used")), fmt(p.get("cost_bp")), fmt(p.get("stress_bp")),
                     fmt(r.get("edge_bp")), fmt(r.get("public_weight"), 4),
                     ", ".join(r["flags"]) + " " + r.get("error", "")])
    def row(cols, tag):
        return "<tr>" + "".join(f"<{tag}>" + escape(x) + f"</{tag}>" for x in cols) + "</tr>"
    html = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Personal USDe · 扫描快照</title><style>
body{background:#f6f5f0;color:#142e33;font:16px/1.55 system-ui;margin:4%}
table{font-variant-numeric:tabular-nums;border-collapse:collapse;background:white}
td,th{padding:12px;border-bottom:1px solid #ddd;text-align:right;white-space:nowrap}
th{background:#12373b;color:white}td:last-child{white-space:normal;min-width:200px;text-align:left}
div{overflow:auto}p{max-width:75ch}small{color:#03675c}</style>
<small>PERSONAL USDe · PUBLIC GET · 只读研究</small><h1>双腿扫描快照</h1>"""
    html += "<p>" + escape(result["finished"]) + " · 每组独立测算 " + str(result["budget"]) + " USDT</p>"
    html += "<div><table>" + row(hdr, "th") + "".join(row(x, "td") for x in rows) + "</table></div>"
    html += """<p>BLOCK 表示拒绝，REVIEW_ONLY 仅供进一步核查。四腿用 L2 逐档模拟全吃单，
压力情景只保留各档 20% 数量。保守周净额取过去四个完整七天区间的最差资金费，再扣较高成本和 8 bp。
折算率 0.90 表示 90%，不代表本人账户可用。风控按零信用，拒绝原因见 README。</p>
<p>时间、盘口及额度会变化。这份静态记录没有刷新功能，也没有交易入口。</p></html>"""
    dest.write_text(html, encoding="utf-8", newline="\n")


async def run(a):
    OUT.mkdir(exist_ok=True)
    if a.mode == "paper":
        result = await demo()
        save(OUT / "paper.json", result)
        print("离线模拟 | 全部成交与时间为测试输入 | 单位 USDT")
        for k, v in result.items():
            print(f"{k:13} {v['state']:11} Delta {v['delta']}  已实现净额 {fmt(v['net'], 6)}")
        print("事件明细", OUT / "paper.json")
    elif a.mode == "replay":
        from .replay import replay
        result = replay(a.venue, a.coin.upper(), positive(a.budget), D(a.retained),
                        positive(a.child), a.delay, a.move)
        save(OUT / "replay.json", result)
        ledger = result["ledger"]
        print("反事实模拟 | 假设现货挂单全部成交 | 未计资金费 | 非交易信号")
        print(result["begin"],result["end"],result["venue"],result["coin"],result["observed_flags"])
        print(ledger["state"],"Delta",ledger["delta"],"净额",fmt(ledger["net"],6),"USDT")
        print("明细",OUT / "replay.json")
    elif a.mode == "shock":
        case = Shock("custom", positive(a.spot), positive(a.mark), mm=positive(a.mm))
        n, cash = positive(a.notional), D(a.cash)
        r = stress(1, n, n, n, cash, case)
        print("现货折算归零 | 预留平仓、扣款及双倍维持保证金 | 模型估算")
        print("现金门槛需严格高于", fmt(r["cash_required"], 4), "缓冲余额", fmt(r["headroom"], 4),
              "当前到模型边界", fmt(distance(1, n, n, cash, case) * 100), "%",
              "PASS" if r["survive"] else "BLOCK")
        save(OUT / "shock.json", r)
    elif a.mode in ("scan", "leaders"):
        notes = read(a.notes) if a.notes else {}
        if not isinstance(notes, dict):
            raise ValueError("expected mapping of venue:coin to notes")
        fees = Fees(*map(D, a.fees)) if a.fees else None
        if a.mode == "leaders":
            triage = await discover(a.limit)
            names = [i["coin"] for i in triage["rows"]]
            venues = ["Bybit"]
            print("Bybit 同币对初筛", triage["ranked"], "复核", names, flush=True)
        else:
            names = list(dict.fromkeys(asset(x.strip().upper()) for x in a.coins.split(",")))
            if not 1 <= len(names) <= 25:
                raise ValueError("choose 1-25 assets")
            venues = VENUES if a.venue == "all" else [a.venue]
        result = await scan(names, venues, positive(a.budget), positive(a.equity), notes, fees)
        if a.mode == "leaders":
            result["discovery"] = triage
        save(OUT / (a.mode + ".json"), result)
        path = OUT / (a.mode + ".html")
        render(result, path)
        for r in result["rows"]:
            print(r["venue"], r["coin"], r["direction"], fmt(r.get("edge_bp")), "bp",
                  ",".join(r["flags"]), r.get("error", ""))
        print(path)
        return 2 if any("error" in r for r in result["rows"]) else 0
    return 0


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    cli = argparse.ArgumentParser(description="Personal USDe | 离线模拟与只读研究")
    sub = cli.add_subparsers(dest="mode")
    cli.set_defaults(mode="paper")
    sub.add_parser("paper", help="离线事件回放，默认")
    rp = sub.add_parser("replay", help="本地盘口强制成交敏感性")
    rp.add_argument("--venue", choices=VENUES, default="OKX")
    rp.add_argument("--coin", choices=["BTC","SOL","DOGE","SUI","ENA","ARB","APT","LINK"], default="SOL")
    rp.add_argument("--budget", default="200")
    rp.add_argument("--child", default="100")
    rp.add_argument("--retained", default=".2")
    rp.add_argument("--delay", type=int, default=35)
    rp.add_argument("--move", type=int, default=0)
    shock = sub.add_parser("shock", help="保证金压力试算")
    for k, default in {"notional":"100", "cash":"150", "spot":"2", "mark":"2.2", "mm":".03"}.items():
        shock.add_argument("--" + k, default=default)
    for name in ("scan", "leaders"):
        p = sub.add_parser(name, help="公开扫描" if name == "scan" else "Bybit 全表初筛和有限复核")
        if name == "scan":
            p.add_argument("--coins", default="SOL,DOGE,ENA")
            p.add_argument("--venue", choices=[*VENUES,"all"], default="all")
        else:
            p.add_argument("--limit", type=int, default=5, choices=range(1, 16))
        p.add_argument("--budget", default="200")
        p.add_argument("--equity", default="2000")
        p.add_argument("--notes", type=Path)
        p.add_argument("--fees", nargs=4, metavar=("SPOT_M","SPOT_T","PERP_M","PERP_T"))
    try:
        return asyncio.run(run(cli.parse_args()))
    except (OSError, ValueError, InvalidOperation, KeyError) as e:
        print("BLOCK |", str(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
