"""Illustrative budget for a linear hedge with no spot margin offset. No account/network commands."""
from __future__ import annotations
import argparse
from dataclasses import dataclass,asdict
from decimal import Decimal as D,ROUND_FLOOR,ROUND_CEILING,localcontext
from .config import dumps

ONE=D(1)
ZERO=D(0)
BP=D("0.0001")
MODEL=dict(effective="0.97",debit="0.01",coverage="2",maintenance="0.05",exit_cost="0.015")
SHOCKS=("1.5","2.2","3.6","5","10","20")
MODE=dict(paper_only=True,live=False,broker_submission=False,orders_allowed=False,
          margin_rule_verified=False,loss_segregation_verified=False)


def as_number(x,lo="-1e12",hi="1e12"):
    if isinstance(x,bool) or not isinstance(x,(str,int,float,D)) or len(str(x))>(90 if isinstance(x,D) else 46):
        raise ValueError("expected bounded decimal")
    v=D(str(x))
    if not v.is_finite() or not D(lo)<=v<=D(hi) or v.as_tuple().exponent < (-70 if isinstance(x,D) else -24):
        raise ValueError("input outside supported range")
    return v


def pressure(x,*,effective="0.97",debit="0.01",coverage="2",maintenance="0.05",exit_cost="0.015"):
    """Total extra initial cash per unit entry face needed in the stated instantaneous stress."""
    a=as_number(effective,".00001","1")
    d=as_number(debit,"0","2")
    k=as_number(coverage,"1","20")
    m=as_number(maintenance,"0","1")
    c=as_number(exit_cost,"0","1")
    z=as_number(x,"1e-15","1e12")
    return max(ZERO,(z*(ONE+k*m+c)-ONE+d)/a)


def linear_view(p,details=False):
    """Stress only. Never assign a wallet balance, collateral credit or available offset."""
    if p["kind"]!="linear" or p["side"]!="short":
        return None
    # Restrict to simple, explicitly denominated regular USDT perpetual identifiers.
    if (p["symbol"] not in (p["coin"]+"USDT",p["coin"]+"-USDT-SWAP") or
            p["coin"].startswith("1000") or p["venue_state"]!="NORMAL"):
        return dict(state="CHECK_CONTRACT_UNIT",verified=False)
    try:
        entry,mark,qty=(as_number(p[k],"1e-20") for k in ("entry","mark","quantity"))
        tests=[]
        for multiple in (1,2,5,10):
            x=mark*multiple/entry
            required=pressure(x,**MODEL)
            test=dict(times_current=multiple,mark_to_open_ratio=float(x),
                      total_extra_per_initial_face=float(required))
            if details:
                test.update(example_total_extra_usdt=float(required*entry*qty))
            tests.append(test)
        return dict(state="STRESS_ONLY",nominal="initial_face",tests=tests,
                    model=MODEL,spot_credit=0,actual_shortfall=None,verified=False)
    except ArithmeticError:
        return dict(state="AMOUNT_UNVERIFIED",verified=False)
    except ValueError:
        return dict(state="AMOUNT_UNVERIFIED",verified=False)


@dataclass(frozen=True)
class Scenario:
    capital:str="5000"
    loss_pct:str="2"
    already_at_risk:str="0"
    free_reserve_pct:str="10"
    spot_cost_per_face:str="1"
    buffer_bp:str="200"
    committed_fee_bp:str="15.5"
    all_in_bp:str="72"
    convergence_bp:str="0"
    cash_pct:str="4"
    gross_pct:str="13"
    days:int=28
    face_step:str="1"
    min_face:str="0"


def round_up(v):
    return v.quantize(D(".000001"),rounding=ROUND_CEILING)


