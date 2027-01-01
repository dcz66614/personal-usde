"""Stateless thresholds and time-aware observations. Every flag is advisory."""
from __future__ import annotations
from collections import deque
from dataclasses import dataclass,field
from .config import number, positive, ms


@dataclass
class Report:
    at: int
    valid: dict=field(default_factory=dict)
    alerts: dict=field(default_factory=dict)
    quotes: list=field(default_factory=list)
    gaps: list=field(default_factory=list)

    def verified(self,scope,stamp):
        self.valid[scope]=int(stamp)

    def add(self,scope,tag,grade,description,**facts):
        key=scope+"/"+tag
        self.alerts[key]=dict(key=key,scope=scope,grade=grade,text=description,facts=facts)

    def health(self,venue,errors,stamp):
        scope="DATA."+venue
        if errors:
            self.gaps.append(venue)
            self.add(scope,"UNVERIFIED",2,"报价缺失、错时或来源中断，暂停判断",affected=errors[:32])
        else:
            self.verified(scope,stamp)


def pool_state(p):
    """M03–M04. Pool pressure is public. It cannot establish an individual reduction."""
    balance=number(p["b"])
    if balance<=0:
        return 3,dict(reason="POOL_NONPOSITIVE",balance=balance)
    threshold=number(p["adl_tt"],0)
    if balance<=threshold:
        return 0,dict(reason="GROUP_TEST_NOT_ACTIVE",balance=balance,threshold=threshold)
    trigger=number(p["i_pr"],-1000.,0.)
    stop=number(p["adl_sr"],trigger,0.)
    ratio=number(p["pr"])
    if trigger==0.:
        raise ValueError("invalid ADL threshold")
    severity=3 if ratio<=trigger else (2 if ratio<=stop or ratio<=trigger*.75 else 0)
    return severity,dict(balance=balance,threshold=threshold,trigger=trigger,stop=stop,ratio=ratio)


def paper_exposure(scenario,mark,spot,negative_next=0.):
    """A static research example. No account data is read, inferred or fetched."""
    x=positive(mark)/scenario["entry"]
    y=positive(spot)/scenario["entry"]
    p,d=scenario["posted"],scenario["debit"]
    m,c=scenario["mm"],scenario["close"]
    rate=min(0.,number(negative_next,-1.,1.))
    if scenario["kind"]=="inverse":
        eq=1.+(p-d-1.)*x
        wallet=eq*y/x
        extra=p-1.-d+rate/x
        two_debits=p-1.-d-.02/x
    else:
        eq=(.97*p+1.-x-d)/x
        wallet=(eq*x+y)
        extra=two_debits=None
    return dict(mark_ratio=x,spot_ratio=y,mark_equity_per_current_unit=eq,
                wallet_per_entry_face=wallet,buffer=eq-2*m-c,floor=eq-m-c,
                stressed_buffer=eq+rate-2*m-c,native_after_one_negative=extra,
                native_after_two_stress_debits=two_debits)


def prior(window,t,horizon):
    # Seek a full lookback, never substitute the first tick after an outage.
    for ts,mark,oi in reversed(window):
        if ts<=t-horizon:
            return (mark,oi) if t-horizon-ts<=4000 else (None,None)
    return None,None


