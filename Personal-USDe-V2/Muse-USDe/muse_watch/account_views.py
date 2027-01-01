"""Project official GET replies to risk fields, omitting all IDs, names, URLs and free text."""
from __future__ import annotations
from dataclasses import dataclass,field
import re
from .account_api import Unavailable
from .config import number,positive


def token(x):
    if not isinstance(x,str) or not re.fullmatch("[A-Z0-9]{1,20}",x):
        raise ValueError("unsupported token code")
    return x


def symbol(x):
    if not isinstance(x,str) or not re.fullmatch("[A-Z0-9_-]{1,46}",x):
        raise ValueError("unsupported instrument")
    return x


def maybe(x):
    return None if x in (None,"") else number(x)


def choice(x,opts):
    if x not in opts:
        raise ValueError("unexpected enum")
    return x


def unique(rows,k):
    out={}
    if not isinstance(rows,list):
        raise Unavailable("FORMAT")
    for r in rows:
        if r[k] in out:
            raise Unavailable("DUPLICATE")
        out[r[k]]=r
    return out


def one(xs):
    if not isinstance(xs,list) or len(xs)!=1 or not isinstance(xs[0],dict):
        raise Unavailable("INCOMPLETE")
    return xs[0]


@dataclass(repr=False)
class View:
    venue:str
    scope:str
    holdings:dict=field(default_factory=dict)
    contracts:dict=field(default_factory=dict)
    margins:dict=field(default_factory=dict)
    flags:set=field(default_factory=set)
    evidence:dict=field(default_factory=dict)

    def balance(self,coin,account,amount,free=None,locked=None,debt=None,collateral=None):
        try:
            c=token(coin)
        except ValueError:
            self.flags.add("UNMAPPED_BALANCE")
            return
        pocket=self.holdings.setdefault(c,{})
        if account in pocket:
            raise Unavailable("DUPLICATE")
        pocket[account]=dict(amount=maybe(amount),free=maybe(free),locked=maybe(locked),
                             debt=maybe(debt),collateral=collateral if isinstance(collateral,bool) else None)

    def margin(self,label,*,value=None,mm=None,usage=None,coverage=None,available=None):
        if label in self.margins:
            raise Unavailable("DUPLICATE")
        eq,need,use,cover,free=map(maybe,(value,mm,usage,coverage,available))
        if need is not None and need<0:
            raise ValueError("negative MM")
        if use is None:
            if cover is not None:
                use=1/cover if cover>0 else None
            elif eq is not None and eq>0 and need is not None:
                use=need/eq
        red=bool((cover is not None and cover<=1.) or (use is not None and use>=1.)
                 or (need is not None and need>0 and eq is not None and eq<=need))
        self.margins[label]=dict(equity=eq,required=need,mm_usage=use,reported_coverage=cover,
                                 at_or_over=red,available=free)

    def position(self,sym,coin,kind,side,units,entry,mark,liq,adl,top,mode,*,allocation=None,
                 mm=None,venue_state="NORMAL",coverage=None,cap=None,period=None):
        c=token(coin)
        s=symbol(sym)
        key=s+"/"+choice(side,("long","short"))+"/"+choice(mode,("isolated","cross","portfolio","unknown"))
        if key in self.contracts:
            raise Unavailable("DUPLICATE")
        k=choice(kind,("linear","inverse"))
        e,m,u=positive(entry),positive(mark),positive(units)
        threshold=maybe(liq)
        if threshold is not None and threshold<=0:
            threshold=None
        rank=maybe(adl)
        if rank is not None and (rank!=int(rank) or not 0<=rank<=top):
            rank=None
            self.flags.add("ADL_FORMAT")
        if c.startswith(("1000","10000")):
            self.flags.add("TOKEN_MULTIPLIER_REVIEW")
        self.contracts[key]=dict(symbol=s,coin=c,kind=k,side=side,mode=mode,entry=e,mark=m,
             quantity=u,base=u/e if k=="inverse" else u,liq=threshold,adl=rank,adl_top=top,
             mm=maybe(mm),allocation=maybe(allocation),coverage=maybe(coverage),
             short_debit_cap=number(cap,0.,1.) if cap is not None else None,
             interval_min=number(period,0,1440) if period is not None else None,
             venue_state=choice(venue_state,("NORMAL","REDUCE_ONLY","LIQ","ADL","UNKNOWN")))


def by_pages(client,category,settle=None):
    q={"category":category,"limit":"200"}
    if settle:
        q["settleCoin"]=settle
    seen=set()
    for _ in range(10):
        data=client.get("by_positions",**q)
        if data.get("category",category)!=category or not isinstance(data.get("list"),list):
            raise Unavailable("FORMAT")
        yield from data["list"]
        cursor=data.get("nextPageCursor")
        if cursor=="":
            return
        if not isinstance(cursor,str) or cursor in seen:
            raise Unavailable("INCOMPLETE")
        seen.add(cursor)
        q["cursor"]=cursor
    raise Unavailable("INCOMPLETE")


