"""Independent hourly scheduling and solvency replay for fully funded inverse sleeves.

Observed prices are bar-open proxies. No assumptions of private credit or recovery
from an external transfer. Scheduled decisions keep the original full-day lag.
"""
from __future__ import annotations
import argparse
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from .common import (read, CAPTURE, START, DAY, HOUR, day, utc, rates, accrue, ann,
                     metrics, export_csv, artifact)
from .rotation import (Scenario, Policy, reserve_choice, enter, leave, load, signals, N)

DAYS=N
HOURS=24*DAYS
RULE=Policy("reserve28","carry_only",28)


@dataclass(frozen=True,slots=True)
class Hour:
    so: float
    sc: float
    fo: float
    fc: float
    mo: float
    mh: float
    ml: float
    mc: float
    turnover: float
    face_traded: float|None
    rate: float|None
    coin_payment: float
    reported: bool


@dataclass(frozen=True)
class Clock:
    enter_hour: int=1
    wait: int=1
    rotate_wait: int=1
    capacity: float=.01
    positive_credit: bool=False
    shock: float=0.
    shock_low: float=.5
    shock_high: float=20.
    forecast_days: int=84
    veto: bool=False
    inside_cash: bool=True
    spread_check: bool=False
    prepaid: float=0.  # already-present coin per USD × mark, before a stressed debit

    def __post_init__(self):
        if (not 0<=self.enter_hour<=23 or not 1<=self.wait<=48
            or not 0<=self.rotate_wait<=48 or not 0<self.capacity<=1.
            or not 0<=self.shock<=.2 or not 0<self.shock_low<=1 or self.shock_high<1
            or self.forecast_days not in (28,84) or not 0<=self.prepaid<=.25):
            raise ValueError("invalid scheduling assumptions")


def series(c,venue):
    if venue=="Bybit":
        files=[CAPTURE/"core"/(c+"-"+x+".json.gz") for x in
               ("spot-trade","inverse-trade","inverse-mark","inverse-fund")]
    elif venue=="Binance":
        files=[CAPTURE/"cm"/(c+"-"+x+".json.gz") for x in ("spot","trade","mark","fund")]
        if not files[0].is_file():
            files[0]=CAPTURE/"quarters"/files[0].name
    else:
        raise ValueError("unknown venue")
    spot,trade,mark,fund=[read(p)["rows"] for p in files]
    def by_hour(rows,is_rate=False):
        data={}
        for x in rows:
            i,r=divmod(x[0]-START,HOUR)
            if (not 0<=i<HOURS or i in data or r>=(60000 if is_rate else 1)):
                raise ValueError("duplicate or unaligned hour")
            data[i]=x
        return data
    a,b,m,r=by_hour(spot),by_hour(trade),by_hour(mark),by_hour(fund,True)
    result=[None]*HOURS
    unit=None
    if venue=="Binance":
        from .collect_cm import universe as cm
        unit=float(cm()[c]["contractSize"])
    for i in sorted(a.keys()&b.keys()&m.keys()):
        s,f,z,receipt=a[i],b[i],m[i],r.get(i)
        rate=cash=None
        direct=False
        if receipt:
            rate=float(receipt[1])
            direct=bool(venue=="Binance" and len(receipt)>2 and receipt[2] and float(receipt[2])>0)
            cash=rate/(float(receipt[2]) if direct else float(z[1]))
        if not all(0<float(v[3])<=min(float(v[1]),float(v[4]))<=max(float(v[1]),float(v[4]))<=float(v[2])
                   for v in (s,f,z)):
            raise ValueError("invalid hour")
        result[i]=Hour(float(s[1]),float(s[4]),float(f[1]),float(f[4]),*map(float,z[1:5]),
                       float(s[5]),float(f[5])*unit if unit else None,rate,cash or 0.,direct)
    return result


def available_six(rows,i):
    """Capacity signal uses only the preceding six *completed* hours."""
    if i<6 or not all(rows[i-6:i]):
        return None
    history=rows[i-6:i]
    cash=sum(x.turnover for x in history)
    known=all(x.face_traded is not None for x in history)
    return min(cash,sum(x.face_traded for x in history)) if known else cash


