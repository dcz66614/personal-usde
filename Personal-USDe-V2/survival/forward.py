"""Forward observation of persistent cash vs linear perpetual quotes, time and inventory limited."""
from __future__ import annotations
import argparse
from collections import Counter,defaultdict
from dataclasses import dataclass,replace
from decimal import Decimal
from functools import lru_cache
from math import floor, lcm
from pathlib import Path
from .common import read,CAPTURE,metrics,utc,export_csv,artifact,price,num
from .collect_after import VENUES,START,LAST,instrument
from .receipt_audit import observed_contracts,pairs,pages

PERIOD=300000
ACCEPT_EARLY=PERIOD*.8
ACCEPT_LATE=PERIOD*1.35
LIQUID_CASH=4.727


@dataclass(frozen=True)
class Study:
    face:int=100
    threshold:int=31
    consecutive:int=3
    costs:int=31
    lag:int=1
    keep:float=1.
    limit:int=24
    name:str="primary"

    def __post_init__(self):
        if (not 10<=self.face<=10000 or self.threshold not in (10,31,72)
            or self.costs not in (10,31,72) or not 0<self.keep<=1.
            or not 1<=self.consecutive<=6 or not 0<=self.lag<=3 or not 2<=self.limit<=24):
            raise ValueError("unsupported assumption")

    def fees(self):
        # The 72 bp test approximates 15 & 6 bp per leg plus 7.5 bp friction for each fill.
        return {31:(.001,.00055),72:(.00225,.00135),10:(.0003,.0002)}[self.costs]


def scenarios():
    r=[Study(face=f,threshold=h,costs=72 if h==72 else 31) for f in (20,100,500) for h in (10,31,72)]
    for h in (10,31):
        a=Study(threshold=h)
        r.extend((replace(a,consecutive=1,name="single"),
                  replace(a,lag=0,name="same_sample"),
                  replace(a,lag=2,name="lag_ten"),
                  replace(a,keep=.2,name="thin"),
                  replace(a,costs=10,name="optimistic_cost"),
                  replace(a,costs=72,name="stress_cost")))
    return r


def valid(x):
    """Survey quality is only as strong as the timestamps supplied by the venue."""
    v,c=x["venue"],x["coin"]
    sb,sa,bs,as_=x["spot_book"]
    fb,fa,bf,af=x["perp_book"]
    clocks=x["clocks"]
    strict={"Bybit":"PAGE_ONLY","OKX":"EXCHANGE_STAMPS","Binance":"NO_SPOT_CLOCK"}
    if (v not in VENUES or x["instrument"]!=instrument(v,c) or x["kind"]!="linear"
        or x["spot"]!=c+("-USDT" if v=="OKX" else "USDT")
        or not all(price(y) for y in (x["unit"],x["mark"],sb,sa,fb,fa))
        or not all(num(y) is not None and y>=0 for y in (bs,as_,bf,af))
        or not (sb<=sa and fb<=fa)
        or x["assumption"]!="USDT" or x["quality"]!=strict[v]
        or not 2<=len(clocks)<=3 or max(clocks)-min(clocks)>5000
        or x["asof"]-min(clocks)>20000 or max(clocks)-x["asof"]>2000
        or abs(x["edge"]-(fb/sa-1))>1.e-10 or abs(x["reverse_edge"]-(fa/sb-1))>1.e-10):
        raise ValueError("unverified pulse field")


def frames(scans):
    dates=[]
    observed=defaultdict(dict)
    for i,row in enumerate(scans):
        t=row["t"]
        if (row["period"]!=PERIOD or dates and t<=dates[-1] or
                not START<t<LAST+3600000):
            raise ValueError("time order")
        dates.append(t)
        for x in row["entries"]:
            if x["kind"]!="linear":
                continue
            valid(x)
            k=x["venue"],x["coin"]
            if i in observed[k] or not t-2000<=x["asof"]<=t+120000:
                raise ValueError("duplicate or late pulse")
            observed[k][i]=x
    return dates,dict(observed)


def aligned(x,y):
    return x is not None and y is not None and ACCEPT_EARLY<=y["asof"]-x["asof"]<=ACCEPT_LATE


