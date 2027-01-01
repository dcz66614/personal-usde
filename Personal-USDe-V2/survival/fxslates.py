"""Conditional FX audit of the public order-book exits, no dollar peg guarantee."""
import csv
from .slates import RESOLUTION, LAG
from .common import read, CAPTURE, export_csv, artifact, metrics, timestamp, day
from .collect_fxslates import terms, file
from .collect_sync import ms


def base_for_quote(levels,quote):
    """Return base quantity when quote is consumed at successive spot levels."""
    if quote<=0:
        raise ValueError("amount")
    total=0.
    left=quote
    for p,q in levels:
        part=min(left,p*q)
        total+=part/p
        left-=part
        if left<=1e-10*quote:
            return total
    return None


def convert(x,opening,closing,fee=.001,slip=.0005):
    if not 0<=fee<=.01 or not 0<=slip<=.01:
        raise ValueError("conversion assumptions")
    if not opening or not closing:
        return dict(state="FX_UNVERIFIED")
    debit=x["cost"]/((1-fee)*(1-slip))
    credit=(x["cost"]+x["net"])/(1+slip)
    paid=base_for_quote(opening,debit)
    received=base_for_quote(closing,credit)
    if paid is None or received is None:
        return dict(state="FX_CAPACITY")
    gained=(1-fee)*received
    spot_fx=debit/paid
    return dict(state="PRICED",debit_usdc=paid,received_usdc=gained,
                before_fee_entry_bid=spot_fx,before_fee_exit_ask=credit/received,
                corrected_edge=((x["entry_gross"]/1e4+1)*spot_fx-1)*1e4,
                net_usdc=gained-paid,fx_delta=gained-paid-x["net"],
                down_50bp=gained*.995-paid,down_200bp=gained*.98-paid)


def levels(batch,t,bid):
    if not batch or batch.get("missing"):
        return None
    j,r=divmod(t-batch["start"],RESOLUTION)
    if r or not 0<=j<len(batch["rows"]):
        raise ValueError("clock mismatch")
    b=batch["rows"][j]
    if b[0]!="OK" or not 0<=t-min(b[1],b[2] or b[1])<=5000:
        return None
    return b[4] if bid else b[5]


def summarize(rows,label,group):
    allcases=[x for x in rows if x["case"]==label and x["group"]==group]
    good=[r for r in allcases if r["state"]=="PRICED"]
    def total(key):
        return sum(r[key] for r in good) if good else None
    return dict(case=label,group=group,complete_pairs=len(allcases),verified=len(good),
                costs=total("debit_usdc"),proxy=total("net"),revised=total("net_usdc"),
                change=total("fx_delta"),positive=sum(x["net_usdc"]>0 for x in good),
                adjusted_above=sum(x["corrected_edge"]>=65 for x in good),
                down_50bp=total("down_50bp"),down_200bp=total("down_200bp"))


def build(out):
    cache={}
    inventory=[]
    for item in terms():
        fx=read(file(CAPTURE/"fxslates",item))
        if fx["plan"]!=item:
            raise ValueError("wrong FX date")
        cache[item["day"]]=fx
        inventory.append(dict(day=item["day"],status=fx.get("missing","OK"),source=fx["source"],
                              bytes=fx.get("nbytes"),sha256=fx.get("sha256")))
    rows=[]
    with (out/"slates_trades.csv").open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            start=ms(row["entered"])
            end=ms(row["closed"])
            inputs={k:float(row[k]) for k in ("cost","net","entry_gross")}
            p=convert(inputs,levels(cache[day(start)],start,True),levels(cache[day(end)],end,False))
            rows.append(dict(**{k:row[k] for k in ("coin","face","case","group","entered","closed")},**inputs,**p))
    stats=[summarize(rows,k,g) for k in sorted({"base"}|{r["case"] for r in rows}) for g in ("case","calendar")]
    export_csv(out/"fxslates_trades.csv",rows,keys=None if rows else ["coin"])
    export_csv(out/"fxslates_summary.csv",stats)
    return artifact(out,"fxslates",dict(archives=inventory,stats=stats,
            note="Conditional on completed original paths. The USD price of USDC remains an independent risk."))


if __name__=="__main__":
    from pathlib import Path
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    build(p.parse_args().out)
