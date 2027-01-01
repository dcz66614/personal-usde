"""Event-clock prospective paper quotes. No inferred fills, no re-use of future rates."""
from pathlib import Path
from decimal import Decimal as D
from collections import Counter
import argparse
from lab.public import read, utc
from lab.pricing import grid, positive, floor_step, num as dec, time_flags, mid
from .common import CAPTURE, END, HOUR, metrics, artifact, export_csv, num, price, avg
from .depth import veto

MINUTE=60000
TARGETS=(25,100,250,1000)
RETAIN=(1.,.2)


def time_span(d):
    stamps=[int(d["meta"][k]["server"]) for k in ("spot","linear","inverse")]
    return min(stamps),max(stamps)


def choice(observations,target,delay):
    """Only whole envelopes. Both first available post-signal and post-exit quotes required."""
    valid=[(time_span(x),x) for x in observations if "error" not in x]
    if not valid:
        raise ValueError("no observations")
    if any(b[0][1]<=a[0][1] for a,b in zip(valid,valid[1:])):
        raise ValueError("nonchronological observations")
    signal_end=target-15*MINUTE
    q=[(ts,x) for ts,x in valid if ts[1]<=signal_end]
    if not q or signal_end-q[-1][0][1]>90000:
        raise ValueError("signal clock missing")
    sig=q[-1]
    entry=next(((ts,x) for ts,x in valid if ts[0]>sig[0][1]),None)
    if not entry or entry[0][1]-sig[0][1]>90000 or entry[0][1]>=target-2*MINUTE:
        raise ValueError("entry missing")
    before=[(ts,x) for ts,x in valid if ts[1]<target]
    if not before or target-before[-1][0][1]>90000:
        raise ValueError("pre-event mark missing")
    end=target+delay*MINUTE
    leave=next(((ts,x) for ts,x in valid if ts[0]>=end),None)
    if not leave or leave[0][1]-end>90000:
        raise ValueError("exit missing")
    included=[ts[1] for ts,x in valid if entry[0][1]<=ts[1]<=leave[0][1]]
    if any(b-a>90000 for a,b in zip(included,included[1:])):
        raise ValueError("missing minute in holding period")
    return sig[1],entry[1],before[-1][1],leave[1]


def valid_quotes(envelope,c,cat="linear",limit=1000):
    m=envelope["meta"]
    if abs(m["spot"]["server"]-m[cat]["server"])>limit:
        raise ValueError("venue clock skew")
    base=envelope["spot"][c]
    swap=envelope[cat][c]
    for leg in (base,swap):
        if any(price(x) is None for x in leg[:4]) or positive(leg[0])>=positive(leg[2]):
            raise ValueError("bad or crossed quotes")
    return base,swap


def clock_notes(envelopes,kind="linear"):
    """A time-stamped response is not a matching-engine quote timestamp."""
    flags=set()
    for tag,row in zip(("SIGNAL","OPEN","REFERENCE","EXIT"),envelopes):
        seen=row.get("read_ms")
        for leg in ("spot",kind):
            m=row["meta"][leg]
            if seen is None or not all(k in m for k in ("server","start","end")):
                flags.add(tag+"_CLOCK_MISSING")
                continue
            # Tolerate cross-clock error up to 1 s (raw local/server offset retained).
            if not 0<=m["end"]-m["start"]<=2000 or not 0<=seen-m["end"]<=2000:
                flags.add(tag+"_SLOW")
            if not -1000<=seen-m["server"]<=2000:
                flags.add(tag+"_STALE")
        if abs(row["meta"]["spot"]["server"]-row["meta"][kind]["server"])>1000:
            flags.add(tag+"_SKEW")
    return sorted(flags)


