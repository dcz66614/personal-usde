"""Anonymous static Pendle pool views pinned to an Ethereum block. No transactions."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import time
from .common import CAPTURE,read,save
from .collect_sync import ms
from .collect_rates import BLOCK,RPC,USDE,SUSDE,get,eth_read
from .collect_capital import FIELDS

ROOT=CAPTURE/"ptsize"
ROUTER="0x263833d47ea3fa4a30f269323aba6a107f9eb14c"
DOLLAR=USDE.lower()
STAKED=SUSDE.lower()
UNIT=10**18
TARGET=ms("2026-12-27T12:16:56+00:00")//1000
MARKETS=(
    "0x00b0d4645233b74fd84f39ea3df52bd0202a1448",
    "0x1abe622fb6876b98f3aa1cf2ed86a32af954b3f9",
    "0x3f714e7623c33cd9bf1f30c6f1326a4ea933d45b",
    "0x643c3a3ba7af0151ad7e1ab5873a32aa197fd0a2",
    "0xf1f53912c156a8c06927746cb20ba11ecec526ce",
)
SIZES=(200,1000,5000,10000)
# First four bytes of the public ABI signatures, independently checked with OpenSSL 3.5.
VIEWS={
   "readTokens()":"2c8ce6bc",
   "decimals()":"313ce567",
   "swapExactTokenForPtStatic(address,address,uint256)":"26e44ccf",
   "swapExactPtForTokenStatic(address,uint256,address)":"31562d05"}


def address(x):
    if not isinstance(x,str) or not re.fullmatch("0x[0-9a-f]{40}",x) or not int(x,16):
        raise ValueError("address")
    return x


def normalize(x):
    if not x.startswith("1-"):
        raise ValueError("chain")
    return address(x[2:])


def assets():
    seen={}
    for p in sorted((CAPTURE/"fixed").glob("page_*.json.gz")):
        packet=read(p)
        for row in packet["rows"]["results"]:
            m=row["address"]
            if m not in MARKETS:
                continue
            if (m in seen or row["chainId"]!=1 or row["protocol"]!="Ethena"
                     or normalize(row["accountingAsset"])!=DOLLAR or row["name"] not in ("USDe","sUSDe")):
                raise ValueError("unexpected market")
            underlying=normalize(row["underlyingAsset"])
            if (underlying!=(STAKED if row["name"]=="sUSDe" else DOLLAR)
                    or "1-"+DOLLAR not in row["inputTokens"]
                    or ["1-"+underlying]!=row["outputTokens"]):
                raise ValueError("direct route unavailable")
            tokens=[normalize(row[k]) for k in ("sy","pt","yt")]
            seen[m]=dict(market=m,asset=row["name"],expiry=row["expiry"],exit_asset=underlying,
                         apy=row["details"]["impliedApy"],tokens=tokens,asof=packet["meta"]["end"])
    if set(seen)!=set(MARKETS):
        raise ValueError("direct market set changed")
    return [seen[x] for x in MARKETS]


def word(x):
    if isinstance(x,str):
        x=int(address(x),16)
    if type(x)!=int or x<0 or x>=2**256:
        raise ValueError("word")
    return f"{x:064x}"


def decode(z,n):
    if not isinstance(z,str) or not re.fullmatch("0x[0-9a-fA-F]{"+str(n*64)+"}",z):
        raise ValueError("unexpected ABI width")
    return [int(z[i:i+64],16) for i in range(2,len(z),64)]


def instruction(pool,kind,size=0):
    m=address(pool["market"])
    if m not in MARKETS:
        raise ValueError("unknown market")
    if kind=="tokens":
        return m,"0x2c8ce6bc",3
    if kind=="scale":
        return address(pool["tokens"][1]),"0x313ce567",1
    if type(size)!=int or size not in SIZES:
        raise ValueError("size")
    if kind=="in":
        return ROUTER,"0x26e44ccf"+word(m)+word(DOLLAR)+word(UNIT*size),5
    if kind=="out" and pool["exit_asset"] in (DOLLAR,STAKED):
        # Same PRE-trade pool and an exact *face* of PT. This is not reversing
        # an earlier buy in a modified state and not predicting a future exit.
        return ROUTER,"0x31562d05"+word(m)+word(UNIT*size)+word(pool["exit_asset"]),5
    raise ValueError("unknown view")


def request(pool,kind,block,size):
    to,payload,width=instruction(pool,kind,size)
    raw,src=get(RPC,dict(jsonrpc="2.0",id=1,method="eth_call",
                     params=[dict(to=to,data=payload),hex(block)]))
    r=json.loads(raw)
    if r.get("id")!=1 or r.get("jsonrpc")!="2.0":
        raise ValueError("RPC response")
    error=r.get("error")
    if error:
        if kind in ("in","out") and "revert" in str(error.get("message","")).lower():
            return dict(status="REVERT",origin=src,code=error.get("code"),to=to,data=payload)
        raise ValueError("view unavailable "+str(error.get("code")))
    values=decode(r["result"],width)
    if kind=="tokens" and values!=[int(x,16) for x in pool["tokens"]]:
        raise ValueError("token mismatch")
    if kind=="scale" and values!=[18]:
        raise ValueError("PT units")
    if kind in ("in","out") and (not values[0] or not values[1]):
        raise ValueError("empty pool quote")
    return dict(status="VIEW",origin=src,raw=r["result"],to=to,data=payload)


def seed(out):
    file=out/"seed.json"
    if not file.exists():
        raw,src=get(BLOCK+str(TARGET))
        row=json.loads(raw)
        if not 18000000<int(row["height"])<40000000 or abs(int(row["timestamp"])-TARGET)>90:
            raise ValueError("block outside target")
        save(file,dict(block=int(row["height"]),timestamp=int(row["timestamp"]),target=TARGET,source=src))
    return read(file)


def plan(pools):
    for i,pool in enumerate(pools):
        for kind in ("tokens","scale"):
            yield f"pool{i}_{kind}",pool,kind,0
    for size in (1000,200,5000,10000):
        for i,pool in enumerate(pools):
            for kind in ("in","out"):
                yield f"pool{i}_{kind}_{size}",pool,kind,size


def collect(out,mode):
    if out.resolve()!=ROOT:
        raise ValueError("dedicated cache required")
    out.mkdir(exist_ok=True)
    pools=assets()
    z=seed(out)
    block=z["block"]
    print("anchor",block,z["timestamp"],"pools",len(pools),flush=True)
    if mode=="seed":
        return
    n=0
    def delay():
        nonlocal n
        if n:
            time.sleep(90)
        n+=1
    for key in ("block","rate","cooldown"):
        p=out/(key+".json.gz")
        if not p.exists():
            delay()
            x,src=eth_read(block,key)
            save(p,dict(block=block,field=key,value=x,origin=src))
        record=read(p)
        if (record["block"]!=block or (key=="block" and record["value"]["timestamp"]!=z["timestamp"])
            or (key=="rate" and not UNIT<=int(record["value"])<=10*UNIT)
            or (key=="cooldown" and not 0<=int(record["value"])<=90*86400)):
            raise ValueError("anchor mismatch")
    for name,pool,kind,size in plan(pools):
        f=out/(name+".json.gz")
        if not f.exists():
            delay()
            u=request(pool,kind,block,size)
            save(f,dict(block=block,market=pool["market"],kind=kind,size=size,**u))
            print(n,name,u["status"],flush=True)
        v=read(f)
        if v["block"]!=block or v["market"]!=pool["market"]:
            raise ValueError("cache mismatch")
        if mode=="pilot" and name=="pool0_out_1000":
            break
    print("reads",n,flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=("seed","pilot","all"))
    parser.add_argument("out",type=Path)
    q=parser.parse_args()
    collect(q.out,q.mode)
