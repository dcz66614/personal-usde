"""Minute checks after a conservative daily flag. Not a forecast, liquidation record or fill."""
from collections import Counter, defaultdict
from pathlib import Path
import argparse
from .common import read, CAPTURE, timestamp, DAY, day, utc, export_csv, artifact, metrics

STEP=60000
LAGS=(0,1,5,15,60)
RULES=("rise10","rise30","distance20","jump10","jump20")


def load_window(date,c):
    folder=CAPTURE/"failure"
    a=timestamp(date)
    paths=[folder/f"{date}_{c}_{s}.json.gz" for s in ("linear_mark","linear_trade","spot_trade")]
    groups=[]
    for p in paths:
        x=read(p)
        if not (x["start"]==a-DAY and x["end"]==a+DAY and x["coin"]==c and x["ms"]==STEP):
            raise ValueError("event identity mismatch")
        z={row[0]:tuple(map(float,row[1:])) for row in x["rows"]}
        if len(z)!=len(x["rows"]):
            raise ValueError("duplicate minute")
        groups.append(z)
    funding=None
    for key in ("core","wide"):
        p=CAPTURE/key/f"{c}-linear-fund.json.gz"
        if p.is_file():
            funding={t:float(v) for t,v in read(p)["rows"] if a<t<a+DAY}
            break
    if funding is None or not all(t%STEP==0 for t in funding):
        raise ValueError("missing funding calendar")
    missing=[sum(t not in z for t in range(a,a+DAY,STEP)) for z in groups]
    if any(missing):
        return None,missing
    rows=[]
    for t in range(a,a+DAY,STEP):
        m,f,s=[z[t] for z in groups]
        if not all(0<b[2]<=min(b[0],b[3])<=max(b[0],b[3])<=b[1] for b in (m,f,s)):
            raise ValueError("invalid minute bar")
        rows.append((t,m,f,s,funding.get(t,0.)))
    return rows,missing


def load_binance_window(date,c):
    a=timestamp(date)
    folder=CAPTURE/"confirm"
    data=[read(folder/f"{date}_{c}_{k}.json.gz") for k in ("mark","trade","spot")]
    if any(x["symbol"]!=c+"USDT" or x["start"]!=a or x["end"]!=a+DAY for x in data):
        raise ValueError("cross venue symbol mismatch")
    times=list(range(a,a+DAY,STEP))
    missing=[len(times)-len(x["rows"]) for x in data]
    if any([r[0] for r in x["rows"]]!=times for x in data):
        return None,missing
    funding=read(CAPTURE/"binance"/"fund"/(c+"USDT.json.gz"))["rows"]
    paid={}
    for t,r,mark,*_ in funding:
        if not a+STEP<=t<a+DAY:
            continue
        rounded=t//STEP*STEP
        if rounded in paid:
            raise ValueError("two events in the same minute")
        if not mark or float(mark)<=0:
            raise ValueError("missing Binance funding-time mark")
        paid[rounded]=float(r)*float(mark)
    rows=[]
    for i,t in enumerate(times):
        m,f,s=(tuple(map(float,d["rows"][i][1:])) for d in data)
        if not all(0<b[2]<=min(b[0],b[3])<=max(b[0],b[3])<=b[1] for b in (m,f,s)):
            raise ValueError("invalid minute bar")
        # Preserve the exact posted funding cash per contract by converting to an equivalent
        # rate at the 1-minute mark open. Binance event timestamps may be a few ms after it.
        rows.append((t,m,f,s,paid.get(t,0.)/m[0]))
    return rows,missing


