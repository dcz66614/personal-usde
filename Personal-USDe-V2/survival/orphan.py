"""Post-hoc single-leg stress. Linear pairs only, no actual executions."""
from __future__ import annotations
from collections import Counter,defaultdict
import csv
from decimal import Decimal as D
from pathlib import Path

from .common import CAPTURE,artifact,export_csv,metrics,utc
from .queue_tape import chunks
from .queue_study import (CASES,ONE,ZERO,SPOT,AGGRESSIVE,PASSIVE,BP,
                          plan,assets,attempt,floor)

SETTING=CASES[0]
TESTS=(("all",None),("depth",ONE),("fifth",D(".2")))
EXIT=(("now",0,ONE),("extra1s",1000,ONE),("lost80",0,D(".2")))


def allocation(tape,t,limit,size,buy,cfg):
    """Independent FIFO check, in exchange match time, identifying partial lots."""
    q=tape.at(t,cfg.age)
    if q is None or (q.bid if buy else q.ask)!=limit:
        raise ValueError("input no longer at touch")
    ahead=(q.bq if buy else q.aq)*cfg.ahead
    amount=ZERO
    first=latest=None
    late=0
    for trade in tape.between(t,t+cfg.wait+cfg.delay):
        if trade.sells!=buy or (trade.price>limit if buy else trade.price<limit):
            continue
        latest=max(latest or 0,trade.pub)
        if trade.price!=limit:
            ahead=ZERO
        left=trade.qty
        consume=min(ahead,left)
        ahead-=consume
        filled=min(left-consume,size-amount)
        if filled>0:
            first=trade.match if first is None else first
            amount+=filled
            late+=int(trade.match>=t+cfg.wait)
            if amount==size:
                break
    if not amount or first is None or latest is None:
        raise ValueError("partial mismatch")
    return amount,first,latest,late


def minimum_share(s,f,units,q,spot):
    """Uses only information preceding the decision, no realized fill or future book."""
    if min(units,q,s.aq,s.bq,f.aq,f.bq)<=0:
        raise ValueError("positive amounts only")
    return max(q/f.bq,units*(1-SPOT)/s.bq) if spot else max(units/s.aq,q/f.aq)


def reverse(a,spot,amount,limit,quote,keep):
    """After abandonment, reverse the single filled side at L1 or report why unavailable."""
    if a.inverse or not ZERO<keep<=ONE or min(amount,limit)<=0:
        raise ValueError("wrong case")
    if quote is None:
        return dict(result="QUOTE_GAP")
    if spot:
        units=floor(amount*(1-SPOT),a.spotlot)
        dust=amount*(1-SPOT)-units
        price,available=quote.bid,quote.bq
        allowed=a.spotmin<=units<=a.spotmax and price*units>=a.spotcash
        paid=amount*limit-price*units*(1-SPOT)
    else:
        units=amount
        dust=ZERO
        price,available=quote.ask,quote.aq
        allowed=(a.minimum<=units<=a.maximum and units%a.lot==0 and units*price>=a.notional)
        paid=amount*(price*(1+AGGRESSIVE)-limit*(1-PASSIVE))
    if not allowed:
        return dict(result="LOT_CHECK")
    if units>available*keep:
        return dict(result="INSUFFICIENT_L1")
    return dict(result="ESTIMATED",cost=float(paid),cost_bp=float(BP*paid/(amount*limit)),
                markout_bp=float(BP*(ONE-price/limit if spot else price/limit-ONE)),
                price=float(price),dust=float(dust))


def event(a,t,sb,fb,how,old,cfg=SETTING):
    if a.inverse or how not in ("SPOT","HEDGE"):
        raise ValueError("linear maker only")
    spot=how=="SPOT"
    row=attempt(a,sb,fb,t,cfg,how)
    if old["result"]!=row["result"] or abs(float(old["fill_fraction"] or 0)-row.get("fill_fraction",0))>1.e-9:
        raise ValueError("original outcome changed")
    state=row["result"]
    tag=dict(symbol=a.sym,decision=t,time=utc(t),method=how,original=state,
             pre_share=None,condition="NO_FILL",entry_change=float(old["gain_bp"]) if old["gain_bp"] else None)
    if "planned" not in row:
        tag["condition"]="INELIGIBLE"
        return tag,[]
    s,f=sb.at(t-cfg.delay,cfg.age),fb.at(t-cfg.delay,cfg.age)
    units,q=plan(a,s,f,how,cfg)
    tag["pre_share"]=float(minimum_share(s,f,units,q,spot))
    if not row.get("fill_fraction",0.):
        return tag,[]
    if state=="PAIRED":
        tag["condition"]="PAIRED"
        return tag,[]
    limit=s.bid if spot else f.ask
    qty=units if spot else q
    tape=sb if spot else fb
    amount,first,latest,late=allocation(tape,t+cfg.delay,limit,qty,spot,cfg)
    if ((amount==qty)!=(state!="PARTIAL") or bool(late)!=row["late"]
            or abs(float(amount/qty)-row["fill_fraction"])>1.e-10):
        raise ValueError("queue disagreement")
    if amount==qty:
        # Hypothetical rejection of the second side, round trip before attempting reversal.
        if row["hedge_at"]!=latest+2*cfg.delay:
            raise ValueError("clock mismatch")
        rescue=row["hedge_at"]+2*cfg.delay
        note="FULL_UNPAIRED"
    else:
        # Await cancel arrival and any later publication. No additional fill after cancel acceptance.
        rescue=max(t+cfg.wait+2*cfg.delay,latest)+2*cfg.delay
        note="PARTIAL"
    tag.update(condition=note,qty=float(amount),notional=float(amount*limit),
               fill_fraction=float(amount/qty),late_prints=late,first_utc=utc(first),reverse_utc=utc(rescue))
    trials=[]
    for code,lag,keep in EXIT:
        now=rescue+lag
        quote=tape.at(now,cfg.age) if now-t<10000 else None
        trial=reverse(a,spot,amount,limit,quote,keep)
        trials.append(dict(**tag,stress=code,unhedged_to_attempt_ms=now-first,**trial))
    return tag,trials


