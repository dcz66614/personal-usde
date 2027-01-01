"""Separate follow-up on missing five-minute exits using 1m prints. No executable fill claims."""
from __future__ import annotations
import argparse
from collections import Counter,defaultdict
from pathlib import Path
from .collect_exitcheck import MIN,ZERO,MID,STOP,START,COINS,LATE,KIND,jobs,page,dest
from .common import read,utc,export_csv,artifact,CAPTURE,metrics
from .forward import frames,Study,executable
from .verify import rows


def panels(base,short=False):
    bars={c:{k:{} for k in KIND} for c in COINS}
    seen=[]
    fees=defaultdict(list)
    for item in rows(base,"rate_events"):
        if item["venue"]!="Binance" or item["coin"] not in COINS:
            continue
        if item["confirmed_clock"]!="True":
            raise ValueError("incomplete funding")
        fees[item["coin"]].append((int(item["t"]),float(item["actual"]),float(item["mark_in_receipt"])))
    for phase in (["main"] if short else ["main","tail"]):
        for task in jobs(phase):
            x=read(dest(*task))
            z=page(x,*task)
            coin,kind,a,b=task
            seen.append(dict(coin=coin,kind=kind,begin=utc(a),end_exclusive=utc(b),
                        receipt=utc(x["meta"]["end"]),sha256=x["meta"]["sha256"],
                        n=len(z),raw=len(x["rows"]),gap=None if kind=="payment" else (b-a)//MIN-len(z)))
            if kind=="payment":
                for c,r in z.items():
                    fees[c].append(r)
            else:
                bars[coin][kind].update(z)
    for c in COINS:
        f=fees[c]
        if (not any(ZERO<=t<ZERO+MIN for t,r,m in f) or
            len({t for t,r,m in f})!=len(f) or any(m<=0 or abs(r)>1 for t,r,m in f)):
            raise ValueError("incomplete receipt dates")
    return bars,fees,seen


def inputs(base):
    _,obs=frames(read(CAPTURE/"muse/night_survey.json.gz")["scans"])
    paths=[]
    for r in rows(base,"forward_trials"):
        if not ((r["name"],r["venue"],r["face"],r["holding"])==("primary","Binance","100","True")
                and r["threshold"] in ("10","31")):
            continue
        coin=r["coin"]
        if coin not in COINS or r["costs"]!="31":
            raise ValueError("selection drift")
        i=int(r["attempt"])
        book=obs["Binance",coin][i]
        q=float(r["q"])
        if (utc(book["asof"])!=r["opened"] or abs(10000*book["edge"]-float(r["at_open_bp"]))>1.e-8 or
                executable(book,q,Study()) or book["edge"]<=float(r["threshold"])/10000):
            raise ValueError("opening quote mismatch")
        paths.append(dict(coin=coin,threshold=int(r["threshold"]),original=r["state"],
                 observed=utc(book["asof"]),observed_ms=book["asof"],q=q,
                 spot=book["spot_book"][1],swap=book["perp_book"][0],opening_bp=book["edge"]*10000))
    if Counter(p["threshold"] for p in paths)!={10:15,31:3}:
        raise ValueError("attempt count")
    return paths


def fee_window(events,a,t):
    """Whole exit minute plus a 60s boundary guard. Both settlement assignments if uncertain."""
    lo=hi=0.
    uncertain=0
    for stamp,rate,mark in events:
        if stamp<a-MIN or stamp>t+2*MIN:
            continue
        per_coin=rate*mark
        if stamp<=a+MIN or stamp>=t-MIN:
            lo+=min(per_coin,0.)
            hi+=max(per_coin,0.)
            uncertain+=1
        else:
            lo+=per_coin
            hi+=per_coin
    return lo,hi,uncertain


def move(p,spot_exit,cover,fee):
    # Same four taker fee assumptions as the 31bp survey, applied to actual side values.
    spot,swap=p["spot"],p["swap"]
    delta=(spot_exit-spot)+(swap-cover)+fee
    return (delta-.001*(spot+spot_exit)-.00055*(swap+cover))/spot*10000


def timed(p,bars,fees,n):
    a=p["observed_ms"]
    t=(a//MIN+n)*MIN
    if not 1<=n<=60:
        raise ValueError("offset must be the ordinal of a whole, post-entry minute")
    d=dict(ordinal=n,exit_minute=utc(t),exit_ms=t,paired_prints=False,side_prints=False,
           one_percent=False,side_cap=None,side_net=None,lower_bp=None,upper_bp=None)
    spot,swap=bars["spot"].get(t),bars["swap"].get(t)
    if not spot or not swap or not spot["trades"] or not swap["trades"]:
        return d
    low,high,uncertain=fee_window(fees,a,t)
    d.update(paired_prints=True,low_fee=low,high_fee=high,ambiguous_receipts=uncertain,
             lower_bp=move(p,spot["low"],swap["high"],low),upper_bp=move(p,spot["high"],swap["low"],high))
    if not spot["side_price"] or not swap["side_price"]:
        return d
    cap=.01*min(spot["side_base"],swap["side_base"])
    lower=move(p,spot["side_price"],swap["side_price"],low)
    upper=move(p,spot["side_price"],swap["side_price"],high)
    if not d["lower_bp"]-1.e-4<=lower<=upper<=d["upper_bp"]+1.e-4:
        raise ValueError("extrema inconsistent")
    d.update(side_prints=True,one_percent=p["q"]<=cap,side_cap=cap,
             side_spot=spot["side_price"],side_swap=swap["side_price"],
             side_lo=lower,side_hi=upper,side_net=None if uncertain else lower)
    return d


def describe(p,bars,fees):
    details=[timed(p,bars,fees,i) for i in range(1,61)]
    upper=[x for x in details if x["paired_prints"]]
    both=[x for x in details if x["side_prints"]]
    sizeable=[x for x in both if x["one_percent"]]
    a=p["observed_ms"]//MIN*MIN
    marks=[bars["mark"].get(t) for t in range(a,a+61*MIN,MIN)]
    indices=[bars["index"].get(t) for t in range(a,a+61*MIN,MIN)]
    # The initial minute contains pre-entry observations. Include it only as a conservative bound.
    marked=max(x["high"] for x in marks if x) if all(marks) else None
    s,f=bars["spot"].get(a),bars["swap"].get(a)
    j=indices[0]
    valid=bool(s and f and s["trades"] and f["trades"] and j)
    local=10000*(j["close"]-s["close"])/s["close"] if valid else None
    perp=10000*(f["close"]-j["close"])/s["close"] if valid else None
    def best(rows,k):
        return max((x[k] for x in rows if x[k] is not None),default=None)
    info=dict(**p,available_minutes=len(upper),both_sides=len(both),capacity_minutes=len(sizeable),
              best_extreme_bp=best(upper,"upper_bp"),best_proxy_upper_bp=best(both,"side_hi"),
              best_proxy_exact_bp=best(both,"side_net"),best_sized_upper_bp=best(sizeable,"side_hi"),
              positive_upper=sum(x["upper_bp"]>0 for x in upper),
              positive_side_upper=sum(x["side_hi"]>0 for x in both),
              positive_sized_upper=sum(x["side_hi"]>0 for x in sizeable),
              mark_observed=sum(x is not None for x in marks),
              max_mark_relative=marked/p["swap"] if marked is not None else None,
              index_observed=sum(x is not None for x in indices),
              local_at_close_bp=local,perp_at_close_bp=perp,
              basis_at_close_bp=local+perp if valid else None)
    return info,[{**p,**d} for d in details]


def decompose(bars):
    result=[]
    for coin,c in bars.items():
        for t in sorted(set(c["index"])&set(c["swap"])&set(c["spot"])):
            if t>=MID:
                continue
            s,f,i=c["spot"][t],c["swap"][t],c["index"][t]
            if not s["trades"] or not f["trades"]:
                continue
            spot=s["close"]
            total=(f["close"]-spot)/spot*10000
            local=(i["close"]-spot)/spot*10000
            perp=(f["close"]-i["close"])/spot*10000
            if abs(total-local-perp)>1.e-8:
                raise ValueError("decomposition")
            result.append(dict(coin=coin,time=utc(t),total_bp=total,index_minus_spot_bp=local,
                          swap_minus_index_bp=perp,spot=spot,swap=f["close"],index=i["close"]))
    return result

def summarize(records):
    reports=[]
    for threshold in [10,31]:
        for h in [1,5,15,30,60]:
            x=[d for d in records if d["ordinal"]==h and d["threshold"]==threshold]
            sides=[d for d in x if d["side_prints"]]
            exact=[d for d in sides if d["side_net"] is not None]
            sized=[d for d in exact if d["one_percent"]]
            reports.append(dict(threshold=threshold,minute=h,selected=len(x),
                both_traded=sum(d["paired_prints"] for d in x),
                positive_extreme=sum(d["paired_prints"] and d["upper_bp"]>0 for d in x),
                proxy=len(sides),positive_proxy_upper=sum(d["side_hi"]>0 for d in sides),
                unambiguous=len(exact),positive_exact=sum(d["side_net"]>0 for d in exact),
                mean_proxy=metrics(d["side_net"] for d in exact)["mean"],
                median_proxy=metrics(d["side_net"] for d in exact)["median"],
                sized=len(sized),sized_positive=sum(d["side_net"]>0 for d in sized)))
    return reports


def build(out,short=False):
    bars,fees,receipts=panels(out,short)
    paths=inputs(out)
    traces=[]
    overview=[]
    for p in paths:
        last=p["observed_ms"]//MIN*MIN+61*MIN
        if last>MID and short:
            continue
        if last>STOP or last>MID and p["coin"] not in LATE:
            raise ValueError("uncovered path")
        summary,detail=describe(p,bars[p["coin"]],fees[p["coin"]])
        traces.extend(detail)
        overview.append(summary)
    evidence=decompose(bars)
    rollup=[]
    for coin in COINS:
        vals=[d for d in evidence if d["coin"]==coin]
        large=[d for d in vals if d["total_bp"]>31]
        rollup.append(dict(coin=coin,n=len(vals),premium=len(large),
               local_above_index=sum(d["index_minus_spot_bp"]<0 for d in large),
               perp_below_index=sum(d["swap_minus_index_bp"]<0 for d in large),
               local_larger=sum(d["index_minus_spot_bp"]>d["swap_minus_index_bp"] for d in large),
               total_median=metrics(d["total_bp"] for d in large)["median"],
               discount_median=metrics(d["index_minus_spot_bp"] for d in large)["median"],
               perp_median=metrics(d["swap_minus_index_bp"] for d in large)["median"]))
    if short:
        return dict(pilot=True,selection=len(overview),paths=overview,quotes=rollup)
    result=summarize(traces)
    for label,records in [("paths",overview),("minutes",traces),("fixed",result),
                           ("prices",evidence),("sources",receipts),("decomposition",rollup)]:
        export_csv(Path(out)/("exitcheck_"+label+".csv"),records)
    return artifact(out,"exitcheck",dict(public=True,executable=False,posthoc=True,
          base_period=[utc(START),utc(MID)],extras_through_exclusive=utc(STOP),
          issues=sum(r["gap"] or 0 for r in receipts),pages=len(receipts),paths=overview,
          fixed=result,quotes=rollup,note="Different cohorts can reuse one signal. Minute high/low need not coincide. Do not replace the survey outcome with this sensitivity."))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    p.add_argument("--pilot",action="store_true")
    args=p.parse_args()
    data=build(args.root,args.pilot)
    print(len(data["paths"]),"attempts")
    for item in data["paths"]:
        if item["threshold"]==31:
            print(item["observed"],item["best_extreme_bp"],item["best_sized_upper_bp"])
    print(data["quotes"][0])
