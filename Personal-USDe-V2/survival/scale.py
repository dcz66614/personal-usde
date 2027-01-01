"""Scale is a constraint; future capacity is not inferred from today's supply.
Use past one-sided OI and spot notional jointly, then compare to the next month.
"""
from collections import Counter
from pathlib import Path
from statistics import median
import argparse
from .common import (CAPTURE,DAY,START,END,read,day,timestamp,metrics,ratio,avg,export_csv,artifact)
from .macro import FIRST,chain
from .panel import MAJORS,load_asset,universe,point
from .rotation import Scenario,boundary,coverage,hold,enter,leave


def one_side(total,single):
    if single is None or single=="":
        return None
    a,b=float(total),float(single)
    if a<0 or b<0 or abs(a-2*b)>max(.0001,a*.0005):
        raise ValueError("one-sided open interest conflict")
    return b


def outcome(bars,signal,c,i,j):
    """A stand-alone monthly diagnostic, bounded by application of the model floor."""
    days=j-i
    if not bars or len(bars)!=days or not all(b and b.active and b.funding_ok for b in bars):
        return dict(state="GAP")
    gross=sum(b.rate for b in bars)*365/days
    cfg=Scenario()
    pos=enter(c,i,bars[0],signal,cfg.capital,cfg)
    if not pos:
        return dict(state="BELOW_LOT",raw_apr=gross)
    stop=False
    state="COMPLETE"
    for index,b in enumerate(bars):
        if index>0:
            boundary(pos,b)
        gap,buffer,low=coverage(pos,b,cfg)
        if gap<=0:
            state="FLOOR"
        if buffer<=0:
            stop=True
        hold(pos,b,cfg)
    result=dict(state=state,raw_apr=gross,policy_warning=stop,peak=pos.max_mult)
    if state=="COMPLETE":
        pnl=leave(pos,bars[-1].sc,bars[-1].fc,cfg)["pnl"]
        result.update(net_on_locked=pnl/pos.cost,net_apr_on_locked=pnl/pos.cost*365/days)
    return result


def observations():
    dates=sorted(x for x in chain() if x>=FIRST and day(x).endswith("-01"))
    rows=[]
    audits=[]
    for c in universe("Bybit","linear"):
        m,meta=load_asset(c,"Bybit","linear")
        raw=read(CAPTURE/"oi"/(c+".json.gz"))["rows"]
        oi={t:one_side(total,one) for t,total,one in raw if t%DAY==0}
        audits.append(dict(coin=c,observations=len(raw),opens=len(oi),
                           missing_single=sum(y is None for y in oi.values())))
        for t,u in zip(dates,dates[1:]):
            i,j=(t-START)//DAY,(u-START)//DAY
            sig=point(c,m[i-29:i-1])
            if not sig:
                continue
            ts=t-DAY
            size=oi.get(ts)
            usd=size*m[i-2].mc if size is not None else None
            # Both public observations are at least one full calendar date old.
            base=dict(coin=c,group="major" if c in MAJORS else "other",month=day(t),
                      prior_oi_at=day(ts),last_bar_day=day(t-2*DAY),oi_usd=usd,
                      turnover=sig.volume,lag_apr=sig.long*365,rate7=sig.short*365,basis=sig.basis,
                      alert=sig.alert or sig.dislocation)
            d=outcome(m[i:j],sig,c,i,j)
            rows.append({**base,**d})
    return rows,audits


def limits(r,p,oi):
    if not r.get("oi_usd") or not r["turnover"]:
        return None
    return min(p*r["turnover"],oi*r["oi_usd"])


def summarize(rows,demand,part=.001,oi=.01):
    eligible=[(r,limits(r,part,oi)) for r in rows if limits(r,part,oi) is not None]
    high=[(x,b) for x,b in eligible if x["lag_apr"]>=.13]
    filtered=[(x,b) for x,b in high if not x["alert"] and x["basis"]>0 and x["rate7"]>0]
    all_size=sum(b for _,b in eligible)
    high_size=sum(b for _,b in high)
    after=sum(b for _,b in filtered)
    verified=[(x,b) for x,b in high if x["state"]=="COMPLETE"]
    return dict(eligible=len(rows),with_capacity=len(eligible),participation=part,oi_fraction=oi,
        total_oi=sum(x["oi_usd"] for x,_ in eligible),cap=all_size,cap_share=ratio(all_size,demand),
        high=len(high),high_capacity=high_size,high_share=ratio(high_size,demand),
        accepted=len(filtered),accepted_capacity=after,accepted_share=ratio(after,demand),
        unknown=sum(r["state"]=="GAP" for r,_ in high),floors=sum(r["state"]=="FLOOR" for r,_ in high),
        next_above=sum(r.get("raw_apr",-1)>.13 for r,_ in high),
        next_above_after_cost=sum(r.get("net_apr_on_locked",-1)>.13 for r,_ in verified),
        next_gross=avg(x.get("raw_apr") for x,_ in high),
        next_net_valid=avg(x["net_apr_on_locked"] for x,b in verified),
        cap_next_high=sum(b for r,b in high if r.get("raw_apr",-1)>.13),
        cap_net_next_high=sum(b for r,b in verified if r["net_apr_on_locked"]>.13))


def build(out):
    rows,checks=observations()
    supply={int(r["date"])*1000:float(r["circulating"]["peggedUSD"])
            for r in read(CAPTURE/"macro"/"supply.json.gz")["rows"]}
    controls=[]
    years=[]
    for date in sorted(set(a["month"] for a in rows)):
        size=supply[timestamp(date)-DAY]
        for scope in ("major","other","both"):
            q=[s for s in rows if s["month"]==date and (scope=="both" or s["group"]==scope)]
            for p,oi in ((.0001,.001),(.001,.01),(.01,.05)):
                controls.append(dict(date=date,group=scope,prior_supply=size,**summarize(q,size,p,oi)))
    for group in ("major","other","both"):
        for year in ("2024","2025","2026","all"):
            for p in (.0001,.001,.01):
                z=[r for r in controls if r["participation"]==p and r["group"]==group
                      and (year=="all" or r["date"].startswith(year))]
                high=sum(r["high"] for r in z)
                years.append(dict(group=group,year=year,participation=p,n=len(z),asset_months=sum(x["eligible"] for x in z),
                    signals=high,complete_after=sum(r["next_above"] for r in z),
                    missing=sum(r["unknown"] for r in z),floor=sum(r["floors"] for r in z),
                    net_above=sum(x["next_above_after_cost"] for x in z),
                    persistence=ratio(sum(r["next_above"] for r in z),high),
                    **{k:metrics(r[k] for r in z) for k in
                        ("high","high_capacity","accepted_capacity","cap_share","high_share","total_oi","cap_net_next_high")}))
    export_csv(out/"capacity_oi.csv",checks)
    export_csv(out/"capacity_token_month.csv",rows)
    export_csv(out/"capacity_controls.csv",controls)
    return artifact(out,"capacity",dict(assets=len(checks),asset_months=len(rows),
                    one_sided_missing=sum(d["missing_single"] for d in checks),panels=years))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    r=build(p.parse_args().out)
    print(r["assets"],r["asset_months"],r["one_sided_missing"])
    for x in r["panels"]:
        if x["participation"]==.001:
            print(x["group"],x["year"],x["signals"],x["complete_after"],x["missing"],x["floor"],
                  x["net_above"],round(x["high_capacity"]["median"]),
                  round(x["high_share"]["median"]*100,5),round(x["cap_share"]["median"]*100,4))