@lru_cache(maxsize=20000)
def lot(spot,contract,unit,smarket,fmarket):
    """Smallest positive common multiple, including separately published market lots."""
    u=Decimal(str(unit))
    lattice=[Decimal(str(spot)),Decimal(str(contract))*u]
    if price(smarket):
        lattice.append(Decimal(str(smarket)))
    if price(fmarket):
        lattice.append(Decimal(str(fmarket))*u)
    if not all(x.is_finite() and x>0 and abs(x.as_tuple().exponent)<=20 for x in lattice):
        raise ValueError("invalid size precision")
    scale=10**max([0]+[-x.as_tuple().exponent for x in lattice])
    return lcm(*(int(x*scale) for x in lattice))/scale


def rules(x):
    s,f=x["spot_rules"],x["contract_rules"]
    if not all(price(a.get(k)) for a in (s,f) for k in ("step","minimum","maximum")):
        return None
    sv=x.get("spot_venue",x["venue"])
    for v,table in [(sv,s),(x["venue"],f)]:
        if v in ("Bybit","Binance") and price(table.get("min_value")) is None:
            return None
        if v=="Binance" and any(num(table.get(k)) is None or num(table.get(k))<0
                   for k in ("market_step","market_min","market_max")):
            return None
    return lot(s["step"],f["step"],x["unit"],s.get("market_step"),f.get("market_step"))


def qualifies(table,q,value):
    if q<float(table["minimum"])*(1.-1.e-9) or q>float(table["maximum"])*(1.+1.e-9):
        return False
    for k,z in (("market_min",q),("min_value",value)):
        if price(table.get(k)) and z<float(table[k])*(1.-1.e-9):
            return False
    for k,z in (("market_max",q),("max_value",value)):
        if price(table.get(k)) and z>float(table[k])*(1.+1.e-9):
            return False
    return True


def executable(x,q,mode,closing=False):
    step=rules(x)
    if not step or q<=0 or abs(q/step-round(q/step))>1.e-6:
        return "LIMIT_UNKNOWN"
    sb,sa,bs,as_=x["spot_book"]
    fb,fa,bf,af=x["perp_book"]
    px,sq,fx,fq=(sb,bs,fa,af) if closing else (sa,as_,fb,bf)
    if (not qualifies(x["spot_rules"],q,px*q)
        or not qualifies(x["contract_rules"],q/x["unit"],fx*q)):
        return "TRADE_SIZE"
    if not closing and not .80-1.e-10<=px*q/mode.face<=1.02+1.e-10:
        return "TARGET_DRIFT"
    spot_too_small=q>sq*mode.keep*(1.+1.e-10)
    perp_too_small=q>fq*x["unit"]*mode.keep*(1.+1.e-10)
    if spot_too_small or perp_too_small:
        return "BOTH_THIN" if spot_too_small and perp_too_small else "SPOT_THIN" if spot_too_small else "PERP_THIN"
    return None


def size(x,mode):
    step=rules(x)
    if not step:
        return 0.,"LIMIT_UNKNOWN"
    q=step*floor(mode.face/x["spot_book"][1]/step+1.e-10)
    if q<=0:
        return 0.,"TRADE_SIZE"
    return q,executable(x,q,mode)


def batches(by_i,mode):
    """A single decision on the first qualifying observation of each separate run."""
    run=0
    for i,x in sorted(by_i.items()):
        if not aligned(by_i.get(i-1),x):
            run=0
        run=run+1 if x["edge"]>mode.threshold/10000.+1.e-12 else 0
        if run==mode.consecutive:
            yield i


def settled(fees,held,q):
    """Surround both limits by a 60s exclusion zone. Mark notional on each actual receipt."""
    if fees is None:
        return None,"RATE_GAP"
    a,b=held[0]["asof"],held[-1]["asof"]
    total=paid=0.
    n=proxy=0
    for t,r,_,mark in fees:
        if min(abs(t-a),abs(t-b))<=60000:
            return None,"SETTLEMENT_EDGE"
        if not a<t<b:
            continue
        if r is None:
            return None,"RATE_GAP"
        if not price(mark):
            before=[x for x in held if 0<t-x["asof"]<=360000]
            if not before:
                return None,"MARK_GAP"
            mark=before[-1]["mark"]
            proxy+=1
        flow=mark*r*q
        total+=flow
        paid+=min(0.,flow)
        n+=1
    return (n,total,paid,proxy),None


