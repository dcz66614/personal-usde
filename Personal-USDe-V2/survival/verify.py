"""Portable offline release checks. No program from the archive is imported by this file."""
from __future__ import annotations

import csv
import hashlib
import json
import math
from datetime import date
from pathlib import Path, PurePosixPath
import re
import sys

ROOT=Path(__file__).resolve().parents[1]
INDEX="V2-校验清单.sha256"
DATA={"data","evidence","lab","research","tests","Muse-USDe","survival","v2data","v2evidence","v2results","v2tests"}
FOLDERS=DATA
LOCAL=re.compile(r"\[[^]\n]+\]\(([^)\n]*)\)")


def require(condition,msg):
    if not condition:
        raise ValueError(msg)


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle,"sha256").hexdigest()


def entries(lines):
    records={}
    seen=set()
    for line in lines:
        m=re.fullmatch(r"([a-f0-9]{64})  ([^\\:\x00-\x1f]+)",line)
        require(m,"manifest line syntax")
        sha,name=m.groups()
        p=PurePosixPath(name)
        require(p.parts and not p.is_absolute() and p.as_posix()==name and
                not set(p.parts)&{"..",".git","output","__pycache__"} and
                all(part.rstrip(" .")==part for part in p.parts) and
                (len(p.parts)==1 or p.parts[0] in FOLDERS),"manifest path "+name)
        require(name!=INDEX and name.casefold() not in seen,"duplicate or recursive entry "+name)
        seen.add(name.casefold())
        records[name]=sha
    require(records,"empty manifest")
    return records


def verify_files(root):
    records=entries((root/INDEX).read_text("utf-8").splitlines())
    require({"V2-先看这里.html","V2-研究报告.md","V2-研究简报.pdf","V2-轮动复核.pdf","V2-资料索引.md",
             "V2-使用说明.md","V2-启动.cmd","survival/verify.py","Muse-USDe/SHA256SUMS.json",
             "v2evidence/acceptance.md","README.md"}<=records.keys(),"missing top-level files")
    seen=set()
    changed=[]
    for path in root.iterdir():
        if path.name in FOLDERS:
            require(path.is_dir() and not path.is_symlink(),"folder "+path.name)
            for item in path.rglob("*"):
                require(not item.is_symlink(),"symlink "+str(item.name))
                if item.is_file() and "__pycache__" not in item.relative_to(root).parts:
                    seen.add(item.relative_to(root).as_posix())
        elif path.is_file() and (path.name in records or path.name.startswith("V2-") and path.name!=INDEX):
            require(not path.is_symlink(),"symlink "+path.name)
            seen.add(path.name)
    missing=sorted(set(records)-seen)
    unknown=sorted(seen-set(records))
    require(not missing and not unknown,"absent=%s extra=%s"%(missing[:10],unknown[:10]))
    for name,sha in records.items():
        if digest(root/name)!=sha:
            changed.append(name)
    require(not changed,"SHA-256 mismatch "+repr(changed[:10]))
    packed=json.loads((root/"Muse-USDe/SHA256SUMS.json").read_text("utf-8"))
    muse={name.removeprefix("Muse-USDe/"):sha for name,sha in records.items()
          if name.startswith("Muse-USDe/") and name!="Muse-USDe/SHA256SUMS.json"}
    require(muse==packed,"Muse manifest mismatch")
    print("SHA-256 OK",len(records),"files including",len(muse)+1,"Muse files")
    return records


def links(root,names):
    hits=set()
    for filename in ["V2-研究报告.md","V2-使用说明.md","V2-资料索引.md"]:
        for ref in LOCAL.findall((root/filename).read_text("utf-8")):
            if ref.startswith(("https://","#")):
                continue
            local=ref.split("#",1)[0]
            require(local in names or local==INDEX,"broken reference "+filename+" -> "+local)
            hits.add(local)
    require(len(hits)>45,"too few local references")
    return len(hits)


