"""An ex post execution and concentration audit. All ten existing tickets, including missing days."""
from __future__ import annotations

from collections import Counter
from math import isfinite,isclose
from pathlib import Path
import csv
from .collect_reprice import DEST,KINDS,SETTING,POLICY,frozen,local,plan,route
from .collect_sync import DELAYS,ms
from .common import CAPTURE,DAY,START,END,ann,accrue,artifact,day,export_csv,read,rates,timestamp,utc
from .intraday import tape,interval,trace,outcome,BASE,STEP

FS,FF=.001,.00055
CAPITAL=5000.
PAD=1.55
MAXAGE=5000


def confirm(a,b,msg,tolerance=1.e-7):
    if not isclose(a,b,rel_tol=1.e-10,abs_tol=tolerance):
        raise ValueError("mismatch "+msg+" "+repr((a,b)))


def include(base):
    expected=plan(base)
    if read(DEST/"plan.json")!=expected:
        raise ValueError("plan drift")
    entries=[]
    books={}
    prints={}
    for item in expected:
        for kind in KINDS:
            product=kind.split("_")[0]
            row=read(local(item,kind))
            if row["plan"]!=item or row["source"]!=route(item,kind) or row["kind"]!=kind:
                raise ValueError("source drift")
            status=row.get("missing","OK")
            rows=row.get("rows",[])
            if status=="OK" and not (len(row["sha256"])==64 and row["nbytes"]>0):
                raise ValueError("hash or length absent")
            stats=row.get("prefix_stats",{})
            entries.append(dict(asset=item["asset"],date=item["day"],kind=kind,status=status,
                total=row.get("full_rows",stats.get("events")),saved=len(rows),jumps=stats.get("jump",0)
                if status=="OK" and kind.endswith("book") else None,clock_issues=row.get("backwards"),
                **{k:row.get(k) for k in ("source","captured","sha256","nbytes")}))
            for anchor in item["anchors"]:
                c=item["asset"]
                if kind.endswith("book"):
                    for delay in DELAYS:
                        points=[r for r in rows if r["target"]==anchor+delay]
                        if status=="OK" and len(points)!=1:
                            raise ValueError("frame count")
                        books[c,anchor,delay,product]=points[0] if points else dict(status=status)
                else:
                    if status=="OK" and (row.get("first") is None or row.get("last") is None):
                        raise ValueError("trade clock")
                    prints[c,anchor,product]=[v for v in rows if anchor<=v[0]<anchor+360000] if status=="OK" else None
    return entries,books,prints


def carry(used,pnl,start,end,quotes):
    if not (isfinite(used+pnl) and used>=0 and START<=start<end<=END):
        raise ValueError("holding")
    return (used+pnl)*(1+accrue(quotes,end,END))-used*(1+accrue(quotes,start,END))


