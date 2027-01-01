"""Opening friction only. Hypothetical orders never reach an exchange."""
from __future__ import annotations
import argparse
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal as D, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path
from .common import CAPTURE, artifact,atlas,export_csv,read,utc,metrics
from .queue_tape import chunks,verify
from .collect_queue import TICKERS

ONE=D(1)
BP=D(10000)
SPOT=D(".001")
AGGRESSIVE=D(".00055")
PASSIVE=D(".0002")
PAD=D(".003")
ZERO=D(0)


@dataclass(frozen=True)
class Asset:
    group:str
    sym:str
    coin:str
    spotlot:D
    spotmin:D
    spotcash:D
    spotmax:D
    lot:D
    minimum:D
    notional:D
    maximum:D

    @property
    def inverse(self):
        return self.group=="inverse"


@dataclass(frozen=True)
class Scenario:
    name:str
    budget:int=100
    delay:int=100
    keep:D=ONE
    ahead:D=ONE
    wait:int=3000
    age:int=3000


CASES=(Scenario("main"),Scenario("quarter",25),Scenario("larger",500),
       Scenario("fast",delay=20),Scenario("slow",delay=500),Scenario("retained_20",keep=D(".2")),
       Scenario("front",ahead=ZERO),Scenario("hidden",ahead=D("2")),
       Scenario("fresher",age=500),Scenario("one_second",wait=1000))


def assets():
    def load(suffix):
        return {x["symbol"]:x for x in atlas("by_"+suffix+"spec")["result"]["list"]}
    spot=load("spot")
    ans=[]
    for group in ("linear","inverse"):
        fut=load("lin" if group=="linear" else "inv")
        for name in TICKERS[group]:
            h=fut[name]
            c=h["baseCoin"]
            l=spot[c+"USDT"]
            if h["status"]!="Trading" or l["status"]!="Trading" or h["quoteCoin"]!=(
                    "USD" if group=="inverse" else "USDT") or l["baseCoin"]!=c:
                raise ValueError("product mismatch")
            s,v=l["lotSizeFilter"],h["lotSizeFilter"]
            ans.append(Asset(group,name,c,D(s["basePrecision"]),D(s["minOrderQty"]),
                       D(s["minOrderAmt"]),min(D(s[k]) for k in ("maxMarketOrderQty","maxLimitOrderQty")),
                       D(v["qtyStep"]),D(v["minOrderQty"]),D(v["minNotionalValue"]),
                       min(D(v[k]) for k in ("maxOrderQty","maxMktOrderQty"))))
    return ans


def floor(value,step):
    return (value/step).to_integral_value(rounding=ROUND_FLOOR)*step


def ceil(value,step):
    return (value/step).to_integral_value(rounding=ROUND_CEILING)*step


def required(a,q,f,fee):
    return q/f*(1+fee+PAD) if a.inverse else q


def plan(a,s,f,how,cfg):
    ps=s.bid if how=="SPOT" else s.ask
    pf=f.ask if how=="HEDGE" else f.bid
    fee=PASSIVE if how=="HEDGE" else AGGRESSIVE
    q=floor(D(cfg.budget)/(1 if a.inverse else s.ask),a.lot)
    units=ceil(required(a,q,pf,fee)/(1-SPOT),a.spotlot)
    if not D(".80")*cfg.budget<=units*ps<=D("1.02")*cfg.budget:
        return "SIZE"
    if not valid(a,units,q,ps,pf):
        return "LOT"
    return units,q


def valid(a,units,q,ps,pf):
    return (a.spotmin<=units<=a.spotmax and units*ps>=a.spotcash and
            a.minimum<=q<=a.maximum and q*(1 if a.inverse else pf)>=a.notional)