def rows(base,name):
    with (base/(name+".csv")).open(encoding="utf-8-sig",newline="") as handle:
        yield from csv.DictReader(handle)


def equal(x,y,label,tol=2e-9):
    require(math.isclose(float(x),float(y),rel_tol=tol,abs_tol=tol),label)


def findings(base):
    months=list(rows(base,"realized_months"))
    prior="2024-03-01"
    high=[]
    weak=[]
    for r in months:
        begin=date.fromisoformat(r["start"])
        end=date.fromisoformat(r["end_exclusive"])
        require(r["start"]==prior and end.day==1 and
                (end.year-begin.year)*12+end.month-begin.month==1,"month gap")
        prior=r["end_exclusive"]
        require((end-begin).days==float(r["days"]),"calendar days")
        if float(r["holder_apy"])>=.13:
            high.append(r["start"][:7])
        if float(r["coin_return"])<float(r["bill"]):
            weak.append(r["start"][:7])
    require(len(months)==33 and prior=="2026-12-01" and
            high==["2024-"+m for m in ("03","04","05","06","11","12")] and
            weak==["2026-02","2026-03"],"monthly counts")
    costs=[]
    for r in rows(base,"holder_cost_windows"):
        if (r["months"],r["market"],r["delayed"],r["scenario"])!=("1","usdt_open","True","cash_5000"):
            continue
        shares=4997.5*.9987/float(r["entry"])
        proceeds=shares*(1+float(r["coin_return"]))*float(r["exit_quote"])*.9987-2.5
        spread=proceeds/5000-1-float(r["benchmark"])
        equal(spread,r["delta"],"holder flow")
        costs.append(spread)
    require(len(costs)==31 and sum(s<0 for s in costs)==25,"cash costs")
    pairs=list(rows(base,"atlas_pairs"))
    require(len({(r["venue"],r["code"]) for r in pairs})==2732==len(pairs)
            and len({r["code"] for r in pairs})==582 and len({r["venue"] for r in pairs})==10
            and sum(bool(r["spot_ask"] and r["perp_bid"]) for r in pairs)==2730,"catalog")
    eligible=[r for r in rows(base,"needle_days") if r["group"]=="hit" and r["accepted"]=="True"]
    require(len(eligible)==173 and sum(r["sized"]=="True" for r in eligible)==77,"needles")
    days=[r for r in rows(base,"collateral_path_days") if
          (r["source"],r["cap_minutes"],r["coverage"],float(r["margin"]))==("index","0","1",1.)]
    require(len({(r["day"],r["symbol"]) for r in days})==len(days)==77,"path sample")
    for h,target in [(0,(77,0,0)),(.8,(3,1,73)),(1.,(0,1,76))]:
        forced=sum(float(r["floor"])>=h for r in days)
        survived=sum(float(r["ceiling"])<h for r in days)
        require((forced,len(days)-forced-survived,survived)==target,"path bounds")
    tape=[r for r in rows(base,"unwind_seconds_timing") if
          r["symbol"]=="TUTUSDT" and r["time"].startswith("2026-08-09T07:10:")
          and float(r["margin"])==1.55 and r["width"]=="5" and r["delay"]=="60"]
    require(len(tape)==1 and round(float(tape[0]["delay_impact"])*100,2)==-16.25,"TUT")
    for r in rows(base,"capital_grid"):
        p=max(0.,(float(r["mark"])*1.115-.99)/.97)
        equal(p,r["posted_ratio"],"posted ratio")
        equal(.9*float(r["capital"])/(1+p+.00155),r["bound_face"],"capital")
    result=[r for r in rows(base,"m15_summary") if r["policy"]=="safe28" and
            r["setting"]=="rise30_15m_margin1.55_slip5_idle"]
    require(len(result)==1 and result[0]["state"]=="COMPLETE","rotation scenario")
    r=result[0]
    total=5000+sum(float(r[k]) for k in ("interest","basis","funding"))-float(r["fees"])
    equal(total,r["total"],"cash conservation")
    equal((total/5000)**(365/(date.fromisoformat(r["last"])-date.fromisoformat(r["first"])).days)-1,
          r["cagr"],"CAGR")
    require(r["roundtrips"]=="10" and round(float(r["cagr"])*100,2)==4.87,"rotation counts")
    ledger=list(rows(base,"reprice_ledger"))
    require(len(ledger)==10 and len({x["entry"] for x in ledger})==10,"trade calendar")
    contrib=[float(x["delta_at_end"]) for x in ledger]
    years=(date.fromisoformat(r["last"])-date.fromisoformat(r["first"])).days/365
    cash=5000*(1+float(r["benchmark"]))**years
    equal(cash+sum(contrib),total,"ten-ticket contribution",1.e-7)
    require(sum(x>0 for x in contrib)==4 and round(max(contrib)/sum(contrib)*100,2)==89.34,
            "concentration")
    for row in ledger:
        equal(float(row["basis"])+float(row["funding"])-float(row["fee"]),row["net"],"old P&L")
    cases=list(rows(base,"reprice_cases"))
    require(len(cases)==360,"repricing dimensions")
    for d,target in ((3000,-3.31),(60000,-3.32),(300000,-3.25)):
        sample=[x for x in cases if x["method"]=="small100" and float(x["slip"])==.0005
                and float(x["retained"])==1. and int(x["delay_ms"])==d]
        priced=[x for x in sample if x["status"]=="PRICED"]
        require(len(sample)==10 and len(priced)==7 and
                all((x["status"]=="PRICED")==(x["entry"]>="2025") for x in sample),"coverage")
        for x in priced:
            qty=float(x["qty"])
            buy,short,sell,cover=(float(x[k]) for k in ("spot_buy","future_sell","spot_sell","future_buy"))
            estimate=qty*(sell*.999-buy/.999+short*(1-.00055)-cover*1.00055)+float(x["funding"])
            equal(estimate,x["net"],"repriced P&L",1.e-7)
        values=[float(x["delta_at_end"]) for x in priced]
        require(max(values)<0 and round(sum(values),2)==target,"reprice versus cash")
    accounts=[x for x in rows(base,"reprice_accounts") if float(x["initial"])==5000.
              and float(x["max_unit"])==.02 and float(x["cash_drag_bp"])==0.]
    require(len(accounts)==3 and {float(x["other_per_exit"]):round(float(x["excess"]),2)
              for x in accounts if float(x["other_per_exit"])<=1.}=={0.:1.36,1.:-9.18},"limited exposure")
    return dict(months=len(months),at_least_13pct=len(high),behind_bill=weak,
                modeled_underperformers=len([x for x in costs if x<0]),
                directory_pairs=len(pairs),accepted_days=len(eligible),paired_days=len(days),
                scenario_ending_usd=round(total,2),rotation_extra=round(sum(contrib),2),
                l2_all_delays_negative=len(priced))