def two_book_flags(entry,exit0,spec,qty,retained):
    from lab.pricing import book
    notes=set()
    for key,pair in (("OPEN",entry),("EXIT",exit0)):
        notes.update(key+"_"+flag for flag in time_flags(pair,pair["read_ms"]))
        sm,pm=[book(pair[part],spec[part]) for part in ("spot","perp")]
        if abs(mid(pm)/mid(sm)-1)>D(".02"):
            notes.add(key+"_DISLOCATION")
        if sum((a[0][0]-b[0][0])/mid((b,a)) for b,a in (sm,pm))>D(".0008"):
            notes.add(key+"_WIDE")
        sides=(sm[1],pm[0]) if key=="OPEN" else (sm[0],pm[1])
        for leg,side in zip((sm,pm),sides):
            close=sum(size for px,size in side if abs(px/mid(leg)-1)<=D(".002"))
            if close*dec(retained)<10*positive(qty):
                notes.add(key+"_SHALLOW")
    return sorted(notes)


def cashflow(start,finish,q,mark,rate,fee_spot=.001,fee_future=.00055):
    """Spot ask and future bid at entry. Spot bid and future ask at exit. No double counting."""
    s0,f0=map(positive,start)
    s1,f1=map(positive,finish)
    m=positive(mark)
    qty=positive(q)
    if not (0<=fee_spot<=.1 and 0<=fee_future<=.1 and -1<=dec(rate)<=1):
        raise ValueError("rates")
    raw=qty*((f0-s0)-(f1-s1))
    funding=qty*m*dec(rate)
    fees=qty*((s0+s1)*dec(fee_spot)+(f0+f1)*dec(fee_future))
    pnl=raw+funding-fees
    return dict(basis_dollars=float(raw),funding_dollars=float(funding),fees_dollars=float(fees),
                net=float(pnl),raw_bp=float(10000*(raw+funding)/(s0*qty)),
                net_bp=float(10000*pnl/(s0*qty)),entry_basis=float(f0/s0-1),
                exit_basis=float(f1/s1-1),used=float(qty*s0),quantity=float(qty))


def hypothetical(chosen,c,spec,actual,capital,retain,target):
    _,entry,pre,exit0=chosen
    s0,f0=valid_quotes(entry,c)
    s1,f1=valid_quotes(exit0,c)
    _,fm=valid_quotes(pre,c)
    if int(f0[7])!=target or int(fm[7])!=target:
        raise ValueError("event schedule changed")
    if actual is None:
        raise ValueError("no realized funding event")
    step=grid(spec["spot"]["step"],spec["perp"]["step"])
    q=floor_step(positive(capital)/positive(s0[2]),step)
    if q<=0 or q*positive(s0[2])<dec(capital)*D(".8"):
        raise ValueError("minimum or excessive rounding")
    for leg,raw,ix in (("spot",s0,2),("spot",s1,0),("perp",f0,0),("perp",f1,2)):
        if q<positive(spec[leg]["minimum"]) or q*positive(raw[ix])<dec(spec[leg]["notional"]):
            raise ValueError("below minimum")
        if q>positive(raw[ix+1])*dec(retain):
            raise ValueError("insufficient top depth")
    return cashflow((s0[2],f0[0]),(s1[0],f1[2]),q,fm[4],actual)


def observations():
    return [read(x) for x in sorted((CAPTURE/"pulse").glob("sample*.json.gz"))]


def survey(obs,spec):
    by_code={}
    gaps=0
    for c in sorted(spec["linear"]["pairs"]):
        sample=[]
        for row in obs:
            if "error" in row:
                continue
            try:
                s,f=valid_quotes(row,c)
                m=price(f[4])
                idx=price(f[5])
                if not m or not idx:
                    raise ValueError("missing mark")
                sample.append((row["meta"]["linear"]["server"],float(f[0])/float(s[2])-1,
                               float(f[6]),m/idx-1,min(float(s[3]),float(f[1]))*float(s[2]),
                               (float(s[0])+float(s[2]))/2,idx))
            except (ValueError,KeyError,ArithmeticError):
                gaps+=1
        if not sample:
            continue
        best=max(sample,key=lambda x:x[1])
        by_code[c]=dict(coin=c,n=len(sample),mid_entry=metrics(x[1] for x in sample)["median"],
               max_entry=best[1],when=utc(best[0]),max_visible=best[4],displayed_at_max=best[2],
               mark_minus_index_at_max=best[3],spot_minus_index_at_max=best[5]/best[6]-1,
               positive=sum(x[1]>0 for x in sample),large=sum(x[1]>.0031 for x in sample),
               positive_funding=sum(x[2]>0 for x in sample),max_negative_rate=min(x[2] for x in sample))
    return list(by_code.values()),gaps