def original(base,quotes):
    cfg=read(CAPTURE/"m15"/"plan.json.gz")
    dates=[x for x in cfg["tickets"] if x["policy"]==POLICY]
    if not dates or dates[0]["idx"] or START+dates[-1]["end"]*DAY!=END or any(
            x["end"]!=y["idx"] for x,y in zip(dates,dates[1:])):
        raise ValueError("partial schedule")
    raw=frozen(base)
    bydate={r["start"]:r for r in raw}
    if len(bydate)!=len(raw):
        raise ValueError("duplicate selection")
    cash=CAPITAL
    rows=[]
    curves={}
    for period in dates:
        start=START+period["idx"]*DAY
        stop=START+period["end"]*DAY
        coin=period["coin"]
        if not coin:
            cash*=1+accrue(quotes,start,stop)
            continue
        prev=bydate.pop(day(start))
        if prev["coin"]!=coin:
            raise ValueError("different asset")
        pages=[(i,j) for c,i,j in cfg["pages"] if c==coin and j>period["idx"] and i<=period["end"]]
        bars,funds,_=tape(coin,pages,CAPTURE/"m15")
        ticks,state=interval(bars,funds,start,stop)
        if state!="OK":
            raise ValueError(state)
        path=trace(ticks,PAD,.0005)
        model=outcome(ticks,path,BASE)
        end=ms(prev["target"])
        if model["state"]!="COMPLETE" or model["target"]!=end or BASE.label!=SETTING:
            raise ValueError("path mismatch")
        for field in ("used","price_s","price_f","end_spot","end_future","basis","fees","funding","net"):
            confirm(model[field],float(prev[field]),field)
        face=min(.9*cash/model["used"],period["median_usdt"]*.001)
        if min(face,face*model["price_s"]/model["price_f"])<10:
            raise ValueError("small face")
        q=face/model["price_f"]
        used,pnl=face*model["used"],face*model["net"]
        pnl_total=carry(used,pnl,start,end,quotes)
        curve=ticks[:1+(end-start)//STEP]
        debit=0.
        fixed=stress=0.
        # Entire admission and exit bars are included even though a delayed fill is inside those bars.
        for i,b in enumerate(curve):
            if i:
                debit+=min(0.,b.mark*b.funding)
            fixed=max(fixed,(1.05+FF)*b.high-debit)
            stress=max(stress,1.115*b.high-debit)
        income=sum(b.mark*b.funding for b in curve[1:])
        confirm(income,model["funding"]*model["price_f"],"funding ticks")
        changes=[curve[0].mark*curve[0].funding,-curve[-1].mark*curve[-1].funding]
        points=[(b.time,b.mark*b.funding*q) for b in curve[1:] if b.funding]
        curves[start]=dict(income=income,change_lo=sum(min(0.,v) for v in changes),
            change_hi=sum(max(0.,v) for v in changes),normal=fixed,stress=stress)
        row=dict(coin=coin,entry=day(start),exit=utc(end),early=model["early"],cash=cash,face=face,qty=q,
                 original_spot=q*model["price_s"],period_end=day(stop),
                 used=used,share_of_wallet=used/cash,volume_cap=period["median_usdt"]*.001,
                 fee=face*model["fees"],basis=face*model["basis"],funding=income*q,
                 net=pnl,cash_cost=used*accrue(quotes,start,end),delta_at_end=pnl_total,
                 exit_multiplier=1+accrue(quotes,end,END),
                 max_receipt=max((v for t,v in points),default=0.),nonzero_settlements=len(points),
                 end_adjusted_bottom=pnl_total+q*curves[start]["change_lo"]*(1+accrue(quotes,end,END)),
                 end_adjusted_top=pnl_total+q*curves[start]["change_hi"]*(1+accrue(quotes,end,END)),
                 old_short=model["price_f"])
        rows.append(row)
        cash=(cash-used)*(1+accrue(quotes,start,stop))+(used+pnl)*(1+accrue(quotes,end,stop))
    if bydate:
        raise ValueError("extra periods")
    baseline=CAPITAL*(1+accrue(quotes,START,END))
    confirm(sum(x["delta_at_end"] for x in rows),cash-baseline,"cash carry conservation")
    with (base/"m15_summary.csv").open(encoding="utf-8-sig",newline="") as f:
        ref,=[r for r in csv.DictReader(f) if r["policy"]==POLICY and r["setting"]==SETTING]
    confirm(cash,float(ref["total"]),"published end")
    for r in rows:
        r.update(end_without=cash-r["delta_at_end"],
                 cagr_without=ann((cash-r["delta_at_end"])/CAPITAL,(END-START)/DAY))
    return rows,curves,cash,baseline


def sweep(levels,qty,remain,buy):
    if not (0<remain<=1 and qty>0 and isfinite(qty)):
        raise ValueError("quantity")
    filled=money=0.
    last=None
    for px,v in levels:
        if not (px>0 and v>0 and isfinite(px*v)) or last is not None and (
                (buy and px<=last) or (not buy and px>=last)):
            raise ValueError("invalid depth")
        take=min(v*remain,qty-filled)
        filled+=take
        money+=take*px
        last=px
        if filled>=qty*(1-1.e-12):
            return money/filled
    return None


def validate(point,t):
    if point["status"]!="OK":
        return point["status"],None
    if point["target"]!=t or point["ts"]>t or (point.get("cts") is not None and point["cts"]>t):
        raise ValueError("book in future")
    if not point["a"] or not point["b"] or not 0<point["b"][0][0]<point["a"][0][0]:
        raise ValueError("empty or crossed")
    age=t-min(point["ts"],point.get("cts") or point["ts"])
    return ("STALE" if age>MAXAGE else "OK"),age


def flow(rows,t,buy):
    if rows is None:
        return None,None,None
    byside=[x for x in rows if t<=x[0]<t+60_000 and x[3]==(1 if buy else -1) and not x[4]]
    if not byside:
        return 0.,None,None
    qty=sum(x[2] for x in byside)
    if not qty>0:
        raise ValueError("zero amount")
    return qty,sum(x[1]*x[2] for x in byside)/qty,min(x[0] for x in byside)-t


def sides(deal,delay,quotes,prints):
    c=deal["coin"]
    a,z=timestamp(deal["entry"]),ms(deal["exit"])
    marks=[]
    for which,t in (("in",a),("out",z)):
        for venue in ("spot","linear"):
            buy=(which=="in")==(venue=="spot")
            point=quotes[c,t,delay,venue]
            status,age=validate(point,t+delay)
            ticks=prints[c,t,venue]
            match,price,wait=flow(ticks,t+delay,buy)
            side=point["a" if buy else "b"] if status=="OK" else []
            marks.append(dict(coin=c,entry=deal["entry"],action=which,market=venue,buy=buy,delay_ms=delay,
                at=utc(t+delay),status=status,age_ms=age,ts=point.get("ts"),cts=point.get("cts"),
                touch=side[0][0] if side else None,qty_60=sum(x[1] for x in side) if side else None,
                taker_qty=match,taker_vwap=price,first_delay_ms=wait,levels=side))
    return marks


def trade_prices(marks,quantity,fraction,slip):
    values=[]
    for i,m in enumerate(marks):
        if m["status"]!="OK":
            return None,m["action"]+"_"+m["market"]+"_"+m["status"]
        size=quantity/(1-FS) if i==0 else quantity
        value=sweep(m["levels"],size,fraction,m["buy"])
        if value is None:
            return None,m["action"]+"_"+m["market"]+"_DEPTH"
        values.append(value*(1+slip if m["buy"] else 1-slip))
    return values,"OK"


def capital(prices,q):
    buy,short=prices[:2]
    return (buy/(1-FS)+short*(PAD+FF))*q


def order_size(marks,r,method,fraction,slip):
    if method=="old_qty":
        return r["qty"],None
    if method=="small100":
        return min(r["face"],100.)/r["old_short"],None
    if method!="risk2":
        raise ValueError("sizing rule")
    if any(m["status"]!="OK" for m in marks[:2]):
        return None,"NO_ENTRY"
    # Independent $5000 illustration; no sizing from exit observations. Search integers down.
    for n in range(int(min(CAPITAL*.02,r["volume_cap"])),9,-1):
        qty=n/marks[1]["touch"]
        px,status=trade_prices(marks[:2],qty,fraction,slip)
        if status=="OK" and capital(px,qty)<=CAPITAL*.02 and min(px)*qty>=10 and qty*px[1]<=r['volume_cap']:
            return qty,None
    return None,"NO_SIZE"


def net(price,qty,pay):
    buy,short,sale,cover=price
    if min(price)<=0 or not isfinite(sum(price)) or not qty>0:
        raise ValueError("unusable price")
    basis=(sale-buy+short-cover)*qty
    fee=(buy*FS/(1-FS)+sale*FS+(cover+short)*FF)*qty
    result=basis-fee+qty*pay
    returned=qty*(sale*(1-FS)+short*(1+PAD)-cover*(1+FF)+pay)
    confirm(capital(price,qty)+result,returned,"cash conservation")
    return result,basis,fee


def measure(marks,r,curve,delay,method,fraction,slip,quotes):
    a,z=timestamp(r["entry"]),ms(r["exit"])
    tag=dict(coin=r["coin"],entry=r["entry"],exit=r["exit"],delay_ms=delay,
             method=method,retained=fraction,slip=slip)
    qty,cause=order_size(marks,r,method,fraction,slip)
    if cause:
        return dict(**tag,status=cause)
    tag.update(qty=qty,original_face=qty*r["old_short"],old_end_delta=r["delta_at_end"]*qty/r["qty"])
    # Flow is an ex post activity diagnostic only. No book is reconstructed from subsequent prints.
    limits=[m["taker_qty"]*((1-FS) if i==0 else 1.) if m["taker_qty"] is not None else None
            for i,m in enumerate(marks)]
    if None not in limits:
        tag["flow_cap_face"]=min(limits)*.01*r["old_short"]
        tag["flow_1pct"]=qty<=min(limits)*.01
        if min(limits)>0:
            flow_px=[m["taker_vwap"] for m in marks]
            result,_,_=net(flow_px,qty,curve["income"])
            tag["flow_end_proxy"]=carry(capital(flow_px,qty),result,a+delay,z+delay,quotes)
    px,status=trade_prices(marks,qty,fraction,slip)
    if status!="OK":
        return dict(**tag,status=status)
    pnl,basis,fees=net(px,qty,curve["income"])
    used=capital(px,qty)
    occupied=used/r["cash"]
    v=carry(used,pnl,a+delay,z+delay,quotes)
    floor=curve["normal"]/px[1]-1
    stress=(curve["stress"]/px[1]-.99)/.97
    weight=qty*(1+accrue(quotes,z+delay,END))
    return dict(**tag,status="PRICED",spot_buy=px[0],future_sell=px[1],spot_sell=px[2],future_buy=px[3],
            basis=basis,fees=fees,funding=qty*curve["income"],net=pnl,used=used,original_ratio=occupied,
            above90=occupied>.9+1.e-12,below10=qty*min(px)<10,required_p=max(0.,floor),
            stress_p=max(0.,stress),normal_alert=floor>=PAD,stress_alert=stress>=PAD,
            delta_at_end=v,low_boundary=v+weight*curve["change_lo"],high_boundary=v+weight*curve["change_hi"])


def summarize(batch):
    present=[r for r in batch if r["status"]=="PRICED"]
    flow_rows=[r for r in batch if "flow_end_proxy" in r]
    limited=[r for r in flow_rows if r["flow_1pct"]]
    def total(name):
        return sum(r[name] for r in present) if present else None
    def count(name):
        return sum(bool(r[name]) for r in present) if present else None
    return dict(tickets=len(batch),priced=len(present),complete=len(batch)==len(present),
        reasons=dict(Counter(r["status"] for r in batch)),above90=count("above90"),below10=count("below10"),
        normal_alerts=count("normal_alert"),stress_alerts=count("stress_alert"),
        old_priced_delta=total("old_end_delta"),new_priced_delta=total("delta_at_end"),
        positives=sum(r["delta_at_end"]>0 for r in present),low_boundary=total("low_boundary"),
        high_boundary=total("high_boundary"),funding=total("funding"),basis=total("basis"),
        fees=total("fees"),flow_available=len(flow_rows),flow_1pct=len(limited),
        flow_sum=sum(r["flow_end_proxy"] for r in flow_rows) if flow_rows else None,
        flow_passed_sum=sum(r["flow_end_proxy"] for r in limited) if limited else None)




def fixed_tickets(initial,quotes,capital,exposure,discount_bp,extra):
    """Keep signal and exit time. Size as a fraction of current wallet. Charge a fixed bill at exit."""
    if not (0<exposure<=.9 and capital>0 and extra>=0 and discount_bp>=0):
        raise ValueError("account inputs")
    earning={k:max(0.,v-discount_bp/1.e4) for k,v in quotes.items()}
    idle_yield=capital*(1+accrue(earning,START,END))
    benchmark=capital*(1+accrue(quotes,START,END))
    value=capital
    open_since=START
    count=0
    risk_wallet=0.
    net_growth=0.
    for x in initial:
        a,b=timestamp(x["entry"]),ms(x["exit"])
        if a<open_since or not (b>a and x["used"]>0 and x["face"]>0):
            raise ValueError("overlap")
        value*=1+accrue(earning,open_since,a)
        open_since=a
        share=min(value*exposure/x["used"],x["volume_cap"]/x["face"])
        if min(x["face"],x["original_spot"])*share<10:
            continue
        locked=x["used"]*share
        profit=x["net"]*share-extra
        if locked>value*exposure+1.e-6 or locked+profit<=0:
            raise ValueError("capital limit")
        risk_wallet=max(locked/value,risk_wallet)
        count+=1
        net_growth+=profit
        # Interest is credited on the unencumbered balance throughout.
        close=timestamp(x["period_end"])
        if b>close:
            raise ValueError("window")
        value=(value-locked)*(1+accrue(earning,a,close))+(locked+profit)*(1+accrue(earning,b,close))
        open_since=close
    value*=1+accrue(earning,open_since,END)
    return dict(initial=capital,max_unit=exposure,cash_drag_bp=discount_bp,other_per_exit=extra,
                selected=len(initial),traded=count,peak_used=risk_wallet,excess=value-benchmark,
                vs_available=value-idle_yield,ending=value,full_cash=benchmark,available_cash=idle_yield,
                hedge=net_growth,interest=value-capital-net_growth,cagr=ann(value/capital,(END-START)/DAY))


def cash_grid(initial,quotes):
    grid=[fixed_tickets(initial,quotes,capital,f,d,e)
          for capital in (200.,1000.,5000.,10000.,100000.)
          for f in (.02,.1,.9) for d in (0.,10.,25.,50.,100.,10000.) for e in (0.,1.,5.)]
    return grid


def build(out):
    out=Path(out)
    quotes=rates()
    archives,quotes_at,prints=include(out)
    initial,curves,total,cash=original(out,quotes)
    end_days=(END-START)/DAY
    impacts=[r["delta_at_end"] for r in initial]
    impact=sum(impacts)
    after=[r for r in initial if r["entry"]>="2025"]
    summary=dict(account=total,benchmark=cash,delta=impact,wins=sum(v>0 for v in impacts),
                 best_share=max(impacts)/impact,extra_cost_limit=impact/sum(r["exit_multiplier"] for r in initial),
                 best_omitted=ann((total-max(impacts))/CAPITAL,end_days),
                 first_two_best_omitted=ann((total-sum(sorted(impacts)[-2:]))/CAPITAL,end_days),
                 low=sum(r["end_adjusted_bottom"] for r in initial),
                 high=sum(r["end_adjusted_top"] for r in initial),
                 after_2024_delta=sum(r["delta_at_end"] for r in after),
                 after_2024_wins=sum(r["delta_at_end"]>0 for r in after))
    accounts=cash_grid(initial,quotes)
    check,=[a for a in accounts if a["initial"]==CAPITAL and a["max_unit"]==.9
            and not a["cash_drag_bp"] and not a["other_per_exit"]]
    confirm(check["ending"],total,"cash simulator")
    export_csv(out/"reprice_accounts.csv",accounts)
    sources=[]
    values=[]
    grid=[]
    for delay in DELAYS:
        groups=[]
        for r in initial:
            group=sides(r,delay,quotes_at,prints)
            for row in group:
                sources.append({k:v for k,v in row.items() if k!="levels"})
            groups.append(group)
        for method in ("old_qty","small100","risk2"):
            for frac,slip in ((1.,.0005),(.2,.0005),(1.,0.),(1.,.002)):
                batch=[measure(m,r,curves[timestamp(r["entry"])],delay,method,frac,slip,quotes)
                       for m,r in zip(groups,initial,strict=True)]
                values.extend(batch)
                for subset in ("all","2024","2025+"):
                    subset_rows=[x for x in batch if subset=="all" or
                                    (x["entry"]<"2025")== (subset=="2024")]
                    grid.append(dict(subset=subset,method=method,delay_ms=delay,slip=slip,
                                     retained=frac,**summarize(subset_rows)))
    if len(sources)!=120 or len(values)!=360 or len(grid)!=108:
        raise ValueError("unexpected dimensions")
    for label,rows in (("sources",archives),("ledger",initial),("sides",sources),("cases",values),("grid",grid)):
        export_csv(out/("reprice_"+label+".csv"),rows)
    focus=[r for r in values if r["delay_ms"]==3000 and r["retained"]==1 and r["slip"]==.0005]
    return artifact(out,"reprice",dict(summary=summary,archives=dict(Counter(x["status"] for x in archives)),
            statuses=dict(Counter(x["status"] for x in sources)),ledger=initial,accounts=accounts,grid=grid,focus=focus))


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("out",type=Path)
    print(build(parser.parse_args().out)["summary"])