def observe(rows,detail,positive=False):
    """Mark at the event-minute OPEN proxies the funding price. No price lead.
    The closing alarm comes after the high in its own candle, never before it.
    """
    fee=detail["close_fee"]
    mm=detail["mm"]
    entry=detail["pos_open"]
    paid=detail["credited_per_qty"] if positive else detail["carried_debit"]
    gross=detail["credited_per_qty"]
    hits={}
    levels=[]
    incomes=[]
    breach=None
    gap=False
    for j,(t,m,f,s,rate) in enumerate(rows):
        paid+=m[0]*(rate if positive else min(0.,rate))
        gross+=m[0]*rate
        incomes.append(gross)
        floor=(entry+detail["collateral_per_qty"]+paid)/(1+mm+fee)
        levels.append(floor)
        if m[1]>=floor and breach is None:
            breach=j
            gap=m[0]>=floor
        change=m[3]/entry-1
        recent=m[3]/(rows[j-5][1][3] if j>=5 else rows[0][1][0])-1
        for k,cond in (("rise10",change>=.1),("rise30",change>=.3),
                       ("distance20",m[3]>=floor/1.2),("jump10",recent>=.1),("jump20",recent>=.2)):
            if cond and k not in hits:
                hits[k]=j
    return dict(hits=hits,levels=levels,incomes=incomes,breach=breach,gap=gap)


def attempt(obs,rows,detail,rule,lag,fees):
    j=obs["hits"].get(rule)
    h=obs["breach"]
    loc=j+1+lag if j is not None else None
    d=dict(rule=rule,delay_min=lag,
           alert_after_bar=utc(rows[j][0]+STEP) if j is not None else None,
           minutes_before_high_bar=(h-j-1 if h is not None and j is not None else None),
           exit_at=None,exit_spread=None,net_per_face=None)
    if h is None:
        return dict(d,state="DAILY_ENVELOPE_ONLY")
    if j is None:
        return dict(d,state="NO_ALERT")
    if loc>=h:
        return dict(d,state="TOO_LATE_OR_AMBIGUOUS")
    t,m,f,s,r=rows[loc]
    if s[4]<=0 or f[1]==f[2]:
        return dict(d,state="UNCERTAIN_TRADES")
    # No guarantee of filling at these opens or of matching legs. Money is per unit of coin.
    slip,spot_fee,future_fee=fees
    exit_s=s[0]*(1-slip)
    exit_f=f[0]*(1+slip)
    fi=detail["pos_open"]
    si=detail["spot_open"]
    pnl=(exit_s-si+fi-exit_f+obs["incomes"][loc]
         -(si+exit_s)*spot_fee-(fi+exit_f)*future_fee)
    d.update(exit_at=utc(t),exit_spread=exit_f/exit_s-1,net_per_face=pnl/fi)
    return dict(d,state="TIME_AVAILABLE_NOT_A_FILL")


def case(row,rows):
    f=row["failed"]
    fees=(row["slip"],row["fee_spot"],row["fee_perp"])
    q=observe(rows,f)
    all_income=observe(rows,f,True)
    h=q["breach"]
    i=h if h is not None else max(range(len(rows)),key=lambda j:rows[j][1][1])
    t,m,p,s,_=rows[i]
    # Synthetic no-haircut or haircut spot credit test using the less favorable minute extremes.
    # No double counting: conditional, no spot premium, and only 10% separate stable margin.
    low_pay=f["carried_debit"]
    h_req=aligned=required_cash=-1e9
    time_peak=0
    max_spike=0.
    for when,mark,_,spot,r in rows:
        low_pay+=min(0.,r)*mark[0]
        aligned=max(aligned,(mark[3]*(1+f["mm"]+f["close_fee"])-1.1*f["pos_open"]-low_pay)/spot[3])
        required_cash=max(required_cash,(mark[1]*(1+f["mm"]+f["close_fee"])-low_pay)/f["pos_open"]-1)
        if mark[1]>max_spike:
            time_peak,max_spike=when,mark[1]
        h_req=max(h_req,(mark[1]*(1+f["mm"]+f["close_fee"])-1.1*f["pos_open"]-low_pay)/spot[2])
    summary=dict(date=f["date"],coin=f["coin"],entry_day=f["since"],policy=row["policy"],
                 variant=row.get("variant","base"),margin=row["margin"],entry=f["pos_open"],
                 held_days=(timestamp(f["date"])-timestamp(f["since"]))//DAY,
                 threshold=q["levels"][i],threshold_x=q["levels"][i]/f["pos_open"],
                 first_cross=utc(t) if h is not None else None,
                 cross_minute=h,open_already_over=q["gap"],cross_high=m[1],
                 credit_all_cross=all_income["breach"] is not None,
                 last_high=p[1],spot_high=s[1],same_bar_spot_low=s[2],spot_close=s[3],
                 mark_spot_close=m[3]/s[3]-1,high_open=m[1]/m[0]-1,
                 day_mark_x=max(v[1][1] for v in rows)/f["pos_open"],
                 day_peak_minute_rise=max(v[1][1]/v[1][0]-1 for v in rows),
                 min_spot_credit_required_with_10pct_cash=h_req,
                 close_to_close_credit_required_with_10pct_cash=aligned,
                 no_credit_margin_required=required_cash,day_peak_time=utc(time_peak),
                 day_peak_price=max_spike,
                 max_cross_gap=max(v[1][3]/v[3][3]-1 for v in rows))
    trials=[dict(date=f["date"],coin=f["coin"],**attempt(q,rows,f,k,d,fees)) for k in RULES for d in LAGS]
    return summary,trials


