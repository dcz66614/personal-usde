"""Joint displayed liquidity at predeclared observation clocks. No execution engine."""
from __future__ import annotations
import argparse
from collections import Counter
from pathlib import Path
from math import ceil, floor, isfinite
from .common import CAPTURE,HOUR
from .common import read,utc,metrics,export_csv,artifact,atlas
from .collect_entry import entry_clocks
from .collect_l2 import timeline, DATES
from .gate_book import ENTRY, address, windows
from .pair_minutes import lots,gate

BASE=CAPTURE/"entry"
MIN=60000
SPOT_FEE=.0015
SWAP_FEE=.0006
FRESH=500
SKEW=500
DELAYS=(0,100,500,1000,5000,15000,30000,60000)


def books(c,opening):
    times=entry_clocks(ENTRY[c]) if opening else timeline(DATES[c])
    o=read((BASE/(c+"-ok-entry.json.gz")) if opening else (CAPTURE/"fills"/(c+"-400.json.gz")))
    if [x[0] for x in o["kept"]]!=times or o["records_read"]<=0:
        raise ValueError("contract sample")
    history=[]
    proofs=[]
    last=None
    for h in (windows(c)[:1] if opening else windows(c)[1:]):
        suffix="entry" if opening else "risk"+str((h-DATES[c])//HOUR)
        d=read(BASE/(c+"-gate-"+suffix+".json.gz"))
        if (d["source"]["url"]!=address(c,h) or d["confirmation"]["url"]!=address(c,h+HOUR)
            or d["changed_levels"]!=0 or not d["events"] or d["hour"]!=h or
            d["final_id"]-d["initial_id"]!=d["events"] or
            (last is not None and d["initial_id"]!=last)):
            raise ValueError("spot sample")
        last=d["final_id"]
        history.extend(d["kept"])
        proofs.append(dict(coin=c,hour=utc(h),records=sum(d["records"].values()),events=d["events"],
                    changed=d["changed_levels"],zero_changes=d.get("zero_changes",0),
                    after_boundary_ms=d["last_ms"]-h-HOUR,sha256=d["source"]["sha256"],
                    confirmation=d["confirmation"]["sha256"],observed=len(d["kept"])))
    if [x[0] for x in history]!=times:
        raise ValueError("unpaired samples")
    def validate(r):
        t,stamp,asks,bids=r[:4]
        if stamp>t or not asks or not bids or asks[0][0]<=bids[0][0]:
            raise ValueError("time or spread")
        for levels,side in ((asks,1),(bids,-1)):
            if (any(not (z>0 and p>0 and isfinite(z+p)) for p,z in levels) or
                    any(side*(u[0]-v[0])>=0 for u,v in zip(levels,levels[1:]))):
                raise ValueError("bad depth")
        return (t-stamp,asks,bids)
    return ({r[0]:validate(r) for r in history},{r[0]:validate(r) for r in o["kept"]},proofs)


def price_for(book,qty,unit,out_step,keep):
    """The total size is an order-size multiple. Do not count fractional remnants after a stress haircut."""
    if min(qty,unit,out_step)<=0 or not 0<keep<=1:
        raise ValueError("bad sizes")
    filled=cost=0.
    for i,(p,z) in enumerate(book):
        available=z*unit
        if keep!=1.:
            available=out_step*floor(available*keep/out_step+1.e-10)
        total=min(qty-filled,available)
        cost+=total*p
        filled+=total
        if filled>=qty-1.e-9:
            return (cost/qty,i+1)
    return (None,None)


def check(c,spot,swap,ts,tf,qty,rules,opening,keep=1.,fee_in_coin=False):
    s,f=rules
    unit=float(f["ctVal"])*float(f["ctMult"])
    stepf=unit*float(f["lotSz"])
    steps=10**(-int(s["amount_precision"]))
    if not (ts in spot and tf in swap):
        return dict(status="NO_CLOCK")
    age_s,asks,bids=spot[ts]
    age_f,fa,fb=swap[tf]
    # Some files end with updates stamped after the nominal hour end.
    # The next SET can already include those updates. Exclude both seconds after the boundary.
    if ts%HOUR<2000:
        return dict(status="HOUR_EDGE")
    if max(age_s,age_f)>FRESH or abs(age_s-age_f)>SKEW:
        return dict(status="STALE")
    gross=qty
    if fee_in_coin and opening:
        gross=ceil(qty/(1.-SPOT_FEE)/steps-1.e-10)*steps
    sbook=asks if opening else bids
    fbook=fb if opening else fa
    ps,n1=price_for(sbook,gross,1.,steps,keep)
    pf,n2=price_for(fbook,qty,unit,stepf,keep)
    if not ps or not pf:
        return dict(status="BOTH_THIN" if not ps and not pf else "SPOT_THIN" if not ps else "SWAP_THIN")
    if (not lots(qty,s,ps,f) or gross*ps>float(s["market_order_max_money"])
        or gross>float(s["market_order_max_stock"])):
        return dict(status="LOT")
    spot_cash=(ps*gross*(1.+SPOT_FEE) if not fee_in_coin else ps*gross) if opening else ps*qty*(1.-SPOT_FEE)
    swap_cash=pf*qty*(1.-SWAP_FEE if opening else 1.+SWAP_FEE)
    value=(swap_cash-spot_cash) if opening else (spot_cash-swap_cash)
    slip_s=1.e4*(ps/sbook[0][0]-1)*(1 if opening else -1)
    slip_f=1.e4*(pf/fbook[0][0]-1)*(-1 if opening else 1)
    if min(slip_f,slip_s)<-1.e-7:
        raise ValueError("inconsistent price")
    return dict(status="QUOTED",coin=c,amount=qty,qty_spot=gross,
                remainder=gross*(1.-SPOT_FEE)-qty if opening and fee_in_coin else 0.,
                t_spot=utc(ts),t_swap=utc(tf),age_spot=age_s,age_swap=age_f,
                spot_vwap=ps,swap_vwap=pf,levels_spot=n1,levels_swap=n2,
                impact_spot=slip_s,impact_swap=slip_f,edge_bp=1.e4*(pf/ps-1),
                leg_pair_usd=value,leg_pair_bp=value/qty/ps*1.e4)


def instruments(c):
    return (next(x for x in atlas("gt_spotspec") if x["id"]==c+"_USDT"),
            next(x for x in atlas("ok_swapspec")["data"] if x["instId"]==c+"-USDT-SWAP"))


def analyse_one(c,ref):
    amounts=dict(enter=ref["qty"],full=ref["qty"],reduce={"LAB":59,"BEAT":54}[c])
    rows=[]
    keypoints=[]
    details=[]
    clocks=[]
    p=[]
    rules=instruments(c)
    for opening in (True,False):
        origin=ENTRY[c] if opening else DATES[c]
        spot,swap,audit=books(c,opening)
        p.extend(audit)
        for mode in (("enter",) if opening else ("full","reduce")):
            qty=amounts[mode]
            for keep,coin_fee in ([(1.,False),(.1,False),(.01,False)] + ([(1.,True)] if opening else [])):
                states=Counter()
                valid=[]
                for t in spot:
                    r=check(c,spot,swap,t,t,qty,rules,opening,keep,coin_fee)
                    states[r["status"]]+=1
                    if r["status"]=="QUOTED":
                        valid.append(r)
                    if coin_fee or keep!=1.:
                        continue
                    now=dict(coin=c,mode=mode,at=utc(t),elapsed_ms=t-origin,**{k:v for k,v in r.items() if k!="coin"})
                    details.append(now)
                rows.append(dict(coin=c,mode=mode,keep=keep,coin_fee=coin_fee,qty=qty,n=len(spot),full=len(valid),
                    states=dict(states),edge=metrics(x["edge_bp"] for x in valid),
                    pair=metrics(x["leg_pair_bp"] for x in valid),spot_impact=metrics(x["impact_spot"] for x in valid),
                    swap_impact=metrics(x["impact_swap"] for x in valid),positive=sum(x["leg_pair_bp"]>0 for x in valid),
                    residue=valid[0]["remainder"] if valid else None))
            for when in ([origin] if opening else [origin,origin+HOUR]):
                for tick in (2,10,30,60,180,300):
                    t0=when+tick*1000
                    result=check(c,spot,swap,t0,t0,qty,rules,opening)
                    keypoints.append(dict(mode=mode,anchor=utc(when),seconds=tick,
                        **(result if "coin" in result else dict(coin=c,**result))))
                for delay in DELAYS:
                    for tag in (["same"] if not delay else ["spot_first","swap_first"]):
                        values=[]
                        available=0
                        issues=Counter()
                        # Uniform 100 ms attempts in the first 60 seconds, with both sample clocks present.
                        for t in range(when+2000,when+60_000,100):
                            s1=t+(delay if tag=="swap_first" else 0)
                            f1=t+(delay if tag=="spot_first" else 0)
                            if s1 not in spot or f1 not in swap:
                                continue
                            available+=1
                            entry=check(c,spot,swap,t,t,qty,rules,opening)
                            if entry["status"]!="QUOTED":
                                issues["SOURCE_"+entry["status"]]+=1
                                continue
                            res=check(c,spot,swap,s1,f1,qty,rules,opening)
                            if res["status"]!="QUOTED":
                                issues[res["status"]]+=1
                                continue
                            values.append((res["leg_pair_usd"]-entry["leg_pair_usd"])*1.e4/qty/entry["spot_vwap"])
                        clocks.append(dict(coin=c,mode=mode,anchor=utc(when),wait_ms=delay,first=tag,
                                       present=available,both=len(values),reject=dict(issues),
                                       delta_bp=metrics(values)))
    prints=gate(c)
    flow=[]
    for n in (1,5,15,30,60):
        lines=[prints[t] for t in range(ENTRY[c],ENTRY[c]+n*MIN,MIN) if t in prints]
        all_usd=sum(r[5] for r in lines)
        buys=sum(r[5]-r[9] for r in lines)
        ask=ref["qty"]*ref["buy"]
        flow.append(dict(coin=c,minutes=n,with_prints=len(lines),target=ask,tape=all_usd,buy_tape=buys,
                         fraction=ask/all_usd if all_usd else None,of_buy=ask/buys if buys else None))
    return rows,clocks,details,flow,keypoints,p


def build(out):
    original=read(out/"pair_minutes.json")["paths"]
    full=[[] for _ in range(6)]
    for coin in ENTRY:
        ref,=[x for x in original if x["coin"]==coin and x["variant"]=="hour"]
        for buf,vals in zip(full,analyse_one(coin,ref)):
            buf.extend(vals)
    rows,clocks,details,flow,keypoints,proofs=full
    for name,group in zip(("joint_depth","joint_lag","joint_clocks","joint_entry_volume","joint_examples","gate_checks"),full):
        export_csv(out/(name+".csv"),group)
    return artifact(out,"entry_lag",dict(summary=rows,lags=clocks,flow=flow,proof=proofs,points=keypoints,
            limits="Two selected cases. Archive clocks are not receipt times. No queue, trade, or fill claim."))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    print([(r["coin"],r["mode"],r["full"]) for r in build(cli.parse_args().out)["summary"]])
