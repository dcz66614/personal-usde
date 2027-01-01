"""Microstructure falsification of the apparently profitable inverse bar strategy.

Conditional quotes are taken on a fixed exchange clock. An unverified archive,
missing side, old quote, or an insufficient level never earns a zero return.
"""
from __future__ import annotations
from collections import Counter
from functools import lru_cache
from pathlib import Path
from .common import CAPTURE, day, HOUR, read, metrics, export_csv, artifact, utc, avg
from .collect_sync import path, sample, plan, KINDS, ms, DELAYS
from .premium import premium


def ticks(tape,t,side):
    if not tape or tape.get("missing"):
        return dict(status="MISSING")
    choice=[x for x in tape["rows"] if t<=x[0]<t+HOUR]
    if not choice:
        return dict(status="NO_PRINT")
    first=choice[0]
    visible=[x for x in choice if not x[4] and x[3]==side and x[0]<t+300_000]
    return dict(status="OBSERVED",first_sec=(first[0]-t)/1e3,first_px=first[1],first_qty=first[2],
                first_side=first[3],first_rpi=first[4],side_5min=sum(x[2] for x in visible),
                first_sec_same=(visible[0][0]-t)/1e3 if visible else None)



def prior_receipt(f,t,px):
    before=[x for x in f.get("rows",[]) if x[0]<t]
    if not before:
        return dict(previous_s=None,previous_match=None)
    last=before[-1]
    return dict(previous_s=(t-last[0])/1000,previous_match=abs(premium(px,last[1]))<.0001)


def continuity(trades):
    from .hourly import series
    from .common import START
    clock=Counter()
    for coin in sorted({x["coin"] for x in trades}):
        z=series(coin,"Bybit")
        for row in trades:
            if row["coin"]!=coin:
                continue
            i=(ms(row["t"])-START)//HOUR
            if i>0 and z[i-1] and z[i]:
                row["same_spot"]=z[i].so==z[i-1].sc
                row["same_inverse"]=z[i].fo==z[i-1].fc
                clock["known"]+=1
                clock["spot"]+=int(row["same_spot"])
                clock["inverse"]+=int(row["same_inverse"])
    return dict(clock)


def execution_ticks(material,tr):
    coin=tr["coin"]
    rows=[]
    for tag,direction,side in (("opened",1,"entry"),("closed",-1,"exit")):
        t=ms(tr[tag])
        s=ticks(material(coin,t,"tape_spot"),t,direction)
        f=ticks(material(coin,t,"tape_inverse"),t,-direction)
        good=s["status"]==f["status"]=="OBSERVED"
        fs=float(tr[side+"_spot"])/(1+direction*.0005)
        ff=float(tr[side+"_perp"])/(1-direction*.0005)
        rows.append(dict(**prior_receipt(material(coin,t,'tape_inverse'),t,ff),coin=coin,t=tr[tag],phase=side,face=float(tr["face"]),
                         aligned=good,entry_proxy_usd=float(tr["pnl"]) if side=="entry" else None,
                         clock_diff=abs(s["first_sec"]-f["first_sec"]) if good else None,
                         spot_first_error_bp=premium(fs,s["first_px"]) if good else None,
                         future_first_error_bp=premium(ff,f["first_px"]) if good else None,
                         matched_face_5min=f["side_5min"]>=float(tr["face"]) if good else None,
                         **{"spot_"+k:v for k,v in s.items()},**{"future_"+k:v for k,v in f.items()}))
    return rows


def point(dataset,target):
    if dataset.get("missing"):
        return dict(status=dataset["missing"])
    hits=[x for x in dataset["rows"] if x["target"]==target]
    if len(hits)!=1:
        raise ValueError("lost or duplicated capture")
    return hits[0]


