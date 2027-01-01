"""Last-hour exit microstructure. Entry is held constant across each pair of exit paths."""
import csv
import argparse
from pathlib import Path
from .common import CAPTURE,DAY,HOUR,read,utc,metrics,export_csv,artifact
from .quarter import audit_expiry

MINUTE=60000
SLIP=.0005
SF=.001
FF=.0005
PAD=.003


def observation(symbol):
    q=read(CAPTURE/"settle"/(symbol+".json.gz"))
    c=q["coin"]
    e=q["expiry"]
    key=CAPTURE/"quarters"
    px=read(key/(c+"-settle.json.gz"))["rows"].get(str(e-8*HOUR))
    loaded=[]
    for k in ("trade","mark"):
        d=read(CAPTURE/"expiry"/(symbol+"-"+k+".json.gz"))
        if d["expiry"]!=e or d["name"]!=symbol or d["kind"]!=k:
            raise ValueError("incorrect contract")
        a=d["rows"]
        if [r[0] for r in a]!=list(range(e-HOUR,e,MINUTE)):
            raise ValueError("missing preclose minute")
        loaded.append({r[0]-e:tuple(map(float,r[1:])) for r in a})
    f,m=loaded
    spot={r[0]-e:tuple(map(float,r[1:])) for r in q["spot"]}
    report=audit_expiry(q,px,m[-MINUTE][3])
    return c,e,f,m,spot,report


def quote(f,m,s,when,unit,face):
    a,b,q=f[when],m[when],s[when]
    v=a[4]*unit
    spot=q[4]
    observed=min(v,spot)
    return dict(minutes=when//MINUTE,
        spread_bp=10000*(a[0]/q[0]-1),mark_gap_bp=10000*(b[0]/q[0]-1),
        futures_usd=v,spot_usdt=spot,active=v>0 and spot>0,face=face,
        enough=observed>=face,at_most_10pct=observed>=10*face,
        sale=q[0]*(1-SLIP),repurchase=a[0]*(1+SLIP))


def guarded(f,s,unit,face,tolerance=.0005):
    """Wait until three completed minute bars support a paired close on the next minute.
    An unfavourable future result cannot be used to skip the selected attempt.
    """
    for minute in range(-57,-2):
        past=[k*MINUTE for k in range(minute-3,minute)]
        if not all(f[k][4]*unit>=10*face and s[k][4]>=10*face for k in past):
            continue
        if all(abs(f[k][3]/s[k][3]-1)<=tolerance for k in past):
            return minute
    return None


def alternatives(row,report,f,m,s,c):
    """Same filled hedge. USD face, directional pad and spot fee; alternative proceeds only."""
    face=float(row["face"])
    unit=100 if c=="BTC" else 10
    base=float(row["coin0"])*(1-SF)/(1+PAD+FF)
    current=float(row["proceeds"])
    capital=float(row["capital"])
    choices=[]
    selected=guarded(f,s,unit,face)
    for signal in (-60,-30,-15,-5,-1,0,5,60,"guarded"):
        when=selected if signal=="guarded" else signal
        if when is None:
            when=5
        if when<0:
            price=quote(f,m,s,when*MINUTE,unit,face)
            sale,cost=price["sale"],price["repurchase"]
            available=price["enough"]
            small=price["at_most_10pct"]
        else:
            sale=s[when*MINUTE][0]*(1-SLIP)
            cost=report["settlement"]
            available=s[when*MINUTE][4]>=face
            small=s[when*MINUTE][4]>=face*10
        value=(face/cost*(1-FF)+base*PAD)*sale*(1-SF)
        if signal==5 and abs(value-current)>1e-5:
            raise ValueError("baseline mismatch")
        choices.append(dict(contract=row["contract"],mode=str(signal),minutes=when,
                exit_kind="paired" if when<0 else "delivery",face=face,enough=available,
                at_most_10pct=small,delivery_source=report["source"],
                close_value=value if available else None,
                pnl=(value-float(row["cost"])) if available else None,
                difference_bp=(value-current)/capital*10000 if available else None,
                gross_ratio=sale/cost,baseline=current))
    return choices


def build(out):
    with (out/"ladder_ledger.csv").open(encoding="utf-8-sig") as fp:
        selected={r["contract"]:r for r in csv.DictReader(fp) if r["label"]=="weekly"}
    sample=[]
    variation=[]
    comparison=[]
    for p in sorted((CAPTURE/"settle").glob("*.json.gz")):
        sym=p.name.split(".")[0]
        c,e,f,m,s,d=observation(sym)
        lot=100 if c=="BTC" else 10
        if sym in selected:
            comparison.extend(alternatives(selected[sym],d,f,m,s,c))
        for n in range(-60,0):
            a=quote(f,m,s,n*MINUTE,lot,4500)
            sample.append(dict(contract=sym,at=utc(e+n*MINUTE),**a))
        for n in (0,1,5,15,30,60):
            spot=s[n*MINUTE]
            variation.append(dict(contract=sym,minute=n,price=spot[0],volume=spot[4],
                         liquid=spot[4]>=4500*10,source=d["source"],
                         slippage_before_fees_bp=10000*(spot[0]/d["settlement"]-1)))
    stats=[]
    for n in (-60,-30,-15,-5,-1):
        q=[a for a in sample if a["minutes"]==n]
        stats.append(dict(minute=n,n=len(q),active=sum(a["active"] for a in q),
                  enough=sum(a["enough"] for a in q),at_most_10pct=sum(a["at_most_10pct"] for a in q),
                  spread=metrics(a["spread_bp"] for a in q if a["active"]),
                  abs_gap=metrics(abs(a["spread_bp"]) for a in q if a["active"])))
    after=[]
    for n in (0,1,5,15,30,60):
        q=[r for r in variation if r["minute"]==n]
        after.append(dict(minute=n,n=len(q),liquid=sum(a["liquid"] for a in q),
                         gaps=metrics(a["slippage_before_fees_bp"] for a in q),
                         absolute=metrics(abs(a["slippage_before_fees_bp"]) for a in q)))
    trials=[]
    for mode in ("-60","-30","-15","-5","-1","0","5","60","guarded"):
        part=[r for r in comparison if r["mode"]==mode]
        trials.append(dict(mode=mode,n=len(part),observed=sum(r["enough"] for r in part),
                      tenpct=sum(r["at_most_10pct"] for r in part),
                      would_preclose=sum(r["exit_kind"]=="paired" for r in part),
                      delta_bp=metrics(r["difference_bp"] for r in part)))
    export_csv(out/"delivery_last_hour.csv",sample)
    export_csv(out/"delivery_spot_after.csv",variation)
    export_csv(out/"delivery_same_trades.csv",comparison)
    return artifact(out,"expiry",dict(before=stats,after=after,weekly_alternates=trials))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out",type=Path)
    result=build(cli.parse_args().out)
    for r in result["before"]+result["after"]:
        print(r["minute"],r["n"],r.get("at_most_10pct",r.get("liquid")),
              round(r.get("abs_gap",r.get("absolute"))["p95"],2))
    for r in result["weekly_alternates"]:
        print(r["mode"],r["n"],r["observed"],r["tenpct"],r["would_preclose"],r["delta_bp"]["median"])
