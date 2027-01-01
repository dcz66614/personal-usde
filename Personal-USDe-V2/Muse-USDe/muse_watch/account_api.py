"""Fixed-route HTTPS account reads. Never save credentials, URLs, headers or exchange replies."""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.client import HTTPSConnection
from urllib.parse import urlencode
import base64
import hmac
import hashlib
import json
import os
import ssl
import time
from .config import ms,reject_dup

# name -> venue, exact host, exact path, private, allowed arguments
BY="api.bybit.com"
OK="www.okx.com"
FM="fapi.binance.com"
CM="dapi.binance.com"
PM="papi.binance.com"
ENDPOINTS={
    "pm_info":("Binance",PM,"/papi/v1/account",True,()),
    "pm_balance":("Binance",PM,"/papi/v1/balance",True,()),
    "pm_um_positions":("Binance",PM,"/papi/v1/um/positionRisk",True,()),
    "pm_cm_positions":("Binance",PM,"/papi/v1/cm/positionRisk",True,()),
    "pm_cm_adl":("Binance",PM,"/papi/v1/cm/adlQuantile",True,()),
    "pm_um_adl":("Binance",PM,"/papi/v1/um/adlQuantile",True,()),
    "pro_tiers":("Binance","api.binance.com","/sapi/v2/portfolio/collateralRate",True,()),
    "by_info":("Bybit",BY,"/v5/account/info",True,()),
    "by_balance":("Bybit",BY,"/v5/account/wallet-balance",True,("accountType",)),
    "by_positions":("Bybit",BY,"/v5/position/list",True,("category","limit","cursor","settleCoin")),
    "by_instrument":("Bybit",BY,"/v5/market/instruments-info",False,("category","symbol")),
    "bn_spot":("Binance","api.binance.com","/api/v3/account",True,("omitZeroBalances",)),
    "um_balance":("Binance",FM,"/fapi/v3/account",True,()),
    "cm_balance":("Binance",CM,"/dapi/v1/account",True,()),
    "um_positions":("Binance",FM,"/fapi/v3/positionRisk",True,()),
    "cm_positions":("Binance",CM,"/dapi/v1/positionRisk",True,()),
    "cm_adl":("Binance",CM,"/dapi/v1/adlQuantile",True,()),
    "um_contract":("Binance",FM,"/fapi/v1/exchangeInfo",False,()),
    "cm_contract":("Binance",CM,"/dapi/v1/exchangeInfo",False,()),
    "ok_info":("OKX",OK,"/api/v5/account/config",True,()),
    "ok_balance":("OKX",OK,"/api/v5/account/balance",True,()),
    "ok_positions":("OKX",OK,"/api/v5/account/positions",True,()),
    "ok_contract":("OKX",OK,"/api/v5/public/instruments",False,("instType",)),
}
MAX_BYTES=16*1024*1024
VENUES=("Bybit","Binance","OKX")


class Unavailable(Exception):
    """Only local, fixed error classifications may leave this process."""
    def __init__(self,label):
        self.label=label if label in {
            "MISSING_VM_SECRET","INVALID_VM_SECRET","CLOCK_OR_AUTH","PERMISSION_OR_REGIONAL",
            "RATE_LIMIT","UPSTREAM","FORMAT","TRANSPORT","NO_ROUTE","OVERSIZE",
            "INTX_RETIRED","BAD_VIEW","STALE","INCOMPLETE","UNSUPPORTED","DUPLICATE","CALL_LIMIT","OPTIONAL_DEPENDENCY"
        } else "UNAVAILABLE"
        super().__init__(self.label)


@dataclass(frozen=True,repr=False)
class Credentials:
    venue:str
    key:str=field(repr=False)
    secret:str=field(repr=False)
    passphrase:str=field(default="",repr=False)

    def __post_init__(self):
        if self.venue not in VENUES:
            raise Unavailable("NO_ROUTE")
        for v in (self.key,self.secret)+((self.passphrase,) if self.venue=="OKX" else ()):
            if not v:
                raise Unavailable("MISSING_VM_SECRET")
            if not isinstance(v,str) or len(v)>2048 or not v.isascii() or not v.isprintable() or v.strip()!=v:
                raise Unavailable("INVALID_VM_SECRET")

    @classmethod
    def environment(cls,venue):
        if venue not in VENUES:
            raise Unavailable("NO_ROUTE")
        base="MUSE_"+venue.upper()+"_"
        return cls(venue,os.environ.get(base+"KEY",""),os.environ.get(base+"SECRET",""),
                   os.environ.get(base+"PASSPHRASE","") if venue=="OKX" else "")