def quote(s,f):
    status="OK"
    for prefix,b in (("spot",s),("future",f)):
        if b["status"]!="OK":
            status=prefix+"_"+b["status"]
            break
    if status!="OK":
        return dict(status=status)
    if f["target"]!=s["target"]:
        raise ValueError("misaligned slate")
    t=s["target"]
    ages=[(t-min(b["ts"],b.get("cts") or b["ts"]))/1000 for b in (s,f)]
    return dict(status="OK",spot_age=ages[0],future_age=ages[1],
                engine_clock=bool(s.get("cts") and f.get("cts")),
                asynchronous_sec=abs(s["ts"]-f["ts"])/1000,
                entry_bp=premium(s["a"][0][0],f["b"][0][0]),
                exit_bp=premium(s["b"][0][0],f["a"][0][0]),
                future_width_bp=premium(f["b"][0][0],f["a"][0][0]),
                spot_width_bp=premium(s["b"][0][0],s["a"][0][0]),
                spot_bid=s["b"][0][0],spot_ask=s["a"][0][0],
                future_bid=f["b"][0][0],future_ask=f["a"][0][0])


def walk(levels,amount,inverse=False):
    if amount<=0:
        raise ValueError("amount")
    remaining=amount
    total=0.
    for p,q in levels:
        cut=min(remaining,q)
        total+=cut/p if inverse else cut*p
        remaining-=cut
        if remaining<=amount*1e-12:
            return (amount/total if inverse else total/amount)
    return None


def price(books,face,coin_per_usd,friction=0):
    """USD face -> harmonic inverse fill -> coin needed -> actual spot depth."""
    if face<=0 or friction<0 or friction>.01:
        raise ValueError("price scale")
    (s,f),(s2,f2)=books
    fee,fee_f,pad=.001,.00055,.03
    short=walk(f["b"],face,True)
    if short is None:
        return dict(result="SMALL_FUTURE_ENTRY")
    short*=1-friction
    need=face/short*(1+pad+fee_f)/(1-fee)
    buy=walk(s["a"],need)
    if buy is None:
        return dict(result="SMALL_SPOT_ENTRY")
    buy*=1+friction
    edge=premium(buy,short)
    back=walk(f2["a"],face,True)
    if back is None:
        return dict(result="SMALL_FUTURE_EXIT",edge=edge)
    back*=1+friction
    released=face*((1-fee_f)/back+pad/short+coin_per_usd)
    if released<=0:
        return dict(result="SOLVENCY_UNKNOWN",edge=edge)
    sell=walk(s2["b"],released)
    if sell is None:
        return dict(result="SMALL_SPOT_EXIT",edge=edge)
    sell*=1-friction
    net=released*sell*(1-fee)-need*buy
    return dict(result="PRICED",edge=edge,cost=need*buy,exit=premium(sell,back),
                net=net,net_face_bp=net/face*1e4,
                spot_buy=buy,spot_sell=sell,future_short=short,future_back=back)


def fresh(q,age):
    return q["status"]=="OK" and (age is None or max(q["spot_age"],q["future_age"])<=age)


def summarize(rows,delay,age,scale):
    a=[x for x in rows if x["delay_ms"]==delay and x["scale"]==scale]
    ready=[x for x in a if fresh(x["opened"],age)]
    retained=[x for x in ready if x["opened"]["entry_bp"]>=65]
    repeat=[x for x in retained if fresh(x["signal_end"],age) and x["signal_end"]["entry_bp"]>=65]
    both=[x for x in ready if fresh(x["closed"],age)]
    priced=[x for x in both if x.get("result")=="PRICED"]
    return dict(delay_ms=delay,fresh_sec=age,scale=scale,total=len(a),ready=len(ready),
                unconfirmed=len(a)-len(ready),open_above_65=len(retained),signal_and_open=len(repeat),
                open_positive=sum(x["opened"]["entry_bp"]>0 for x in ready),
                both=len(both),priced=len(priced),
                depth_pass=sum(x["edge"]>=65 for x in priced),
                wins=sum(x["net"]>0 for x in priced),profit_5bp=sum(x["net_slip"]>0 for x in priced
                    if x.get("net_slip") is not None),
                first_edge=metrics(x["opened"]["entry_bp"] for x in ready),
                spread=metrics(x["opened"]["future_width_bp"] for x in ready),
                net_face_bp=metrics(x["net_face_bp"] for x in priced),
                sum_proxy=sum(x["proxy_full"] for x in priced) if scale=="original" and priced else None,
                sum_repriced=sum(x["net"] for x in priced) if priced else None)

