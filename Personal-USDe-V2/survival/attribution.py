"""Reconcile native funding to USD and test paired venue selection risk.
Receipt conversion at contemporaneous spot is an attribution, not a fee-free trading proposal.
"""
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from dataclasses import replace
import argparse
from .common import CAPTURE,HOUR,START,END,DAY,read,day,utc,timestamp,rates,metrics,artifact,export_csv
from .rotation import Scenario,Policy,POLICY,load,signals,run,products,N
from .panel import universe


@lru_cache(maxsize=3)
def native(c,venue):
    if venue=="Bybit":
        root=CAPTURE/"core"
        names=[root/(c+"-"+x+".json.gz") for x in ("spot-trade","inverse-mark","inverse-fund")]
    elif venue=="Binance":
        root=CAPTURE/"cm"
        names=[root/(c+"-"+x+".json.gz") for x in ("spot","mark","fund")]
        if not names[0].exists():
            names[0]=CAPTURE/"quarters"/names[0].name
    else:
        raise ValueError("unknown market")
    spot,mark=[{v[0]:float(v[1]) for v in read(p)["rows"]} for p in names[:2]]
    fund=read(names[-1])["rows"]
    return spot,mark,fund


def split_funding(deal,venue,source=None,buffer=.003):
    spot,mark,fund=source if source is not None else native(deal["coin"],venue)
    start=timestamp(deal["start"])
    end=timestamp(deal["end"])
    fi=deal["entry_perp"]
    so=deal["exit_spot"]
    face=deal["qty"]
    received=paid=constant=marked=native_income=neg=0.
    worst_running=0.
    min_equity=1.
    funding_count=0
    for row in fund:
        t,r=row[0],float(row[1])
        a=t//HOUR*HOUR
        if not start<a<=end or a>=END:
            continue
        if not 0<=t-a<60000:
            raise ValueError("event clock")
        positive_px=venue=="Binance" and len(row)>2 and row[2] and float(row[2])>0
        price=float(row[2]) if positive_px else mark[a]
        cash=face*r/price
        constant+=face*r
        marked+=cash*spot[a]
        native_income+=cash
        if cash<0:
            paid-=cash*spot[a]
            neg+=cash
        else:
            received+=cash*spot[a]
        worst_running=min(worst_running,native_income)
        min_equity=min(min_equity,1+(face/fi*buffer+neg)*price/face)
        funding_count+=1
    cash_at_sale=native_income*so
    if abs(cash_at_sale-deal["funding"])>max(1e-6,abs(cash_at_sale)*1e-10):
        raise ValueError("funding mismatch at "+deal["coin"]+" "+deal["start"])
    # After every historical debit through exit, before fees, with no outside top-up.
    # A positive normalized remainder has no finite upside root in the ideal inverse formula.
    deficit=max(0.,-neg*fi/face-buffer)
    credit_deficit=max(0.,-worst_running*fi/face-buffer)
    return dict(coin=deal["coin"],start=deal["start"],end=deal["end"],face=face,
                hold=deal["hold_days"],fund_count=funding_count,pnl=deal["pnl"],
                nominal=constant,at_receipt=marked,paid_at_receipt=paid,received_at_receipt=received,
                cash_at_sale=cash_at_sale,receipt_basis=marked-constant,
                native_revaluation=cash_at_sale-marked,trade_basis=deal["basis"],directional_pad=deal["pad"],
                fees=deal["fees"],theoretical_flat_income=deal["pnl"]-cash_at_sale+marked,
                worst_running_debit=-worst_running*fi/face,all_negative=-neg*fi/face,
                minimum_event_coverage=min_equity,
                case_upper_gate_if_swept=(1-.05*2-.015)/deficit if deficit else None,
                case_upper_gate_if_available=(1-.05*2-.015)/credit_deficit if credit_deficit else None)


def ledger_summary(analysis):
    totals={k:sum(r[k] for r in analysis) for k in ("nominal","fund_count","at_receipt","cash_at_sale",
            "native_revaluation","receipt_basis","trade_basis","directional_pad","fees","pnl","theoretical_flat_income")}
    net=totals["nominal"]+totals["receipt_basis"]+totals["native_revaluation"]+totals["trade_basis"]
    net+=totals["directional_pad"]-totals["fees"]
    if abs(net-totals["pnl"])>1e-6:
        raise ValueError("contribution mismatch")
    x=sorted(analysis,key=lambda r:-r["pnl"])
    totals.update(top_two=[r["coin"] for r in x[:2]],
                  top_two_pnl=sum(d["pnl"] for d in x[:2]),
                  minimum_20x=sum(r["case_upper_gate_if_swept"] is not None and
                                  r["case_upper_gate_if_swept"]<20 for r in x))
    return totals


def evaluate(out,venue):
    cfg=Scenario(kind="inverse",venue=venue,fee_future=.00055 if venue=="Bybit" else .0005)
    market,metadata=load(venue,"inverse")
    d=signals(market)
    q=rates()
    focus=set(products(read(CAPTURE/"pulse"/"spec.json.gz"))[0])
    reserve=Policy("reserve28","carry_only",28)
    agreed=set(universe("Bybit","inverse"))&set(universe("Binance","inverse"))
    ledger=[]
    totals=[]
    loo=[]
    for p in (reserve,POLICY["rate28"],POLICY["BTC"],POLICY["safe28"]):
        summary,positions,_=run(market,d,q,cfg,p,focus)
        if summary["status"]!="COMPLETE":
            totals.append(dict(policy=p.label,state=summary["status"],failed=summary["failed"]))
            continue
        a=[split_funding(row,venue) for row in positions]
        ledger.extend(dict(label=p.label,**r) for r in a)
        totals.append(dict(policy=p.label,state="COMPLETE",**ledger_summary(a)))
    for k,exclusions in ([("all",set()),("common",set(market)-agreed),("no_LTC_MNT",{"LTC","MNT"})]
                         +[("omit_"+c,{c}) for c in sorted(market)]):
        for start in (0,366):
            x,_,_=run(market,d,q,cfg,reserve,focus,first=start,exclusions=[exclusions]*N)
            loo.append(dict(mask=k,**x))
    sensitivity=metrics(r["cagr"] for r in loo if r["mask"].startswith("omit_") and r["from_date"]==day(START))
    stem=venue.lower()+"_attribution"
    export_csv(out/(stem+"_events.csv"),ledger)
    export_csv(out/(stem+"_without.csv"),loo)
    native.cache_clear()
    return artifact(out,stem,dict(contributions=totals,common=sorted(agreed),
                                   leave_one_out=sensitivity,masks=loo))


def build(out):
    return {v:evaluate(out,v) for v in ("Bybit","Binance")}


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("--venue",choices=("Bybit","Binance"),default="Bybit")
    x=p.parse_args()
    result=evaluate(x.out,x.venue)
    print(result["contributions"][0])
    for r in result["masks"][:6]:
        print(r["mask"],r["from_date"],r["status"],r["cagr"])
    print(result["leave_one_out"])