def capacity_crosscheck(base):
    scale=json.loads((base/"capacity.json").read_text(encoding="utf-8"))
    book=json.loads((base/"room_capacity.json").read_text(encoding="utf-8"))
    require((scale["assets"],scale["asset_months"])==(270,3731) and
            book["posthoc"] is True and book["executable"] is False and len(book["table"])==9,
            "two distinct capacity studies")
    names=list(rows(base,"forward_names"))
    require(len(names)==len({(x["venue"],x["coin"]) for x in names})==843 and
            sum(int(x["n"]) for x in names)==book["all_rows"]==76925,"forward sample")
    high=list(rows(base,"capacity_above10"))
    require(len(high)==1071==len({(x["venue"],x["coin"],x["index"]) for x in high}),
            "candidate set")
    starts=list(rows(base,"capacity_starts"))
    grid=list(rows(base,"capacity_grid"))
    require(len(grid)==9,"missing room grid")
    for x in grid:
        bp=int(x["threshold_bp"])
        face=int(x["face"])
        subset=[z for z in high if float(z["edge_bp"])>bp+1.e-8]
        four=[float(z["four"]) for z in subset]
        actual=(len(subset),sum(float(z["open_only"])>=face for z in subset),
                sum(q>=face for q in four),sum(q>=face*5 for q in four))
        target=tuple(int(x[k]) for k in ("above","entry_depth","four_sides","stressed"))
        require(actual==target and actual[0]==sum(int(r["above"+str(bp)]) for r in names),"depth ladder")
        require(int(x["distinct_runs"])==sum(int(s["face"])==face and int(s["threshold_bp"])==bp
                for s in starts),"qualifying episodes")
        if face==100 and bp==31:
            require(actual==(217,53,31,0),"four-sided depth")
    require(len(starts)==5 and sum(x["coin"]=="PORTAL" for x in starts)==4
            and all(x["venue"]=="Binance" and x["face"]=="25" and x["threshold_bp"]=="10"
                    for x in starts),"stress runs")
    candidates=[x for x in rows(base,"orphan_decisions") if x["method"]=="HEDGE" and x["pre_share"]
                and x["condition"] in ("PARTIAL","FULL_UNPAIRED","PAIRED")]
    for batch,targets in (("main",(603,65,68,62)),("roll",(352,48,49,42))):
        actual=tuple(sum(x["session"]==batch and x["condition"]!="PAIRED" and
                     (not restrict or x["symbol"] in ("BTCUSDT","ETHUSDT","SOLUSDT"))
                     and (not thin or float(x["pre_share"])<=.2) for x in candidates)
                     for restrict in (False,True) for thin in (False,True))
        require(actual==targets,"detached composition")
    events=list(rows(base,"rate_events"))
    require(len(events)==len({(x["venue"],x["coin"],x["t"]) for x in events})==1481 and
            sum(float(x["actual"])>0 for x in events)==1011 and
            max(float(x["actual"]) for x in events)<.0031,"realized funding")
    attempts=[x for x in rows(base,"forward_trials") if x["face"]=="100" and
              x["threshold"]=="31" and x["name"]=="primary" and x["opened"]]
    require(len(attempts)==3 and all(x["coin"]=="RUNE" and x["venue"]=="Binance" and not x["profit"]
            for x in attempts),"unknown exits must stay unknown")
    return dict(linear_readings=book["all_rows"],confirmed_rates=len(events),
                attempted_31bp=len(attempts),posthoc_runs=len(starts))