def queue(book,arrival,limit,amount,buy,cfg):
    """Only prints reduce queue. Trade-through counts at most the published volume."""
    q=book.at(arrival,cfg.age)
    if q is None:
        return dict(result="QUEUE_GAP")
    if (buy and q.ask<=limit) or (not buy and q.bid>=limit):
        return dict(result="POST_CANCEL")
    if (q.bid if buy else q.ask)!=limit:
        # Beyond L1, or improves the BBO and changes the subsequent matching path.
        return dict(result="MOVED")
    ahead=(q.bq if buy else q.aq)*cfg.ahead
    stop=arrival+cfg.wait
    # Cancel is requested at stop. A fill before its hypothetical arrival remains exposure.
    done=ZERO
    first=late=seen=0
    through=False
    ready=None
    for tr in book.between(arrival,stop+cfg.delay):
        if tr.sells!=buy or (tr.price!=limit and (tr.price>limit)==buy):
            continue
        available=tr.qty
        seen=max(seen,tr.pub)
        if tr.price==limit:
            used=min(ahead,available)
            ahead-=used
            available-=used
        else:
            through=True
            ahead=ZERO
        if not available:
            continue
        if tr.match>=stop:
            late=1
        if not first:
            first=tr.match
        done+=min(amount-done,available)
        if done==amount:
            ready=seen
            break
    state="COMPLETE" if ready else "PARTIAL" if done else "NO_PRINT_FILL"
    d=dict(result=state,fill_fraction=float(done/amount),through=through,late=bool(late))
    if first:
        d.update(first_ms=first-arrival)
    if ready:
        d.update(full_ms=ready-arrival,hedge_at=ready+2*cfg.delay,
                 exposure_ms=ready+2*cfg.delay-first)
    return d


def economics(a,q,s,f,ps,pf,ff,keep):
    # Only the matched quantity. Dust and reserve are tracked separately and never called income.
    matched=q*(1+ff)/pf if a.inverse else q
    price=matched*ps/(1-SPOT)
    proceeds=q if a.inverse else q*pf*(1-ff)
    usd=(q/f.ask*(1-AGGRESSIVE) if a.inverse else q)
    back=usd*s.bid*(1-SPOT)
    if not a.inverse:
        back+=proceeds-q*f.ask*(1+AGGRESSIVE)
    can_sell=(s.bq*keep>=usd and f.aq*keep>=q and usd*s.bid>=a.spotcash and usd>=a.spotmin
              and valid(a,usd,q,s.bid,f.ask))
    return dict(entry_bp=float(BP*(proceeds/price-1)),
                unwind_bp=float(BP*(back/price-1)) if can_sell else None)


def attempt(a,sb,fb,t,cfg,how):
    """t is a decision clock on the same hypothetical venue timeline as publications."""
    d=dict(decision=t,symbol=a.sym,market=a.group,method=how)
    def end(tag):
        d["result"]=tag
        return d
    s=sb.at(t-cfg.delay,cfg.age)
    f=fb.at(t-cfg.delay,cfg.age)
    if not s or not f:
        return end("INPUT_GAP")
    size=plan(a,s,f,how,cfg)
    if isinstance(size,str):
        return end(size)
    units,q=size
    arrival=t+cfg.delay
    d.update(planned=float(q),spot_units=float(units))
    if how!="BOTH":
        passive_spot=how=="SPOT"
        path=(queue(sb,arrival,s.bid,units,True,cfg) if passive_spot else
              queue(fb,arrival,f.ask,q,False,cfg))
        d.update(path)
        if d["result"]!="COMPLETE":
            return d
        if d["exposure_ms"]>cfg.wait+3*cfg.delay or d["hedge_at"]-t>=10000:
            return end("LATE_REPORT")
        arrival=d["hedge_at"]
    S=sb.at(arrival,cfg.age)
    F=fb.at(arrival,cfg.age)
    if not S or not F:
        return end("HEDGE_GAP")
    ps=s.bid if how=="SPOT" else S.ask
    pf=f.ask if how=="HEDGE" else F.bid
    if how!="SPOT" and S.aq*cfg.keep<units:
        return end("SPOT_THIN")
    if how!="HEDGE" and F.bq*cfg.keep<q:
        return end("HEDGE_THIN")
    if not valid(a,units,q,ps,pf):
        return end("LOT_AFTER")
    ff=PASSIVE if how=="HEDGE" else AGGRESSIVE
    diff=units*(1-SPOT)-required(a,q,pf,ff)
    d.update(paid=float(units*ps),spare_usd=float(diff*S.bid))
    if diff<0:
        return end("RESERVE_GAP")
    d.update(economics(a,q,S,F,ps,pf,ff,cfg.keep))
    if how=="SPOT":
        d["markout_bp"]=float(BP*((S.bid+S.ask)/(2*ps)-1))
    if how=="HEDGE":
        d["markout_bp"]=float(BP*(1-(F.bid+F.ask)/(2*pf)))
    return end("PAIRED")



def samples(a,sb,fb,t,cfg):
    both=attempt(a,sb,fb,t,cfg,"BOTH")
    yield both
    for method in ("SPOT","HEDGE"):
        d=attempt(a,sb,fb,t,cfg,method)
        if d["result"]==both["result"]=="PAIRED" and both["planned"]==d["planned"]:
            d["gain_bp"]=d["entry_bp"]-both["entry_bp"]
            d["excess_unwind_bp"]=(None if d["unwind_bp"] is None or both["unwind_bp"] is None else
                                   d["unwind_bp"]-both["unwind_bp"])
        yield d