def actual_rates(root,cat,c,start,end):
    p=root/(cat+"-"+c+".json.gz")
    if not p.exists():
        return []
    d=read(p)
    if d["category"]!=cat or d["coin"]!=c:
        raise ValueError("wrong receipt")
    return [(t,float(r)) for t,r in d["rows"] if start<=t<=end]



def multilevel_cases(target,root,receipts,spec,pre):
    """Selected L2 cases, separate clock. Sweep four books at one matched base size."""
    from lab.pricing import price as book_price, book, vwap
    from .collect_cases import CODES
    cases=[]
    for c in CODES:
        snapshots=[read(p) for p in sorted(root.glob("*-"+c+".json.gz"))]
        def stamps(row):
            return [row[k]["ts"] for k in ("spot","perp")]
        before=[row for row in snapshots if max(stamps(row))<=target-3*MINUTE]
        after=[row for row in snapshots if min(stamps(row))>=target+5*MINUTE]
        if not before or not after:
            continue
        entry=before[-1]
        leave=after[0]
        actual=actual_rates(receipts,"linear",c,max(stamps(entry)),min(stamps(leave)))
        if len(actual)!=1 or actual[0][0]!=target:
            continue
        for z in (25,100,250,1000):
            for k in (1.,.2):
                d=dict(target=utc(target),coin=c,principal=z,depth=k,start=utc(max(stamps(entry))),
                       end=utc(min(stamps(leave))),rate=actual[0][1])
                try:
                    ref=book_price(entry,spec[c],D(z))
                    q=ref["q"]
                    if ref["used"]<D(z)*D(".8"):
                        raise ValueError("rounding above 20%")
                    vals=[]
                    for pair,part,side in [(entry,"spot",1),(entry,"perp",0),(leave,"spot",0),(leave,"perp",1)]:
                        levels=book(pair[part],spec[c][part])[side]
                        p=vwap(levels,q,dec(k))
                        if q*p<dec(spec[c][part]["notional"]):
                            raise ValueError("notional")
                        vals.append(p)
                    flows=cashflow(vals[:2],vals[2:],q,pre["linear"][c][4],actual[0][1])
                    flags=two_book_flags(entry,leave,spec[c],q,k)
                    d.update(available=True,flags=flags,clock_and_depth_screen=not flags,**flows)
                except (ValueError,KeyError,ArithmeticError) as exc:
                    d.update(available=False,reason=str(exc)[:100])
                cases.append(d)
    return cases