def result(a,z,q,mode,flows):
    buy=a["spot_book"][1]
    sell=z["spot_book"][0]
    short=a["perp_book"][0]
    cover=z["perp_book"][1]
    ss,ff=mode.fees()
    basis=q*(short-buy+sell-cover)
    cost=q*((buy+sell)*ss+(short+cover)*ff)
    n,funding,negative,proxy=flows
    total=basis+funding-cost
    debit=q*buy
    reserve=(debit*(1+ss)+q*short*(LIQUID_CASH+ff))/.9
    return dict(used=debit,exposure=short*q,capital=reserve,entry_bp=a["edge"]*1e4,
            exit_bp=z["reverse_edge"]*1e4,basis=basis,gross_bp=basis/debit*1e4,
            funding=funding,receipts=n,negative=negative,mark_proxies=proxy,fee=cost,profit=total,
            net_bp=total/debit*1e4,capital_bp=total/reserve*1e4,crossed_midnight=a["asof"]<LAST<=z["asof"])


def episode(dates,k,by_i,signal,mode,fees):
    v,c=k
    s=by_i[signal]
    sv=s.get("spot_venue",v)
    log=dict(name=mode.name,face=mode.face,threshold=mode.threshold,costs=mode.costs,
             spot_venue=sv,venue=v,coin=c,quality=s["quality"],signal=signal,at=utc(s["asof"]),
             first_bp=by_i[signal-mode.consecutive+1]["edge"]*1.e4,
             signal_bp=s["edge"]*1.e4,signal_reverse=s["reverse_edge"]*1.e4,
             marked_bp=s["mark_edge"]*1.e4,holding=False,final=signal)
    q,error=size(s,mode)
    if error:
        return dict(log,state="SIGNAL_"+error)
    j=signal+mode.lag
    log.update(q=q,attempt=j,final=min(j,len(dates)-1))
    if j>=len(dates):
        return dict(log,state="RIGHT_CENSORED_BEFORE")
    for i in range(signal+1,j+1):
        if not aligned(by_i.get(i-1),by_i.get(i)):
            return dict(log,state="OPEN_TIME_GAP")
    a=by_i[j]
    log["at_open_bp"]=a["edge"]*10000.
    if a["edge"]<=mode.threshold/10000.+1.e-12:
        return dict(log,state="VANISHED")
    reason=executable(a,q,mode)
    if reason:
        return dict(log,state="OPEN_"+reason)
    log.update(holding=True,opened=utc(a["asof"]),latency_ms=a["asof"]-s["asof"])
    due=j+mode.limit
    tag="TIMEOUT"
    hold=[a]
    for idx in range(j+1,j+mode.limit+1):
        if idx>=len(dates):
            return dict(log,state="RIGHT_CENSORED",final=idx-1)
        current=by_i.get(idx)
        if not aligned(by_i.get(idx-1),current):
            return dict(log,state="HOLD_TIME_GAP",final=idx)
        hold.append(current)
        if current["asof"]-a["asof"]>mode.limit*PERIOD+30000:
            return dict(log,state="HORIZON_CLOCK_GAP",final=idx)
        if idx>=due:
            break
        if current["reverse_edge"]<=.0005+1.e-12:
            due=idx+1
            tag="NARROWED"
    denominator=a["perp_book"][0]
    log.update(final=idx,exit_reason=tag,exit_at=utc(current["asof"]),
               duration_ms=current["asof"]-a["asof"],peak_mark=max(x["mark"] for x in hold)/denominator)
    if log["peak_mark"]*1.05055>=1+.97*LIQUID_CASH-.01:
        return dict(log,state="OBSERVED_PRESSURE")
    end_gap=executable(current,q,mode,True)
    if end_gap:
        return dict(log,state="EXIT_"+end_gap)
    settled_value,fault=settled(fees,hold,q)
    if fault:
        return dict(log,state=fault)
    if (log["peak_mark"]*1.05055>=1+.97*LIQUID_CASH-.01+settled_value[2]/(q*denominator)):
        return dict(log,state="NEGATIVE_DEBIT_STRESS")
    return dict(log,state="MODELED",**result(a,current,q,mode,settled_value))


