"""Offline stress calculator and optional one-shot public radar. There is no order route."""
import argparse
import json
import asyncio
import sys
from .radar import Rules, archive, current
from .margin import Shock, linear, inverse, inverse_boundary, pos, value, fraction, cash_fraction
from .stress import withdrawal


def risk(args):
    capital=pos(args.capital)
    sh=Shock(args.mark,args.spot,args.mm,2.,args.close)
    stable=fraction(args.stable)
    posted=value(args.posted)
    deposit=value(args.coin)
    debit=value(args.debit)
    h=fraction(args.recognized)
    short=linear(sh,posted,stable,debit)
    inv=inverse(sh,deposit,debit,h)
    ratio=cash_fraction(short["required_posted"]) if short["required_posted"] is not None else None
    broken=withdrawal(args.cut_price,args.adl,args.after)
    return dict(capital=capital,mark=sh.mark,spot=sh.spot,assumptions=vars(args),
                linear=short,inverse=inv,
                ideal_adl=broken,face_at_threshold=ratio*capital if ratio is not None else None,
                inverse_multiple=inverse_boundary(deposit,debit,h,args.mm,2.,args.close),
                paper_only=True,live=False,broker_submission=False,can_trade=False)


def number(v,fmt=",.2f"):
    return format(v,fmt) if v is not None else "—"


def risk_text(r):
    x,y=r["linear"],r["inverse"]
    print(f"总资产 {r['capital']:,.2f} USD　标记 {r['mark']:g}×　现货 {r['spot']:g}×　均以合约入价为 1")
    print("按每 1 美元面值、2 倍维持保证金和退出预算测算，不计其他账户资产。")
    print(f"线性空单　维持底线以上 {x['headroom']:+.4f}　双倍缓冲以上 {x['buffer_surplus']:+.4f} USD")
    print("所需现金比",number(x["required_posted"],".4f"),"另买现货并留 10% 后，边界面值",
          number(r["face_at_threshold"]),"USD。边界相等仍不通过。")
    print(f"币本位空单　缓冲折合标记价值 {y['buffer_surplus']*r['mark']:+.4f} USD　按现货价值 {y['spot_value']:.4f} USD")
    bound=r["inverse_multiple"]
    print("币本位缓冲上界",number(bound,".4f")+"×" if bound is not None else "理想等式无有限上界，仍有其他风险")
    z=r["ideal_adl"]
    print(f"独立 ADL 情景　满额无费用对冲在 {z['reduced_at']:g}× 被减 {z['fraction']:.0%}，"
          f"随后价格变为 {z['terminal']:g}×，净值变化 {z['gap_vs_one']:+.2%}。")
    print("固定档位算例。给出的底线含自定压力，无法视为平台实际强平价。")


def radar_text(rows):
    print("合约            面值USD    现买成本   净额情景   额外需币      状态与风险项")
    for z in rows:
        if z["state"]=="DATA_BLOCK":
            print(f"{z['symbol']!s:13}　数据被拦截　{z['reason']}")
            continue
        t=z["stress"]
        print(f"{z['symbol']:13} {z['face']:9,.0f} {z['cost']:10,.2f} {z['scenario_net']:+9,.2f} "
              f"{number(t['minimum_extra_coin'],'.7g'):>11}  {z['state']} {' '.join(z['flags'])}")
        if z.get("prefunding"):
            p=z["prefunding"]
            print(f"  同币预付压力情景　总购币 {p['coin_buy']:.8g}　额外原币折价上限 ${p['extra_cost_bound']:.2f}　"
                  f"预扣后原币覆盖 {p['min_principal_fraction']:.4f}×　始终需手工核实余额与档位。")
    print("净额按永续持有期或对应交割日计算，期限各异。额外需币仅检验压力边界，— 代表未知。")
    print("账户模式、成交、公告全文、自动减仓和 USD/USDT 兑换风险均未获确认。所有结果禁止下单。")