def early_warning(base):
    items=list(rows(base,"sentinel_days"))
    table=list(rows(base,"sentinel_summary"))
    require(len(items)==len({(x["coin"],x["session"]) for x in items})==2505 and
            len(table)==len({(x["line"],x["rule"]) for x in table})==18,
            "warning coverage")
    require(sum(r["group"]=="allhigh" for r in items)==1005 and
            all(sum(r["group"]=="lower" and r["year"]==y for r in items)==500
                for y in ("2024","2025","2026")),"warning strata")
    for r in table:
        targets=[x for x in items if float(x["ratio"])>=float(r["level"])-1.e-12]
        require(len(targets)==int(r["events"]) and len(targets)+int(r["other_days"])==401105,
                "warning denominator")
        valid=[x for x in targets if x["state"]=="OK"]
        early=[int(x[r["line"]])-int(x[r["rule"]]) for x in valid if x[r["rule"]]]
        require(len(targets)-len(valid)==int(r["gaps"]) and len(valid)-len(early)==int(r["none"])
                and sum(i<0 for i in early)==int(r["same_or_late"])
                and sum(i==0 for i in early)==int(r["zero"]),"known warning times")
        for minutes in (1,5,15):
            require(sum(v>minutes for v in early)==int(r["strict_"+str(minutes)]),"warning lead")
        if r["rule"]=="height150":
            require(int(float(r["false_point"]))+len(targets)==1005,"exact false alerts")
        if r["false_point"]:
            require(float(r["false_low"])<=float(r["false_point"])<=float(r["false_high"]),
                    "point outside interval")
    return len(items)