class Engine:
    def __init__(self,feed):
        self.f=feed
        self.cfg=feed.cfg
        self.history={}
        self.last_rates={}
        self.last_clocks={}
        self.paper={(p["kind"],p["coin"]):p for p in self.cfg.paper}
        self.restart={}

    def pool(self,k,r):
        stamp=self.f.adl_time.get(k)
        errors=[]
        for kind,c,sym in self.cfg.pairs:
            if k!=kind:
                continue
            key=k,sym
            scope="POOL."+sym
            data=None
            mode="UNAVAILABLE"
            if stamp and k in self.f.active and -2000<=r.at-stamp<=20000 and key in self.f.adl:
                data,when,mode=self.f.adl[key],stamp,"STREAM"
            elif (self.f.rest_at and -2000<=r.at-self.f.rest_at<=165000 and sym in self.f.rest_pool):
                data,when,mode=self.f.rest_pool[sym],self.f.rest_at,"PUBLIC_MINUTE"
            if data is None:
                self.f.pool_modes[sym]="UNAVAILABLE"
                errors.append(sym)
                continue
            self.f.pool_modes[sym]="UNAVAILABLE"
            try:
                level,context=pool_state(data)
                context["source"]=mode
                context["asof"]=when
            except (KeyError,TypeError,ValueError,ArithmeticError):
                errors.append(sym)
                continue
            self.f.pool_modes[sym]=mode
            r.verified(scope,when)
            if level:
                r.add(scope,"ADL",level,"公共池出现自动减仓条件或逼近阈值，需核对两腿是否仍匹配",**context)
        r.health("ADL_"+k,errors,max(stamp or 0,self.f.rest_at))

    def stable(self,r):
        x=self.f.fresh("spot","USDEUSDT",r.at)
        y=self.f.fresh("spot","USDCUSDT",r.at)
        if not x or not y or abs(x["ts"]-y["ts"])>6500:
            r.health("STABLE",["USDEUSDT/USDCUSDT"],0)
            return
        t=min(x["ts"],y["ts"])
        r.health("STABLE",[],t)
        r.verified("STABLE",t)
        for name,ratio in (("USDE_USDC",x["bid"]/y["ask"]),("USDC_USDT",y["bid"])):
            if abs(ratio-1)>=self.cfg.thresholds["stablecoin"]:
                r.add("STABLE",name,3 if abs(ratio-1)>=.02 else 2,
                      "稳定币本地可见兑换价偏离，需核对独立市场和赎回状态",observed=ratio)
        r.quotes.append(dict(symbol="USDEUSDT",ts=t,spot=x["mid"],usdc_bid_ratio=x["bid"]/y["ask"]))

    def step(self,t=None):
        r=Report(ms() if t is None else t)
        self.stable(r)
        for k in self.cfg.sources:
            if self.f.since.get(k)!=self.restart.get(k):
                self.restart[k]=self.f.since.get(k)
                for key in list(self.history):
                    if key[0]==k:
                        self.history.pop(key,None)
                        self.last_rates.pop(key,None)
                        self.last_clocks.pop(key,None)
            missing=[]
            times=[]
            for sym in sorted(self.f.instruments[k]):
                row=self.f.fresh(k,sym,r.at)
                if row:
                    times.append(row["ts"])
                else:
                    missing.append(sym)
                    self.history.pop((k,sym),None)
            r.health(k,missing,min(times) if times else r.at)
            if k in ("inverse","linear"):
                self.pool(k,r)
        self.reference(r)
        stale=[]
        times=[]
        for k,c,sym in self.cfg.pairs:
            z=self.f.fresh(k,sym,r.at)
            s=self.f.fresh("spot",c+"USDT",r.at)
            if not z:
                stale.append(sym)
                self.f.peak.pop((k,sym),None)
                continue
            if not s or abs(z["ts"]-s["ts"])>5000:
                stale.append(sym)
                s=None
            else:
                times.append(min(z["ts"],s["ts"]))
            self.check(k,c,sym,z,s,r)
        r.health("PAIR_SYNC",stale,min(times) if times else r.at)
        return r

    def reference(self,r):
        if not self.cfg.reference:
            return
        errors=[]
        times=[]
        for c in self.cfg.reference:
            x=self.f.fresh("spot",c+"USDT",r.at)
            y=self.f.fresh("ref",c+"-USDT",r.at)
            if not x or not y or abs(y["ts"]-x["ts"])>5000:
                errors.append(c)
                continue
            t=min(x["ts"],y["ts"])
            times.append(t)
            key="CROSS."+c
            r.verified(key,t)
            difference=x["mid"]/y["mid"]-1
            if abs(difference)>.006:
                r.add(key,"VENUE_GAP",3 if abs(difference)>.02 else 2,
                      "Bybit 与 OKX 现货中间价分离，检查单场所异常",distance=difference)
        r.health("REFERENCE_SYNC",errors,min(times) if times else r.at)

    def check(self,k,c,sym,z,spot,r):
        key=(k,sym)
        scoped=k+"."+sym
        r.verified(scoped,z["ts"])
        cfg=self.cfg.thresholds
        mark=z["mark"]
        lo,hi=self.f.peak.pop(key,(mark,mark))
        q=dict(symbol=sym,ts=z["ts"],mark=mark,index=z["index"],oi=z["oi"],
               estimate=z["rate"],settlement=z["next"],mark_low=lo,mark_high=hi)
        window=self.history.setdefault(key,deque(maxlen=850))
        if window and z["ts"]-window[-1][0]>10000:
            window.clear()
        while window and z["ts"]-window[0][0]>310000:
            window.popleft()
        reference=window[-1][1] if window else mark
        for n,bound in ((5,cfg["rise_5s"]),(60,cfg["rise_60s"])):
            old,_=prior(window,z["ts"],n*1000)
            if old is None:
                continue
            change=hi/old-1
            q["high_"+str(n)+"s"]=change
            if change>=bound:
                r.add(scoped,"UP_"+str(n)+"S",3 if change>=2*bound else 2,
                      "标记价快速上行，空头承压",change=change,high=hi,seconds=n)
            drop=lo/old-1
            if drop<=-bound:
                r.add(scoped,"DOWN_"+str(n)+"S",3 if drop<=-2*bound else 2,
                      "标记价快速下行，关注盈利空单减仓和现货残余敞口",change=drop,low=lo,seconds=n)
        if max(hi,reference)/min(reference,lo)-1>=cfg["rise_5s"]:
            r.add(scoped,"RANGE",3,"区间内标记价发生大跳变，先检查强平缓冲",
                  old=reference,low=lo,high=hi)
        old,oi=prior(window,z["ts"],300000)
        if z["oi"] is not None and oi and abs(z["oi"]/oi-1)>=cfg["oi_5m"]:
            r.add(scoped,"OI",2,"五分钟单边未平仓量变化过快",change=z["oi"]/oi-1)
        if not window or z["ts"]>window[-1][0]:
            window.append((z["ts"],mark,z["oi"]))
        distance=mark/z["index"]-1
        if abs(distance)>=cfg["mark_index"]:
            r.add(scoped,"MARK_INDEX",3 if abs(distance)>.02 else 2,
                  "标记价与指数分离，需核对参考源",difference=distance)
        minutes=(z["next"]-r.at)/60000
        prev=self.last_clocks.get(key)
        if prev and (z["next"]<prev[0] or (prev[1] and z["period"] and prev[1]!=z["period"])):
            r.add(scoped,"SCHEDULE_CHANGE",2,"资金费结算时钟改变，重查期限与资金需求",
                  previous=prev[0],current=z["next"],interval=z["period"])
        self.last_clocks[key]=(z["next"],z["period"])
        if minutes<-.5 or minutes>481:
            r.add(scoped,"FUND_CLOCK",2,"结算时间异常，停止推算本期资金费",minutes=minutes)
        elif 0<=minutes<=cfg["near_funding_minutes"] and z["rate"]<=cfg["negative_rate"]:
            r.add(scoped,"CARRY_DEBIT",2,"邻近结算且预估费率明显为负，空单可能被扣币",
                  estimate=z["rate"],minutes=minutes)
        if z["rate"]>=.003 or z["rate"]<=-.003:
            r.add(scoped,"EXTREME_RATE",2,"单次预估费率异常，不能外推全年收益",estimate=z["rate"])
        if key in self.last_rates and self.last_rates[key]>=0>z["rate"] and minutes<=30:
            r.add(scoped,"SIGN_CHANGE",1,"接近结算，资金费显示值由非负转负",estimate=z["rate"])
        self.last_rates[key]=z["rate"]
        liq=self.f.liq.get(key)
        if liq:
            while liq and liq[0][0]<r.at-60000:
                liq.popleft()
            for side in ("Sell","Buy"):
                count=sum(1 for t,d,_ in liq if d==side)
                amount=sum(v for t,d,v in liq if d==side)
                if count>=10 or amount>=250000.:
                    r.add(scoped,"LIQ_"+side,2,
                          "公开强平成交密集，可能发生挤压或对手方减仓",
                          positions="SHORT" if side=="Sell" else "LONG",records=count,approx_usd=amount)
        if spot:
            bkey=scoped+".PAIR"
            r.verified(bkey,min(z["ts"],spot["ts"]))
            ratio=z["bid"]/spot["ask"]-1
            cross=10000*((z["ask"]-z["bid"])/z["mid"]+(spot["ask"]-spot["bid"])/spot["mid"])
            q.update(spot=spot["mid"],unit_assumption="USD~USDT" if k=="inverse" else "USDT",
                     matched_top_face=min(z["bid_qty"] if k=="inverse" else z["bid_qty"]*z["bid"],
                                          spot["ask_qty"]*spot["ask"]),edge=ratio,cross_bp=cross,mark_basis=mark/spot["mid"]-1,
                     leg_skew_ms=abs(z["ts"]-spot["ts"]))
            if cross>cfg["wide_bp"]:
                r.add(bkey,"WIDE",2,"两腿合计买卖价差扩大，退出成本上升",spread_bp=cross)
            if max(abs(ratio),abs(q["mark_basis"]))>=cfg["basis"]:
                r.add(bkey,"BASIS",3 if max(abs(ratio),abs(q["mark_basis"]))>=.03 else 2,
                      "现货与合约价格分离，不将账面价差认作利润",entry=ratio,mark_basis=q["mark_basis"])
        if (k,c) in self.paper:
            model=self.paper[(k,c)]
            # Evaluate margin even when the spot leg is missing. Suppress unknown wallet value.
            spot_ref=spot["mid"] if spot else model["entry"]
            edges=[paper_exposure(model,p,spot_ref,z["rate"]) for p in (lo,hi)]
            stress=min(edges,key=lambda e:e["buffer"])
            if k=="inverse":
                stress["native_after_one_negative"]=min(e["native_after_one_negative"] for e in edges)
                stress["native_after_two_stress_debits"]=min(e["native_after_two_stress_debits"] for e in edges)
            if spot is None:
                stress["spot_ratio"]=stress["wallet_per_entry_face"]=None
            q["paper"]=stress
            if stress["floor"]<=0:
                r.add(scoped,"PAPER_MARGIN",3,"静态纸面情景穿过维持压力线，非账户强平回执",**stress)
            elif stress["stressed_buffer"]<=.1 or (stress["native_after_one_negative"] is not None
                                                       and min(stress["native_after_one_negative"],
                                                           stress["native_after_two_stress_debits"])<=1.e-12):
                r.add(scoped,"PAPER_MARGIN",2,"纸面预警，双倍维持缓冲不足或扣费后原币不足",**stress)
        r.quotes.append(q)
