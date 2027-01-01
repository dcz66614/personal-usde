"""Shock surfaces, posted balances, funding depletion and broken-hedge tail costs."""
from __future__ import annotations
import argparse
from pathlib import Path
from .common import artifact, read, CAPTURE, export_csv, metrics, utc
from .margin import (Credit, Shock, linear, inverse, evidence, value, fraction, pos,
                     linear_boundary, inverse_boundary, cash_fraction, tiers, tier_at)

AMOUNTS=(200,1000,5000,10000)
MOVES=(.05,.25,.5,1.,1.5,2.,2.2,3.6,5.,10.,15.634,20.,50.,100.)
VERIFIED_SCENARIO=Credit(True,True,True)  # hypothetical only


def effective_fraction(venue,levels,units):
    """Lower/upper bounds in native units. Never fill a missing tier by extension."""
    q=pos(units)
    if venue=="Bybit":
        keys=("minQty","maxQty","collateralRatio")
    elif venue=="OKX":
        keys=("minAmt","maxAmt","discountRate")
    else:
        raise ValueError("unknown credit table")
    prior,total,rate=0.,0.,1.
    for j,row in enumerate(levels):
        a,b,r=[row[k] for k in keys]
        if b=="" and j!=len(levels)-1:
            raise ValueError("intermediate open tier")
        start=value(a)
        end=pos(b) if b!="" else float("inf")
        if start!=prior or start>=end or fraction(r)>rate:
            raise ValueError("unusable collateral tier")
        rate=fraction(r)
        total+=max(min(q,end)-start,0.)*rate
        prior=end
    return min(1.,total/q) if prior>=q else None


def haircut_grid():
    rows,summary=[],[]
    tpath=CAPTURE/"tiers"
    table=read(tpath/"linear.json.gz")["rows"]
    for venue,key in (("Bybit","b_tier"),("OKX","o_tier")):
        source=read(tpath/(key+".json.gz"))
        when=utc(source["sources"][0]["end"])
        if venue=="Bybit":
            scales={r["currency"]:r["collateralRatioList"] for r in source["rows"]["list"]}
        else:
            scales={r["ccy"]:r["details"] for r in source["rows"] if not r["collateralRestrict"]}
        product=read(CAPTURE/"l2b"/(venue+".json.gz"))["pairs"]
        for c in sorted(product):
            path=CAPTURE/"l2b"/venue/(c+".json.gz")
            if not path.is_file():
                continue
            data=read(path)
            price=pos(data["spot"]["a"][0][0])
            for principal in (100,1000,5000,10000,100000,1000000):
                units=principal/price
                rec=dict(venue=venue,coin=c,spot_price=price,spot_time=utc(data["read_ms"]),
                         table_time=when,spot_principal=principal,units=units,granted=0)
                try:
                    h=effective_fraction(venue,scales.get(c,[]),units)
                    rec.update(effective=h,first_status="SCENARIO_ONLY" if h is not None else "UNVERIFIED")
                except (ValueError,KeyError):
                    h=None
                    rec.update(effective=None,first_status="TIER_FORMAT")
                if venue=="Bybit" and c+"USDT" in table:
                    bracket=tiers(table[c+"USDT"])
                    # Omit MM deduction conservatively. No assumption about the user's account.
                    for m in (1,5,20):
                        level=tier_at(bracket,principal*m)
                        rec["mm"+str(m)]=level.maintenance if level else None
                if h is not None:
                    for y,tag in ((5.,"together"),(4.,"lag20"),(1.05,"divergence")):
                        x=linear(Shock(5.,y,.05),.5,collateral=h,credit=VERIFIED_SCENARIO)
                        rec[tag+"_stable"]=x["required_posted"]
                        rec[tag+"_buffer"]=x["buffer_surplus"]
                    rec["degrade10_stable"]=linear(Shock(5.,4.,.05),.5,collateral=max(0.,h-.10),
                                             credit=VERIFIED_SCENARIO)["required_posted"]
                rows.append(rec)
        for amount in sorted({r["spot_principal"] for r in rows}):
            a=[x for x in rows if x["venue"]==venue and x["spot_principal"]==amount]
            b=[x for x in a if x["effective"] is not None]
            summary.append(dict(venue=venue,principal=amount,n=len(a),tiers=len(b),unknown=len(a)-len(b),
                 ratio=metrics(r["effective"] for r in b),at_least_90=sum(r["effective"]>=.9 for r in b),
                 tier_changed_20x=sum(r.get("mm20") is not None and r.get("mm1") is not None and
                                      r["mm20"]>r["mm1"] for r in a) if venue=="Bybit" else None,
                 no_tier_20x=sum(r.get("mm20") is None for r in a) if venue=="Bybit" else None,
                 **{key:metrics(r[key+"_stable"] for r in b)
                    for key in ("together","lag20","divergence","degrade10")}))
    return rows,summary


def withdrawal(mark_when_reduced,fraction_removed,terminal_mark,terminal_spot=None,delta=0.):
    """Terminal spot value per unit face if ADL removes a fraction of an inverse short."""
    a,p,z=fraction(fraction_removed),pos(mark_when_reduced),pos(terminal_mark)
    y=z if terminal_spot is None else value(terminal_spot)
    total=a*y/p+(1-a)*y/z+value(delta,lo=-1.)*y
    return dict(reduced_at=p,fraction=a,terminal=z,spot=y,native_delta=delta,wallet=total,
                gap_vs_one=total-1,unhedged_coin=a/p+delta)


