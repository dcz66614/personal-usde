"""Anonymous OKX read-only minute slices for two fixed, already identified failure cases."""
from __future__ import annotations
import argparse
from pathlib import Path
import time
from urllib.parse import urlencode
from .common import timestamp,HOUR,DAY,utc,save,read
from .collect_split import HISTORY,decode
from .collect_atlas import URLS,fetch,now

DAYS={"LAB":"2026-04-21","BEAT":"2026-05-19"}
ROWS={"mark":100,"swap":300}
MIN=60000


def bounds(c):
    a=timestamp(DAYS[c])-HOUR
    return a,a+28*DAY


def pages(sym,v):
    a,b=bounds(sym)
    start=a-60*MIN
    for t in range(start,b+HOUR,ROWS[v]*MIN):
        yield t,min(b+HOUR,t+ROWS[v]*MIN)


def url(sym,v,t,u):
    if sym not in DAYS or v not in ROWS or (t,u) not in pages(sym,v):
        raise ValueError("invalid fixed range")
    args=(dict(instId=sym+"-USDT-SWAP",before=t-1,after=u,bar="1m",limit=(u-t)//MIN)
         if v!="Gate" else dict(currency_pair=sym+"_USDT",interval="1m",**{"from":t//1000,"to":(u-1)//1000}))
    return HISTORY[v][0]+"?"+urlencode(args)


def lines(data,v):
    payload=data["rows"]
    return payload["data"] if isinstance(payload,dict) and v!="Gate" else payload


def check(data,v,t,u):
    observed=set()
    for row in lines(data,v):
        stamp,*_,done=decode(v,row)
        if not t<=stamp<u or stamp%MIN or stamp in observed or not done:
            raise ValueError("inconsistent bar clock")
        observed.add(stamp)
    return (u-t)//MIN-len(observed)


def dest(root,s,v,t):
    return root/s/(v+"-"+str(t)+".json.gz")


def capture(root,probe,pace):
    count=0
    gaps=0
    for s in DAYS:
        (root/s).mkdir(exist_ok=True,parents=True)
        for v in ROWS:
            for j,(t,u) in enumerate(pages(s,v)):
                if probe and j>0:
                    break
                path=dest(root,s,v,t)
                if path.exists():
                    continue
                q="intraminute_"+s+"_"+v
                URLS[q]=url(s,v,t,u)
                time.sleep(pace)
                try:
                    result=fetch(q)
                    diff=check(result,v,t,u)
                    save(path,result)
                    count+=1
                    gaps+=diff
                    if diff==(u-t)//MIN:
                        raise ValueError("empty minute page")
                    if probe or count%100==1 or diff:
                        print(utc(now()),s,v,j,count,gaps,flush=True)
                except Exception as e:
                    save(root/("gap-"+str(now())+".json"),dict(coin=s,venue=v,start=t,error=repr(e)[:140]))
                    raise
    print("finished",count,"pages",gaps,"unavailable minutes",flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("folder",type=Path)
    p.add_argument("--probe",action="store_true")
    p.add_argument("--pace",type=float,default=1.8)
    z=p.parse_args()
    if not 1.5<=z.pace<=30.:
        p.error("use public feeds at low frequency")
    capture(z.folder,z.probe,z.pace)
