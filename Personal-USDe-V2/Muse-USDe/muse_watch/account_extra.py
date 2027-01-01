"""Optional VM readers. Only fixed HTTPS read endpoints; Hyperliquid /info has no signing facility."""
from __future__ import annotations
from collections import defaultdict
from http.client import HTTPSConnection
from urllib.parse import parse_qs,urlsplit,urlencode
import base64
import json
import os
import re
import secrets
import ssl
import time
from .account_api import Unavailable,MAX_BYTES,unpack
from .account_views import View,token,choice
from .account_global import GlobalReader,global_derivatives,HOST as GLOBAL_HOST,AUTH as GLOBAL_AUTH
from .config import number,positive,ms

EXTRA=("Coinbase","Robinhood","Hyperliquid")
CB="api.coinbase.com"
RH="trading.robinhood.com"
HL="api.hyperliquid.xyz"
RH_PATH="/api/v1/crypto/trading/holdings/"
CB_PATH="/api/v3/brokerage/accounts"



def variable(name):
    x=os.environ.get("MUSE_"+name,"")
    if not x:
        raise Unavailable("MISSING_VM_SECRET")
    if not x.isascii() or not x.isprintable() or len(x)>2048 or x.strip()!=x:
        raise Unavailable("INVALID_VM_SECRET")
    return x


def require_regex(x,p):
    if not isinstance(x,str) or not re.fullmatch(p,x):
        raise Unavailable("BAD_VIEW")
    return x


def coinbase_header(path):
    try:
        import jwt
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1,EllipticCurvePrivateKey
    except ImportError:
        raise Unavailable("OPTIONAL_DEPENDENCY") from None
    if path not in (CB_PATH,GLOBAL_AUTH):
        raise Unavailable("NO_ROUTE")
    name=variable("COINBASE_KEY")
    pem=os.environ.get("MUSE_COINBASE_SECRET","")
    if not pem:
        raise Unavailable("MISSING_VM_SECRET")
    now=ms()//1000
    try:
        if len(pem)>8192:
            raise ValueError("length")
        k=serialization.load_pem_private_key(pem.replace("\\n","\n").encode("ascii"),password=None)
        if not isinstance(k,EllipticCurvePrivateKey) or not isinstance(k.curve,SECP256R1):
            raise ValueError("unsupported")
        uri="GET "+CB+path if path==CB_PATH else "POST "+GLOBAL_HOST+path
        payload={"sub":name,"iss":"cdp","nbf":now,"exp":now+120,"uri":uri}
        auth=jwt.encode(payload,k,algorithm="ES256",headers={"kid":name,"nonce":secrets.token_hex()})
    except Exception:
        raise Unavailable("INVALID_VM_SECRET") from None
    return {"Authorization":"Bearer "+auth}


