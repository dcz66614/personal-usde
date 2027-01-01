"""Coinbase Global Derivatives. Read-only JSON-RPC methods and isolated slots.

CDP 2.1.1 paths differ from the retired INTX paths. No account identifiers,
server text, credentials, private responses, or bearer values are exported.
"""
from __future__ import annotations
from http.client import HTTPSConnection
from urllib.parse import urlencode
import json
import re
import time
from .account_api import Unavailable,MAX_BYTES,unpack
from .account_views import token,maybe
from .config import ms,number,positive

HOST="drb.coinbase.com"
PREFIX="/api/v2/"
AUTH=PREFIX+"public/auth"
READS={"positions":"private/get_positions","summaries":"private/get_account_summaries"}


def decode(payload,request_id=None):
    if (not isinstance(payload,dict) or payload.get("jsonrpc")!="2.0" or "error" in payload
        or payload.get("result") is None or (request_id is not None and
            (type(payload.get("id")) is not int or payload["id"]!=request_id))):
        raise Unavailable("BAD_VIEW")
    if payload.get("testnet",False) is not False:
        raise Unavailable("UNSUPPORTED")
    if "usOut" in payload:
        sent=payload["usOut"]
        if type(sent) is not int or not -2000<=ms()-sent//1000<=15000:
            raise Unavailable("STALE")
    return payload["result"]


class GlobalReader:
    def __init__(self,context):
        self.context=context
        self._expires=0.
        self._bearer=None

    def _request(self,what):
        headers={"Accept":"application/json"}
        body=None
        if what=="auth":
            from .account_extra import coinbase_header
            method,path="POST",AUTH
            signed=coinbase_header(AUTH)["Authorization"].removeprefix("Bearer ")
            request=dict(jsonrpc="2.0",id=1,method="public/auth",
                         params=dict(grant_type="coinbase_cdp",token=signed))
            headers["Content-Type"]="application/json"
            body=json.dumps(request,separators=(",",":")).encode("ascii")
        elif what in READS and self._bearer and time.monotonic()<self._expires:
            method="GET"
            path=PREFIX+READS[what]+"?"+urlencode({"include_isolated":"true"})
            headers["Authorization"]="Bearer "+self._bearer
        else:
            raise Unavailable("NO_ROUTE")
        started=time.monotonic()
        conn=None
        try:
            conn=HTTPSConnection(HOST,443,context=self.context,timeout=4.)
            conn.request(method,path,headers=headers,body=body)
            response=conn.getresponse()
            raw=response.read(MAX_BYTES+1)
            status=response.status
        except Exception:
            raise Unavailable("TRANSPORT") from None
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        if time.monotonic()-started>6.:
            raise Unavailable("STALE")
        reply=unpack("Coinbase",status,raw,ms())
        return decode(reply,1 if what=="auth" else None)

    def get(self,key):
        if key not in READS:
            raise Unavailable("NO_ROUTE")
        try:
            start=time.monotonic()
            if start>=self._expires or not self._bearer:
                result=self._request("auth")
                token_value=result.get("access_token")
                if (not isinstance(token_value,str) or not token_value.isascii()
                       or not re.fullmatch(r"[a-zA-Z0-9_./+~=-]{1,8192}",token_value)
                       or str(result.get("token_type","bearer")).lower()!="bearer"):
                    raise Unavailable("BAD_VIEW")
                ttl=positive(result["expires_in"])
                if ttl<=30:
                    raise Unavailable("STALE")
                self._expires=start+min(ttl-20,840)
                self._bearer=token_value
            return self._request(key)
        except Exception:
            self._expires=0.
            self._bearer=None
            raise


def margin_group(v,rows,label):
    if not isinstance(rows,list):
        raise Unavailable("BAD_VIEW")
    aggregate=set()
    groups={}
    for row in rows:
        code=token(row["currency"])
        if code in groups:
            raise Unavailable("DUPLICATE")
        groups[code]=row
        amount=maybe(row.get("total_margin_balance_usd"))
        mm=maybe(row.get("total_maintenance_margin_usd"))
        if (amount is None)!=(mm is None):
            raise Unavailable("INCOMPLETE")
        if amount is not None:
            aggregate.add((amount,mm))
    # Cross totals can be repeated once per settlement coin. Do not sum.
    if len(aggregate)>1:
        raise Unavailable("BAD_VIEW")
    if aggregate:
        total,mm=next(iter(aggregate))
        v.margin(label+"_CROSS_USD",value=total,mm=mm)
    else:
        for code,r in groups.items():
            v.margin(label+"_"+code,value=r.get("margin_balance"),mm=r.get("maintenance_margin"),
                     available=r.get("available_funds"))
    if not groups:
        v.flags.add("MARGIN_SUMMARY_MISSING")


def global_derivatives(v,reader):
    summary=reader.get("summaries")
    margin_group(v,summary["summaries"],"GLOBAL")
    isolated=summary.get("isolated_account_summaries")
    if isolated is None:
        v.flags.add("ISOLATED_SCOPE_UNPROVEN")
        isolated=[]
    if not isinstance(isolated,list):
        raise Unavailable("BAD_VIEW")
    ids=set()
    for i,row in enumerate(isolated):
        ident=row["id"]
        if type(ident) is not int or ident in ids:
            raise Unavailable("BAD_VIEW")
        ids.add(ident)
        margin_group(v,row["summaries"],"ISOLATED_"+str(i+1))
    rows=reader.get("positions")
    if not isinstance(rows,list):
        raise Unavailable("BAD_VIEW")
    for p in rows:
        m=re.fullmatch(r"([A-Z0-9]{1,20})_USDC-PERPETUAL",p["instrument_name"])
        if not m or p.get("kind")!="future":
            v.flags.add("UNMAPPED_CONTRACT")
            continue
        direction=p["direction"]
        magnitude=abs(number(p["size"]))
        currency=maybe(p.get("size_currency"))
        if not magnitude and not currency and direction=="zero":
            continue
        if not magnitude or not currency or direction not in ("buy","sell"):
            v.flags.add("UNCONFIRMED_SIZE")
            continue
        # Require explicit base size. An amount on a linear instrument can
        # be in base units, while the generic position schema also uses USD.
        units=abs(currency)
        mark=positive(p["mark_price"])
        if min(abs(magnitude/(units*mark)-1),abs(magnitude/units-1))>.02:
            v.flags.add("UNCONFIRMED_SIZE")
            continue
        iso=p.get("isolated",False)
        if type(iso) is not bool:
            raise Unavailable("BAD_VIEW")
        if iso and (not ids or p.get("user_id") not in ids):
            v.flags.add("ISOLATED_SCOPE_UNPROVEN")
        # The OpenAPI explicitly deprecates the estimated liquidation field.
        # The aggregate account margin, not a guessed price, is tracked.
        v.position(p["instrument_name"],m.group(1),"linear","short" if direction=="sell" else "long",
                   units,p["average_price"],mark,None,None,5,"isolated" if iso else "unknown",
                   mm=p.get("maintenance_margin"))
    v.flags.add("GLOBAL_MARGIN_UNIT_REVIEW")