def possible(hour):
    return bool(hour and hour.turnover>0 and (hour.face_traded is None or hour.face_traded>0))


def guard(pos,tape,cfg,clock,only_open=False):
    available=pos.income if clock.positive_credit else pos.withheld
    spare=cfg.pad/pos.future+available/pos.qty
    worst=tape.mo if only_open else (tape.mh if spare<0 else tape.ml)
    eq=1.+spare*worst
    floor=eq-cfg.mm-cfg.fee_future
    buffer=eq-cfg.k*cfg.mm-cfg.close
    # Hypothetical extra negative payment at a depressed price, followed by a gap.
    # These rates are fixed stress inputs, not today's cap projected into history.
    anchor=tape.mo if only_open else tape.mc
    jump=1.+clock.shock_high*(spare*anchor-clock.shock/clock.shock_low)-cfg.k*cfg.mm-cfg.close
    return floor,buffer,spare,jump


def delayed_adl(position,rows,i,delay,share=.5):
    """Loss vs an intact hedge after a hypothetical partial ADL at this hour's mark.
    USD loss per dollar of face. Future observations only enter this ex post diagnostic.
    """
    t=i+delay
    if t>=len(rows) or not 0<=share<=1 or not rows[i]:
        return None
    h=rows[i]
    if h.mo>=position.future or not all(rows[i+1:t+1]):
        return None
    last=rows[t]
    lost_cash=sum(x.coin_payment for x in rows[i+1:t+1])
    return share*last.so*(1/h.mo-1/last.mo-lost_cash)


def stress_held(records,raw):
    """Apply shocks on the same dates. Does not feed back into selection or fills."""
    cases=[]
    for deal in records:
        a,b=deal["start_hour"],deal["end_hour"]
        bars=raw[deal["coin"]]
        for lag in (1,6,24):
            n=0
            worst=None
            for i in range(a,b-lag+1):
                if bars[i].mo>=deal["entry_perp"]:
                    continue
                y=delayed_adl(Entry(deal["entry_perp"]),bars,i,lag)
                if y is None:
                    continue
                n+=1
                if worst is None or y<worst[0]:
                    worst=(y,i)
            if worst is not None:
                cases.append(dict(coin=deal["coin"],start=deal["start"],delay_hours=lag,
                     tested=n,worst_change_per_face=worst[0],worst_dollars=deal["face"]*worst[0],
                     adl_clock=utc(START+worst[1]*HOUR)))
    return cases


@dataclass(frozen=True,slots=True)
class Entry:
    future:float


def proxy(pos,bar,cfg):
    """Conservative hypothetical paired liquidation now. Separate from margin-account value."""
    s=bar.sc*(1-cfg.slip)
    f=bar.fc*(1+cfg.slip)
    native=pos.qty/f*(1-cfg.fee_future)+pos.qty*cfg.pad/pos.future+pos.income
    return native*s*(1-cfg.fee_spot)


