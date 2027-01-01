"""Day-aligned, historical common-legs inventory for carry research.

A tradeable-looking row is a proxy, never a historical permission or a tick record.
Bybit focus names use hourly marks at funding; for daily-only data the day OPEN is
an explicit approximation, with a separate worst directional intraday sensitivity.
"""
from collections import Counter, defaultdict
from math import fsum
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from .common import CAPTURE, START, END, DAY, HOUR, timestamp, read, day, avg, metrics, export_csv, artifact
from .collect_history import products
from .margin import funding_cash

N=(END-START)//DAY
MAJORS=("BTC","ETH")


@dataclass(frozen=True,slots=True)
class Bar:
    # Open / close, 24h spot turnover, future trade, mark open/extremes/close.
    so:float
    sc:float
    volume:float
    fo:float
    fc:float
    mo:float
    mh:float
    ml:float
    mc:float
    rate:float
    boundary:float  # cash for quantity 1 charged before rebalancing
    inside:float
    negative:float # conservative debits, intraday negative cash only
    lower:float    # pessimistic non-boundary funding cash
    upper:float
    count:int
    active:bool
    funding_ok:bool
    proxied:int


@dataclass(frozen=True,slots=True)
class Point:
    symbol:str
    short:float  # 7d mean per day
    long:float   # 28d mean per day
    basis:float
    residual:float
    volume:float
    alert:bool
    dislocation:bool
    s:float
    f:float


def read_rows(path):
    return read(path)["rows"] if path.is_file() else []


def by_days(rows):
    d=defaultdict(list)
    prev=START-1
    for r in rows:
        if r[0]<=prev or not START<=r[0]<END:
            raise ValueError("duplicate or out-of-window observations")
        d[(r[0]-START)//DAY].append(r)
        prev=r[0]
    return d


def good_candles(a,step):
    return (len(a)==DAY//step and all(r[0]%step==0 and
            0<float(r[3])<=min(float(r[1]),float(r[4]))<=max(float(r[1]),float(r[4]))<=float(r[2]) for r in a))


def aggregate(i,a,b,m,events,step,venue,kind):
    start=START+i*DAY
    if not (good_candles(a,step) and good_candles(b,step) and good_candles(m,step)):
        return None
    # Input to the pinned ticket median. Preserve small amounts on older Python as well.
    volume=fsum(float(r[5]) for r in a)
    changed=max(float(r[2]) for r in b)>min(float(r[3]) for r in b)
    active=volume>0 and changed and not (len(b[0])>=7 and sum(int(v[6]) for v in b)<=0)
    mo=float(m[0][1])
    mh=max(float(r[2]) for r in m)
    ml=min(float(r[3]) for r in m)
    zero=inside=rate=negative=lower=upper=0.
    proxy=0
    # Missing settlements are not replaced by zero. A gap larger than the maximum
    # supported 8h cadence is censored; shorter missing funding changes may be undetectable.
    ok=(len(events)>=3 and events[0][0]-start<60000 and
        start+DAY-events[-1][0]<=8*HOUR+60000 and
        all(0<y[0]-x[0]<=8*HOUR+60000 for x,y in zip(events,events[1:])))
    # Announcement B17 explicitly cancelled this single COIN-M settlement.
    # It is no cash flow, not an inferred 0% receipt. Count only the actual events.
    if (venue=="Binance" and kind=="inverse" and start==timestamp("2026-06-30") and
        len(events)==2 and all(0<=x[0]-start-n*HOUR<60000 for x,n in zip(events,(0,16)))):
        ok=True
    for row in events:
        t,r=row[0],float(row[1])
        rate+=r
        if venue=="Binance" and len(row)>2 and row[2] and float(row[2])>0:
            px=float(row[2])
            lo=hi=px
        else:
            j=(t-start)//step
            px=float(m[j][1])
            lo,hi=float(m[j][3]),float(m[j][2])
            if step==DAY and t-start>=60000:
                proxy+=1
        f=funding_cash(kind,1.,px,r)
        if t-start<60000:
            zero+=f
        else:
            inside+=f
            low,high=sorted((funding_cash(kind,1.,lo,r),funding_cash(kind,1.,hi,r)))
            negative+=min(0.,low)
            lower+=low
            upper+=high
    return Bar(float(a[0][1]),float(a[-1][4]),volume,float(b[0][1]),float(b[-1][4]),mo,mh,ml,float(m[-1][4]),
               rate,zero,inside,negative,lower,upper,len(events),active,ok,proxy)