def bybit(client,parts):
    info=client.get("by_info")
    mode={"ISOLATED_MARGIN":"isolated","REGULAR_MARGIN":"cross","PORTFOLIO_MARGIN":"portfolio"}.get(
        info.get("marginMode"),"unknown")
    v=View("Bybit","UNIFIED / "+"+".join(parts))
    if info.get("unifiedMarginStatus") not in (5,6):
        v.flags.add("CHECK_UNIFIED_VERSION")
    if mode=="unknown":
        v.flags.add("ACCOUNT_MODE_UNKNOWN")
    page=one(client.get("by_balance",accountType="UNIFIED")["list"])
    if page["accountType"]!="UNIFIED":
        raise Unavailable("UNSUPPORTED")
    if mode!="isolated":
        v.margin("UTA_USD",value=page.get("totalMarginBalance") if mode!="portfolio" else page.get("totalEquity"),
             mm=page.get("totalMaintenanceMargin"),usage=page.get("accountMMRate"),
             available=page.get("totalAvailableBalance"))
    for c,a in unique(page["coin"],"coin").items():
        borrowed=maybe(a.get("borrowAmount"))
        spot=maybe(a.get("spotBorrow"))
        # Post-change walletBalance is gross of spot borrowing. Do not subtract it twice.
        if spot is None and borrowed==0:
            spot=0.
        cash=number(a["walletBalance"])-spot if spot is not None else None
        pledge=False if a.get("marginCollateral") is False else (
             a.get("collateralSwitch") if a.get("marginCollateral") is True else None)
        v.balance(c,"UTA",cash,locked=a.get("locked"),debt=borrowed,collateral=pledge)
        if str(a.get("colRes")) in ("1","2"):
            v.flags.add("COLLATERAL_RESTRICTION")
    for k in parts:
        cat="inverse" if k=="CM" else "linear"
        for x in by_pages(client,cat,None if k=="CM" else "USDT"):
            qty=number(x["size"],0)
            if not qty:
                continue
            try:
                s=symbol(x["symbol"])
            except ValueError:
                v.flags.add("UNMAPPED_CONTRACT")
                continue
            spec=one(client.get("by_instrument",category=cat,symbol=s)["list"])
            if (spec["symbol"]!=s or spec.get("quoteCoin")!=("USD" if cat=="inverse" else "USDT")
                or spec["settleCoin"]!=(spec["baseCoin"] if cat=="inverse" else "USDT")):
                v.flags.add("UNMAPPED_CONTRACT")
                continue
            if spec.get("status")!="Trading":
                v.flags.add("NOT_TRADING")
            state={"Normal":"NORMAL","Liq":"LIQ","Adl":"ADL"}.get(x.get("positionStatus"),"UNKNOWN")
            if state=="NORMAL" and x.get("isReduceOnly"):
                state="REDUCE_ONLY"
            side={"Buy":"long","Sell":"short"}[x["side"]]
            cap=period=None
            if cat=="inverse":
                if spec.get("contractType")=="InversePerpetual":
                    raw=maybe(spec.get("lowerFundingRate"))
                    minutes=maybe(spec.get("fundingInterval"))
                    if raw is not None and -1.<=raw<=0. and minutes and 0<minutes<=1440 and minutes.is_integer():
                        cap,period=-raw,int(minutes)
                elif (spec.get("contractType")=="InverseFutures" and int(spec.get("deliveryTime") or 0)>0):
                    cap=period=0
            v.position(s,spec["baseCoin"],cat,side,qty,x["avgPrice"],x["markPrice"],
                 x.get("liqPrice"),x.get("adlRankIndicator"),5,mode,mm=x.get("positionMM"),
                 venue_state=state,cap=cap,period=period)
    return v


def binance(client,parts):
    v=View("Binance","CLASSIC SPOT / "+"+".join(parts))
    a=client.get("bn_spot",omitZeroBalances="true")
    if a.get("accountType")!="SPOT":
        raise Unavailable("UNSUPPORTED")
    for c,x in unique(a["balances"],"asset").items():
        free,locked=number(x["free"],0),number(x["locked"],0)
        v.balance(c,"SPOT",free+locked,free,locked,0.)
    for k in parts:
        inverse=k=="CM"
        prefix="cm" if inverse else "um"
        w=client.get(prefix+"_balance")
        assets=unique(w["assets"],"asset")
        if not inverse:
            v.margin("UM_TOTAL",value=w.get("totalMarginBalance"),mm=w.get("totalMaintMargin"),
                     available=w.get("availableBalance"))
        for c,x in assets.items():
            wallet=number(x["walletBalance"])
            used=maybe(x.get("maintMargin"))
            if wallet==0 and used==0:
                continue
            v.balance(c,k,wallet,free=x.get("availableBalance"),debt=None)
            if inverse or (used and used>0):
                try:
                    label=k+"_"+token(c)
                except ValueError:
                    v.flags.add("UNMAPPED_BALANCE")
                    continue
                v.margin(label,value=x.get("marginBalance"),mm=used,available=x.get("availableBalance"))
        binance_positions(client,v,prefix,inverse)
    return v