def calculate(cfg,shock):
    """All percentages in CLI are percentage points per year except the two balance percentages."""
    with localcontext() as ctx:
        ctx.prec=48
        capital=as_number(cfg.capital,".01","1e10")
        risk=as_number(cfg.loss_pct,"0","100")/100
        other=as_number(cfg.already_at_risk,"0",str(capital))
        reserve=as_number(cfg.free_reserve_pct,"0","100")/100
        s=as_number(cfg.spot_cost_per_face,".01","100")
        pad=as_number(cfg.buffer_bp,"0","10000")*BP
        entry=as_number(cfg.committed_fee_bp,"0","10000")*BP
        cost=as_number(cfg.all_in_bp,"0","100000")*BP
        if cost<entry:
            raise ValueError("round-trip cost must include committed fees")
        basis=as_number(cfg.convergence_bp,"-10000","10000")*BP
        cash=as_number(cfg.cash_pct,"0","100")/100
        gross=as_number(cfg.gross_pct,"-1000","1000")/100
        step=as_number(cfg.face_step,".000001","1e8")
        minimum=as_number(cfg.min_face,"0","1e10")
        if type(cfg.days) is not int or not 1<=cfg.days<=366:
            raise ValueError("1 to 366 days")
        tau=D(cfg.days)/365
        times=as_number(shock,"1","10000")
        required=pressure(times,**MODEL)
        guarded=round_up(required+pad)
        per_face=s+guarded+entry
        cash_limit=max(ZERO,capital*(ONE-reserve)-other)
        loss_limit=max(ZERO,capital*risk-other)
        allowance=min(cash_limit,loss_limit)
        units=(allowance/(step*per_face)).to_integral_value(rounding=ROUND_FLOOR)
        face=units*step
        if face<minimum:
            face=ZERO
        while face>0 and face*per_face>allowance:
            face=max(ZERO,face-step)
        if face<minimum:
            face=ZERO
        used=face*per_face
        if used>allowance:
            raise ArithmeticError("rounding above cap")
        excess_rate=gross-cash*per_face
        excess_per_face=excess_rate*tau+basis-cost
        net=(gross*tau+basis-cost)*face
        required_annual=(cost-basis)/tau+cash*per_face
        days=(cost-basis)*365/excess_rate if cost>basis and excess_rate>0 else None
        status=("EXISTING_RISK_OVER_BUDGET" if other>capital*risk else
                "RESERVE_ALREADY_USED" if other>capital*(ONE-reserve) else
                "NO_SIZE" if face==0 else "BELOW_CASH" if excess_per_face<=0 else
                "UNVERIFIED_POSITIVE_SCENARIO")
        # Amounts in this display are never rounded into order quantities.
        return dict(shock=float(times),model_needed=float(required),
            cash_per_face_with_pad=float(guarded),total_per_face=float(per_face),
            loss_budget_remaining=float(loss_limit),cash_budget_remaining=float(cash_limit),
            face_before_rounding=float(allowance/per_face),face=str(face),occupied=float(used),
            exposed_with_other=float(other+used),gross_funding=float(face*gross*tau),
            assumed_convergence=float(face*basis),all_in_cost=float(face*cost),
            hedge_pnl=float(net),cash_on_occupied=float(used*cash*tau),
            extra_over_cash=float(face*excess_per_face),
            extra_fraction_of_total=float(face*excess_per_face/capital),
            required_gross_pct=float(required_annual*100),
            days_to_equal_cash=float(days) if days is not None else None,
            can_earn_back_positive_friction=bool(cost>basis and excess_rate>0),
            state=status)


def report(cfg,shocks=SHOCKS):
    return dict(scenario=asdict(cfg),assumed_model=MODEL,rows=[calculate(cfg,x) for x in shocks],
        no_spot_credit=True,no_account_reads=True,all_costs_once=True,
        advisory="Scenario only. Requires true segregation, no clawback, no debt and no shared losses. "
                 "Quoted amounts are not orders or verified trade sizes.",**MODE)

def main(argv=None):
    p=argparse.ArgumentParser(description="线性期现的风险与短券比较，离线研究。输入年率用 4 表示 4%。")
    p.add_argument("--demo",action="store_true",help="展示虚构的 5000 美元情景")
    p.add_argument("--capital",help="总本金")
    p.add_argument("--loss-pct",help="同一事故损失预算占比，百分数")
    p.add_argument("--cash-pct",help="闲钱可取得的年收益，百分数，无则填 0")
    p.add_argument("--gross-pct",help="假设整个持有期按名义收到的简单年率，百分数")
    p.add_argument("--already-at-risk",help="同一单元已经暴露的其他金额")
    p.add_argument("--free-reserve-pct")
    p.add_argument("--spot-cost-per-face",help="买入现货成本除以开仓的期货名义")
    p.add_argument("--buffer-bp")
    p.add_argument("--committed-fee-bp")
    p.add_argument("--all-in-bp",help="全程总手续费、滑点和换汇等损耗，含已经占用的费用")
    p.add_argument("--convergence-bp",help="基差变化对初始名义的净贡献，默认不给收益")
    p.add_argument("--days",type=int)
    p.add_argument("--face-step")
    p.add_argument("--min-face")
    p.add_argument("--shock",nargs="+")
    args=vars(p.parse_args(argv))
    demo=args.pop("demo")
    shocks=args.pop("shock")
    options={k:v for k,v in args.items() if v is not None}
    if demo and (options or shocks):
        p.error("演练不接受附加输入")
    if not demo and not {"capital","loss_pct","cash_pct","gross_pct"}<=set(options):
        p.error("使用 --demo，或填 capital、loss-pct、cash-pct、gross-pct")
    try:
        if shocks and len(shocks)>20:
            raise ValueError("at most 20 shocks")
        result=report(Scenario(**options),shocks or SHOCKS)
    except (ValueError,ArithmeticError) as exc:
        p.error(type(exc).__name__+" 输入范围有误。请检查单位、精度、占款和完整费用")
    print(dumps(dict(result,demo=demo)))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