def robin_header(path):
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError:
        raise Unavailable("OPTIONAL_DEPENDENCY") from None
    if not path.split("?")[0]==RH_PATH:
        raise Unavailable("NO_ROUTE")
    key=variable("ROBINHOOD_KEY")
    value=variable("ROBINHOOD_SECRET")
    t=str(ms()//1000)
    try:
        k=Ed25519PrivateKey.from_private_bytes(base64.b64decode(value,validate=True))
        s=k.sign((key+t+path+"GET").encode("ascii"))
    except Exception:
        raise Unavailable("INVALID_VM_SECRET") from None
    return {"x-api-key":key,"x-signature":base64.b64encode(s).decode("ascii"),"x-timestamp":t}


def prepare(venue,which,cursor=None):
    if cursor is not None and (not isinstance(cursor,str) or len(cursor)>1600 or not cursor):
        raise Unavailable("BAD_VIEW")
    if venue=="Coinbase" and which=="spot":
        args={} if cursor is None else {"cursor":cursor}
        target=CB_PATH+("?"+urlencode(args) if args else "")
        return CB,"GET",target,coinbase_header(CB_PATH),None
    if venue=="Robinhood" and which=="spot":
        path=RH_PATH+("?"+urlencode(dict(cursor=cursor)) if cursor else "")
        return RH,"GET",path,robin_header(path),None
    if venue=="Hyperliquid" and which in ("spot","perps") and cursor is None:
        # The owner supplies only a public account address. No wallet keys or signing.
        address=require_regex(variable("HYPERLIQUID_ADDRESS"),r"0x[0-9a-fA-F]{40}")
        body={"type":"spotClearinghouseState" if which=="spot" else "clearinghouseState","user":address}
        return HL,"POST","/info",{"Content-Type":"application/json"},json.dumps(body).encode("ascii")
    raise Unavailable("NO_ROUTE")


class ExtraReader:
    def __init__(self,venue):
        if venue not in EXTRA:
            raise Unavailable("NO_ROUTE")
        self.venue=venue
        self.context=ssl.create_default_context()
        self.global_reader=GlobalReader(self.context) if venue=="Coinbase" else None
        self.start()

    def start(self):
        self.t0=time.monotonic()

    def get(self,key,cursor=None):
        a=time.monotonic()
        if a-self.t0>15.:
            raise Unavailable("STALE")
        if key in ("summaries","positions") and self.global_reader is not None and cursor is None:
            return self.global_reader.get(key)
        domain,method,path,headers,body=prepare(self.venue,key,cursor)
        conn=None
        try:
            conn=HTTPSConnection(domain,443,context=self.context,timeout=4.)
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
        if time.monotonic()-a>6.:
            raise Unavailable("STALE")
        data=unpack(self.venue,status,raw,ms())
        if not isinstance(data,dict):
            raise Unavailable("BAD_VIEW")
        return data


def next_robin(link):
    if link is None:
        return None
    url=urlsplit(link)
    q=parse_qs(url.query,strict_parsing=True)
    if (url.scheme!="https" or url.netloc!=RH or url.path.rstrip("/")!=RH_PATH.rstrip("/") or
           url.fragment or set(q)!={"cursor"} or len(q["cursor"])!=1):
        raise Unavailable("BAD_VIEW")
    return q["cursor"][0]


def pages(venue,r):
    cursor=None
    used=set()
    for _ in range(24):
        data=r.get("spot",cursor)
        if venue=="Coinbase":
            a=data["accounts"]
            if type(data["has_next"]) is not bool:
                raise Unavailable("BAD_VIEW")
            cursor=data["cursor"] if data["has_next"] else None
            if data["has_next"] and not cursor:
                raise Unavailable("INCOMPLETE")
        else:
            a=data["results"]
            cursor=next_robin(data["next"])
        if not isinstance(a,list):
            raise Unavailable("BAD_VIEW")
        yield from a
        if cursor is None:
            return
        if cursor in used:
            raise Unavailable("INCOMPLETE")
        used.add(cursor)
    raise Unavailable("INCOMPLETE")


def spot_wallet(v,reader):
    seen=set()
    balance=defaultdict(lambda:[0.,0.])
    for x in pages(v.venue,reader):
        if v.venue=="Coinbase":
            code=x["currency"]
            if code!=x["available_balance"]["currency"] or code!=x["hold"]["currency"]:
                raise Unavailable("BAD_VIEW")
            ref=x["uuid"]
            free=number(x["available_balance"]["value"])
            locked=number(x["hold"]["value"],0.)
        else:
            code=x["asset_code"]
            ref=(x["account_number"],code)
            free=number(x["quantity_available_for_trading"])
            locked=number(x["total_quantity"])-free
        if ref in seen:
            raise Unavailable("DUPLICATE")
        seen.add(ref)
        if free or locked:
            balance[code][0]+=free
            balance[code][1]+=locked
    for name,(free,locked) in balance.items():
        v.balance(name,"SPOT",free+locked,free,locked)


def hyper(reader):
    v=View("Hyperliquid","DEFAULT PERPS + SPOT / ADDRESS ONLY")
    coins=reader.get("spot")["balances"]
    data=reader.get("perps")
    if (not isinstance(coins,list) or not isinstance(data["assetPositions"],list)
        or type(data.get("time")) is not int or not -2000<=ms()-data["time"]<=15000):
        raise Unavailable("STALE")
    for x in coins:
        total=number(x["total"])
        locked=number(x["hold"])
        v.balance(x["coin"],"SPOT",total,free=total-locked,locked=locked)
    v.margin("CROSS_USD_ESTIMATE",value=data["crossMarginSummary"]["accountValue"],
             mm=data["crossMaintenanceMarginUsed"],available=data.get("withdrawable"))
    # Unified, isolated, vault and portfolio-margin coverage can differ.
    v.flags.add("VERIFY_ACCOUNT_ABSTRACTION")
    for entry in data["assetPositions"]:
        p=entry["position"]
        size=number(p["szi"])
        if not size:
            continue
        try:
            c=token(p["coin"])
        except ValueError:
            v.flags.add("UNMAPPED_CONTRACT")
            continue
        implied=positive(p["positionValue"])/abs(size)
        mode=choice(p["leverage"]["type"],("cross","isolated"))
        v.position(c+"-PERP",c,"linear","long" if size>0 else "short",abs(size),
                   p["entryPx"],implied,p.get("liquidationPx"),None,5,mode,allocation=p.get("marginUsed"))
    return v


def collect_extra(venue,reader):
    reader.start()
    if venue=="Hyperliquid":
        return hyper(reader)
    if venue not in ("Coinbase","Robinhood"):
        raise Unavailable("NO_ROUTE")
    setting=os.environ.get("MUSE_COINBASE_GLOBAL","0") if venue=="Coinbase" else "0"
    if setting not in ("0","1"):
        raise Unavailable("BAD_VIEW")
    if venue=="Coinbase" and os.environ.get("MUSE_COINBASE_PORTFOLIO"):
        raise Unavailable("INTX_RETIRED")
    v=View(venue,"SPOT + GLOBAL USDC PERPETUALS" if setting=="1" else "SPOT ONLY")
    spot_wallet(v,reader)
    if setting=="1":
        global_derivatives(v,reader)
    return v
