"""Public reference rates; anonymous GET and fixed, view-only Ethereum JSON-RPC.

No wallet connection, user input for addresses/selectors, transaction methods or credentials.
"""
import argparse
from datetime import date, datetime, timedelta, timezone
import csv
import hashlib
import json
from pathlib import Path
import time
import urllib.request
import urllib.error
from xml.etree import ElementTree

from lab.public import NoRedirect, now, read, save

START = date(2024,1,1)
END = date(2026,12,27)  # exclusive, UTC
EVENTS = [date(2025,2,21),date(2025,10,10)]
SUSDE = "0x9D39A5DE30e57443BfF2A8307A4256c8797A3497"
USDE = "0x4c9EDD5852cd905f086C759E8383e09bff1E68B3"
RPC = "https://eth.drpc.org"
BLOCK = "https://coins.llama.fi/block/ethereum/"
BILL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
        "pages/xml?data=daily_treasury_bill_rates&field_tdr_date_value=")
GS = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS3MO&cosd=2023-12-20"
YIELD = "https://yields.llama.fi/chart/66985a81-9c51-46ca-9977-42b4fe7bc6df"
SUPPLY = "https://stablecoins.llama.fi/stablecoin/146"
PROTOCOL = "https://ethena.fi/api/yields/protocol-and-staking-yield"
PEG = "https://stablecoins.llama.fi/stablecoincharts/all?stablecoin=146"
FIELDS = {"assets":(SUSDE,"0x01e1d114"), "shares":(SUSDE,"0x18160ddd"),
          "usde":(USDE,"0x18160ddd"), "rate":(SUSDE,"0x07a2d13a"+format(10**18,"064x"))}


def get(url, rpc=None):
    if not ((url in {GS,YIELD,SUPPLY,PROTOCOL,PEG} or (url.startswith(BILL) and url[len(BILL):].isdigit())
             or (url.startswith(BLOCK) and url[len(BLOCK):].isdigit())) and rpc is None
            or url == RPC and rpc is not None and rpc.get("method") in {"eth_call","eth_getBlockByNumber"}):
        raise ValueError("not a permitted read")
    payload = json.dumps(rpc).encode() if rpc else None
    headers = {"User-Agent":"PersonalCarryResearch/2.0"}
    if rpc:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url,data=payload,headers=headers,method="POST" if rpc else "GET")
    start = now()
    with urllib.request.build_opener(NoRedirect).open(req,timeout=35) as response:
        raw = response.read(20000001)
    if len(raw)>20000000:
        raise ValueError("unexpected response size")
    return raw, dict(url=url,start=start,end=now(),sha256=hashlib.sha256(raw).hexdigest())


def bills(dest):
    bill, sources = {}, []
    for year in range(2023,2027):
        raw,meta = get(BILL+str(year))
        sources.append(meta)
        for x in ElementTree.fromstring(raw).findall(".//{*}properties"):
            d = x.findtext("{*}INDEX_DATE")[:10]
            v = x.findtext("{*}ROUND_B1_YIELD_13WK_2")
            if v and "2023-12-20"<=d<str(END):
                bill[d] = v
    print("13W C/E",len(bill),min(bill),max(bill),flush=True)
    save(dest/"t_bill.json.gz",dict(rows=bill,sources=sources))


def constant_maturity(dest):
    raw,meta = get(GS)
    gov = {r["observation_date"]:r["DGS3MO"] for r in csv.DictReader(raw.decode().splitlines())
           if r["DGS3MO"] and r["observation_date"]<str(END)}
    save(dest/"gs3m.json.gz",dict(rows=gov,meta=meta))

def reference(dest):
    dest.mkdir(parents=True,exist_ok=True)
    if not (dest/"t_bill.json.gz").exists():
        bills(dest)
    for k,url in [("apy",YIELD),("supply",SUPPLY)]:
        if (dest/(k+".json.gz")).exists():
            continue
        raw,m = get(url)
        r = json.loads(raw)
        rows = r["data"] if k=="apy" else r["tokens"]
        print(k, len(rows),str(rows[0])[:180],str(rows[-1])[:200],flush=True)
        save(dest/(k+".json.gz"),dict(rows=rows,meta=m))


    for k,url in [("protocol",PROTOCOL),("peg",PEG)]:
        if not (dest/(k+".json.gz")).exists():
            raw,m=get(url)
            save(dest/(k+".json.gz"),dict(rows=json.loads(raw),meta=m))
    if not (dest/"gs3m.json.gz").exists():
        constant_maturity(dest)


def midnight(d):
    return int(datetime(d.year,d.month,d.day,tzinfo=timezone.utc).timestamp())


def eth_read(block, key):
    if not (18000000<=block<40000000):
        raise ValueError("out of range")
    if key=="block":
        method,params = "eth_getBlockByNumber",[hex(block),False]
    else:
        address,data = FIELDS[key]
        method,params = "eth_call",[dict(to=address,data=data),hex(block)]
    raw,m = get(RPC,dict(jsonrpc="2.0",id=1,method=method,params=params))
    r = json.loads(raw)
    if r.get("error") or not r.get("result"):
        raise ValueError(str(r.get("error","RPC unavailable"))[:170])
    if r.get("id")!=1:
        raise ValueError("RPC id")
    if key=="block":
        x=r["result"]
        if int(x["number"],16)!=block:
            raise ValueError("wrong block")
        return dict(timestamp=int(x["timestamp"],16),hash=x["hash"]),m
    if len(r["result"])!=66:
        raise ValueError("empty contract view")
    return str(int(r["result"],16)),m


def query_day(d, full):
    t = midnight(d)
    raw,meta = get(BLOCK+str(t))
    anchor = json.loads(raw)
    b = int(anchor["height"])
    row = dict(date=str(d),block=b,target=t,timestamp=anchor["timestamp"],meta={"anchor":meta})
    if abs(row["timestamp"]-t)>90:
        raise ValueError("block timestamp outside tolerance")
    for key in (["assets","shares","usde"] if full else ["rate"]):
        time.sleep(25 if full else 1)
        data,m = eth_read(b,key)
        if key=="block":
            if data["timestamp"]!=row["timestamp"]:
                raise ValueError("block mismatch")
            row["block_hash"]=data["hash"]
        else:
            row[key]=data
        row["meta"][key]=m
    return row


def all_days():
    return [START+timedelta(days=n) for n in range((END-START).days+1)]


def collect_chain(dest,mode):
    dest.mkdir(exist_ok=True,parents=True)
    dates = [d for d in all_days() if d.day==1 or d==END or
             any(abs((d-e).days) in (0,1,7,30) for e in EVENTS)]
    if mode=="daily":
        dates=[d for d in all_days() if d>=date(2024,3,1) and d not in dates and d.weekday()==0]
    if mode=="capital":
        dates=[d for d in all_days() if d.day==1 or d==END]
    for i,d in enumerate(dates):
        p=dest/(str(d)+".json.gz")
        if p.exists():
            continue
        try:
            r=query_day(d,mode=="capital")
        except urllib.error.HTTPError as exc:
            print("public endpoint",exc.code,"retry-after",exc.headers.get("Retry-After"),d,flush=True)
            raise
        save(p,r)
        if i%10==0 or i+1==len(dates):
            print(i+1,len(dates),d,int(r.get("rate",r.get("assets")))/1e18,flush=True)
        if i+1<len(dates):
            time.sleep(86)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("mode",choices=["reference","anchors","daily","capital"])
    cli.add_argument("folder",type=Path)
    a=cli.parse_args()
    if a.mode=="reference":
        reference(a.folder)
    else:
        collect_chain(a.folder,a.mode)