def build(out,mid=False):
    pulses=observations()
    config=read(CAPTURE/"pulse"/"spec.json.gz")
    codes=config["linear"]["pairs"]
    inventory,gaps=survey(pulses,config)
    export_csv(out/"pulse_surface.csv",inventory)
    news=read(CAPTURE/"notices.json.gz")
    notices=read(CAPTURE/"reviewed_notices.json")
    all_quotes=[]
    summary=[]
    records=[]
    audits=[]
    cases=[]
    path=CAPTURE/("receipts12" if mid else "receipts")
    for h in ((12,) if mid else (12,16)):
        target=END+h*HOUR
        delays=(1,5) if mid else (1,5,10)
        windows={m:choice(pulses,target,m) for m in delays}
        signal=windows[5][0]
        cases.extend(multilevel_cases(target,CAPTURE/("case"+str(h)),path,codes,windows[5][2]))
        timeline=[utc(time_span(o)[1]) for o in windows[5]]
        events=[]
        for cat,names in (("linear",codes),("inverse",config["inverse"])):
            for c in sorted(names):
                f=signal[cat].get(c)
                if not f or not f[7] or int(f[7])!=target:
                    continue
                hist=actual_rates(path,cat,c,target-1,target+1)
                realized=dict(hist).get(target)
                estimate=num(f[6])
                flags=veto("Bybit",c,time_span(signal)[1],notices,news)
                s=signal["spot"].get(c)
                basis=(float(f[0])/float(s[2])-1) if s and price(s[2]) and price(f[0]) else None
                item=dict(hour=h,category=cat,coin=c,signal=timeline[0],entry=timeline[1],mark_proxy=timeline[2],
                       exit5=timeline[3],displayed=estimate,realized=realized,basis_signal=basis,alerts=flags)
                if estimate is not None and realized is not None:
                    item.update(error_bp=10000*(realized-estimate),sign_flip=realized*estimate<0)
                all_quotes.append(item)
                if cat=="linear":
                    events.append(item)
        for dt,chosen in windows.items():
            time_alerts=clock_notes(chosen)
            for budget in TARGETS:
                for keep in RETAIN:
                    test=[]
                    rejects=Counter()
                    for ev in events:
                        row=dict(hour=h,coin=ev["coin"],delay=dt,target=budget,retain=keep,
                                 displayed=ev["displayed"],funded=ev["realized"],veto=ev["alerts"])
                        try:
                            pnl=hypothetical(chosen,ev["coin"],codes[ev["coin"]],ev["realized"],budget,keep,target)
                            row.update(valid=True,clock_flags=time_alerts,**pnl)
                            test.append(row)
                        except (ArithmeticError,ValueError,KeyError,IndexError,TypeError) as exc:
                            rejects[str(exc)[:80]]+=1
                            row.update(valid=False,reason=str(exc)[:80])
                        records.append(row)
                    summary.append(dict(hour=h,delay=dt,target=budget,retain=keep,quoted=len(events),
                       full=len(test),clock_flags=time_alerts,clock_and_notice_ok=sum(not r["veto"] and not time_alerts for r in test),gross_positive=sum(x["raw_bp"]>0 for x in test),
                       net_positive=sum(x["net"]>0 for x in test),median_bp=metrics(x["net_bp"] for x in test)["median"],
                       best=max((x["net_bp"] for x in test),default=None),rejects=dict(rejects)))
        for cat in ("linear","inverse"):
            a=[x for x in all_quotes if x["hour"]==h and x["category"]==cat]
            b=[x for x in a if "error_bp" in x]
            audits.append(dict(hour=h,category=cat,announced=len(a),matched=len(b),sign_flips=sum(x["sign_flip"] for x in b),
                        abs_err_bp=metrics(abs(x["error_bp"]) for x in b),
                        positive=sum(x["realized"]>0 for x in b),negative=sum(x["realized"]<0 for x in b)))
    if cases:
        export_csv(out/"pulse_cases.csv",cases)
    export_csv(out/"pulse_receipts.csv",all_quotes)
    export_csv(out/"pulse_windows.csv",records)
    export_csv(out/"pulse_summary.csv",summary)
    span=[time_span(r) for r in pulses if "error" not in r]
    return artifact(out,"pulse",dict(samples=len(pulses),intact=len(span),start=utc(span[0][0]),end=utc(span[-1][1]),
         scope="INCOMPLETE" if mid else "FINITE_PANEL",gaps=gaps,skew=metrics(b-a for a,b in span),
         entries=len(inventory),observed=sum(r["n"] for r in inventory),
         above_fee_floor=sum(x["large"] for x in inventory),unique_above=sum(x["large"]>0 for x in inventory),
         top_dislocations=sorted(inventory,key=lambda x:-x["max_entry"])[:10],
         cases=[x for x in cases if x["principal"]==100 and x["depth"]==1],realized=audits,summary=summary,examples=[r for r in all_quotes if r["coin"] in
               ("INIT","SONIC","ZEREBRO","PIEVERSE","BTC","ETH","SOL","SUI")]))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    cli.add_argument("--mid",action="store_true")
    a=cli.parse_args()
    s=build(a.out,a.mid)
    print(s["samples"],[(x["hour"],x["quoted"],x["full"],x["net_positive"]) for x in s["summary"]
                         if x["delay"]==5 and x["target"]==100 and x["retain"]==1])
