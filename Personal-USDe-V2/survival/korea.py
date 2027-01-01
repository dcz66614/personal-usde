"""T45. Check the order of events, never infer that a subsequent print led the first jump."""
from __future__ import annotations
import argparse
import csv
from datetime import datetime
from collections import Counter,defaultdict
from pathlib import Path
from .collect_korea import KOREA,HOSTS,ALL,LABELS,MINUTE,WINDOW,screen,url
from .common import read,utc,artifact,export_csv,metrics


def query(v,m,t,prior):
    f=KOREA/"candles"/(f"{v}_{m}_{t}"+("_prior" if prior else "")+".json.gz")
    d=read(f)
    if (d["venue"]!=v or d["market"]!=m or d["sample"]!=t or d["before"]!=prior
            or d["origin"]["url"]!=url(v,m,t,prior)):
        raise ValueError("source identity")
    a=d["minutes"]
    until=t if prior else t+WINDOW*MINUTE
    if (len(a)>(1 if prior else 200) or a!=sorted(set(a)) or
            any(type(x) is not int or x<=0 or x%MINUTE or x>=until for x in a)):
        raise ValueError("bad minutes")
    return a


def analyze(item,v,listed,read_page=query):
    t=item["sample"]
    market="KRW-"+item["coin"]
    base=dict(**item,at=utc(t),venue=v,market=market,currently_listed=listed)
    if not listed:
        return dict(base,state="NO_CURRENT_MATCH")
    times=read_page(v,market,t,False)
    before=[x for x in times if x<t]
    recent=[x for x in times if x>=t]
    if before:
        state="TRADED_EARLIER"
    else:
        if read_page(v,market,t,True):
            raise ValueError("contradiction")
        state=("FIRST_IN_WINDOW" if recent else "NO_EARLY_DATA")
    first=min(recent) if recent else None
    return dict(base,state=state,retained=len(times),
                earliest_returned=utc(times[0]) if times else None,
                latest_before=utc(before[-1]) if before else None,
                at_or_after=utc(first) if first is not None else None,
                minutes_to_first=(first-t)//MINUTE if state=="FIRST_IN_WINDOW" else None)


def group(rows):
    box=defaultdict(list)
    for r in rows:
        subset=["all"]
        if r["sized"]:
            subset.append("initial_100")
        if r["jump"]>=.1:
            subset.append("peak_10")
        if r["jump"]>=.5:
            subset.append("peak_50")
        if r["jump"]>=1.:
            subset.append("peak_100")
        for label in subset:
            box[r["venue"],r["group"],label].append(r)
    table=[]
    for (v,g,scope),bag in sorted(box.items()):
        amounts=Counter(x["state"] for x in bag)
        timed=[x for x in bag if x["state"]=="FIRST_IN_WINDOW"]
        table.append(dict(venue=v,kind=g,scope=scope,total=len(bag),
                     earlier=amounts["TRADED_EARLIER"],first=len(timed),
                     no_activity=amounts["NO_EARLY_DATA"],no_symbol=amounts["NO_CURRENT_MATCH"],
                     leads=metrics(r["minutes_to_first"] for r in timed),
                     same_minute=sum(x["minutes_to_first"]==0 for x in timed)))
    return table


# Visible local media timestamps, only used for the separate post-hoc case table.
# Each source identifier points to the accompanying public source index.
CLOCKS={
    ("AGLD","2024-11-13"):("15:23","B54"),
    ("ALT","2025-06-16"):("18:08","B55"),
    ("CYBER","2025-08-12"):("16:31","B51"),
    ("API3","2025-08-19"):("16:30","B52"),
    ("RED","2025-09-05"):("16:46","B56"),
    ("F","2025-10-21"):("14:12","B53"),
    ("BMT","2026-10-24"):("11:35","B57"),
    ("IOTX","2026-12-09"):("20:40","B58"),
    ("DIA","2026-12-23"):("15:50","B59")
}


def coverage(out,first):
    def rows(f):
        with (Path(out)/f).open(encoding="utf-8-sig",newline="") as h:
            return list(csv.DictReader(h))
    peaks={(x["symbol"][:-4],x["event"]):x for x in rows("needle_peaks.csv")
               if x["offset"]=="0" and x["group"]=="hit"}
    warnings=defaultdict(dict)
    for x in rows("needle_warnings.csv"):
        if x["group"]=="hit" and x["barrier"]=="margin_100":
            warnings[x["symbol"][:-4],x["event"]][x["rule"]]=x
    result=[]
    for x in first:
        key=x["coin"],x["event"]
        if key not in CLOCKS or x["group"]!="hit" or x["venue"]!="Upbit":
            raise ValueError("unreviewed media observation")
        article,ref=CLOCKS[key]
        ts=local_press(key[1],article)
        k=peaks[key]
        z=warnings[key]
        if int(k["when"])!=x["sample"]%86400000//MINUTE or set(z)!={"pace","height","joint","fast"}:
            raise ValueError("inconsistent sample")
        result.append(dict(**x,media_kst=article,source=ref,media_utc=utc(ts),
            media_minus_jump=(ts-x["sample"])//MINUTE,
            threshold_minute=int(z["joint"]["when"]),max_lead=best(z),
            prior=float(k["previous_close"]),high=float(k["mark_high"]),
            spot=float(k["spot_high"]) if k.get("spot_high") else None,
            index=float(k["index_high"]) if k.get("index_high") else None))
    return result


def local_press(date,clock):
    ts=datetime.fromisoformat(date+"T"+clock+":00+09:00")
    return round(ts.timestamp()*1000)


def best(rules):
    return max((int(r["lead"]) for r in rules.values() if r["lead"]!=""),default=None)


def build(out):
    pool=screen(Path(out))
    rows=[]
    market_count={}
    labels={}
    for c,n in LABELS.items():
        h=read(KOREA/(c+"_header.json.gz"))
        if (h["symbol"]!=c or h["entry"]!=n or "("+c+")" not in h["title"]
                   or h["origin"]["url"]!="https://www.upbit.com/service_center/notice?id="+str(n)):
            raise ValueError("notice identity")
        labels[c]=dict(id=n,url=h["origin"]["url"])
    for venue in HOSTS:
        catalog=read(KOREA/(venue+".json.gz"))
        if catalog["origin"]["url"]!=HOSTS[venue]+ALL[venue]:
            raise ValueError("catalog")
        market_count[venue]=len(catalog["rows"])
        for x in pool:
            rows.append(analyze(x,venue,"KRW-"+x["coin"] in catalog["rows"]))
    work=group(rows)
    first=[x for x in rows if x["state"]=="FIRST_IN_WINDOW"]
    media=coverage(out,first)
    export_csv(out/"korea_cases.csv",media)
    export_csv(out/"korea_clock.csv",rows)
    export_csv(out/"korea_scope.csv",work)
    return artifact(out,"korea",dict(groups=work,first=first,cases=media,headers=labels,catalog=market_count,
           note="First available KRW candle at or after the peak minute, not announcement, causality or fills."))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("out",type=Path)
    a=build(parser.parse_args().out)
    for r in a["first"]:
        print(r["coin"],r["event"],r["venue"],r["group"],r["minutes_to_first"])