def fixed_term(base):
    q=list(rows(base,"ptsize_quotes"))
    prices=list(rows(base,"ptsize_charges"))
    require(len(q)==len({(x["market"],x["size_usde"]) for x in q})==20 and len(prices)==80,
            "PT panel")
    require(len({x["market"] for x in q})==5 and {int(x["size_usde"]) for x in q}=={200,1000,5000,10000},
            "PT markets")
    for r in q+prices:
        if r["entry"]!="VIEW":
            require(not r["net_excess_usde"] and not r["pt"],"reverted entry")
            continue
        amount=float(r["size_usde"])
        paid=float(r["fixed"])
        pt=float(r["pt"])
        allowance=float(r["outside_cost_bp"])*.0001
        benchmark=(1.+float(r["matched_proxy"]))*amount
        net=pt*(1.-allowance)-paid-benchmark
        equal(net,r["net_excess_usde"],"PT net USD equivalent",1.e-7)
        equal((net-pt*(1.-allowance)*.02)/amount,r["extra_loss_2pct"],"PT haircut case")
        equal((pt/amount)**(365/float(r["days"]))-1,r["pool_apy"],"PT pool APY")
    return sum(x["entry"]=="VIEW" for x in q)


def minute_bounds(base):
    samples=list(rows(base,"exitcheck_minutes"))
    require(len(samples)==18*60==len({(r["coin"],r["threshold"],r["observed_ms"],r["ordinal"])
                                    for r in samples}),"follow-up periods")
    at31=[]
    exact={10:[],31:[]}
    for r in samples:
        offset=int(r["ordinal"])
        require(1<=offset<=60 and int(r["exit_ms"])==(int(r["observed_ms"])//60000+offset)*60000,
                "minute after observation")
        if r["side_prints"]!="True":
            require(not r["side_hi"] and not r["side_net"],"missing proxy")
            continue
        spot,short,sell,cover=(float(r[k]) for k in ("spot","swap","side_spot","side_swap"))
        gross=sell*.999-spot*1.001+short*.99945-cover*1.00055
        for target,k in (("side_hi","high_fee"),("side_lo","low_fee")):
            equal((gross+float(r[k]))*1.e4/spot,r[target],"minute side VWAP",1.e-6)
        t=int(r["threshold"])
        require((r["one_percent"]=="True")==(float(r["side_cap"])>=float(r["q"])),
                "side capacity")
        if t==31:
            at31.append(r)
        if offset in (1,5,15,30,60) and r["side_net"]:
            exact[t].append(float(r["side_net"]))
    require(len(at31)==85 and all(float(r["side_hi"])<0 and r["one_percent"]=="False"
                                  for r in at31),"optimistic proxy")
    require((len(exact[10]),len(exact[31]))==(34,8) and max(exact[10]+exact[31])<=0,
            "fixed minutes")
    return len(at31)


def minute_review(base):
    paths=list(rows(base,"exitcheck_paths"))
    sample=[x for x in paths if int(x["threshold"])==31]
    require(len(paths)==18 and len(sample)==3 and all(x["coin"]=="RUNE" for x in sample),
            "minute review cohort")
    prices=list(rows(base,"exitcheck_prices"))
    for r in prices:
        s,f,i=map(float,(r["spot"],r["swap"],r["index"]))
        equal((f/s-1.)*10000,r["total_bp"],"basis split total")
        equal((i/s-1.)*10000,r["index_minus_spot_bp"],"basis local")
        equal((f-i)/s*10000,r["swap_minus_index_bp"],"basis hedge")
    rune=[x for x in prices if x["coin"]=="RUNE" and float(x["total_bp"])>31]
    require(len(rune)==290 and sum(float(x["swap"])<float(x["index"]) for x in rune)==284
            and all(float(x["spot"])<float(x["index"]) for x in rune),"local discount")
    return len(rune)


def book_proof(data):
    from collections import Counter
    from statistics import median
    first,final=data[0],data[-1]
    require(first["phase"]=="START" and final["phase"]=="END" and
            first["account_linked"] is False and first["assumptions"]["face"]==100
            and len(set(first["symbols"]))==18,"public book scope")
    names=sorted(first["symbols"])
    reasons=Counter()
    values=[]
    checks=all_ok=complete=0
    for msg in data[1:-1]:
        active=0
        require(msg["phase"]=="SAMPLE" and sorted(x["coin"] for x in msg["observations"])==names,
                "sample universe")
        for x in msg["observations"]:
            checks+=1
            if x["stage"]=="UNVERIFIED":
                require("entry_bp" not in x and x["issues"],"unknown book")
                reasons.update(x["issues"])
                continue
            active+=1
            ages=list(x["ages_ms"].values())
            require(min(ages)>=-750 and max(ages)<=5000 and max(ages)-min(ages)==x["skew_ms"]<=3000,
                    "stale quote")
            equal(x["spot_paid_usdt"]*.30,x["spot_minus30_loss_before_exit_cost"],"lost hedge")
            cash_fx=x["spot_paid_usdt"]/x["fx_paid_usdc"]/(1-first["spot_fee"])/(1-first["assumptions"]["slip_bp"]*.0001)
            equal((x["entry_bp"]+10000)*cash_fx-10000,x["entry_fx_bp"],"FX premium",1.e-7)
            values.append(x)
        complete+=active==len(names)
        all_ok+=active>0
    require(len(data)-2==final["samples"] and len(values)>0,"depth samples")
    top=max(values,key=lambda v:v["entry_bp"])
    fx=[x["flat_fx_scenario_bp"] for x in values if x["flat_fx_scenario_bp"] is not None]
    return dict(rounds=final["samples"],total=checks,eligible=len(values),unverified=checks-len(values),
                complete=complete,none=final["samples"]-all_ok,gaps=dict(reasons),
                positive=sum(x["entry_bp"]>0 for x in values),best_coin=top["coin"],
                best_raw=top["entry_bp"],both65=sum(min(x["entry_bp"],x["entry_fx_bp"])>=65 for x in values),
                engine_stamps=sum(bool(x["engine_clocks"]) for x in values),
                best_converted=max(x["entry_fx_bp"] for x in values),
                best_round=max(x["round_fx_bp"] for x in values),
                median_round=median(x["round_fx_bp"] for x in values),
                best_flat=max(fx,default=None),flat_n=len(fx),flat_above=sum(x>=10 for x in fx))


def depth_proof(root):
    import gzip
    with gzip.open(root/"v2data/muse/depth_night.json.gz","rt",encoding="utf-8") as f:
        report=book_proof(json.load(f))
    base=json.loads((root/"v2evidence/depth_validation.json").read_text(encoding="utf-8"))
    night,=[x for x in base["observations"] if x["run"]=="night"]
    reference=night["summary"]
    require(report["total"]==reference["all_observations"] and
            report["unverified"]==reference["states"].get("UNVERIFIED",0),"depth evidence")
    return report


def main():
    records=verify_files(ROOT)
    print("Local targets OK",links(ROOT,records))
    print("Published checks OK",json.dumps(findings(ROOT/"v2results"),ensure_ascii=False))
    print("Inverse depth OK",json.dumps(depth_proof(ROOT)))
    base=ROOT/"v2results"
    print("Cross-checks OK",json.dumps(dict(**capacity_crosscheck(base),
        pt_view_count=fixed_term(base),local_discount_minutes=minute_review(base),
        proxy_minutes=minute_bounds(base),early_warning_days=early_warning(base))))


if __name__=="__main__":
    try:
        main()
    except (ValueError,KeyError,ArithmeticError,OSError,csv.Error) as exc:
        print("FAILED",str(exc)[:500],file=sys.stderr)
        sys.exit(2)
