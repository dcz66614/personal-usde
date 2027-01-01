"""Offline acceptance of the common data contract. Does not declare missing samples healthy."""
from collections import Counter
import argparse
import hashlib
import json
from pathlib import Path
import re
from lab.public import read, save, utc
from .collect_history import CAPTURE, START, END, HOUR, DAY, products


def require(condition,message):
    if not condition:
        raise ValueError(message)


def receipt(m):
    require(m["url"].startswith("https://") and re.fullmatch("[a-f0-9]{64}",m["sha256"])
            and m["start"]<=m["end"],"invalid source receipt")


def verify(prefix=False):
    spec=read(CAPTURE/"pulse"/"spec.json.gz")
    focus,rest=products(spec)
    require(len(focus)>1 and not set(focus).intersection(rest),"asset partition")
    results=dict(core=len(focus),wide=len(rest),inverse=len(spec["inverse"]),series={})
    for c in ("BTC","ETH"):
        for cat,kind in [("linear","fund"),("linear","mark"),("linear","trade"),("spot","trade"),
                         ("inverse","fund"),("inverse","mark"),("inverse","trade")]:
            k=f"{c}-{cat}-{kind}"
            a=read(CAPTURE/"core"/(k+".json.gz"))
            require(a["coin"]==c and a["category"]==cat and a["kind"]==kind,k)
            rows=a["rows"]
            for m in a["sources"]:
                receipt(m)
            step=HOUR*8 if kind=="fund" else HOUR
            require([x[0] for x in rows]==list(range(START,END,step)),k+" gap")
            results["series"][k]=len(rows)
    for cat in ("linear","inverse"):
        data=read(CAPTURE/"tiers"/f"{cat}.json.gz")
        for m in data["sources"]:
            receipt(m)
        results[cat+"_tiers"]=len(data["rows"])
        names=spec["inverse"] if cat=="inverse" else spec["linear"]["pairs"]
        results[cat+"_missing"]=sorted(c for c in names if c+("USD" if cat=="inverse" else "USDT") not in data["rows"])
    q=read(CAPTURE/"quarters"/"BTCUSD_240329-trade.json.gz")
    require(q["missing"]==0 and len(q["sources"])==6,"BTC Q1 archive")
    for m in q["sources"]:
        receipt(m)
    settled=read(CAPTURE/"quarters"/"BTC-settle.json.gz")
    # The history API labels calendar dates at midnight. Contract expiry itself is 08:00 UTC.
    require(q["end"]%DAY==8*HOUR and str(q["end"]-8*HOUR) in settled["rows"],"settlement day")
    results["settlement_example"]={"label":utc(q["end"]-8*HOUR),"expiry":utc(q["end"]),
                                   "delivery":settled["rows"][str(q["end"]-8*HOUR)]}
    for key in ["t_bill","gs3m","supply","peg","apy","protocol"]:
        d=read(CAPTURE/"macro"/f"{key}.json.gz")
        require(bool(d["rows"]),"missing macro "+key)
        for m in d.get("sources",[d.get("meta")]):
            receipt(m)
        results[key]=len(d["rows"])
    for key in ("2024-03-01","2025-01-01"):
        d=read(CAPTURE/"chain"/(key+".json.gz"))
        require(d["date"]==key and abs(d["timestamp"]-d["target"])<=90 and int(d["rate"])>0,"wrong chain day")
        receipt(d["meta"]["rate"])
        receipt(d["meta"]["anchor"])
        results[key]=d["rate"]
    for key in ("linear","spot","inverse"):
        x=read(CAPTURE/"pulse"/"sample000.json.gz")
        receipt(x["meta"][key])
        require(x[key]["BTC"][0] and x[key]["BTC"][2],"no BTC top")
    results["first_pulse"]=utc(x["read_ms"])
    results["atlas_observed"]=len(list((CAPTURE/"atlas").glob("*.gz")))
    results["atlas_gaps"]=[item["key"] for g in (CAPTURE/"atlas").glob("gaps*") for item in read(g)]
    results["binance_status"]=dict(Counter(x["current"] for x in read(CAPTURE/"binance"/"universe.json.gz").values()))
    if not prefix:
        bars=sorted((CAPTURE/"pulse").glob("sample*.gz"))
        results["pulse_count"]=len(bars)
        results["pulse_errors"]=[p.name for p in bars if "error" in read(p)]
        results["last_pulse"]=utc(read(bars[-1])["read_ms"])
        require(len(bars)==320,"finite intraday panel incomplete")
        results["chain_count"]=len(list((CAPTURE/"chain").glob("*.gz")))
        for folder in ("core","wide","oi","quarters","binance/fund","binance/spot","binance/mark","binance/trade"):
            results[folder]=dict(files=len(list((CAPTURE/folder).glob("*.gz"))))
    return results


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--prefix",action="store_true")
    cli.add_argument("--save",type=Path)
    a=cli.parse_args()
    r=verify(a.prefix)
    if a.save:
        save(a.save,r)
    print(json.dumps(r,ensure_ascii=False))
