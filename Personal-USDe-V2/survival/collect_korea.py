"""Anonymous regional catalog and candle audit. Current names remain an incomplete mapping."""
from __future__ import annotations
import argparse
import csv
from datetime import datetime,timezone,timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
import time
from urllib.parse import urlencode
from urllib.request import build_opener,Request
from lab.public import NoRedirect,now
from .common import CAPTURE,DAY,read,save,timestamp,utc

KOREA=CAPTURE/"korea"
MINUTE=60000
WINDOW=180
HOSTS={"Upbit":"https://api.upbit.com","Bithumb":"https://api.bithumb.com"}
ALL={"Upbit":"/v1/market/all?is_details=true","Bithumb":"/v1/market/all?isDetails=true"}
LABELS={"CYBER":5409,"API3":5429,
       "AGLD":4641,"BMT":1471060801,
       "DIA":"e9483b61-c23a-4a59-b923-5df97310aa58","IOTX":"e6ff936c-b127-42a2-9ccd-64a867961ce0"}


def screen(source):
    with (source/"needle_days.csv").open(encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    hits={(x["symbol"],x["event"]):x for x in rows if x["group"]=="hit" and x["accepted"]=="True"}
    if len(hits)!=173:
        raise ValueError("incomplete cohort")
    items=[]
    for r in rows:
        key=r["symbol"],r["event"]
        if key not in hits or r["accepted"]!="True":
            continue
        h=hits[key]
        if not re.fullmatch(r"[A-Z0-9]{1,24}USDT",key[0]):
            raise ValueError("unmapped instrument")
        t=timestamp(r["session"])+int(h["largest_jump_at"])*MINUTE
        if t!=timestamp(r["event"])+int(h["largest_jump_at"])*MINUTE-(14*DAY if r["group"]=="prior" else 0):
            raise ValueError("event timing")
        items.append(dict(coin=key[0][:-4],group=r["group"],event=r["event"],sample=t,
                   jump=float(h["largest_jump"]),sized=h["sized"]=="True"))
    return items


def code(v):
    if not isinstance(v,str) or not re.fullmatch("KRW-[A-Z0-9]{1,24}",v):
        raise ValueError("code")
    return v


def stamp(t,venue):
    zone=timezone.utc if venue=="Upbit" else timezone(timedelta(hours=9))
    return datetime.fromtimestamp(t/1000,zone).strftime("%Y-%m-%dT%H:%M:%S")+("Z" if venue=="Upbit" else "")


def url(venue,market,peak,before=False):
    t=peak+(0 if before else WINDOW*MINUTE)
    q=urlencode(dict(market=code(market),count=1 if before else 200,to=stamp(t,venue)))
    return HOSTS[venue]+"/v1/candles/minutes/1?"+q


def decode(rows,market,until,limit):
    if not isinstance(rows,list) or len(rows)>limit:
        raise ValueError("response type")
    packed=[]
    last=until
    for r in rows:
        t=round(datetime.fromisoformat(r["candle_date_time_utc"]+"+00:00").timestamp()*1000)
        if (r["market"]!=market or t>=last or t%MINUTE or
             stamp(t,"Bithumb")!=r["candle_date_time_kst"] or int(r["unit"])!=1
             or not 0<float(r["candle_acc_trade_volume"])<1.e20):
            raise ValueError("unexpected candle timing or amount")
        packed.append(t)
        last=t
    return list(reversed(packed))


def get(page):
    permitted={HOSTS[v]+ALL[v] for v in HOSTS}
    permitted.update("https://www.upbit.com/service_center/notice?id="+str(n) for n in LABELS.values())
    if not (page in permitted or any(page.startswith(h+"/v1/candles/minutes/1?market=KRW-") for h in HOSTS.values())):
        raise ValueError("endpoint")
    started=now()
    req=Request(page,headers={"User-Agent":"PersonalCarryResearch/2.1"})
    with build_opener(NoRedirect).open(req,timeout=18) as r:
        raw=r.read(2000001)
    if not 1<=len(raw)<=2000000:
        raise ValueError("response size")
    return raw,dict(url=page,start=started,end=now(),sha256=sha256(raw).hexdigest(),bytes=len(raw))


def inventory(folder):
    views={}
    for v in HOSTS:
        path=folder/(v+".json.gz")
        if not path.exists():
            raw,meta=get(HOSTS[v]+ALL[v])
            a=json.loads(raw)
            if not isinstance(a,list) or len(a)<150:
                raise ValueError("catalog length")
            rows={}
            for item in a:
                m=item["market"]
                if not m.startswith("KRW-"):
                    continue
                if m in rows:
                    raise ValueError("duplicate")
                rows[code(m)]={k:item.get(k) for k in ("english_name","market_event","market_warning")}
            save(path,dict(rows=rows,observed=len(a),origin=meta))
            time.sleep(1.4)
        data=read(path)
        if data["origin"]["url"]!=HOSTS[v]+ALL[v]:
            raise ValueError("catalog identity")
        views[v]=set(data["rows"])
    for symbol,n in LABELS.items():
        out=folder/(symbol+"_header.json.gz")
        if not out.exists():
            raw,meta=get("https://www.upbit.com/service_center/notice?id="+str(n))
            label=re.search('<meta property="og:title" content="([^"]+)"',raw.decode("utf-8"))
            if (not label or "("+symbol+")" not in label[1] or
                    ("KRW" not in label[1] and not
                    (symbol=="DIA" and "신규 거래지원" in label[1] and "(GEN)" in label[1] and "(DNA)" in label[1]))):
                raise ValueError("unmatched notice")
            save(out,dict(origin=meta,symbol=symbol,entry=n,title=label[1]))
            time.sleep(1.4)
    return views


def plan(source,views):
    todo=[]
    for item in screen(source):
        m="KRW-"+item["coin"]
        for v in HOSTS:
            if m in views[v]:
                todo.append((v,m,item["sample"]))
    return sorted(set(todo),key=lambda x:(not x[1] in {"KRW-CYBER","KRW-API3","KRW-F"},x[2],x[0]))


def record(folder,v,m,t,before):
    key=f"{v}_{m}_{t}"+("_prior" if before else "")+".json.gz"
    f=folder/"candles"/key
    dest=url(v,m,t,before)
    if not f.exists():
        raw,meta=get(dest)
        minutes=decode(json.loads(raw),m,t if before else t+WINDOW*MINUTE,1 if before else 200)
        save(f,dict(origin=meta,market=m,venue=v,sample=t,before=before,minutes=minutes))
        time.sleep(1.4)
    result=read(f)
    if result["origin"]["url"]!=dest or result["sample"]!=t:
        raise ValueError("page identity")
    return result["minutes"]


def collect(source,folder):
    if folder.resolve()!=KOREA or not source.is_dir():
        raise ValueError("research folder")
    folder.mkdir(exist_ok=True)
    (folder/"candles").mkdir(exist_ok=True)
    views=inventory(folder)
    tasks=plan(source,views)
    print("catalog",[(k,len(x)) for k,x in views.items()],"requests",len(tasks),flush=True)
    for i,(v,m,t) in enumerate(tasks):
        group=record(folder,v,m,t,False)
        if not group or group[0]>=t:
            prev=record(folder,v,m,t,True)
            if prev:
                raise ValueError("conflicting prior activity")
        if i<12 or not i%50:
            print(i+1,v,m,utc(t),len(group),utc(group[0]) if group else "none",flush=True)
    print("completed",len(tasks))


if __name__=="__main__":
    a=argparse.ArgumentParser()
    a.add_argument("source",type=Path)
    a.add_argument("out",type=Path)
    q=a.parse_args()
    collect(q.source,q.out)