def seat(attempts):
    """Highest observed eligible quote, no view of the future, one seat. Unresolved holdings stop it."""
    busy=-1
    sequence=[]
    unsettled=False
    decisions=0
    for r in sorted(attempts,key=lambda x:(x["signal"],-x["signal_bp"],x["venue"],x["coin"],x["spot_venue"])):
        if r["signal"]<=busy or r["state"].startswith("SIGNAL_"):
            continue
        decisions+=1
        busy=r["final"]
        if r["state"]=="MODELED":
            sequence.append(r)
        elif r["holding"]:
            unsettled=True
            break
    return dict(attempts=decisions,pairs=len(sequence),unknown_held=unsettled,
              profit=sum(r["profit"] for r in sequence) if sequence and not unsettled else None,
              max_committed=max((r["capital"] for r in sequence),default=None),
              closed_coins=[r["coin"] for r in sequence])


def describe(mode,surface,tally,attempts):
    done=[x for x in attempts if x["state"]=="MODELED"]
    held=[x for x in attempts if x["holding"]]
    eligible=[x for x in attempts if not x["state"].startswith("SIGNAL_")]
    d=dict(name=mode.name,threshold=mode.threshold,consecutive=mode.consecutive,
         face=mode.face,costs=mode.costs,lag=mode.lag,scope=surface,
         readings=tally,episodes=len(attempts),symbols=len({r["coin"] for r in attempts}),
         signal_liquid=len(eligible),opened=len(held),modeled=len(done),unresolved=len(held)-len(done),
         positive=sum(r["profit"]>0 for r in done),with_fees=sum(r["receipts"]>0 for r in done),
         cross_zero=sum(r["crossed_midnight"] for r in done),states=dict(Counter(x["state"] for x in attempts)),
         quote_bp=metrics(x["signal_bp"] for x in attempts),basis_bp=metrics(x["gross_bp"] for x in done),
         net_bp=metrics(x["net_bp"] for x in done),capital_bp=metrics(x["capital_bp"] for x in done),
         single_seat=seat(attempts))
    if d["modeled"]+d["unresolved"]!=d["opened"] or sum(d["states"].values())!=d["episodes"]:
        raise ValueError("attempt accounting")
    return d


def analyze(dates,by,receipts,modes=None):
    reports=[]
    attempts=[]
    for m in (scenarios() if modes is None else modes):
        lines=[]
        tally=Counter()
        for key,data in sorted(by.items()):
            v,c=key
            tally[v]+=sum(x["edge"]>m.threshold/10000.+1.e-12 for x in data.values())
            for i in batches(data,m):
                lines.append(episode(dates,key,data,i,m,receipts.get(key)))
        attempts.extend(lines)
        reports.append(describe(m,"all",sum(tally.values()),lines))
        if m.name=="primary":
            for v in VENUES:
                reports.append(describe(m,v,tally[v],[r for r in lines if r["venue"]==v]))
    return reports,attempts


def build(out):
    scans=read(CAPTURE/"muse/night_survey.json.gz")["scans"]
    raw,_,gaps=pages()
    verified,events,summary=pairs(observed_contracts(scans),raw,gaps)
    dates,by=frames(scans)
    stats,attempts=analyze(dates,by,verified)
    overview=[]
    for (v,c),data in sorted(by.items()):
        vals=list(data.values())
        overview.append(dict(venue=v,coin=c,quality=vals[0]["quality"],n=len(vals),
             positive=sum(x["edge"]>0 for x in vals),above10=sum(x["edge"]>.001+1.e-12 for x in vals),
             above31=sum(x["edge"]>.0031+1.e-12 for x in vals),above72=sum(x["edge"]>.0072+1.e-12 for x in vals),
             high=max(x["edge"] for x in vals),reviewed_rate=(v,c) in verified))
    export_csv(out/"forward_names.csv",overview)
    export_csv(out/"forward_trials.csv",attempts,keys=None if attempts else ["name","coin","state"])
    export_csv(out/"forward_summary.csv",stats)
    return artifact(out,"forward",dict(samples=len(scans),begin=utc(dates[0]),end=utc(dates[-1]),
              time_step=metrics((t-s)/1000 for s,t in zip(dates,dates[1:])),contracts=len(by),
              observed=sum(len(x) for x in by.values()),verified_rates=len(verified),
              snapshot_gap_count=sum(not ACCEPT_EARLY<=b-a<=ACCEPT_LATE for a,b in zip(dates,dates[1:])),
              coverage=dict(Counter(v for v,c in by)),summary=stats,
              note="Only observed pairs. Hypothetical common quantity. No live orders, intrabar margin proof or annualization."))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    r=build(cli.parse_args().out)
    print(r["samples"],r["contracts"],r["observed"],r["verified_rates"])