def combine(events,details,session,method,policy,retain,stress):
    def chosen(r):
        return (r["session"]==session and r["method"]==method and
                (retain is None or (r["pre_share"] is not None and r["pre_share"]<=float(retain))))
    batch=[r for r in events if chosen(r)]
    tries=[r for r in details if chosen(r) and r["stress"]==stress]
    c=Counter(r["condition"] for r in batch)
    states=Counter(r["result"] for r in tries)
    paired=c["PAIRED"]
    mismatches=c["PARTIAL"]+c["FULL_UNPAIRED"]
    if mismatches!=len(tries):
        raise ValueError("missing fallback trials")
    valid=[r for r in tries if r["result"]=="ESTIMATED"]
    amount=sum(r["notional"] for r in valid)
    cost=sum(r["cost"] for r in valid)
    eligible=sum(r["pre_share"] is not None for r in batch)
    gain=[r["entry_change"] for r in batch if r["entry_change"] is not None]
    trial=metrics([r["unhedged_to_attempt_ms"] for r in tries])
    money=metrics([r["cost_bp"] for r in valid])
    return dict(session=session,method=method,policy=policy,stress=stress,retained_decisions=len(batch),
        possible=eligible,pairs=paired,partial=c["PARTIAL"],unpaired=c["FULL_UNPAIRED"],detached=mismatches,
        conditional=mismatches/(mismatches+paired) if mismatches+paired else None,
        comparable=len(gain),entry_change_median=metrics(gain)["median"] if gain else None,
        delayed_prints=sum(r["late_prints"]>0 for r in tries),estimated=len(valid),
        rejected=mismatches-len(valid),l1_thin=states["INSUFFICIENT_L1"],quote_gaps=states["QUOTE_GAP"],
        size_checks=states["LOT_CHECK"],lost=sum(r["cost"]>0 for r in valid),
        first_to_attempt_median_ms=trial.get("median"),first_to_attempt_p95_ms=trial.get("p95"),
        cost_usd=cost if valid else None,priced_dollars=amount if valid else None,
        weighted_bp=10000*cost/amount if valid else None,median_bp=money.get("median"),
        p95_bp=money.get("p95"),max_bp=max((r["cost_bp"] for r in valid),default=None))


def build(out):
    out=Path(out)
    saved={}
    with (out/"queue_trials.csv").open(encoding="utf-8-sig",newline="") as stream:
        for r in csv.DictReader(stream):
            if r["market"]=="linear" and r["method"] in ("SPOT","HEDGE"):
                key=(r["session"],r["symbol"],int(r["decision"]),r["method"])
                if key in saved:
                    raise ValueError("duplicate")
                saved[key]=r
    market=[a for a in assets() if not a.inverse]
    events=[]
    attempts=[]
    for session in ("main","roll"):
        for tapes,stats,clocks in chunks(CAPTURE/"queue"/session):
            skip={(r["market"],r["symbol"]) for r in stats if r["regressed"]}
            for a in market:
                b,f=("spot",a.coin+"USDT"),(a.group,a.sym)
                for t in clocks:
                    for side in ("SPOT","HEDGE"):
                        ref=saved.pop((session,a.sym,t,side))
                        if b in skip or f in skip:
                            if ref["result"]!="INPUT_GAP":
                                raise ValueError("uncertain clock")
                            row=dict(symbol=a.sym,decision=t,time=utc(t),method=side,original="INPUT_GAP",
                                     condition="INELIGIBLE",pre_share=None,entry_change=None)
                            checks=[]
                        else:
                            row,checks=event(a,t,tapes[b],tapes[f],side,ref)
                        events.append(dict(session=session,**row))
                        attempts.extend(dict(session=session,**r) for r in checks)
    if saved or not attempts:
        raise ValueError("incomplete replay")
    grid=[combine(events,attempts,name,method,p,h,s) for name in ("main","roll")
          for method in ("SPOT","HEDGE") for p,h in TESTS for s,_,_ in EXIT]
    for key,rows in (("decisions",events),("costs",attempts),("grid",grid)):
        export_csv(out/("orphan_"+key+".csv"),rows)
    return artifact(out,"orphan",dict(linear_only=True,conclusions_about_fills=False,rows=len(events),
                    single_leg_probes=len(attempts),grid=grid))