def binance_positions(client,v,prefix,inverse,portfolio=False):
    route=("pm_" if portfolio else "")+prefix
    rows=client.get(route+"_positions")
    if not isinstance(rows,list):
        raise Unavailable("FORMAT")
    live=[x for x in rows if number(x["positionAmt"])]
    if not live:
        return
    catalog=unique(client.get(prefix+"_contract")["symbols"],"symbol")
    rankings={}
    if inverse or portfolio:
        try:
            rankings=unique(client.get(route+"_adl"),"symbol")
        except Unavailable as e:
            if e.label in ("RATE_LIMIT","TRANSPORT","PERMISSION_OR_REGIONAL","CLOCK_OR_AUTH"):
                raise
            v.flags.add("ADL_UNAVAILABLE")
    for x in live:
        z=catalog.get(x["symbol"])
        if not z or z.get("underlyingType")!="COIN":
            v.flags.add("UNMAPPED_CONTRACT")
            continue
        try:
            s=symbol(x["symbol"])
            c=token(z["baseAsset"])
        except ValueError:
            v.flags.add("UNMAPPED_CONTRACT")
            continue
        if inverse and (z.get("quoteAsset")!="USD" or z.get("marginAsset")!=c):
            v.flags.add("UNMAPPED_CONTRACT")
            continue
        if not inverse and (z.get("quoteAsset")!=z.get("marginAsset") or z.get("quoteAsset") not in ("USDT","USDC")):
            v.flags.add("UNMAPPED_CONTRACT")
            continue
        if z.get("contractStatus" if inverse else "status")!="TRADING":
            v.flags.add("NOT_TRADING")
        qty=number(x["positionAmt"])
        direction=choice(x["positionSide"],("BOTH","LONG","SHORT"))
        if (direction=="LONG" and qty<0) or (direction=="SHORT" and qty>0):
            raise Unavailable("BAD_VIEW")
        if inverse:
            mode={"isolated":"isolated","cross":"cross"}.get(x.get("marginType"),"unknown")
            units=abs(qty)*positive(z["contractSize"])
            rank=rankings.get(s,{}).get("adlQuantile",{}).get(direction)
        else:
            mode="isolated" if maybe(x.get("isolatedWallet")) else "unknown"
            units=abs(qty)
            rank=x.get("adl")
        if portfolio:
            mode="portfolio"
            rank=rankings.get(s,{}).get("adlQuantile",{}).get(direction)
        v.position(s,c,"inverse" if inverse else "linear","short" if qty<0 else "long",
                   units,x["entryPrice"],x["markPrice"],x.get("liquidationPrice"),rank,4,mode,
                   allocation=x.get("isolatedMargin") if mode=="isolated" else None,mm=x.get("maintMargin"))


def binance_portfolio(client,parts):
    """Standard PAPI account only. Shared balance seen once, never available as a dedicated coin buffer."""
    v=View("Binance","PAPI PORTFOLIO / "+"+".join(parts))
    account=client.get("pm_info")
    state=choice(account["accountStatus"],("NORMAL","MARGIN_CALL","SUPPLY_MARGIN","REDUCE_ONLY",
                                            "ACTIVE_LIQUIDATION","FORCE_LIQUIDATION","BANKRUPTED"))
    if state!="NORMAL":
        v.flags.add("PM_STATE_"+state)
    ratio=maybe(account.get("uniMMR"))
    v.margin("PAPI_UNIFIED_USD",value=account.get("accountEquity"),mm=account.get("accountMaintMargin"),
             coverage=ratio,available=account.get("totalAvailableBalance"))
    if ratio is None:
        v.flags.add("PM_RATIO_UNKNOWN")
    elif ratio<=1.2:
        v.flags.add("PM_AT_OR_BELOW_120")
    if set(parts)!={"CM","UM"}:
        v.flags.add("PARTIAL_PORTFOLIO_SCOPE")
    rows=unique(client.get("pm_balance"),"asset")
    if not rows:
        v.flags.add("PM_EMPTY_WALLET_VIEW")
    for c,r in rows.items():
        total=maybe(r.get("totalWalletBalance"))
        debt=maybe(r.get("crossMarginBorrowed"))
        accrued=maybe(r.get("crossMarginInterest"))
        short=maybe(r.get("negativeBalance"))
        locked=maybe(r.get("crossMarginLocked"))
        # The API aggregate includes sub-wallets. Never add CM/UM balances a second time.
        values=[maybe(r.get(z)) for z in ("crossMarginAsset","umWalletBalance","cmWalletBalance")]
        unknown=total is None or any(x is None for x in values)
        if not unknown and abs(sum(values)-total)>max(1.e-8,abs(total)*1.e-5):
            unknown=True
            v.flags.add("PM_COMPONENTS_DIFFER")
        if total==0 and not any(values) and debt==accrued==short==0:
            continue
        if short:
            v.flags.add("PM_NEGATIVE_BALANCE")
        if None in (debt,accrued,short):
            v.flags.add("PM_BORROWING_UNKNOWN")
            unknown=True
        liability=None if None in (debt,accrued) else abs(debt)+abs(accrued)
        # Refuse quantity netting with funding debt or uncertain treatment of accrued interest.
        amount=None if unknown or liability or short else total
        v.balance(c,"PM_SHARED",amount,locked=locked,debt=liability)
    for k in parts:
        binance_positions(client,v,k.lower(),k=="CM",True)
    if any(x["kind"]=="inverse" for x in v.contracts.values()):
        v.flags.add("PM_NATIVE_ALLOCATION_UNKNOWN")
    return v


