"""Match DEX and CEX funding on the same completed calendar days. No cross-venue fills assumed."""
from pathlib import Path
import argparse
from collections import Counter,defaultdict
from .common import (CAPTURE,START,END,DAY,HOUR,read,day,utc,timestamp,avg,corr,metrics,
                     export_csv,artifact,num)
from .macro import daily_fund,fund_series

DATES=(("2024",START,timestamp("2025-01-01")),
       ("2025",timestamp("2025-01-01"),timestamp("2026-01-01")),
       ("2026",timestamp("2026-01-01"),END),("all",START,END))


def strict_hours(data):
    # Preserve raw catch-up settlements. The entire calendar date is ineligible
    # when records bunch in a single hour, even if a UTC day contains 24 rows.
    return daily_fund(data,24)


def gross(daily):
    a=list(daily)
    return dict(days=len(a),apr=avg(a)*365 if a else None,
                negative=sum(x<0 for x in a),positive=sum(x>0 for x in a),
                worst_day=min(a,default=None),best_day=max(a,default=None))


def series():
    data={}
    inventory=[]
    dates=[]
    for p in sorted((CAPTURE/"dex").glob("*.json.gz")):
        v,c=p.name.split(".")[0].split("-",1)
        raw=fund_series(c,venue=v)
        rows=strict_hours(raw)
        data[c,v]=rows
        hours={t//HOUR for t,_ in raw}
        bunched=[dict(hour=utc(k*HOUR),events=v)
                 for k,v in Counter(t//HOUR for t,_ in raw).items() if v>1]
        holes=sorted(set(range(min(hours),max(hours)+1))-hours)
        inventory.append(dict(coin=c,venue=v,events=len(raw),complete_days=len(rows),
                 first=utc(raw[0][0]),last=utc(raw[-1][0]),missing_interior_hours=len(holes),
                 first_holes=[utc(t*HOUR) for t in holes[:6]],bunched=bunched))
        for y,a,b in DATES:
            r=gross(rate for t,rate in rows.items() if a<=t<b)
            dates.append(dict(coin=c,venue=v,year=y,**r))
    return inventory,dates,data


def common(data):
    aligned=[]
    annual=[]
    for c in ("BTC","ETH","SOL"):
        x={v:daily_fund(fund_series(c,venue=v)) for v in ("Bybit","Binance")}
        x.update(Hyperliquid=data[c,"hl"],dYdX=data[c,"dy"])
        shared=sorted(set.intersection(*(set(d) for d in x.values())))
        for t in shared:
            aligned.append(dict(asset=c,date=day(t),**{k:d[t] for k,d in x.items()}))
        for y,a,b in DATES:
            active=[t for t in shared if a<=t<b]
            source=[x["Binance"][t] for t in active]
            for k,d in x.items():
                series=[d[t] for t in active]
                annual.append(dict(coin=c,period=y,venue=k,possible=(b-a)//DAY,
                    corr_bn=corr(source,series),opposite_bn=sum(u*v<0 for u,v in zip(source,series)),
                    **gross(series)))
    return aligned,annual


def boros(out):
    rows=[]
    seen=set()
    for p in sorted((CAPTURE/"boros").glob("rates_*.json.gz")):
        page=read(p)
        snap=int(page["rows"]["syncStatus"]["timestamp"])*1000
        for m in page["rows"]["results"]:
            i=m["marketId"]
            if i in seen:
                raise ValueError("repeated Boros market")
            seen.add(i)
            im=m["imData"]
            data=m["data"]
            md=m["metadata"]
            days=(im["maturity"]*1000-snap)/DAY
            symbol=im["symbol"]
            if days<=0:
                continue
            bid=num(data.get("bestBid"))
            ask=num(data.get("bestAsk"))
            # Short a rate at its bid; no assumed available depth. No fee or basis guarantee.
            covered=bool(md.get("isUiWhitelisted") and not md.get("isSpreadMarket")
                         and md["underlyingSymbol"] in ("BTC","ETH","HYPE")
                         and bid is not None and ask is not None and bid<=ask)
            rows.append(dict(id=i,symbol=symbol,platform=m["platform"]["name"],token_id=m["tokenId"],
                        time=utc(snap),days=days,base=md["underlyingSymbol"],spread=md.get("isSpreadMarket"),
                        funding_ref=md["fundingRateSymbol"],period=m["extConfig"]["paymentPeriod"],
                        mark_apr=data.get("markApr"),bid=bid,ask=ask,flag=covered,
                        display_volume=data.get("volume24h"),display_oi=data.get("notionalOI"),
                        simple_fixed_leg=bid*days/365 if covered else None))
    eligible=[r for r in rows if r["flag"]]
    export_csv(out/"funding_swap_quotes.csv",rows)
    return dict(total_markets=len(seen),unexpired=len(rows),crypto_risk_only=len(eligible),
                platforms=len(set(x["platform"] for x in eligible)),short_bid=metrics(x["bid"] for x in eligible),
                single_leg=[x for x in eligible if x["base"]=="BTC"])


def build(out):
    inventory,years,data=series()
    aligned,comparison=common(data)
    export_csv(out/"dex_inputs.csv",inventory)
    export_csv(out/"dex_assets.csv",years)
    export_csv(out/"funding_common_days.csv",aligned)
    export_csv(out/"funding_common_years.csv",comparison)
    wide=[]
    for y,a,b in DATES:
        sub=[v["apr"] for v in years if v["year"]==y and v["venue"]=="hl" and v["coin"] not in ("BTC","ETH")
             and v["days"]>=.75*(b-a)/DAY]
        wide.append(dict(year=y,hl_other=metrics(sub),above13=sum(x>.13 for x in sub)))
    return artifact(out,"onchain",dict(inventory=inventory,annual=comparison,smaller=wide,boros=boros(out)))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    result=build(cli.parse_args().out)
    for x in result["annual"]:
        if x["coin"]=="BTC":
            print(x["period"],x["venue"],x["days"],round(100*x["apr"],2))
    print([(x["year"],x["above13"],x["hl_other"]["n"]) for x in result["smaller"]])
    print(result["boros"]["short_bid"],result["boros"]["platforms"])
