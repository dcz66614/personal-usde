"""Muse VM account-only watcher. It never requests order, withdrawal or other write permissions."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor,as_completed
import json
from pathlib import Path
import sys
import time
from .account_api import Unavailable,Reader,Credentials,VENUES
from .account_views import collect,token
from .account_extra import ExtraReader,EXTRA,collect_extra
from .account_risk import BOUNDS,summarize,mirror,two_legs
from .config import ms,iso,dumps,reject_dup


def read_mirror(path):
    if not path.is_file() or path.stat().st_size>1024*1024:
        raise Unavailable("BAD_VIEW")
    with path.open("rb") as f:
        b=f.read(1024*1024+1)
    if len(b)>1024*1024:
        raise Unavailable("OVERSIZE")
    return mirror(json.loads(b.decode("utf-8-sig"),object_pairs_hook=reject_dup),ms())


def failure(venue,label,origin):
    return dict(utc=iso(ms()),venue=venue,source=origin,state="DATA_GAP",issue=label,priority=3,
                account_observed=False,previous_unresolved=True,positions=None,coins=None,**BOUNDS)


def demo_snapshot(t):
    return dict(timestamp_ms=t,balances=[dict(coin="TEST",wallet=1.012,free=.012,locked=0.,debt=0.)],
        positions=[dict(symbol="TEST-USD-SWAP",coin="TEST",kind="inverse",side="short",units=100.,
                        entry=100.,mark=60.,liq=97.,adl=4,top=5,mode="isolated")],
        margins=[dict(equity=48.,required=21.,available=6.)])


def demo():
    t=ms()
    a=demo_snapshot(t)
    b=demo_snapshot(t)
    b["positions"][0].update(units=50.,adl=5)
    c=demo_snapshot(t)
    c["positions"]=[]
    old=None
    for raw in (a,b,c):
        v=mirror(raw,t)
        print(dumps(summarize(v,t,old,details=True,origin="SIMULATED")),flush=True)
        old=v
    print(dumps(failure("Local","STALE","SIMULATED")),flush=True)


class Tracker:
    """Previous snapshots exist in process memory only, in a per-venue worker."""
    def __init__(self,venue,args):
        self.venue=venue
        self.args=args
        self.reader=None
        self.last=None
        self.gap=False
        self.origin=("PUBLIC_ADDRESS" if venue=="Hyperliquid" else "LOCAL" if venue=="Local" else "GET")
        self.disabled=None
        self.hold=set()

    def once(self):
        start=ms()
        then=time.monotonic()
        try:
            if self.disabled:
                raise Unavailable(self.disabled or "RATE_LIMIT")
            if self.venue in EXTRA:
                if self.reader is None:
                    self.reader=ExtraReader(self.venue)
                v=collect_extra(self.venue,self.reader)
            elif self.origin=="GET":
                if self.reader is None:
                    self.reader=Reader(Credentials.environment(self.venue))
                v=collect(self.venue,self.reader,tuple(self.args.products),
                          portfolio=self.venue=="Binance" and getattr(self.args,"binance_pm",False))
            else:
                v=read_mirror(self.args.mirror)
            end=ms()
            spent=int((time.monotonic()-then)*1000)
            if end<start or max(spent,end-start)>18000 or abs((end-start)-spent)>2000:
                raise Unavailable("STALE")
            # Continue to flag a spot remainder after a short disappears. Dropping
            # one leg does not prove ADL and is never taken to authorize an action.
            prior_coins={p["coin"] for p in self.last.contracts.values() if p["side"]=="short"} if self.last else set()
            present={p["coin"] for p in v.contracts.values() if p["side"]=="short"}
            self.hold=(self.hold|prior_coins)-present
            self.hold={c for c in self.hold if not (
                v.holdings.get(c) and all(h["amount"]==0 for h in v.holdings[c].values()))}
            report=summarize(v,end,self.last,set(self.args.focus)|self.hold,self.args.details,self.origin,
                             self.args.reserve,self.args.limit,spent,self.gap,
                             getattr(self.args,"debit_low",.05),getattr(self.args,"payments",1))
            if self.hold:
                report["unresolved_missing_shorts"]=sorted(self.hold)
                report["priority"]=3
                report["state"]="URGENT"
            self.last=v
            self.gap=False
            return report
        except Unavailable as e:
            label=e.label
        except Exception:
            # Never display traceback, server string, request, or credential fields.
            label="BAD_VIEW"
        self.gap=True
        if label in ("INTX_RETIRED","MISSING_VM_SECRET","INVALID_VM_SECRET","CLOCK_OR_AUTH","PERMISSION_OR_REGIONAL","RATE_LIMIT","OPTIONAL_DEPENDENCY"):
            self.disabled=label
        return failure(self.venue,label,self.origin)




def comparisons(items,venues):
    # Explicit pairs only. A spot lot may not be reused by another pair in the same run.
    out=[]
    seen=set()
    for item in items:
        fields=item.split(":")
        if len(fields)!=3:
            raise ValueError("expected COIN:SpotVenue:ShortVenue")
        c,a,b=fields
        token(c)
        if a==b or a not in venues or b not in venues or b=="Robinhood" or c in seen:
            raise ValueError("overlap or missing venue")
        seen.add(c)
        out.append((c,a,b))
    return out


def compare_pair(coin,spot,hedge,span,limit=.03,detail=False):
    """Economic check only. Never net a free spot balance into the short venue's margin."""
    report=dict(utc=iso(ms()),coin=coin,spot_venue=spot.venue,short_venue=hedge.venue,source="TWO_VENUES",
                external_margin_credit=0,asset_identity_confirmed=False,span_ms=span,**BOUNDS)
    def halt(issue):
        return dict(report,state="DATA_GAP",priority=3,issue=issue)
    if span>5000 or spot.gap or hedge.gap or not spot.last or not hedge.last:
        return halt("SKEW_OR_MISSING")
    cash=spot.last.holdings.get(coin,{})
    if not cash or any(x["amount"] is None for x in cash.values()):
        return halt("EXTERNAL_COIN_UNKNOWN")
    if any(x["debt"] not in (None,0.) for x in cash.values()):
        return halt("COIN_BORROW")
    if any(p["coin"]==coin for p in spot.last.contracts.values()):
        return halt("ADDITIONAL_POSITION_ON_SPOT_VENUE")
    if any(x["amount"] is None or abs(x["amount"])>1e-12 for x in hedge.last.holdings.get(coin,{}).values()):
        return halt("ADDITIONAL_INVENTORY")
    if spot.last.flags.intersection({"UNMAPPED_CONTRACT","TOKEN_MULTIPLIER_REVIEW"}) or (
        hedge.last.flags.intersection({"UNMAPPED_CONTRACT","UNCONFIRMED_SIZE","TOKEN_MULTIPLIER_REVIEW"})):
        return halt("UNCERTAIN_UNITS")
    rows=[p for p in hedge.last.contracts.values() if p["coin"]==coin]
    if not rows and sum(x["amount"] for x in cash.values())>0:
        return halt("EXTERNAL_SPOT_NO_VISIBLE_SHORT")
    if not rows or not all(p["side"]=="short" and p["kind"]=="linear" for p in rows):
        return halt("NEED_LINEAR_SHORT_ONLY")
    external=sum(x["amount"] for x in cash.values())
    needed=sum(p["base"] for p in rows)
    exposure=external/needed-1.
    report["directional_shock"]=two_legs(external,0.,needed)
    if detail:
        report.update(coin_held=external,short_units=needed)
    return dict(report,state="URGENT" if abs(exposure)>=limit else "REVIEW",
                priority=3 if abs(exposure)>=limit else 1,coin_gap_fraction=exposure,
                warning="CHECK_ASSET_IDENTITY_AND_LOCKS")