def main(argv=None):
    parser=argparse.ArgumentParser(prog="python -m survival",description="Personal USDe V2 | 只读研究")
    sub=parser.add_subparsers(dest="cmd",required=True)
    s=sub.add_parser("stress",help="离线压力测试，价格填写入场合约价的倍数，比例用小数。")
    for name,v,tip in (("mark",5.,"标记倍数"),("spot",1.05,"现货倍数"),
                       ("posted",1.55,"线性保证金/面值"),("coin",1.003,"原币保证金/理想数量"),
                       ("stable",.97,"现金认可比例"),("recognized",1.,"原币认可比例"),
                       ("debit",.01,"单独作用于各自的初始单位的累计净扣减"),
                       ("adl",.5,"独立情景中 ADL 被减比例"),("cut-price",.25,"被减仓价倍数"),
                       ("after",.05,"被减仓后的价格倍数")):
        s.add_argument("--"+name,type=float,default=v,help=tip)
    r=sub.add_parser("radar",help="归档或单次公开询价，默认不联网")
    r.add_argument("--asset",help="标的代码，例如 BTC")
    r.add_argument("--contract",help="仅单次公开询价指定合约，默认该币永续")
    r.add_argument("--online",action="store_true",help="显式请求 Bybit 公共只读数据，需指定 --asset")
    r.add_argument("--archived-legs",action="store_true",help="复查分开采集的标记与盘口，显示时钟问题")
    r.add_argument("--prefund",action="store_true",help="先用原币预付压力扣款，再按本金和额外原币限额重算名义")
    r.add_argument("--extra-budget",type=float,help="额外原币按总资本计的比例上限，仅配合 --prefund，默认 0.005")
    r.add_argument("--fraction",type=float,default=.2,help="本次研究分配至该平台的资产上限，默认 0.2")
    r.add_argument("--bill",type=float,help="年化现金门槛假设，例如 0.04。未给出时只使用未过期的归档。")
    r.add_argument("--days",type=int,default=28,help="永续净额观察期限")
    r.add_argument("--down",type=float,default=.05,help="先跌到入场倍数")
    r.add_argument("--jump",type=float,default=20.,help="再涨到入场倍数")
    r.add_argument("--events",type=int,default=1,help="低点按公开负费率边界扣款次数")
    for cmd in (s,r):
        cmd.add_argument("--capital",type=float,default=5000.,help="总本金示例，USD")
        cmd.add_argument("--mm",type=float,default=.05,help="压力维持率，雷达与档位取较高")
        cmd.add_argument("--close",type=float,default=.015,help="额外退出预算率")
        cmd.add_argument("--json",action="store_true",help="输出完整 JSON")
    a=parser.parse_args(argv)
    try:
        if a.cmd=="stress":
            result=risk(a)
        else:
            if a.online and (not a.asset or a.archived_legs) or a.contract and not a.online:
                parser.error("公开询价使用 --online --asset BTC，禁止与归档模式混用")
            if a.extra_budget is not None and not a.prefund:
                parser.error("--extra-budget 只适用于 --prefund")
            cfg=Rules(prefund=a.prefund,extra_budget=.005 if a.extra_budget is None else a.extra_budget,
                      capital=a.capital,venue_fraction=a.fraction,horizon=a.days,mm=a.mm,
                      close=a.close,down=a.down,jump=a.jump,bill=a.bill,debit_events=a.events)
            rows=asyncio.run(current(cfg,a.asset,a.contract)) if a.online else archive(cfg,a.asset,not a.archived_legs)
            result=dict(paper_only=True,live=False,broker_submission=False,can_trade=False,
                        mode="ANONYMOUS_PUBLIC_READ" if a.online else "OFFLINE",
                        settings=vars(cfg),rows=rows)
        if a.json:
            print(json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2))
        else:
            print("仅研究  |  paper_only=true  live=false  broker_submission=false")
            if a.cmd=="stress":
                risk_text(result)
            else:
                radar_text(result["rows"])
        if a.cmd=="radar" and all(row["state"]=="DATA_BLOCK" for row in result["rows"]):
            return 2
    except (ValueError,KeyError,TypeError,IndexError,ArithmeticError,OSError,RuntimeError) as exc:
        print("未通过输入或来源核验，停止计算。",str(exc)[:220],file=sys.stderr)
        return 2
    return 0


if __name__=="__main__":
    raise SystemExit(main())