def okx(client,parts):
    info=one(client.get("ok_info"))
    mode=choice(str(info["acctLv"]),("1","2","3","4"))
    v=View("OKX","TRADING "+mode+" / "+"+".join(parts))
    perms=str(info.get("perm","")).split(",")
    if "trade" in perms or "withdraw" in perms:
        v.flags.add("PREFER_READ_ONLY_KEY")
    wallet=one(client.get("ok_balance"))
    v.margin("CROSS_USD",value=wallet.get("adjEq"),mm=wallet.get("mmr"),coverage=wallet.get("mgnRatio"),
             available=wallet.get("availEq"))
    for c,z in unique(wallet["details"],"ccy").items():
        v.balance(c,"TRADING",z["cashBal"],free=z.get("availBal"),locked=z.get("frozenBal"),
                  debt=z.get("liab"),collateral=z.get("collateralEnabled"))
        if maybe(z.get("mgnRatio")) is not None:
            try:
                label="CCY_"+token(c)
            except ValueError:
                v.flags.add("UNMAPPED_BALANCE")
                continue
            v.margin(label,coverage=z["mgnRatio"],available=z.get("availEq"))
    products={}
    all_positions=client.get("ok_positions")
    if not isinstance(all_positions,list):
        raise Unavailable("FORMAT")
    for x in all_positions:
        n=number(x["pos"])
        if not n:
            continue
        typ=x["instType"]
        if typ not in ("SWAP","FUTURES"):
            v.flags.add("NON_FUTURE_RISK")
            continue
        if typ not in products:
            products[typ]=unique(client.get("ok_contract",instType=typ),"instId")
        a=products[typ].get(x["instId"])
        if not a or a.get("ctType") not in ("inverse","linear"):
            v.flags.add("UNMAPPED_CONTRACT")
            continue
        inverse=a["ctType"]=="inverse"
        if ("CM" if inverse else "UM") not in parts:
            v.flags.add("OTHER_PRODUCT_PRESENT")
            continue
        try:
            s=symbol(x["instId"])
            c=token(a["settleCcy"] if inverse else a["ctValCcy"])
        except ValueError:
            v.flags.add("UNMAPPED_CONTRACT")
            continue
        if (a.get("instType")!=typ or not s.startswith(c+"-") or (inverse and a.get("ctValCcy")!="USD")
            or (not inverse and a["settleCcy"] not in ("USDT","USDC","USD"))):
            v.flags.add("UNMAPPED_CONTRACT")
            continue
        if a.get("state")!="live":
            v.flags.add("NOT_TRADING")
        size=abs(n)*positive(a["ctVal"])*positive(a["ctMult"])
        side=choice(x.get("posSide"),("net","short","long"))
        if side=="net":
            side="short" if n<0 else "long"
        margin_mode=choice(x.get("mgnMode"),("isolated","cross"))
        v.position(s,c,a["ctType"],side,size,x["avgPx"],x["markPx"],x.get("liqPx"),x.get("adl"),
                   5,margin_mode,allocation=x.get("margin"),mm=x.get("mmr"),coverage=x.get("mgnRatio"))
    return v


def collect(venue,reader,parts,*,portfolio=False):
    if not parts or not set(parts).issubset({"CM","UM"}) or len(parts)!=len(set(parts)):
        raise Unavailable("UNSUPPORTED")
    reader.start()
    if portfolio:
        if venue!="Binance":
            raise Unavailable("UNSUPPORTED")
        return binance_portfolio(reader,parts)
    return {"Bybit":bybit,"Binance":binance,"OKX":okx}[venue](reader,parts)