def load_asset(c,venue,kind):
    if venue=="Bybit":
        d=CAPTURE/"core"
        if not (d/f"{c}-{kind}-mark.json.gz").exists():
            d=CAPTURE/"wide"
        step=HOUR if d.name=="core" else DAY
        paths=[d/f"{c}-{suffix}.json.gz" for suffix in ["spot-trade",kind+"-trade",kind+"-mark",kind+"-fund"]]
    elif venue=="Binance" and kind=="inverse":
        d=CAPTURE/"cm"
        step=HOUR
        spot=CAPTURE/"quarters"/(c+"-spot.json.gz")
        paths=[spot if spot.is_file() else d/spot.name]+[d/f"{c}-{k}.json.gz" for k in ("trade","mark","fund")]
        if not all(p.is_file() for p in paths):
            raise ValueError("COIN-M asset incomplete: "+c)
    elif venue=="Binance" and kind=="linear":
        d=CAPTURE/"binance"
        step=DAY
        paths=[d/k/(c+"USDT.json.gz") for k in ("spot","trade","mark","fund")]
    else:
        raise ValueError("unsupported data")
    spot,future,mark,fund=[read_rows(p) for p in paths]
    a,b,m,r=map(by_days,(spot,future,mark,fund))
    bars=[None]*N
    valid=0
    events=0
    for i in sorted(a.keys() & b.keys() & m.keys()):
        x=aggregate(i,a[i],b[i],m[i],r.get(i,[]),step,venue,kind)
        bars[i]=x
        if x and x.active and x.funding_ok:
            valid+=1
            events+=x.count
    max_unchanged=0
    run=0
    last=None
    if venue=="Binance":
        for row in fund:
            value=row[2]
            run=run+1 if last==value and value else 1
            max_unchanged=max(max_unchanged,run)
            last=value
    indices=[i for i,x in enumerate(bars) if x and x.active and x.funding_ok]
    obs=dict(venue=venue,kind=kind,coin=c,spot_rows=len(spot),trade_rows=len(future),
             mark_rows=len(mark),fund_rows=len(fund),joint_complete=sum(x is not None for x in bars),
             active_days=valid,eligible_funding_receipts=events,span_step_hours=step/HOUR,
             no_spot_or_stale=sum(1 for x in bars if x and not x.active),
             first=day(START+indices[0]*DAY) if indices else None,last=day(START+indices[-1]*DAY) if indices else None,
             max_identical_funding_marks=max_unchanged,
             missing_funding_days=sum(1 for x in bars if x and x.active and not x.funding_ok),
             proxy_count=sum(x.proxied for x in bars if x and x.active and x.funding_ok))
    return bars,obs


def point(symbol,q):
    """Input sequence has exactly 28 prior completed dates. No access to future dates."""
    if len(q)!=28 or not all(x and x.active and x.funding_ok for x in q):
        return None
    w=q[-7:]
    z=q[-1]
    med=median(x.volume for x in w)
    if med<500000:
        return None
    basis=z.fc/z.sc-1
    shock=(z.mh/z.ml>=1.25 or abs(z.mc/q[-2].mc-1)>=.10
           or z.volume>=5*median(x.volume for x in q[-8:-1]) or abs(z.mc/z.sc-1)>=.01)
    divergence=(abs(z.mc/z.sc-1)>.02 or abs(z.fc/z.mc-1)>.01 or abs(basis)>.03)
    return Point(symbol,sum(x.rate for x in w)/7,sum(x.rate for x in q)/28,basis,
                 basis-median(x.fc/x.sc-1 for x in q[-15:-1]),med,shock,divergence,z.sc,z.fc)


def universe(venue,kind):
    if venue=="Bybit":
        spec=read(CAPTURE/"pulse"/"spec.json.gz")
        return sorted(spec["inverse"] if kind=="inverse" else spec["linear"]["pairs"])
    if kind=="inverse":
        from .collect_cm import universe as coin_markets
        return sorted(coin_markets())
    return [s[:-4] for s,x in read(CAPTURE/"binance"/"universe.json.gz").items()
            if x["spot_archive"] or x["spot_active"]]


