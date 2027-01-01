"""Classify official account read notifications. No event is a complete balance sheet."""
from __future__ import annotations
from .account_api import Unavailable
from .account_views import token,symbol,maybe
from .config import number

SUBSCRIPTIONS={
    "Bybit":("position","wallet"),
    "OKX":("balance_and_position","liquidation-warning")
}
OK_EVENTS={"snapshot","delivered","exercised","transferred","filled","liquidation",
           "claw_back","adl","funding_fee","adjust_margin","set_leverage","interest_deduction",
           "settlement","ca_rebase","coin_ca_rebase"}


def package(kind,level,codes=(),**facts):
    return dict(event=kind,priority=level,check=sorted(set(codes)),needs_snapshot=True,**facts)


def stamp(value,now):
    published=int(value)
    if not -2000<=now-published<=15000:
        raise Unavailable("STALE")
    return published


def names(rows,field,rule):
    listed=set()
    extra=0
    for x in rows:
        try:
            listed.add(rule(x[field]))
        except (TypeError,KeyError,ValueError):
            extra+=1
    return dict(instruments=sorted(listed)[:50],unlisted=extra+max(len(listed)-50,0))


class Events:
    def __init__(self,venue):
        if venue not in SUBSCRIPTIONS:
            raise Unavailable("NO_ROUTE")
        self.venue=venue
        self.prev={}

    def parse(self,frame,now,view=None):
        rows=frame["data"]
        if not isinstance(rows,list) or not rows or len(rows)>5000 or not all(isinstance(r,dict) for r in rows):
            raise Unavailable("FORMAT")
        if self.venue=="Bybit":
            at=stamp(frame["creationTime"],now)
            if frame["topic"]=="wallet":
                return [self.wallet(row,at) for row in rows]
            if frame["topic"]=="position":
                return [self.position(row,at,view) for row in rows]
        elif self.venue=="OKX":
            topic=frame["arg"]["channel"]
            if topic=="liquidation-warning":
                # No reliable lead time. Never infer whether the account still has this position.
                return [package("PLATFORM_RISK_WARNING",3,["MAY_ALREADY_BE_LIQUIDATED"],
                         **names(rows,"instId",symbol))]
            if topic=="balance_and_position":
                return [self.balance(row,now) for row in rows]
        raise Unavailable("FORMAT")

    def wallet(self,row,at):
        if row["accountType"]!="UNIFIED":
            return package("OTHER_WALLET",2,["CHECK_ACCOUNT_MODE"],published_ms=at)
        usage=maybe(row.get("accountMMRate"))
        grade=3 if usage is not None and usage>=.8 else 2
        coins=row.get("coin",[])
        info=names(coins,"coin",token)
        return package("WALLET_NOTICE",grade,["RECHECK_BALANCES","INCOMPLETE_WALLET"],
                       published_ms=at,mm_usage=usage,coins=info["instruments"],unlisted=info["unlisted"])

    def position(self,r,at,view):
        if r["category"] not in ("linear","inverse"):
            return package("UNMAPPED_POSITION",2,["OTHER_PRODUCT"],published_ms=at)
        try:
            s=symbol(r["symbol"])
        except ValueError:
            return package("UNMAPPED_POSITION",2,["IDENTITY"],published_ms=at)
        idx=int(r["positionIdx"])
        if idx not in (0,1,2):
            raise Unavailable("FORMAT")
        side=r.get("side")
        qty=number(r["size"],0.)
        rank=maybe(r.get("adlRankIndicator"))
        if side not in ("Buy","Sell") and not (qty==0 and side in ("",None)):
            raise Unavailable("FORMAT")
        seq=int(r["seq"]) if r.get("seq") not in (None,"") else None
        key=(r["category"],s,idx)
        last=self.prev.get(key)
        codes=[]
        level=1
        if r.get("positionStatus") in ("Liq","Adl"):
            codes.append("PLATFORM_"+r["positionStatus"].upper())
            level=3
        elif r.get("positionStatus")!="Normal" or r.get("isReduceOnly") is True:
            codes.append("REDUCE_ONLY_OR_STATUS")
            level=2
        if rank is not None and rank>=4:
            codes.append("ADL_PRIORITY")
            level=max(level,3 if rank>=5 else 2)
        liq=maybe(r.get("liqPrice"))
        mark=maybe(r.get("markPrice"))
        gap=None
        if qty and side=="Sell" and liq and liq>0 and mark and mark>0:
            gap=liq/mark-1
            if gap<=.25:
                codes.append("REPORTED_LINE_NEAR")
                level=max(level,3 if gap<=.10 else 2)
        short=qty if side=="Sell" else 0.
        reference=None
        if idx!=1 and view and view.venue==self.venue:
            reference=sum(p["quantity"] for p in view.contracts.values()
                          if p["symbol"]==s and p["kind"]==r["category"] and p["side"]=="short")
        if last and (at<last[0] or (seq is not None and last[1] is not None and seq<last[1])):
            codes.append("ORDERING_UNCERTAIN")
            level=3
        else:
            if not last and reference is None:
                codes.append("FIRST_PUSH_CHECK_QUANTITY")
                level=max(level,2)
            if last and seq is not None and seq==last[1] and short!=last[2]:
                codes.append("SAME_SEQUENCE_QUANTITY_CHANGED")
                level=3
            if len(self.prev)>=4096 and key not in self.prev:
                raise Unavailable("OVERSIZE")
            if idx!=1:
                prior=[v for v in (last[2] if last else None,reference) if v is not None]
                if prior and short<max(prior):
                    codes.append("SHORT_DOWN_OR_CLOSED")
                    level=3
                elif prior and short>min(prior):
                    codes.append("SHORT_UP_CHECK_BACKING")
                    level=max(level,2)
                elif not prior and not qty:
                    codes.append("FLAT_RECHECK_SPOT")
                    level=3
            self.prev[key]=(at,seq,short)
        return package("POSITION_NOTICE",level,codes or ["NO_QUANTITY_CHANGE_CONFIRMED"],symbol=s,
                       published_ms=at,short_now=bool(short),reported_gap=gap,adl_rank=rank)

    def balance(self,row,now):
        at=stamp(row["pTime"],now)
        kind=row["eventType"]
        bal=row.get("balData") or []
        pos=row.get("posData") or []
        if not isinstance(pos,list) or not isinstance(bal,list):
            raise Unavailable("FORMAT")
        risk=kind in {"adl","liquidation","claw_back"}
        code="OKX_"+kind.upper() if kind in OK_EVENTS else "OKX_UNCLASSIFIED"
        grade=3 if risk else 1 if kind=="snapshot" else 2
        tag=[code]
        if kind=="snapshot":
            tag.append("MAY_BE_SPLIT")
        # Native pos is a contract count. Never net it with units of coin or assume a symbol multiplier.
        for p in pos:
            if p.get("instType") in ("FUTURES","SWAP") and number(p["pos"])==0 and kind!="snapshot":
                grade=3
                tag.append("ZERO_RECHECK_BOTH_LEGS")
        a=names(bal,"ccy",token)
        b=names(pos,"instId",symbol)
        return package("BALANCE_POSITION_NOTICE",grade,tag,published_ms=at,coins=a["instruments"],
                       instruments=b["instruments"],unlisted=a["unlisted"]+b["unlisted"])