def summarize(rows):
    states=Counter(r["result"] for r in rows)
    fills=[r for r in rows if r.get("fill_fraction")==1]
    okay=[r for r in rows if r["result"]=="PAIRED"]
    return dict(decisions=len(rows),eligible=len(rows)-sum(states.get(k,0) for k in ("LOT","SIZE","INPUT_GAP")),
                pairs=len(okay),active_changes=sum(r.get("late",False) for r in rows),
                complete=len(fills),unpaired_full=len(fills)-sum("fill_fraction" in r for r in okay),
                partial=states["PARTIAL"],no_fill=states["NO_PRINT_FILL"],moved=states["MOVED"],
                post_cancel=states["POST_CANCEL"],crossed=sum(r.get("through",False) for r in fills),
                entry_positive=sum(r["entry_bp"]>0 for r in okay),
                unwind_positive=sum((r["unwind_bp"] or 0)>0 for r in okay),
                gain_positive=sum(r.get("gain_bp",0)>0 for r in okay),
                states=dict(sorted(states.items())),
                **{col:metrics([r.get(col) for r in rows]) for col in (
                   "entry_bp","unwind_bp","markout_bp","gain_bp","excess_unwind_bp",
                   "exposure_ms","first_ms","full_ms","spare_usd")})


def compact(row):
    d={}
    for k,v in row.items():
        if isinstance(v,dict) and "median" in v:
            d.update({k+"_"+j:v[j] for j in ("n","median","p05","p95","mean")})
        else:
            d[k]=v
    return d


def window(folder,name,summary,detail,audit,grid,records):
    meta,_=verify(folder)
    pairs=assets()
    trials={(a.sym,cfg.name,side):[] for a in pairs for cfg in CASES for side in ("BOTH","SPOT","HEDGE")}
    times=[]
    for tapes,stats,clocks in chunks(folder):
        audit.extend(dict(session=name,**r) for r in stats)
        times.extend(clocks)
        skip={(r["market"],r["symbol"]) for r in stats if r["regressed"]}
        for a in pairs:
            b=("spot",a.coin+"USDT")
            f=(a.group,a.sym)
            for cfg in CASES:
                for t in clocks:
                    if b in skip or f in skip:
                        samples_at_t=[dict(decision=t,symbol=a.sym,market=a.group,method=m,
                                           result="INPUT_GAP") for m in ("BOTH","SPOT","HEDGE")]
                    else:
                        samples_at_t=samples(a,tapes[b],tapes[f],t,cfg)
                    for row in samples_at_t:
                        trials[a.sym,cfg.name,row["method"]].append(row)
                        if cfg.name=="main":
                            detail.append(dict(session=name,**row))
    for a in pairs:
        for cfg in CASES:
            for m in ("BOTH","SPOT","HEDGE"):
                rows=trials[a.sym,cfg.name,m]
                s=dict(session=name,symbol=a.sym,market=a.group,method=m,setting=cfg.name,**summarize(rows))
                grid.append(compact(s))
                if cfg.name=="main":
                    summary.append(s)
    records.append(dict(session=name,begin=utc(meta["begin"]),end=utc(meta["until"]),decisions=len(times),
                        received=sum(meta["public_rows"].values()),first=utc(min(times)) if times else None,
                        last=utc(max(times)) if times else None,events=Counter(x["state"] for x in meta["events"])))


def build(out,folders=None):
    folders=folders or [(n,CAPTURE/"queue"/n) for n in ("main","roll")]
    summary,detail,audit,grid,records=[],[],[],[],[]
    for name,folder in folders:
        window(folder,name,summary,detail,audit,grid,records)
    export_csv(out/"queue_trials.csv",detail)
    export_csv(out/"queue_summary.csv",grid)
    export_csv(out/"queue_quality.csv",audit)
    result=dict(observations=records,main=summary,
                note="Friction only. L1, no hidden ranks or executions. Permissive displayed-quantity upper bounds, not income.")
    return artifact(out,"queue_study",result)


if __name__=="__main__":
    a=argparse.ArgumentParser()
    a.add_argument("out",type=Path)
    a.add_argument("--pilot",type=Path)
    args=a.parse_args()
    print(build(args.out,[("pilot",args.pilot)] if args.pilot else None)["observations"])