def load(venue,kind="linear",subset=None):
    result={}
    status=read(CAPTURE/"binance"/"universe.json.gz") if venue=="Binance" else {}
    details=[]
    for c in (subset if subset is not None else universe(venue,kind)):
        bars,info=load_asset(c,venue,kind)
        if venue=="Binance":
            info["end_status"]=status[c+"USDT"]["current"] if kind=="linear" else "CM_TRADING"
        details.append(info)
        # Keep even short series. Inclusion never requires future price availability.
        result[c]=bars
    return result,details


def signals(markets):
    daily=[{} for _ in range(N)]
    for c,bars in markets.items():
        for i in range(29,N):
            if not bars[i-2]:
                continue
            x=point(c,bars[i-29:i-1])
            if x:
                daily[i][c]=x
    return daily

def groups(markets,details,points,venue,kind,out):
    spans=[("2024",0,366),("2025",366,731),("2026",731,N),("all",0,N)]
    status={r["coin"]:r.get("end_status") for r in details}
    bycoin=[]
    for c,bars in markets.items():
        for year,i,j in spans:
            arr=[x for x in bars[i:j] if x and x.active and x.funding_ok]
            if not arr:
                continue
            bycoin.append(dict(coin=c,label=year,days=len(arr),funding_apr=365*avg(x.rate for x in arr),
                negative_days=sum(x.rate<0 for x in arr),max_jump=max(x.mh/x.mo-1 for x in arr),
                turn_median=median(x.volume for x in arr),end_status=status[c]))
    name=(venue+"_"+kind).lower()
    export_csv(out/(name+"_coins.csv"),bycoin)
    export_csv(out/(name+"_inventory.csv"),details)
    daily=[]
    for i in range(N):
        valid={c:a[i] for c,a in markets.items() if a[i] and a[i].active and a[i].funding_ok}
        small=[x for c,x in valid.items() if c not in MAJORS]
        core=[x for c,x in valid.items() if c in MAJORS]
        if not small or not core:
            continue
        def rate(pred):
            a=avg(x.rate for c,x in valid.items() if pred(c))
            return a*365 if a is not None else None
        daily.append(dict(date=day(START+i*DAY),n=len(valid),screened=len(points[i]),
                     blue=rate(lambda c:c in MAJORS),other=rate(lambda c:c not in MAJORS),
                     median_other=365*median(x.rate for x in small),
                     active_today=rate(lambda c:status[c]=="TRADING"),
                     inactive_today=rate(lambda c:status[c] in ("SETTLING","NOT_IN_CATALOG")),
                     other_negative=sum(x.rate<0 for x in small)/len(small),
                     # Diagnostic daily oracle. Never traded or fed into a signal.
                     other_above13=sum(x.rate>.13/365 for x in small)/len(small),
                     lagged_effective=rate(lambda c:c in points[i] and c not in MAJORS)))
    export_csv(out/(name+"_daily.csv"),daily)
    groups=[]
    for year,i,j in spans:
        days=[x for x in daily if year=="all" or x["date"].startswith(year)]
        eligible=[x for x in bycoin if x["label"]==year and x["days"]>=.75*(j-i) and x["coin"] not in MAJORS]
        fm=metrics(x["funding_apr"] for x in eligible)
        groups.append(dict(period=year,days=len(days),coverage_75=len(eligible),
                    above13=sum(x["funding_apr"]>.13 for x in eligible),
                    positive=sum(x["funding_apr"]>0 for x in eligible),per_asset=fm,
                    **{k:avg(x[k] for x in days) for k in ["blue","other","median_other","other_negative",
                    "other_above13","screened","active_today","inactive_today","lagged_effective"]}))
    return dict(venue=venue,kind=kind,requested=len(details),series=sum(r["active_days"]>0 for r in details),
            funding_events=sum(r["fund_rows"] for r in details),eligible_events=sum(r["eligible_funding_receipts"] for r in details),
            coverage_days=sum(r["active_days"] for r in details),groups=groups,
            max_repeated=sorted(details,key=lambda x:-x["max_identical_funding_marks"])[:5] if venue=="Binance" else [],
            inactive_series=sum(r.get("end_status") in ("SETTLING","NOT_IN_CATALOG") and r["active_days"]>0 for r in details))
