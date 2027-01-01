"""Daily screen for within-hour rebounds. Only public Binance mark archives."""
from __future__ import annotations
from collections import Counter
from pathlib import Path
from .collect_needle import cohort,jobs,Archive,one,local,now,D,day,DAY,CAPTURE,read,save,utc
from .common import START,END


def days():
    for file in sorted((CAPTURE/"binance"/"mark").glob("*.gz")):
        x=read(file)
        sym=x["symbol"]
        if x["kind"]!="mark" or x["ms"]!=DAY or sym+".json.gz"!=file.name:
            raise ValueError("symbol")
        rows={r[0]:r for r in x["rows"]}
        if len(rows)!=len(x["rows"]):
            raise ValueError("duplicate day")
        for t,r in sorted(rows.items()):
            if t-DAY in rows:
                yield sym,t,r,rows[t-DAY]


def candidate(today,yesterday):
    return D(today[2])>=D("1.80")*min(D(today[3]),D(yesterday[3]))


def inventory():
    old=jobs(cohort())
    needed={}
    n=seen=0
    cases=[]
    for s,t,r,y in days():
        seen+=1
        if candidate(r,y):
            n+=1
            if t-DAY<START or t>=END:
                raise ValueError("range")
            needed[s,t,"mark"]=True
            needed.setdefault((s,t-DAY,"mark"),False)
            cases.append(dict(s=s,t=t,ref=y[4],ohlc=r[1:5],previous=y[1:5]))
    data=[]
    for key,full in sorted(needed.items()):
        take=key in old and (old[key] or not full)
        data.append(dict(s=key[0],t=key[1],full=full,cache="needle" if take else "rebound"))
    if (seen,n,len(data),sum(r["cache"]=="rebound" for r in data))!=(401105,1768,2871,2547):
        raise ValueError("panel drift")
    return data,cases


def collect(folder):
    if folder.resolve()!=CAPTURE/"rebound":
        raise ValueError("dedicated folder")
    data,_=inventory()
    if any(not local(CAPTURE/"needle",q["s"],q["t"],"mark").exists() for q in data if q["cache"]=="needle"):
        raise ValueError("finish prior needle records first")
    q=[d for d in data if d["cache"]=="rebound"]
    folder.mkdir(exist_ok=True)
    p=folder/"plan.json.gz"
    if not p.exists():
        save(p,data)
    if read(p)!=data:
        raise ValueError("plan changed")
    counts=Counter()
    bad=[]
    successive=0
    api=Archive(1.8)
    try:
        for i,r in enumerate(q):
            s,t=r["s"],r["t"]
            file=local(folder,s,t,"mark")
            if file.exists():
                continue
            try:
                x=one(api,s,t,"mark",r["full"])
                save(file,x)
                counts[x["status"]]+=1
                successive=0
            except Exception as e:
                api.stop()
                successive+=1
                bad.append(dict(symbol=s,date=day(t),clock=now(),error=repr(e)[:150]))
                save(folder/("gaps-"+str(bad[0]["clock"])+".json"),bad)
                print(bad[-1],flush=True)
                if isinstance(e,PermissionError) or successive>=3 or len(bad)>=10:
                    raise
            if not i%125:
                print(utc(now()),i+1,dict(counts),flush=True)
    finally:
        api.stop()
        print("requests",api.total,dict(counts),"exceptions",len(bad),flush=True)
    if bad:
        raise SystemExit(2)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("folder",type=Path)
    collect(parser.parse_args().folder)
