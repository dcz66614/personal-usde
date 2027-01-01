"""sUSDe attribution checks. Accounting illustrations and associations, not causality."""
from __future__ import annotations
import argparse
from pathlib import Path
from math import fsum, log, sqrt
from statistics import fmean
from .common import read,export_csv,artifact,corr,metrics

INCIDENTS=("2025-02-01","2025-10-01")


def budget(row,source="staked_share"):
    """Freeze the opening assets. Flows during each month are deliberately not counted."""
    d=row["days"]
    staked=row[source]
    payout=row["coin_return"]
    if not 0<staked<=1.05 or not d>0:
        raise ValueError("invalid denominators")
    target=1.13**(d/365)-1
    return dict(start=row["start"],days=d,source=source,year=row["start"][:4],
          holder_simple=payout*365/d,holder_apy=row["holder_apy"],btc=row["btc"],
          supply=row["supply_initial"],ln_scale=log(row["supply_initial"]),
          carry=row["large_carry"],begin_share=staked,
          income_proxy=payout*staked,annual_proxy=payout*staked*365/d,
          implied_apy_at_full=(1+payout*staked)**(365/d)-1,
          implied_apy_at_half=(1+payout*staked/.5)**(365/d)-1,
          to_deliver13=target*staked*365/d,shortfall13=(target-payout)*staked*365/d,
          max_share_at13=payout*staked/target,required_to_tie_bill=staked*row["bill"]*365/d,
          excess=row["excess"],supply_change=row["supply_change"],
          shock_month=row["start"] in INCIDENTS)


def decompose(before,after):
    """For h=g/p use the average of the two orders in which g and p can be changed."""
    if not before or not after:
        raise ValueError("empty cohort")
    x=[]
    y=[]
    for a in before:
        for b in after:
            sa,sb=a["begin_share"],b["begin_share"]
            ga,gb=a["annual_proxy"],b["annual_proxy"]
            x.append((gb-ga)*(.5/sa+.5/sb))
            y.append((ga+gb)*.5*(1/sb-1/sa))
    first=fmean(a["holder_simple"] for a in before)
    last=fmean(a["holder_simple"] for a in after)
    amount=fmean(x)
    share=fmean(y)
    if abs(amount+share-(last-first))>1.e-10:
        raise ValueError("distribution identity")
    return dict(n0=len(before),n1=len(after),start_simple=first,end_simple=last,
                delta=last-first,payout_budget=amount,denominator=share)


def dot(x,y):
    return fsum(a*b for a,b in zip(x,y))


def partial(rows,column,controls):
    if len(rows)<=len(controls)+2:
        return None
    def vector(key):
        if key=="constant":
            return [1. for r in rows]
        if key in ("2025","2026"):
            return [float(r["year"]==key) for r in rows]
        return [r[key] for r in rows]
    basis=[]
    def residual(x):
        z=x.copy()
        for unit in basis:
            k=dot(unit,z)
            z=[v-k*w for v,w in zip(z,unit)]
        return z
    for code in ["constant"]+controls:
        z=residual(vector(code))
        length=sqrt(dot(z,z))
        if length<=1.e-10:
            continue
        basis.append([a/length for a in z])
    x,y=residual(vector(column)),residual(vector("holder_apy"))
    denom=sqrt(dot(x,x)*dot(y,y))
    return dot(x,y)/denom if denom>1.e-14 else None


def relationships(rows):
    columns=("carry","ln_scale","btc","begin_share")
    sample=[r for r in rows if all(r[k] is not None for k in columns)]
    results=[]
    for k in columns:
        others=["2025","2026"]+[x for x in columns if x!=k]
        filtered=[r for r in sample if not r["shock_month"]]
        previous=[r[k] for r in sample[:-1]]
        y=[r["holder_apy"] for r in sample[1:]]
        results.append(dict(variable=k,n=len(sample),raw=partial(sample,k,[]),
                  no_incidents_raw=partial(filtered,k,[]),control=others,
                  adjusted=partial(sample,k,others),ex_shocks=partial(filtered,k,others),
                  leave_month_out=metrics(partial(sample[:i]+sample[i+1:],k,others) for i in range(len(sample))),
                  raw_lag1=corr(previous,y)))
    return results


def build(out):
    d=read(Path(out)/"macro.json")
    samples=[]
    groups=[]
    factors=[]
    for name in ("staked_share","staked_eth"):
        rec=[budget(r,name) for r in d["months"]]
        if len(rec)!=len(set(x["start"] for x in rec)) or len(rec)!=33:
            raise ValueError("monthly cohorts")
        samples+=rec
        for y in ["2024","2025","2026"]:
            group=[x for x in rec if x["year"]==y]
            groups.append(dict(year=y,source=name,months=len(group),
                          above13=sum(x["holder_apy"]>=.13 for x in group),
                          full_share_above13=sum(x["implied_apy_at_full"]>=.13 for x in group),
                          half_share_above13=sum(x["implied_apy_at_half"]>=.13 for x in group),
                          **{k:fmean(r[k] for r in group) for k in
                               ("holder_simple","begin_share","annual_proxy","carry","to_deliver13")}))
        for a,b in [("2024","2025"),("2024","2026"),("2025","2026")]:
            for mask in ("all","ex_incidents","equal_months"):
                rows=[x for x in rec if (mask!="ex_incidents" or not x["shock_month"])
                          and (mask!="equal_months" or "03"<=x["start"][5:7]<="11")]
                x,y=[[r for r in rows if r["year"]==k] for k in (a,b)]
                factors.append(dict(source=name,selection=mask,earlier=a,later=b,**decompose(x,y)))
    associations=relationships([r for r in samples if r["source"]=="staked_share"])
    export_csv(out/"distribution_months.csv",samples)
    export_csv(out/"distribution_changes.csv",factors)
    export_csv(out/"distribution_associations.csv",associations)
    return artifact(out,"distribution",dict(years=groups,shifts=factors,associations=associations,
        note="Frozen start-of-month staked balances. A mechanical payout proxy, not protocol revenue or causal effects."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    q=build(p.parse_args().out)
    print(q["years"][:3])
    for x in q["associations"]:
        print(x["variable"],x["raw"],x["adjusted"],x["ex_shocks"],x["raw_lag1"])