def build(out,source=None):
    rows=sample(source if source else out)
    root=CAPTURE/"sync"
    items=plan(rows)
    if read(root/"plan.json")!=items:
        raise ValueError("selection drift")
    d={(x["asset"],x["day"]):x for x in items}
    @lru_cache(maxsize=12)
    def one(c,date,k):
        z=read(path(root,d[c,date],k))
        if z["plan"]!=d[c,date] or z["kind"]!=k:
            raise ValueError("pair identity")
        return z
    def material(c,t,k):
        return one(c,day(t),k)
    archive=[]
    for x in items:
        for k in KINDS:
            z=one(x["asset"],x["day"],k)
            archive.append(dict(coin=x["asset"],date=x["day"],kind=k,
                  status=z.get("missing","OK"),source=z["source"],sha256=z.get("sha256"),
                  nbytes=z.get("nbytes"),prefix=z.get("prefix_stats"),
                  original_ticks=z.get("full_rows"),late=z.get("out_of_order_or_bounds")))
    trades,executions,quotes=[],[],[]
    for tr in rows:
        c=tr["coin"]
        trades.extend(execution_ticks(material,tr))
        funding=float(tr["funding"])/float(tr["face"])/float(tr["exit_spot"])
        for delay in DELAYS:
            data=dict(coin=c,entry=tr["opened"],end=tr["closed"],proxy_full=float(tr["pnl"]),
                      delay_ms=delay,face_full=float(tr["face"]))
            pairs=[]
            for name in ("signal_end","opened","closed"):
                t=ms(tr[name])
                pair=[point(material(c,t,k),t+delay) for k in ("book_spot","book_inverse")]
                if name!="signal_end":
                    pairs.append(pair)
                data[name]=quote(*pair)
                quotes.append(dict(coin=c,phase=name,t=utc(t+delay),delay_ms=delay,
                                   **data[name],inverse_file=pair[1]["status"],spot_file=pair[0]["status"]))
            for name,face in (("25",25.),("100",100.),("original",float(tr["face"]))):
                z=dict(**data,scale=name,face=face)
                if all(fresh(z[phase],None) for phase in ("opened","closed")):
                    z.update(price(pairs,face,funding))
                    slipped=price(pairs,face,funding,.0005)
                    z["net_slip"]=slipped.get("net")
                    z["slip_state"]=slipped["result"]
                else:
                    z["result"]="UNVERIFIED"
                executions.append(z)
    summaries=[summarize(executions,delay,age,scale) for scale in ("25","100","original")
               for delay in DELAYS for age in (5,60,None)]
    ticks_known=[x for x in trades if x["aligned"]]
    audit=dict(continuity=continuity(trades),
               prev_time=metrics(x["previous_s"] for x in trades),
               prev_matches=sum(x["previous_match"] is True for x in trades),
               future_first_matches=sum(abs(x["future_first_error_bp"])<.0001 for x in ticks_known),
               spot_first_matches=sum(abs(x["spot_first_error_bp"])<.0001 for x in ticks_known),
               archive=len(archive),not_found=sum(x["status"]!="OK" for x in archive),
               nbytes=sum(x["nbytes"] or 0 for x in archive),
               observed=len(trades),aligned=len(ticks_known),
               mismatch=metrics(x["clock_diff"] for x in ticks_known),
               within_1=sum(x["clock_diff"]<=1 for x in ticks_known),
               within_10=sum(x["clock_diff"]<=10 for x in ticks_known),
               within_60=sum(x["clock_diff"]<=60 for x in ticks_known),
               side_face_300=sum(x["matched_face_5min"] for x in ticks_known),
               spot_error=metrics(abs(x["spot_first_error_bp"]) for x in ticks_known),
               future_error=metrics(abs(x["future_first_error_bp"]) for x in ticks_known),
               for_source="USD face, calendar-anchored conditional sample, no new fills inferred")
    for tag,table in (("archives",archive),("ticks",trades),("quotes",quotes),("execution",executions),
                      ("summary",summaries)):
        export_csv(Path(out)/("sync_"+tag+".csv"),table)
    return artifact(out,"sync",dict(audit=audit,conditions=summaries))


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    build(p.parse_args().out)
