"""Audit dated entry/exit prices for offset zero; no extrapolation to other paths."""
from __future__ import annotations
from collections import Counter
from functools import lru_cache
from .common import CAPTURE, metrics, export_csv, artifact, day, read
from .collect_corebook import members, groups
from .collect_sync import path, ms, DELAYS, KINDS
from .sync import point, price, quote, fresh, execution_ticks, continuity, premium


def spot_print(r,t,direction,seconds=60):
    """Adverse non-RPI taker print, only within a backward-looking window.

    Quantity is a diagnostic, never a claim that the printed volume is still there.
    """
    if r.get("missing"):
        return None
    seen=[x for x in r["rows"] if t-seconds*1000<x[0]<=t and not x[4] and x[3]==direction]
    if not seen:
        return None
    price=(max if direction==1 else min)(x[1] for x in seen)
    qty=sum(x[2] for x in seen)
    return dict(status="PRINT",ts=seen[-1][0],px=price,qty=qty,
                a=[(price,qty)] if direction==1 else [],
                b=[(price,qty)] if direction==-1 else [])


def precheck(f,t,age):
    return f.get("status")=="OK" and (
        age is None or t-min(f["ts"],f.get("cts") or f["ts"])<=1000*age)


def paired(material,tr,delay):
    details=[]
    for side,direction in (("start",1),("end",-1)):
        c=tr["coin"]
        when=ms(tr[side])
        at=when+delay
        data={k:material(c,when,k) for k in ("book_spot","book_inverse","tape_spot")}
        s=point(data["book_spot"],at)
        f=point(data["book_inverse"],at)
        alt=spot_print(data["tape_spot"],at,direction)
        details.append(dict(s=s,f=f,alt=alt,t=at,display=quote(s,f)))
    return details


def study(d,tag,age):
    f=d["f"]
    if not precheck(f,d["t"],age):
        return None
    if tag=="PRINT_ONLY":
        return (d["alt"],f) if d["alt"] else None
    if tag!="BOOK_ONLY":
        raise ValueError("separate diagnostics")
    if not fresh(d["display"],age):
        return None
    return d["s"],f


def reprice(terms,tr,tag,age,face,slip):
    i,o=[study(k,tag,age) for k in terms]
    detail=dict(entry_ready=bool(i),exit_ready=bool(o),entry_gap=terms[0]["display"]["status"],
                exit_gap=terms[1]["display"]["status"])
    if not i or not o:
        return dict(**detail,result="UNVERIFIED")
    credit=tr["funding"]/tr["exit_spot"]/tr["face"]
    row=price([i,o],face,credit,slip)
    if row["result"]!="PRICED":
        return dict(**detail,**row)
    basis=tr["pnl"]*face/tr["face"]
    return dict(**detail,**row,old=basis,change=row["net"]-basis,
                cost_delta=row["cost"]-tr["used"]*face/tr["face"],
                changed_sign=(row["net"]>0)!=(basis>0))


def summarize(rows):
    groups={}
    for row in rows:
        groups.setdefault(tuple(row[k] for k in ("year","delay","method","age","scale","slip")),[]).append(row)
    sums=[]
    for (y,d,tag,age,scale,slip),subset in groups.items():
        valid=[r for r in subset if r["result"]=="PRICED"]
        def total(k):
            return sum(x[k] for x in valid) if valid else None
        sums.append(dict(year=y,delay=d,method=tag,age=age,scale=scale,slip=slip,all=len(subset),
             entry=sum(x["entry_ready"] for x in subset),exit=sum(x["exit_ready"] for x in subset),
             ready=sum(x["entry_ready"] and x["exit_ready"] for x in subset),
             priced=len(valid),incomplete=len(subset)-len(valid),
             positive=sum(x["net"]>0 for x in valid),changed=sum(x["changed_sign"] for x in valid),
             old=total("old"),net=total("net"),increment=total("change"),
             peak_additional=max((r["cost_delta"] for r in valid),default=None),
             pnl_per_face=metrics(x["net_face_bp"] for x in valid)))
    return sums


def build(out):
    root=CAPTURE/"corebook"
    rows=members()
    scope=groups(rows)
    if scope!=read(root/"plan.json"):
        raise ValueError("exposure changed")
    index={(it["asset"],it["day"]):it for it in scope}
    @lru_cache(maxsize=10)
    def material(c,t,k):
        entry=index[c,day(t)]
        r=read(path(root,entry,k))
        if r["plan"]!=entry or r["kind"]!=k:
            raise ValueError("different event clock")
        return r
    sizes=Counter()
    archives=[]
    for item in scope:
        for kind in KINDS:
            r=material(item["asset"],item["anchors"][0],kind)
            status=r.get("missing","OK")
            archives.append(dict(coin=item["asset"],date=item["day"],kind=kind,
                                 status=status,source=r["source"],sha256=r.get("sha256"),
                                 nbytes=r.get("nbytes"),prefix=r.get("prefix_stats")))
            sizes[status]+=1
    prices,quotes,tape=[],[],[]
    for tr in rows:
        tape.extend(dict(year=tr["year"],**row) for row in
                    execution_ticks(material,dict(**tr,opened=tr["start"],closed=tr["end"])))
        for delay in DELAYS:
            labels=dict(year=tr["year"],coin=tr["coin"],begin=tr["start"],end=tr["end"],
                        delay=delay,reason=tr["reason"])
            terms=paired(material,tr,delay)
            for side,x in zip(("entry","exit"),terms):
                quotes.append(dict(**labels,stage=side,spot_state=x["s"]["status"],
                                   inverse_state=x["f"]["status"],**x["display"]))
            for tag in ("BOOK_ONLY","PRINT_ONLY"):
                for age in (5,60,None):
                    for scale in ("100","original"):
                        qty=100. if scale=="100" else tr["face"]
                        for slip in (0.,.0005,.002):
                            p=reprice(terms,tr,tag,age,qty,slip)
                            prices.append(dict(**labels,method=tag,age=age,scale=scale,face=qty,slip=slip,**p))
    sums=summarize(prices)
    sample=[x for x in tape if x["aligned"]]
    audit=dict(states=dict(sizes),nbytes=sum(q["nbytes"] or 0 for q in archives),
               continuity=continuity(tape),prior_matches=sum(x["previous_match"] is True for x in tape),
               prior_age=metrics(x["previous_s"] for x in tape),clock=metrics(x["clock_diff"] for x in sample),
               side_5min=sum(x["matched_face_5min"] for x in sample))
    for tag,table in (("positions",rows),("archives",archives),("quotes",quotes),
                      ("tape",tape),("fills",prices),("summary",sums)):
        export_csv(out/("corebook_"+tag+".csv"),table)
    return artifact(out,"corebook",dict(audit=audit,conditions=sums,
                    note="Only repricing. Terms fixed, no changed future margin path or reinvestment inferred."))


if __name__=="__main__":
    import argparse
    from pathlib import Path
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    build(p.parse_args().out)