def jump_grid():
    rows=[]
    for m in MOVES:
        for y in sorted({m,m*.8,1.05}):
            for mm in (.005,.03,.05,.10):
                sh=Shock(m,y,mm)
                flat=linear(sh,1.55)
                inv=inverse(sh,1.,0.)
                impaired=inverse(sh,1.,.01)
                rows.append(dict(mark=m,spot=y,mm=mm,posted=1.55,linear_head=flat["headroom"],
                    linear_surplus=flat["buffer_surplus"],min_stable=flat["required_posted"],
                    max_face=cash_fraction(flat["required_posted"]),inverse_wallet=inv["spot_value"],
                    inverse_surplus=inv["buffer_surplus"]*m,after_one_pct_debit=impaired["buffer_surplus"]*m,
                    inverse_wallet_after_debit=impaired["spot_value"]))
    return rows


def erosion(multiple,unfavorable_rate,native_buffer=.003,mm=.05,recognized=1.):
    """One or more negative payments at the same depressed price; then an unannounced spike."""
    m,r,b=pos(multiple),value(unfavorable_rate),value(native_buffer)
    debit=r/m
    return dict(low=m,mm=mm,rate_paid=r,coin_debit=debit,initial_buffer=b,recognized=recognized,
                residual_coin=(1+b)*fraction(recognized)-1-debit,
                upper_buffer=inverse_boundary(1+b,debit,recognized,mm=mm),
                upper_floor=inverse_boundary(1+b,debit,recognized,mm=mm,coverage=1.),
                topup_coin_if_available=max(0.,debit-b),
                at_20x=inverse(Shock(20.,20.,mm),1+b,debit,recognized)["buffer_surplus"]*20)


def forced_case(mark_close,spot_when_sold,posted=1.55,overrun=0.):
    """One linear short and one spot unit. Liquidation execution price is a stress input.
    Uncapped so that recovery and deficit guarantees are NOT assumed.
    """
    x,y,z,fee=pos(mark_close),value(spot_when_sold),value(posted),value(overrun)
    pnl=y-x-fee
    return dict(assumed_short_exit=x,later_spot=y,margin=z,extra_close_cost=fee,
                margin_residual=z+1-x-fee,delta_pnl=pnl,return_committed=pnl/(1+z),
                with_10pct_reserve=.9*pnl/(1+z))


def build(out):
    entries,summary=haircut_grid()
    shocks=jump_grid()
    adl=[withdrawal(x,a,y) for x in (.25,.5,1.,2.)
         for a in (.25,.5,1.) for y in (.01,.05,.25,.5,1.,2.)]
    erosion_rows=[erosion(low,rate,b,mm,h) for low in (1.,.5,.2,.1,.05,.01)
                  for rate in (0,.001,.003,.005,.01,.03)
                  for b in (0.,.003,.02) for mm in (.03,.05) for h in (1.,.98,.90)]
    failure=[forced_case(x,y,z,.015*x) for z in (1.,1.55,3.15)
             for x in (1.8,2.2,2.35,3.6,5.) for y in (x,1.05,1.,.5)]
    sizing=[]
    for capital in AMOUNTS:
        for m in (1.5,2.2,3.6,5.,10.,20.):
            sh=Shock(m,m,.05)
            result=linear(sh,1.55)
            h=result["required_posted"]
            amount=cash_fraction(h)*capital
            sizing.append(dict(capital=capital,mark=m,posted_ratio=h,bound_face=amount,
                 margin=amount*h,cost_entry=.00155*amount,free=.1*capital,
                 carry_if_13pct_gross_no_cost=amount*.13/capital))
    for name,rows in (("haircuts",entries),("shock_grid",shocks),("adl_grid",adl),
                      ("erosion_grid",erosion_rows),("broken_hedge",failure),("capital_grid",sizing)):
        export_csv(out/(name+".csv"),rows)
    return artifact(out,"stress",dict(credit=summary,formula_examples=evidence(),
        credit_examples=[x for x in entries if x["spot_principal"]==5000 and
                          x["coin"] in ("BTC","ETH","SOL","SUI","ENA","ZEREBRO","INIT","SONIC")],
        erosion=[x for x in erosion_rows if x["initial_buffer"]==.003 and x["mm"]==.05 and
                 x["rate_paid"]==.01 and x["recognized"]==1.],
        sizing=[x for x in sizing if x["capital"]==5000],
        first_buffer=linear_boundary(1.55,mm=.05),first_floor=linear_boundary(1.55,mm=.05,coverage=1),
        adl=withdrawal(.25,.5,.05),forced=forced_case(2.35,1.,1.55,2.35*.015)))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    x=build(p.parse_args().out)
    print([(r["venue"],r["tiers"],r["n"],r["ratio"]["median"],r["at_least_90"])
           for r in x["credit"] if r["principal"]==5000])
    print(x["first_buffer"],x["first_floor"],x["adl"],x["forced"])
