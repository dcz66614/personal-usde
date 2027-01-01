"""Offline delivery integrity and independent headline checks. Never downloads anything."""
import csv
import hashlib
from decimal import Decimal as D
from statistics import median
from .analyze import ROOT
from lab.public import DATA, DAY, read, VENUES


def require(test, message):
    if not test:
        raise ValueError(message)


def rows(name):
    with (ROOT / "evidence" / (name+".csv")).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def verify():
    files = set()
    for line in (ROOT / "evidence/manifest.sha256").read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ",1)
        p = (ROOT / name).resolve()
        require(p.is_relative_to(ROOT) and p not in files, "invalid manifest path")
        require(hashlib.sha256(p.read_bytes()).hexdigest()==digest, "hash mismatch "+name)
        files.add(p)
    require(len(files)>200 and (ROOT/"先看这里.html") in files, "short manifest")
    print("SHA-256 OK",len(files),"files")
    for tag, weeks, expected, observations, above in [("panel",12,75,19420,0),("wide",4,829,120701,91)]:
        folder = DATA / tag
        window = read(folder / "period.json")
        start, end = window["start"],window["end"]
        require(end-start==weeks*7*DAY,tag+" period")
        table = {(r["venue"],r["coin"]):r for r in rows(tag+"_weekly") if r["reason"]=="OK"}
        require(len(table)==expected,tag+" population")
        n = positive = beats = 0
        for v in VENUES:
            if tag == "wide":
                records = read(folder / (v+".json.gz"))
            else:
                records = [read(p) for p in folder.glob(v+"-*.json.gz") if "tiers" not in p.name]
            for r in records:
                key = v,r["coin"]
                if key not in table:
                    continue
                rates = r["rates"]
                require(len(set(t for t,_ in rates))==len(rates) and
                        all(start<=t<end for t,_ in rates), "invalid settlement")
                n += len(rates)
                for i in range(weeks):
                    a = start+i*7*DAY
                    total = sum(D(x) for t,x in rates if a<=t<a+7*DAY)*10000
                    require(total==D(table[key][f"W{i+1}_bp"]),"weekly total mismatch")
                    positive += total>0
                    beats += total>(31 if v=="Bybit" else 30)
        require(n==observations and beats==above,tag+" summary")
        print(tag,n,"observations",positive,"positive weekly totals",beats,"above fees")
    for days, count, wins in [(7,300,1),(28,75,22),(84,25,15)]:
        group = [x for x in rows("binance_hold") if int(x["days"])==days]
        require(len(group)==count and sum(D(x["net_bp"])>0 for x in group)==wins,"hold proxy")
        for x in group:
            s,p,y,f = [D(x[k]) for k in ("spot_entry","perp_entry","spot_exit","perp_exit")]
            estimate = (y-s+p-f)*10000/s+D(x["funding_bp"])-((s+y)*10+(p+f)*5)/s
            require(abs(estimate-D(x["net_bp"]))<D("1e-14"),"cashflow")
    tail = rows("tail_forward")
    require(len(tail)==46 and [sum(D(x["net_bp"])>t for x in tail) for t in [0,10,30]]==[27,26,12],
            "tail counts")
    dep = [r for r in rows("tail_depth") if int(r["target"])==200]
    require(len(dep)==62 and round(median(D(x["median_bp"]) for x in dep),2)==D("61.46"),"depth")
    core = rows("core_depth")
    require(len(core)==96 and all(int(x["n"])==24 for x in core),"incomplete tape")
    for name in ("scan","leaders"):
        x = read(ROOT / "evidence" / (name+".json"))
        require(x["paper_only"] and not x["live"] and not x["broker_submission"] and
                all(not r["orders_enabled"] and r["direction"]=="BLOCK" for r in x["rows"]),name)
    print("Price paths, 46 conditional cases, 24 rounds, 62 tail pairs and read-only flags OK")


if __name__ == "__main__":
    verify()
