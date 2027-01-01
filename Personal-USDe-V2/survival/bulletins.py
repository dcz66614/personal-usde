"""After-the-fact bulletin audit. Publication dates do not turn a partial feed into PIT coverage."""
import argparse
from collections import Counter
from pathlib import Path
from .common import START,END,DAY,timestamp,day,utc,CAPTURE,ROOT,read,rates,artifact,export_csv
from .rotation import load,signals,Scenario,POLICIES,run,N
from .collect_history import products


def blocks(news,wait):
    if not isinstance(wait,int) or wait<1:
        raise ValueError("at least next midnight")
    series=[set() for _ in range(N)]
    for x in news:
        if x["focus"] not in x["symbols"] or "binance.com/" not in x["url"]:
            raise ValueError("unverified entry")
        start=timestamp(x["published"][:10])+wait*DAY
        for i in range(max(0,(start-START)//DAY),N):
            series[i].update(x["symbols"])
    return series


def investigated(record,news):
    observed=Counter()
    for r in record["portfolio"]+record["sensitivity"]:
        if r["status"] in ("ENTRY_UNVERIFIED","OPEN_POSITION_DATA_GAP"):
            observed[r["failed"]["coin"],r["failed"]["date"]]+=1
    lookup={x["focus"]:x for x in news}
    rows=[]
    for (c,date),count in sorted(observed.items()):
        d=timestamp(date)
        p=lookup.get(c)
        details={}
        for key in ("spot","trade","fund","mark"):
            x=read(CAPTURE/f"binance/{key}/{c}USDT.json.gz")["rows"]
            z=[r for r in x if d<=r[0]<d+DAY]
            details[key+"_rows"]=len(z)
            if not z:
                continue
            if key=="spot":
                details["spot_volume_usdt"]=float(z[0][5])
            if key=="trade":
                details["has_futures_range"]=float(z[0][2])>float(z[0][3])
            if key=="fund":
                details["fund_times"]=[utc(y[0]) for y in z]
        if p:
            details.update(reference=p["ref"],effective=p["one_leg_utc"],affected=p["leg"],
                           publication=p["published"],notice_days=(d-timestamp(p["published"][:10]))/DAY,
                           gap_vs_effective_days=(d-timestamp(p["one_leg_utc"]))/DAY)
        rows.append(dict(coin=c,first_incomplete=date,simulations=count,**details))
    return rows


def build(out):
    news=read(ROOT/"v2evidence/binance_bulletins.json")
    prior=read(out/"binance_linear.json")
    events=investigated(prior,news)
    market,meta=load("Binance","linear")
    daily=signals(market)
    quotes=rates()
    focus=set(products(read(CAPTURE/"pulse"/"spec.json.gz"))[0])
    histories=[]
    exits=[]
    cfg=Scenario(venue="Binance",fee_future=.0005)
    # Research only: terminal membership here is intentionally a look-ahead control.
    survivors=set(x["coin"] for x in meta if x["end_status"]=="TRADING")
    endcut=set(market)-survivors
    studies=[("publication_plus_2",blocks(news,2)),("publication_plus_5",blocks(news,5)),
             ("biased_current_only",[endcut]*N)]
    for mode,filter_ in studies:
        for policy in POLICIES:
            stats,ledger,_=run(market,daily,quotes,cfg,policy,focus,exclusions=filter_)
            histories.append(dict(filter_mode=mode,forced=sum(x["exit_reason"]=="notice" for x in ledger),**stats))
            exits.extend(dict(filter_mode=mode,policy=policy.label,**x) for x in ledger if x["exit_reason"]=="notice")
    export_csv(out/"bulletin_incidents.csv",events)
    export_csv(out/"bulletin_policies.csv",histories)
    export_csv(out/"bulletin_exits.csv",exits,keys=list(exits[0]) if exits else ["filter_mode","policy"])
    return artifact(out,"bulletins",dict(coverage=events,matched_rules=len(news),
        labels=len({s for x in news for s in x["symbols"]}),survivors=len(survivors),
        never_used_in_control=len(endcut),end_status=dict(Counter(x["end_status"] for x in meta)),
        scenarios=histories))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    a=build(p.parse_args().out)
    print(a["matched_rules"],a["labels"],a["end_status"])
    for r in a["scenarios"]:
        if r["filter_mode"]=="publication_plus_2":
            print(r["policy"],r["forced"],r["status"],r["failed"]["coin"] if r["failed"] else round(r["cagr"]*100,3))