def bookkeeper(bars,signals_by_date,raw,q,cfg,clock=Clock(),offset=0,first=0,end=DAYS,detail=False,
               policy=RULE,travel=None,blackout=None):
    """One pre-funded account. No cash from pending proceeds or positive uncredited margin."""
    if (not cfg.inverse or not 0<=first<end<=DAYS or not 0<=offset<28 or cfg.sweep
        or policy.signal!="carry_only"):
        raise ValueError("unsupported replay")
    if travel is not None and blackout is not None:
        raise ValueError("independent experiments only")
    cash=peak=cfg.capital
    interest=draw=0.
    state="COMPLETE"
    issue=None
    deals,curve=[],[]
    target=None
    target_at=None
    emergency_at=None
    pos=None
    minimum=minimum_extra=minimum_at_open=1e9
    min_mark_equity=1e9
    max_ratio=0.
    exit_burden=0.
    face_hours=0.
    tally=Counter()
    active=0
    event_count=0
    no_fill=0
    hit_at=None
    def finish(i,reason,s,f):
        nonlocal cash,pos,exit_burden,emergency_at,hit_at
        p=leave(pos,s,f,cfg)
        earlier=available_six(raw[pos.coin],i)
        rate=pos.qty/earlier if earlier else None
        if rate is not None:
            exit_burden=max(exit_burden,rate)
        if rate is None or rate>clock.capacity:
            tally["thin_exit"]+=1
        deals.append(dict(coin=pos.coin,start_hour=pos.start,end_hour=i,start=utc(START+pos.start*HOUR),
                          end=utc(START+i*HOUR),hours=i-pos.start,reason=reason,face=pos.qty,used=pos.cost,
                          min_buffer=pos.min_spare,max_mult=pos.max_mult,prior_capacity_share=rate,
                          guard=(utc(START+hit_at*HOUR) if hit_at is not None else None),
                          **p))
        cash+=p["proceeds"]
        tally[reason]+=1
        pos=emergency_at=hit_at=None

    def schedule_guard(i,delay):
        nonlocal emergency_at,target,target_at,hit_at
        if emergency_at is None:
            emergency_at=i+delay
            hit_at=i
            target=target_at=None
            tally["alerts"]+=1

    availability=first*24
    excursions=[]
    charge_cost=0.
    committed=False
    hours_inside=0
    signal_day=None
    policy_days=min(clock.forecast_days,84)
    for i in range(first*24,end*24):
        d,h=divmod(i,24)
        t=START+i*HOUR
        prior=q[START+DAY*d]
        bar=None
        if h==0:
            gross=(1+prior/365.)**(1./24)-1 if cfg.idle and clock.inside_cash else 0.
            if d>=first+offset and (d-first-offset)%policy.interval==0 and emergency_at is None:
                if target_at is not None:
                    raise ValueError("unsettled switch")
                if travel is not None and i<availability:
                    tally["transfer_cooldown"]+=1
                else:
                    look=min(policy_days,end-d)
                    adjusted=prior
                    if travel is not None and not pos:
                        look=min(policy_days,end-d-travel.days)
                        if look>0:
                            adjusted+=travel.apr_cost(cash,cfg,look,prior)
                    target=(reserve_choice(policy,signals_by_date[d],pos.coin if pos else None,cfg,
                                           adjusted,look,set()) if look>0 else None)
                    signal_day=d
                    target_at=i+clock.enter_hour
                    if travel is not None and not pos and target:
                        cost=travel.quote(cash)
                        charge_cost+=cost
                        cash-=cost
                        committed=True
                        target_at+=24*travel.days
                        excursions.append(dict(signal=utc(t),planned=utc(START+target_at*HOUR),
                                               selected=target,cost=cost,filled=False,returned=None))
        if pos:
            bar=raw[pos.coin][i]
            ref=bars[pos.coin][d]
            # Current-day and intrahour data are ONLY grounds for censoring a path,
            # not signals or permission to silently substitute another opportunity.
            if not bar or not ref or not ref.funding_ok:
                state="HELD_DATA_GAP"
                issue=dict(time=utc(t),coin=pos.coin)
                break
            if bar.rate is not None:
                charge=bar.coin_payment*pos.qty
                pos.income+=charge
                pos.withheld+=min(0.,charge)
                tally["fund_events"]+=1
                tally["mark_proxy"]+=int(not bar.reported)
                event_count+=1
            f0,b0,native0,jump0=guard(pos,bar,cfg,clock,True)
            minimum_at_open=min(minimum_at_open,b0)
            if f0<=0.:
                state="MODEL_FLOOR_BREACH"
                issue=dict(time=utc(t),coin=pos.coin,decision="before_exit",deficit=f0)
                break
            if emergency_at is not None and i>=emergency_at:
                if not possible(bar):
                    state="EXIT_UNVERIFIED"
                    issue=dict(time=utc(t),coin=pos.coin)
                    break
                finish(i,"guard",bar.so,bar.fo)
                target=target_at=None
            elif blackout is not None and blackout[pos.coin][i]:
                # Cutoffs calculated from earlier complete bars alone. A same-hour settlement
                # is already irrevocable above, even if a signal demands an exit now.
                if not possible(bar):
                    state="EXIT_UNVERIFIED"
                    issue=dict(time=utc(t),coin=pos.coin)
                    break
                reason="pre_alert" if blackout[pos.coin][i]>0 else "pre_gap"
                finish(i,reason,bar.so,bar.fo)
                target=target_at=None
            elif target_at==i and target!=pos.coin:
                if not possible(bar):
                    state="EXIT_UNVERIFIED"
                    issue=dict(time=utc(t),coin=pos.coin)
                    break
                finish(i,"change" if target else "cash",bar.so,bar.fo)
                if target:
                    target_at+=clock.rotate_wait
            elif (native0<0 or b0<=0 or (clock.veto and jump0<=0)
                  or (clock.prepaid and native0*bar.mo<=clock.prepaid)):
                schedule_guard(i,clock.wait)

        if target_at==i:
            if target and not pos:
                if travel is not None and travel.recheck:
                    # Hold the originally selected asset fixed. Recheck only with completed daily data.
                    data=signals_by_date[d]
                    check={target:data[target]} if target in data else {}
                    if reserve_choice(policy,check,None,cfg,prior,min(policy_days,end-d),set())!=target:
                        tally["cancelled_recheck"]+=1
                        target=None
                    else:
                        signal_day=d
            if target and not pos and blackout is not None and blackout[target][i]:
                tally["skip_pre_alert" if blackout[target][i]>0 else "skip_pre_gap"]+=1
                target=None
            if target and not pos:
                series_now=raw[target]
                cap=available_six(series_now,i)
                bar=series_now[i]
                ref=bars[target][d]
                if not possible(bar) or not ref or not ref.funding_ok:
                    state="ENTRY_UNVERIFIED"
                    issue=dict(time=utc(t),coin=target)
                    break
                old=series_now[i-1] if i else None
                if not cap or not old:
                    no_fill+=1
                elif clock.spread_check and (abs(old.mc/old.sc-1)>.01 or old.fc/old.sc-1<-.003
                                             or abs(old.fc/old.mc-1)>.01 or old.mh/old.ml>1.15):
                    tally["price_block"]+=1
                else:
                    signal=signals_by_date[signal_day][target]
                    # Truncate the order rather than extrapolating a depth assumption.
                    point=replace(signal,volume=min(signal.volume,clock.capacity*cap/cfg.participation))
                    candidate=enter(target,i,bar,point,cash,cfg)
                    if candidate is None:
                        no_fill+=1
                    elif clock.prepaid and min(old.mc,bar.mo)*cfg.pad/candidate.future<=clock.prepaid:
                        # Prior completed mark and the modeled entry quote must both be sufficient.
                        tally["reserve_block"]+=1
                    elif clock.veto and guard(candidate,bar,cfg,clock,True)[3]<=0:
                        tally["stress_block"]+=1
                    else:
                        pos=candidate
                        cash-=pos.cost
                        if travel is not None:
                            excursions[-1]["filled"]=True
                        if bar.face_traded is not None:
                            tally["entry_over_hour"]+=int(pos.qty>bar.face_traded)
                        tally["entry_over_spot_hour"]+=int(pos.cost>bar.turnover)
            target=target_at=None

        if pos:
            floor,buffer,native,jump=guard(pos,bar,cfg,clock)
            minimum=min(minimum,buffer)
            minimum_extra=min(minimum_extra,jump)
            pos.min_spare=min(pos.min_spare,buffer)
            pos.max_mult=max(pos.max_mult,bar.mh/pos.future)
            max_ratio=max(max_ratio,pos.max_mult)
            min_mark_equity=min(min_mark_equity,(1.+native*bar.mc)*bar.sc/bar.mc)
            if floor<=0:
                state="MODEL_FLOOR_BREACH"
                issue=dict(time=utc(t),coin=pos.coin,decision="intrahour",deficit=floor)
                break
            if native<0:
                tally["coin_deficit_hours"]+=1
            if jump<=0:
                tally["stress_hours"]+=1
            # Close-based shocks are first known at i+1. A debit is known only after
            # the opening receipt. At no point is a modeled breach healed by a future exit.
            if native<0:
                schedule_guard(i,clock.wait)
            if (buffer<=0 or (clock.veto and jump<=0)
                or (clock.prepaid and native*bar.mc<=clock.prepaid)):
                schedule_guard(i,clock.wait+1)
            active+=1
            face_hours+=pos.qty
        if cash<-1e-7:
            raise ValueError("overcommitted")
        if travel is not None:
            if committed and pos is None and target is None:
                availability=i+24*travel.days
                excursions[-1]["returned"]=utc(START+availability*HOUR)
                committed=False
            if pos and not committed:
                raise ValueError("unfunded venue")
            outside=not committed and i>=availability
            hours_inside+=int(not outside)
            gross=(1+prior/365.)**(1./24)-1 if cfg.idle and outside else 0.
        interest+=cash*gross
        cash*=1+gross
        if i==end*24-1 and pos:
            if not possible(bar):
                state="FINAL_EXIT_UNVERIFIED"
                issue=dict(time=utc(t),coin=pos.coin)
                break
            finish(i+1,"period_end",bar.sc,bar.fc)
        nav=cash+(proxy(pos,bar,cfg) if pos else 0.)
        if nav<=0:
            state="CAPITAL_EXHAUSTED"
            issue=dict(time=utc(t))
            break
        peak=max(nav,peak)
        draw=min(draw,nav/peak-1)
        if detail and h==23:
            curve.append(dict(date=day(t),nav=nav,cash=cash,coin=pos.coin if pos else None,
                              drawdown=nav/peak-1))
    complete=state=="COMPLETE"
    total=sum(z["pnl"] for z in deals)
    if travel is not None and complete and committed:
        if pos is not None or target is not None:
            raise ValueError("unclosed transfer")
        excursions[-1]["returned"]=utc(START+(end*24+travel.days*24)*HOUR)
    if complete and abs(cash-cfg.capital-total-interest+charge_cost)>max(1e-6,cfg.capital*1e-9):
        raise ValueError("hourly ledger imbalance")
    days=end-first
    base=ann(1+accrue(q,START+first*DAY,START+end*DAY),days)
    report=dict(venue=cfg.venue,policy=policy.label,capital=cfg.capital,offset=offset,status=state,issue=issue,
                first=day(START+first*DAY),last=day(START+(end-1)*DAY),trades=len(deals),held_hours=active,
                allocation=face_hours/(days*24*cfg.capital),annual=ann(cash/cfg.capital,days) if complete else None,
                total_return=cash/cfg.capital-1 if complete else None,benchmark=base,
                drawdown=draw if complete else None,interest=interest,closed_pnl=total,receipts=event_count,
                minimum_buffer=minimum if minimum<1e8 else None,minimum_additional=minimum_extra if minimum_extra<1e8 else None,
                minimum_open=minimum_at_open if minimum_at_open<1e8 else None,low_spot_wallet=min_mark_equity if min_mark_equity<1e8 else None,
                max_mark=max_ratio if active else None,exit_burden=exit_burden if deals else None,
                guard_count=tally["guard"],depleted_hours=tally["coin_deficit_hours"],
                stress_hours=tally["stress_hours"],no_fill=no_fill,account=tally)
    if travel is not None:
        report.update(transit=excursions,transfer_cost=charge_cost,locked_hours=hours_inside,
                      terminal_value="VALUED_ON_RETURN" if committed or availability>end*24 else "OUTSIDE")
    return report,deals,curve


