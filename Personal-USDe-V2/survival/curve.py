"""T39. A fixed-tenor bill proxy, with last available quotation, versus rolled cash.

The observed bill's remaining maturity can differ from a calendar window. Hold
the quoted bank discount constant over the target tenor; report the mismatch.
"""
from __future__ import annotations
import csv
from bisect import bisect_left
from math import isfinite
from pathlib import Path
from .common import CAPTURE,DAY,timestamp,day,read,metrics,artifact,export_csv
from .collect_sync import ms
from .collect_rates import BILL

TENORS=(4,6,8,13,17,26,52)


def fixed(discount_pct,days):
    if not (isfinite(discount_pct+days) and -5.<discount_pct<40 and 0<days<=400):
        raise ValueError("bill inputs")
    return 1/(1-discount_pct/100*days/360)-1


def records():
    original=read(CAPTURE/"macro"/"t_bill.json.gz")["rows"]
    curve={}
    for year in range(2023,2027):
        z=read(CAPTURE/"curve"/(str(year)+".json.gz"))
        if z["source"]["url"]!=BILL+str(year):
            raise ValueError("unexpected year")
        for d,r in z["rows"].items():
            if d not in original:
                continue
            if (d!=r["QUOTE_DATE"][:10] or d!=r["INDEX_DATE"][:10] or d[:4]!=str(year)
                    or r["ROUND_B1_YIELD_13WK_2"]!=original[d]):
                raise ValueError("13-week series disagreement")
            t=timestamp(d)
            if t in curve:
                raise ValueError("duplicate quotation")
            curve[t]={}
            for w in TENORS:
                k=f"{w}WK"
                dates=r.get("MATURITY_DATE_"+k)
                if not dates and w==6:
                    continue
                maturity=dates[:10]
                n=(timestamp(maturity)-t)/DAY
                rate=float(r[f"ROUND_B1_CLOSE_{k}_2"])
                c=float(r[f"ROUND_B1_YIELD_{k}_2"])
                curve[t][w]=dict(quote=d,maturity=maturity,cusip=r["CUSIP_"+k],tranche=w,
                    bank_discount_pct=rate,coupon_pct=c,remaining_from_quote=n,
                    price_per_100_on_quote_day=100/(1+fixed(rate,n)))
    if len(curve)!=len(original):
        raise ValueError("curve coverage")
    return curve


def panel(curve):
    dates=sorted(curve)
    def at(t,days,w=None):
        i=bisect_left(dates,t//DAY*DAY)-1
        if i<0 or t-dates[i]>8*DAY:
            raise ValueError("no previous bank quotation")
        reference=curve[dates[i]]
        if w is None:
            end=t+days*DAY
            w=min(reference,key=lambda n:(abs(timestamp(reference[n]["maturity"])-end),n))
        r=reference[w]
        gain=fixed(r["bank_discount_pct"],days)
        gap=(timestamp(r["maturity"])-t)/DAY-days
        return dict(**r,target_days=days,maturity_minus_target_days=gap,
                    quotation_lag_days=(t-dates[i])/DAY,matched_proxy=gain,
                    matched_simple_pct=gain*36500/days)
    return at


def compare_weeks(rows,at):
    cases=[]
    for r in rows:
        w=int(r["weeks"])
        if w==1:
            continue
        t=timestamp(r["start"])
        if timestamp(r["end_exclusive"])-t!=7*DAY*w:
            raise ValueError("tenor")
        inv=at(t,w*7,w)
        live=float(r["holder"])
        roll=float(r["benchmark"])
        cases.append(dict(start=r["start"],end_exclusive=r["end_exclusive"],holder=live,
                  rolled=roll,edge_bp=(live-inv["matched_proxy"])*1e4,
                  below_fixed=live<inv["matched_proxy"],below_roll=live<roll,
                  changed=(live<inv["matched_proxy"])!=(live<roll),
                  early_btc_drawdown=float(r["start_draw"]),**inv))
    return cases


def summarize(cases):
    out=[]
    for w in (4,13,26,52):
        for scope in ("all","draw20","2024","2025","2026"):
            rows=[r for r in cases if r["tranche"]==w and (scope=="all"
                   or r["start"][:4]==scope or scope=="draw20" and r["early_btc_drawdown"]<=-.2+1e-12)]
            if not rows:
                continue
            out.append(dict(weeks=w,scope=scope,n=len(rows),changed=sum(r["changed"] for r in rows),
                  below_fixed=sum(r["below_fixed"] for r in rows),below_roll=sum(r["below_roll"] for r in rows),
                  below_after_10bp=sum(r["edge_bp"]<10 for r in rows),
                  median_edge_bp=metrics(r["edge_bp"] for r in rows)["median"],
                  worst_bp=min(r["edge_bp"] for r in rows),
                  within_seven_days=sum(abs(r["maturity_minus_target_days"])<=7 for r in rows),
                  max_term_gap_days=max(abs(r["maturity_minus_target_days"]) for r in rows)))
    return out


def compare_terms(rows,at):
    result=[]
    for z in rows:
        t=ms(z["at"])
        days=(ms(z["expiry"])-t)/DAY
        b=at(t,days)
        gross=float(z["gross_simple_pct"])
        simple=float(z["simple_apr_pct"])
        result.append(dict(venue=z["venue"],contract=z["symbol"],capture=z["at"],expiry=z["expiry"],
                 clock_status=z["mode"],gross_simple_pct=gross,conservative_simple_pct=simple,
                 gross_minus_coupon_points=gross-b["coupon_pct"],gross_minus_match_points=gross-b["matched_simple_pct"],
                 conservative_minus_match_points=simple-b["matched_simple_pct"],**b))
    return result


def build(out):
    data=records()
    at=panel(data)
    with (out/"weeks.csv").open(encoding="utf-8-sig") as f:
        weeks=compare_weeks(csv.DictReader(f),at)
    with (out/"terms_primary.csv").open(encoding="utf-8-sig") as f:
        terms=compare_terms(csv.DictReader(f),at)
    if len(terms)!=16 or not weeks:
        raise ValueError("no aligned comparison")
    view=summarize(weeks)
    prices=[t for d in sorted(data) for t in data[d].values()]
    for name,rows in (("tranches",prices),("weeks",weeks),("summary",view),("terms",terms)):
        export_csv(out/("curve_"+name+".csv"),rows)
    return artifact(out,"curve",dict(dates=len(data),prices=len(prices),windows=len(weeks),summary=view,
                     gross_above=sum(x["gross_minus_match_points"]>0 for x in terms),
                     best_difference=max(x["gross_minus_match_points"] for x in terms),last=data[max(data)],
                     note="Constant-discount fixed horizon proxy, not a contemporaneous bond execution. 1-week excluded."))


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("out",type=Path)
    a=build(parser.parse_args().out)
    print(a["dates"],a["prices"],a["windows"],a["gross_above"])