def signed(credentials,route,params,now):
    """Prepare a single in-memory GET. Never return this tuple to the CLI."""
    if route not in ENDPOINTS:
        raise Unavailable("NO_ROUTE")
    venue,host,path,private,allowed=ENDPOINTS[route]
    if venue!=credentials.venue or any(k not in allowed or not isinstance(v,str) or len(v)>1024
                                       for k,v in params.items()):
        raise Unavailable("NO_ROUTE")
    q=urlencode(sorted(params.items()))
    target=path+("?"+q if q else "")
    hdr={"Accept":"application/json","Accept-Encoding":"identity","User-Agent":"Muse-Account-Read/1"}
    if not private:
        return host,target,hdr
    ts=str(now)
    key=credentials.key
    window="5000"

    def sign(s):
        return hmac.new(credentials.secret.encode("ascii"),s.encode("ascii"),hashlib.sha256)

    if venue=="Bybit":
        hdr.update({"X-BAPI-API-KEY":key,"X-BAPI-TIMESTAMP":ts,"X-BAPI-RECV-WINDOW":window,
                    "X-BAPI-SIGN":sign(ts+key+window+q).hexdigest()})
    elif venue=="Binance":
        payload=(q+"&" if q else "")+"recvWindow="+window+"&timestamp="+ts
        hdr["X-MBX-APIKEY"]=key
        target=path+"?"+payload+"&signature="+sign(payload).hexdigest()
    elif venue=="OKX":
        stamp=datetime.fromtimestamp(now//1000,tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.")+f"{now%1000:03d}Z"
        hdr.update({"OK-ACCESS-KEY":key,"OK-ACCESS-PASSPHRASE":credentials.passphrase,
                    "OK-ACCESS-TIMESTAMP":stamp,
                    "OK-ACCESS-SIGN":base64.b64encode(sign(stamp+"GET"+target).digest()).decode("ascii")})
    return host,target,hdr


def unpack(venue,http_code,raw,now):
    if http_code in (418,429):
        raise Unavailable("RATE_LIMIT")
    if http_code in (401,403,451):
        raise Unavailable("PERMISSION_OR_REGIONAL")
    if http_code not in (200,400):
        raise Unavailable("UPSTREAM")
    if len(raw)>MAX_BYTES:
        raise Unavailable("OVERSIZE")
    def invalid(k):
        raise ValueError("nonfinite")
    try:
        data=json.loads(raw.decode("utf-8"),object_pairs_hook=reject_dup,parse_constant=invalid)
    except Exception:
        raise Unavailable("FORMAT") from None
    if not isinstance(data,(list,dict)):
        raise Unavailable("FORMAT")
    if venue in ("Coinbase","Robinhood","Hyperliquid"):
        if http_code!=200 or not isinstance(data,dict) or "error" in data:
            raise Unavailable("UPSTREAM")
        return data
    if venue=="Bybit":
        if not isinstance(data,dict):
            raise Unavailable("FORMAT")
        code=str(data.get("retCode"))
    else:
        code=str(data.get("code",0 if venue=="Binance" else "")) if isinstance(data,dict) else "0"
    if code in ("10006","50011","-1003","50040"):
        raise Unavailable("RATE_LIMIT")
    if code in ("10002","10003","10004","50113","50102","50111","-1021","-1022","-2015"):
        raise Unavailable("CLOCK_OR_AUTH")
    if code in ("10005","10010","50110","50120"):
        raise Unavailable("PERMISSION_OR_REGIONAL")
    if code!="0" or http_code!=200:
        raise Unavailable("UPSTREAM")
    if venue=="Bybit":
        if not isinstance(data.get("time"),int) or abs(data["time"]-now)>10000:
            raise Unavailable("STALE")
        if not isinstance(data.get("result"),dict):
            raise Unavailable("FORMAT")
        return data["result"]
    if venue=="OKX":
        if not isinstance(data,dict) or not isinstance(data.get("data"),list):
            raise Unavailable("FORMAT")
        return data["data"]
    return data


class Reader:
    """Only GET, no redirects, no retries, no arbitrary URLs, TLS certificate checks on."""
    def __init__(self,creds):
        self.creds=creds
        self.cache={}
        self.ctx=ssl.create_default_context()
        self.start()

    def start(self):
        self.start_s=time.monotonic()
        self.requests=0
        self.cache={k:v for k,v in self.cache.items() if 0<=self.start_s-v[0]<300.}

    def get(self,route,**params):
        started=time.monotonic()
        host,path,headers=signed(self.creds,route,params,ms())
        public=not ENDPOINTS[route][3]
        if public and path in self.cache:
            return self.cache[path][1]
        self.requests+=1
        if self.requests>48:
            raise Unavailable("CALL_LIMIT")
        if started-self.start_s>16:
            raise Unavailable("STALE")
        conn=None
        try:
            conn=HTTPSConnection(host,443,context=self.ctx,timeout=4.)
            conn.request("GET",path,headers=headers)
            r=conn.getresponse()
            status=r.status
            raw=r.read(MAX_BYTES+1)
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
        data=unpack(self.creds.venue,status,raw,ms())
        if public:
            self.cache[path]=(started,data)
        return data