def cases(c,g):
    yield "basic",c,g
    yield "guard6h",c,replace(g,wait=6)
    yield "guard24h",c,replace(g,wait=24)
    yield "entry6h",c,replace(g,enter_hour=6)
    yield "entry12h",c,replace(g,enter_hour=12)
    yield "roll24h",c,replace(g,rotate_wait=24)
    yield "native_credit",c,replace(g,positive_credit=True)
    yield "no_cash",c,replace(g,inside_cash=False)
    yield "slippage_20bp",replace(c,slip=.002),g
    yield "cap_20pct",replace(c,reserve=.8),g
    yield "cap_10pct",replace(c,reserve=.9),g
    yield "signal_recheck",c,replace(g,spread_check=True)
    yield "horizon28",c,replace(g,forecast_days=28)
    yield "low_activity",c,replace(g,capacity=.001)
    yield "stress_half_50bp",c,replace(g,shock=.005,shock_low=.5,veto=True)
    yield "stress_twentieth_50bp",c,replace(g,shock=.005,shock_low=.05,veto=True)
    yield "stress_half_250bp",c,replace(g,shock=.025,shock_low=.5,veto=True)
    yield "stress_half_250bp_plus",replace(c,pad=.01),replace(g,shock=.025,shock_low=.5,veto=True)
    for cash in (200.,1000.,10000.,50000.):
        yield "size_"+str(int(cash)),replace(c,capital=cash),g


