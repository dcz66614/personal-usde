"""Cost, actual historical wait parameters and USD proxies on Monday share windows."""
from __future__ import annotations
from collections import Counter,defaultdict
from pathlib import Path
from .common import CAPTURE,DAY,END,read,day,timestamp,ann,accrue,metrics,export_csv,artifact
from .weekly import context,join,SPANS,WEEK,drawdown,span_return
from .holders import durations,price_map,COSTS,nav
from .collect_capital import FIELDS
from .collect_wwait import todo


def timeline(ctx,obs):
    table=durations(ctx)
    required=todo()
    root=CAPTURE/"wwait"
    if read(root/"plan.json")!=required:
        raise ValueError("anchor drift")
    for anchor in required:
        d=anchor["date"]
        item=read(root/(d+".json.gz"))
        if any(item[k]!=v for k,v in anchor.items()):
            raise ValueError("receipt")
        if (item["address"],item["call"])!=FIELDS["cooldown"]:
            raise ValueError("nonstandard view")
        n=item["seconds"]
        t=timestamp(d)
        if type(n)!=int or not 0<=n<=90*86400 or t in table:
            raise ValueError("inconsistent duration")
        table[t]=n
    result={t:table[t] for t in sorted(obs) if t>min(obs)}
    if len(result)!=146:
        raise ValueError("coverage")
    return result


def schedule(t,u,first,last,wait,precaution):
    if u<=t or type(wait)!=int or wait<0 or type(precaution)!=bool:
        raise ValueError("clock")
    if abs(first*1000-t)>90000 or abs(last*1000-u)>90000:
        raise ValueError("sample block mismatch")
    rounded=(wait+86399)//86400
    a=t-DAY if precaution else t
    b=u+DAY*(rounded+int(precaution))
    if precaution and (a>=first*1000 or b<=(last+wait)*1000):
        raise ValueError("retroactive pricing")
    return a,b


def markets(ctx):
    asset=price_map("USDE")
    usd=price_map("USDC")
    cross={t:v/usd[t] for t,v in asset.items() if t in usd}
    bn={int(r[0]):float(r[1]) for r in read(CAPTURE/"confirm/usde_daily.json.gz")["rows"]
        if float(r[5])>0 and float(r[1])>0}
    return {"bybit_usdt":asset,"bybit_usdc_cross":cross,
            "aggregate_proxy":ctx["peg"],"binance_usdt":bn}


def runs(ctx,obs,waits,views):
    clocked=[]
    gaps=[]
    calendar=sorted(obs)
    base=[]
    for w in SPANS:
        for i,(t,u) in enumerate(zip(calendar,calendar[w:])):
            if u-t!=w*WEEK or u not in waits:
                raise ValueError("broken clock")
            holder,_=span_return(obs[t],obs[u])
            wait=waits[u]
            trend=drawdown(ctx["prices"],t)
            for strict in (True,False):
                a,b=schedule(t,u,obs[t]["ts"],obs[u]["ts"],wait,strict)
                labels=dict(weeks=w,start=day(t),unstake=day(u),buy=day(a),cash=day(b),
                         wait_days=wait/86400,precaution=strict,offset=i%w,
                         pressure=trend<=-.20+1e-12,btc_start_draw=trend,share=holder)
                if b>END:
                    for market in views:
                        gaps.append(dict(**labels,view=market,reason="AFTER_WINDOW"))
                    continue
                proxy=accrue(ctx["rates"],a,b)
                for market,px in views.items():
                    if a not in px or b not in px or min(px[a],px[b])<=0:
                        gaps.append(dict(**labels,view=market,reason="NO_PRICE"))
                        continue
                    for label,capital,slip,fixed in COSTS:
                        if label=="at_par" or market!="bybit_usdt" and label not in ("no_cost","cash_5000"):
                            continue
                        r=nav(1+holder,px[a],px[b],1+proxy,capital,slip,fixed)
                        eq=dict(**labels,view=market,case=label,capital=capital,rate_each=slip,
                              flat_usd=fixed,entry=px[a],sale=px[b],bill=proxy,days=(b-a)/DAY,
                              bp=1e4*r["delta"],net_cagr=ann(1+r["net"],(b-a)/DAY),**r)
                        clocked.append(eq)
                        if strict and label=="cash_5000" and market=="bybit_usdt":
                            base.append(eq)
    return clocked,gaps,base


def aggregate(rows):
    sets=defaultdict(list)
    for r in rows:
        for scope in ("all","draw20" if r["pressure"] else "other",r["start"][:4]):
            key=(r["weeks"],r["view"],r["case"],r["precaution"],scope)
            sets[key].append(r)
    result=[]
    for (w,m,case,strict,scope),items in sorted(sets.items()):
        e=metrics(q["bp"] for q in items)
        result.append(dict(weeks=w,view=m,case=case,precaution=strict,scope=scope,n=len(items),
                  below=sum(q["bp"]<0 for q in items),below_zero=sum(q["net"]<0 for q in items),
                  over_13=sum(q["net_cagr"]>=.13 for q in items),
                  median_bp=e["median"],worst_bp=e["low"],best_bp=e["high"],
                  worst_from=min(items,key=lambda r:r["bp"])["start"],
                  days_median=metrics(q["days"] for q in items)["median"]))
    return result


def build(out):
    ctx=context()
    obs=join(ctx)
    waits=timeline(ctx,obs)
    observations=[dict(unstake=day(t),block=obs[t]["block"],timestamp=obs[t]["ts"],seconds=n,
                       weeks_since_start=(t-min(obs))//WEEK) for t,n in waits.items()]
    raw,miss,base=runs(ctx,obs,waits,markets(ctx))
    brief=aggregate(raw)
    for k,rows in (("anchors",observations),("costs",raw),("gaps",miss),("summary",brief),("base",base)):
        export_csv(out/("wwait_"+k+".csv"),rows)
    switches=[]
    prev=None
    for x in observations:
        if prev!=x["seconds"]:
            switches.append(x)
        prev=x["seconds"]
    focus=[r for r in brief if r["scope"] in ("all","draw20") and r["case"]=="cash_5000"]
    return artifact(out,"wwait",dict(anchors=len(waits),states=dict(Counter(x["seconds"] for x in observations)),
              changes_between_samples=switches,observations=len(raw),missing_valuation=len(miss),focus=focus,
              note="Overlapping holds. Actual historical unstake settings, not user-specific redemption evidence."))


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    x=build(p.parse_args().out)
    print(x["anchors"],x["states"],x["observations"],x["missing_valuation"])