def study(out,venue="Bybit"):
    if venue not in ("Bybit","Binance"):
        raise ValueError("venue")
    stem="failure" if venue=="Bybit" else "failure_binance"
    report=read(out/(venue.lower()+"_linear.json"))
    observed=defaultdict(list)
    for r in report["portfolio"]+report["sensitivity"]:
        if r["status"]=="MODEL_FLOOR_BREACH":
            f=r["failed"]
            observed[f["date"],f["coin"]].append(r)
    selection=[]
    variations=[]
    attempts=[]
    missing=[]
    for (date,c),rl in sorted(observed.items()):
        rows,gaps=(load_window if venue=='Bybit' else load_binance_window)(date,c)
        if rows is None:
            missing.append(dict(date=date,coin=c,missing=gaps))
            continue
        vals=[case(r,rows) for r in rl]
        # A single example per event, first choose default full-window paths,
        # otherwise take the first (predefined policy and scenario order).
        summaries=[v[0] for v in vals]
        chosen=next((i for i,r in enumerate(rl)
                     if "variant" not in r and r["from_date"]=="2024-01-01" and r["until"]=="2026-12-27"),0)
        selection.append(summaries[chosen])
        variations.extend(summaries)
        attempts.extend(vals[chosen][1])
    result=[]
    for rule in RULES:
        for lag in LAGS:
            v=[x for x in attempts if x["rule"]==rule and x["delay_min"]==lag]
            times=[x["minutes_before_high_bar"] for x in v]
            result.append(dict(rule=rule,delay=lag,examples=len(v),
                               temporal_only=dict(Counter(x["state"] for x in v)),
                               lead=metrics(times),paired_exit_return_per_face=metrics([x["net_per_face"] for x in v])))
    export_csv(out/f"{stem}_minutes.csv",selection)
    export_csv(out/f"{stem}_alternates.csv",variations)
    export_csv(out/f"{stem}_delays.csv",attempts)
    return artifact(out,stem,dict(venue=venue,examples=selection,missing=missing,n_variants=len(variations),timing=result))


def build(out):
    return {k:study(out,k) for k in ["Bybit","Binance"]}


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    cli.add_argument("--venue",choices=["Bybit","Binance"],default="Bybit")
    args=cli.parse_args()
    z=study(args.out,args.venue)
    print("examples",len(z["examples"]),"gaps",z["missing"])
    for r in z["examples"]:
        print(r["date"],r["coin"],r["margin"],r["first_cross"],round(r["day_mark_x"],3),
              round(r["day_peak_minute_rise"],3),round(r["min_spot_credit_required_with_10pct_cash"],3))