def prepare(venue):
    cfg=Scenario(venue=venue,kind="inverse",fee_future=.00055 if venue=="Bybit" else .0005)
    quotes=rates()
    market,info=load(venue,"inverse")
    daily=signals(market)
    raw={c:series(c,venue) for c in sorted(market)}
    return market,daily,raw,quotes,cfg


def evaluate(out,venue):
    market,daily,raw,quotes,cfg=prepare(venue)
    clock=Clock()
    summary,ledger,diagnostics,curves,shifts,cohorts=[],[],[],[],[],[]
    for key,c,g in cases(cfg,clock):
        result,trades,curve=bookkeeper(market,daily,raw,quotes,c,g,detail=key=="basic")
        summary.append(dict(case=key,**result))
        if key=="basic":
            diagnostics=stress_held(trades,raw)
            curves=curve
        if key in ("basic","signal_recheck","horizon28","stress_half_250bp_plus","guard24h"):
            ledger.extend(dict(case=key,**x) for x in trades)
    for i in range(28):
        r,_,_=bookkeeper(market,daily,raw,quotes,cfg,clock,offset=i)
        shifts.append(r)
    for a,b in ((0,366),(366,731),(731,N),(366,N)):
        for name,group in (("all","all"),("major","major"),("alt","small")):
            x,_,_=bookkeeper(market,daily,raw,quotes,cfg,clock,first=a,end=b,
                             policy=replace(RULE,group=group))
            cohorts.append(dict(group=name,**x))
    stem=venue.lower()+"_hourly"
    for key,arr in (("cases",summary),("trades",ledger),("adl",diagnostics),
                    ("curve",curves),("offsets",shifts),("cohorts",cohorts)):
        if arr:
            export_csv(out/(stem+"_"+key+".csv"),arr)
    adl={}
    for h in (1,6,24):
        a=[x for x in diagnostics if x["delay_hours"]==h]
        adl[str(h)]=dict(grids=sum(x["tested"] for x in a),
             worst_case=min(a,key=lambda x:x["worst_change_per_face"]) if a else None,
             worst_by_position=metrics(x["worst_change_per_face"] for x in a))
    return artifact(out,stem,dict(venue=venue,scope=len(market),cases=summary,cohorts=cohorts,adl=adl,
                   offsets=metrics(x["annual"] for x in shifts),
                   shift_states=dict(Counter(x["status"] for x in shifts))))


def build(out):
    return {v:evaluate(out,v) for v in ("Bybit","Binance")}


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("--venue",default="Bybit",choices=("Bybit","Binance"))
    a=p.parse_args()
    q=evaluate(a.out,a.venue)
    for r in q["cases"]:
        print(r["case"],r["trades"],r["guard_count"],r["depleted_hours"],
              round(r["annual"]*100,3) if r["annual"] is not None else r["status"])
    print(q["offsets"],q["shift_states"])
