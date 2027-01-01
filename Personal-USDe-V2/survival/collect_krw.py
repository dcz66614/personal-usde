"""T47. Reverse the selection using KRW calendar bars. No account or non-public route."""
from __future__ import annotations
import argparse
from datetime import datetime,timezone
from hashlib import sha256
import json
from pathlib import Path
import time
from urllib.parse import urlencode
from urllib.request import build_opener,Request
from lab.public import NoRedirect,now
from .common import CAPTURE,START,END,DAY,HOUR,day,read,save,timestamp,utc
from .collect_korea import KOREA,MINUTE,HOSTS,ALL,stamp,code

FOLDER=CAPTURE/"krw"
INTERVALS={"months":(200,DAY),"days":(32,DAY),"minutes/60":(24,HOUR),"minutes/1":(60,MINUTE)}
PILOT=("API3","DIA","BTC","CYBER","AGLD","F","ALT","RED","BMT","IOTX")


def symbols():
    x=read(KOREA/"Upbit.json.gz")
    if x["origin"]["url"]!=HOSTS["Upbit"]+ALL["Upbit"]:
        raise ValueError("catalog source")
    a={code(m)[4:] for m in x["rows"]}
    b={p.name.removesuffix("USDT.json.gz") for p in (CAPTURE/"binance"/"mark").glob("*USDT.json.gz")}
    if (len(a),len(b),len(a&b))!=(308,471,200) or not set(PILOT)<=a&b:
        raise ValueError("market selection")
    return list(PILOT)+sorted((a&b)-set(PILOT))


def month(t):
    return timestamp(day(t)[:7]+"-01")


def next_month(t):
    return month(month(t)+32*DAY)


def previous_month(t):
    return month(month(t)-DAY)


def url(c,kind,cutoff):
    count,step=INTERVALS[kind]
    if cutoff%step or not timestamp("2016-01-01")<=cutoff<=END:
        raise ValueError("time bound")
    q=urlencode(dict(market=code("KRW-"+c),count=count,to=stamp(cutoff,"Upbit")))
    return HOSTS["Upbit"]+"/v1/candles/"+kind+"?"+q


def ticks(c,kind,until,data):
    limit,step=INTERVALS[kind]
    if (not isinstance(data,list) or len(data)>limit or
            (kind=="months" and len(data)>=limit)):
        raise ValueError("incomplete view")
    out=[]
    last=until
    for r in data:
        t=round(datetime.fromisoformat(r["candle_date_time_utc"]+"+00:00").timestamp()*1000)
        if (r["market"]!="KRW-"+c or t>=last or t%step or
            (kind=="months" and month(t)!=t) or
            stamp(t,"Bithumb")!=r["candle_date_time_kst"] or
            (kind.startswith("minutes/") and int(r["unit"])!=step//MINUTE) or
            not 0<float(r["candle_acc_trade_volume"])<1.e25):
            raise ValueError("calendar candle mismatch")
        last=t
        out.append(t)
    return list(reversed(out))


def stored(folder,c,kind):
    return folder/kind.replace("/","_")/(code("KRW-"+c)+".json.gz")


def decode(folder,c,kind,until):
    x=read(stored(folder,c,kind))
    a=x["times"]
    count,step=INTERVALS[kind]
    if (x["origin"]["url"]!=url(c,kind,until) or x["symbol"]!=c or x["kind"]!=kind
            or x["cutoff"]!=until or a!=sorted(set(a)) or len(a)>count or
            (kind=="months" and len(a)>=count)
            or any(type(v) is not int or not 0<v<until or v%step or
                   (kind=="months" and month(v)!=v) for v in a)):
        raise ValueError("record identity or clock")
    return a


class Capture:
    def __init__(self,folder):
        self.count=0
        self.folder=folder

    def __call__(self,c,kind,until):
        f=stored(self.folder,c,kind)
        if not f.exists():
            if self.count>=810:
                raise ValueError("request budget")
            page=url(c,kind,until)
            req=Request(page,headers={"User-Agent":"PersonalCarryResearch/2.1"})
            started=now()
            with build_opener(NoRedirect).open(req,timeout=20) as response:
                raw=response.read(2000001)
                if response.status!=200 or len(raw)>2000000:
                    raise ValueError("response")
            meta=dict(url=page,start=started,end=now(),sha256=sha256(raw).hexdigest(),bytes=len(raw))
            result=ticks(c,kind,until,json.loads(raw))
            save(f,dict(origin=meta,symbol=c,kind=kind,cutoff=until,times=result))
            self.count+=1
            time.sleep(1.6)
        return decode(self.folder,c,kind,until)


def walk(c,page):
    # Max 31 daily bars in this month, 24 hourly bars in this day and 60 minutes in this hour.
    # Reject if the records themselves contain any trades before the supposed first interval.
    months=page(c,"months",END)
    if not months:
        return months,None,"NO_RECORDED_MONTH"
    m=months[0]
    if m<START:
        return months,None,"EARLIER_MONTH"
    daily=page(c,"days",min(next_month(m),END))
    if not daily or month(daily[0])!=m:
        raise ValueError("first month contradiction "+c)
    d=daily[0]
    hours=page(c,"minutes/60",d+DAY)
    if not hours or not d<=hours[0]<d+DAY:
        raise ValueError("first day contradiction "+c)
    h=hours[0]
    minutes=page(c,"minutes/1",h+HOUR)
    if not minutes or not h<=minutes[0]<h+HOUR:
        raise ValueError("first hour contradiction "+c)
    return months,minutes[0],"OBSERVED_IN_WINDOW"


def collect(folder,mode):
    if folder.resolve()!=FOLDER:
        raise ValueError("research folder")
    folder.mkdir(exist_ok=True)
    records=Capture(folder)
    for i,c in enumerate(symbols() if mode=="all" else PILOT):
        m,t,s=walk(c,records)
        if i<10 or (i+1)%20==0:
            print(i+1,c,s,day(m[0]) if m else None,utc(t) if t else None,records.count,flush=True)
    print("new pages",records.count,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=("pilot","all"))
    p.add_argument("folder",type=Path)
    q=p.parse_args()
    collect(q.folder,q.mode)