def main(argv=None):
    ap=argparse.ArgumentParser(description="只读核对现货、永续与到期仓位。无交易权限，不在本机保存账户文件。")
    choice=ap.add_mutually_exclusive_group(required=True)
    choice.add_argument("--demo",action="store_true",help="内置模拟，不访问网络或环境变量")
    choice.add_argument("--venues",nargs="+",choices=VENUES+EXTRA,help="只选择实际授权的交易所")
    choice.add_argument("--mirror",type=Path,help="已有只读数据源生成的本地标准 JSON")
    ap.add_argument("--products",nargs="+",choices=("UM","CM"),default=["UM","CM"])
    ap.add_argument("--binance-pm",action="store_true",help="只读币安标准组合保证金 PAPI，不与普通钱包或 Pro 混用")
    ap.add_argument("--focus",nargs="*",default=[],help="另查这些现货币种，已有合约仓位自动纳入")
    ap.add_argument("--pair",action="append",default=[],help="仅核对跨所线性空单与另一站现货的数量，如 BTC:Coinbase:Bybit")
    ap.add_argument("--details",action="store_true",help="仅限私有终端，另输出余额、数量、价格和可用额度")
    ap.add_argument("--debit-low",type=float,default=.05,help="同币压力付款时相对当前标记的倍数，默认 0.05")
    ap.add_argument("--payments",type=int,default=1,help="上下限压力下，空方支付次数，默认 1")
    ap.add_argument("--reserve",type=float,default=.02,help="同币余量预警阈值，当前标记面值口径")
    ap.add_argument("--limit",type=float,default=.03,help="数量偏差预警阈值")
    ap.add_argument("--seconds",type=int,default=0,help="默认单次，24 小时用 86400")
    ap.add_argument("--interval",type=int,default=30,help="按轮次开始计，最短 15 秒")
    a=ap.parse_args(argv)
    names=a.venues or ["Local"]
    if a.binance_pm and "Binance" not in names:
        ap.error("--binance-pm requires --venues Binance")
    try:
        list(map(token,a.focus))
        paired=comparisons(a.pair,names)
    except ValueError:
        ap.error("invalid coin symbol or pair selection")
    if (len(set(names))!=len(names) or len(set(a.products))!=len(a.products) or len(a.focus)>80
        or not 0<=a.seconds<=604800 or not 15<=a.interval<=600 or not .0001<=a.limit<=1.
        or not 0<=a.reserve<=.5 or not .001<=a.debit_low<=1. or not 1<=a.payments<=24):
        ap.error("invalid bounds")
    if a.demo:
        demo()
        return 0
    trackers=[Tracker(n,a) for n in names]
    lookup={t.venue:t for t in trackers}
    end=time.monotonic()+a.seconds
    ever_gap=False
    try:
        with ThreadPoolExecutor(max_workers=len(trackers)) as pool:
            while True:
                t=time.monotonic()
                # Publish a venue alert as soon as it arrives. Compare pairs after the entire round.
                for future in as_completed([pool.submit(tk.once) for tk in trackers]):
                    r=future.result()
                    ever_gap|=r["state"]=="DATA_GAP"
                    print(dumps(r),flush=True)
                for c,v,w in paired:
                    row=compare_pair(c,lookup[v],lookup[w],int((time.monotonic()-t)*1000),a.limit,a.details)
                    ever_gap|=row["state"]=="DATA_GAP"
                    print(dumps(row),flush=True)
                if all(tk.disabled for tk in trackers):
                    break
                if not a.seconds or time.monotonic()>=end:
                    break
                delay=min(end,t+a.interval)-time.monotonic()
                if delay>0:
                    time.sleep(delay)
                if time.monotonic()>=end:
                    break
    except KeyboardInterrupt:
        return 130
    return 2 if ever_gap else 0


if __name__=="__main__":
    sys.exit(main())
