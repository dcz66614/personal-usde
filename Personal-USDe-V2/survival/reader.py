"""Build an offline Chinese reader from V2 results, research notes and the public URL register."""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import html
import json
from math import isfinite
from pathlib import Path
import re
from urllib.parse import urlsplit

from .common import ROOT,RESULTS

PAGES=Path(__file__).with_name("pages")
GROUPS=dict(E="Ethena 机制、储备与治理",S="事件、研究与美国短期国债",
            R="交易规则、保证金与产品风险",P="平台与钱包",
            D="数据口径与接口",B="产品变动、行情归档与事件",
            M="行情订阅、撮合与委托规则",A="账户、公告、风控与公开接口")
TOKEN=re.compile(r"\[([^\]\n]+)\]\(([^()\n]+)\)|\*\*([^*\n]+)\*\*|`([^`\n]+)`")
esc=html.escape


def url(link):
    parsed=urlsplit(link)
    if any(x.isspace() or ord(x)<32 or x in "\\<>\"'" for x in link):
        raise ValueError("unsafe link")
    if parsed.scheme=="https" and parsed.hostname and not parsed.username and not parsed.password:
        return esc(link)
    if link=="review.example.json":
        return link
    if re.fullmatch(r"(?:[\w-]+/)?[\w-]+\.(?:pdf|csv|md|html|json|txt|zip|py)",link):
        return esc(link)
    raise ValueError("unexpected reference "+link[:80])


def inline(source):
    pieces=[]
    start=0
    for tag in TOKEN.finditer(source):
        pieces.append(esc(source[start:tag.start()]))
        label,link,bold,code=tag.groups()
        if link:
            attr=' rel="noreferrer noopener" target="_blank"'
            k="file" if link.startswith("v2results/") else "ref"
            pieces.append(f'<a class="{k}" href="{url(link)}"{attr}>{esc(label)}</a>')
        elif code:
            pieces.append("<code>"+esc(code)+"</code>")
        else:
            pieces.append("<strong>"+inline(bold)+"</strong>")
        start=tag.end()
    pieces.append(esc(source[start:]))
    return "".join(pieces)


def table(rows):
    cells=[[v.strip() for v in r.strip("|").split("|")] for r in rows]
    h=cells[0]
    if (len(cells)<3 or any(len(x)!=len(h) for x in cells) or
        any(not re.fullmatch(":?-{2,}:?",x) for x in cells[1])):
        raise ValueError("table mismatch "+str(h))
    out=['<div class="scroll" tabindex="0" role="region" aria-label="横向表格"><table><thead><tr>']
    out.extend('<th scope="col">'+inline(x)+'</th>' for x in h)
    out.append("</tr></thead><tbody>")
    for row in cells[2:]:
        out.append('<tr><th scope="row">'+inline(row[0])+"</th>")
        out.extend("<td>"+inline(x)+"</td>" for x in row[1:])
        out.append("</tr>")
    return "".join(out)+"</tbody></table></div>"


def article(md):
    """Accept the tightly bounded markup used in this report only. Raw HTML is escaped."""
    headings=[]
    result=[]
    lines=md.splitlines()
    i=0
    section=False
    while i<len(lines):
        s=lines[i].strip()
        i+=1
        if not s or s.startswith("# "):
            continue
        if s.startswith("## "):
            m=re.fullmatch(r"## (\d\d)\s+(.+)",s)
            if not m or int(m[1])!=len(headings)+1:
                raise ValueError("section order")
            if section:
                result.append("</section>")
            section=True
            headings.append((m[1],m[2]))
            result.append(f'<section id="c{m[1]}" class="chapter"><h2><small>{m[1]}</small>{esc(m[2])}</h2>')
        elif s.startswith("### "):
            result.append("<h3>"+inline(s[4:])+"</h3>")
        elif s.startswith("#### "):
            result.append("<h4>"+inline(s[5:])+"</h4>")
        elif s.startswith("|") or s.startswith("- "):
            batch=[s]
            token="|" if s.startswith("|") else "- "
            while i<len(lines) and lines[i].strip().startswith(token):
                batch.append(lines[i].strip())
                i+=1
            if token=="|":
                result.append(table(batch))
            else:
                result.append("<ul>"+"".join("<li>"+inline(x[2:])+"</li>" for x in batch)+"</ul>")
        elif s.startswith("> "):
            result.append("<blockquote>"+inline(s[2:])+"</blockquote>")
        else:
            result.append("<p>"+inline(s)+"</p>")
    if section:
        result.append("</section>")
    toc="".join(f'<a href="#c{k}"><small>{k}</small>{esc(t)}</a>' for k,t in headings)
    return toc,"\n".join(result)


def register():
    raw=json.loads((ROOT/"v2evidence/sources.json").read_text("utf-8"))
    entries=raw["items"]
    if len({x["id"] for x in entries})!=len(entries):
        raise ValueError("duplicate id")
    for x in entries:
        if x["id"][0] not in GROUPS or not re.fullmatch("[A-Z][0-9]{2}",x["id"]):
            raise ValueError("unexpected ID")
        url(x["url"])
    return raw["retrieved_utc"],entries


def references(entries,when):
    unique=len({x["url"] for x in entries})
    s=["# Personal USDe V2｜数据与原始资料",
       f"本次登记以 {when} UTC 为基准。共 {len(entries)} 个证据编号，{unique} 个不同链接。重复链接可支持不同命题。接口批次、历史区块、交易时点、接收时刻和失败页以各自原始记录为准。滚动文档和费率表可能改变，不能用今天的风险档代替当年的规则。",
       "[交互检索](V2-先看这里.html#refs)　[完整研究](V2-研究报告.md)　[机器可读目录](v2evidence/sources.json)　[操作与复核](V2-使用说明.md)",
       "链接用于核对对应事实。交易所与协议自述、独立机构分析、链上历史值和本地情景推导证据力度不同。未知、访问受限或没有报价的记录不能当成零。外部页面由相应站点维护，离线包不镜像整站内容。"]
    for key,title in GROUPS.items():
        batch=[x for x in entries if x["id"].startswith(key)]
        s.append("## "+title+"（"+str(len(batch))+"）")
        for x in batch:
            s.append("- ["+x["id"]+" "+x["title"]+"]("+x["url"]+")　"+x["claim"])
    return "\n\n".join(s)+"\n"


def number(v):
    if not v:
        return None
    x=float(v)
    if not isfinite(x):
        raise ValueError("nonfinite")
    return x


def read_csv(base,name):
    with (base/(name+".csv")).open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def collateral_day(row):
    if row["excluded_by_known_notice"] not in ("True","False"):
        raise ValueError("missing notice classification")
    return [row["symbol"],row["day"],row["excluded_by_known_notice"]=="True",
            int(row["pressure_minutes"]),int(row["unknown_minutes"]),
            number(row["floor"]),number(row["ceiling"]),row["floor_time"]]


def grid_key(row):
    return "/".join([row["source"],row["cap_minutes"],row["coverage"],format(float(row["margin"]),"g")])


def collateral_grid(base):
    from .collateral_path import RULES, BUFFER, MARGINS
    groups={f"{a}/{m}/{k}/{p:g}":[] for a,m in RULES for k in BUFFER for p in MARGINS}
    for row in read_csv(base,"collateral_path_days"):
        groups[grid_key(row)].append(collateral_day(row))
    if len(groups)!=24:
        raise ValueError("unexpected scenario count")
    reference=None
    for rows in groups.values():
        rows.sort(key=lambda d:(d[1],d[0]))
        unique={(a,b) for a,b,*_ in rows}
        keys=[tuple(r[:3]) for r in rows]
        if (len(rows)!=77 or len(unique)!=77 or sum(r[2] for r in rows)!=4 or
                (reference is not None and keys!=reference)):
            raise ValueError("missing or inconsistent coin-day")
        for _,_,_,hits,missing,lo,hi,_ in rows:
            if not (0<=missing<=hits<=1440 and (not hits or
                    ((missing==hits)==(lo is None) and (missing>0)==(hi is None))) and
                    (lo is None or hi is None or 0<=lo<=hi)):
                raise ValueError("bad pressure interval")
        reference=keys
    return groups


def collateral_vectors(base,groups):
    from .collateral_path import classify, OUTCOMES, RATIOS
    from collections import Counter
    checks=[]
    expected={(key,round(100*h),cut) for key in groups for h in RATIOS for cut in (0,20)}
    for exclude,name in enumerate(("table","notice")):
        seen=set()
        for row in read_csv(base,"collateral_path_"+name):
            key=grid_key(row)
            h,cut=number(row["credit"]),number(row["step_cut"])
            item=(key,round(h*100),round(cut*100))
            if item in seen or item not in expected or abs(h*100-item[1])+abs(cut*100-item[2])>1e-9:
                raise ValueError("bad grid")
            seen.add(item)
            counts=Counter(classify(dict(pressure_minutes=d[3],unknown_minutes=d[4],
                    floor=d[5],ceiling=d[6]),h,cut) for d in groups[key] if not (exclude and d[2]))
            actual=[counts[k] for k in OUTCOMES]
            if actual!=[int(row[k]) for k in OUTCOMES] or sum(actual)!=int(row["total"]):
                raise ValueError("reader counts disagree with research table")
            checks.append([*item,exclude,actual])
        if seen!=expected:
            raise ValueError("incomplete grid")
    return checks


def size_ladder(base):
    fields=("above","entry_depth","four_sides","stressed","three_consecutive","distinct_runs")
    out={}
    prior={10:1071,31:217,72:55}
    for row in read_csv(base,"capacity_grid"):
        amount,bp=int(row["face"]),int(row["threshold_bp"])
        name=f"{amount}_{bp}"
        if name in out or amount not in (25,100,500) or bp not in prior:
            raise ValueError("duplicate or unexpected size study")
        values=[int(row[k]) for k in fields]
        if (values[0]!=prior[bp] or min(values)<0 or sorted(values,reverse=True)!=values
                or bool(values[-1])!=bool(values[-2])):
            raise ValueError("inconsistent cumulative book counts")
        out[name]=values
    if len(out)!=9:
        raise ValueError("missing size study")
    # A larger face or more demanding spread cannot add eligible observations.
    # Interruption can split one qualifying episode into several, so exclude run count.
    for left,right in ((25,100),(100,500)):
        for bp in prior:
            if any(a<b for a,b in zip(out[f"{left}_{bp}"][:5],out[f"{right}_{bp}"][:5])):
                raise ValueError("nonmonotone sizes")
    for amount in (25,100,500):
        for left,right in ((10,31),(31,72)):
            if any(a<b for a,b in zip(out[f"{amount}_{left}"][:5],out[f"{amount}_{right}"][:5])):
                raise ValueError("nonmonotone thresholds")
    return out


def warning_tradeoff(base):
    rules={"height130":3073,"height150":1005,"height150_pace":None}
    targets={"margin_100":283,"two":174,"margin_155":92}
    result={k:{} for k in targets}
    for r in read_csv(base,"sentinel_summary"):
        tag=r["rule"]
        if tag not in rules:
            continue
        line=r["line"]
        if line not in result or tag in result[line] or r["method"] not in ("CENSUS_DAILY","CENSUS_INTRADAY"):
            raise ValueError("warning table key")
        n,known,gaps,one,five,quarter,lo,hi=[int(r[k]) for k in
            ("events","known","gaps","strict_1","strict_5","strict_15","false_low","false_high")]
        if (n!=targets[line] or known+gaps!=n or not 0<=quarter<=five<=one<=known<=n
                or not 0<=lo<=hi<=401105-n):
            raise ValueError("invalid warning counts")
        if rules[tag] is not None and (lo!=hi or lo+n!=rules[tag]):
            raise ValueError("other days inconsistent with census")
        result[line][tag]=dict(events=n,known=known,gaps=gaps,lead=[one,five,quarter],low=lo,high=hi)
    if any(set(x)!=set(rules) for x in result.values()):
        raise ValueError("incomplete warning table")
    for seq in result.values():
        for left,right in (("height130","height150"),("height150","height150_pace")):
            a,b=seq[left],seq[right]
            if (a["known"]!=b["known"] or a["low"]<b["low"] or
                    any(x<y for x,y in zip(a["lead"],b["lead"]))):
                raise ValueError("alert nesting")
    return result


def data(base):
    monthly=[dict(date=r["start"][:7],**{k:number(r[k]) for k in
             ("coin_return","bill","holder_apy","bill_apy","btc","staked_share","large_carry","days")})
             for r in read_csv(base,"realized_months")]
    tape=[[number(r["seller_price"]),number(r["seller_quote"]),int(r["trades"])]
          for r in read_csv(base,"unwind_seconds_tut")]
    timings=[[int(r["delay"]),number(r["later_price"]),number(r["max_face_at_one_percent"]),
              number(r["delay_impact"]),number(r["later_result"])] for r in read_csv(base,"unwind_seconds_timing")
              if r["symbol"]=="TUTUSDT" and r["time"].startswith("2026-08-09T07:10:")
              and number(r["margin"])==1.55 and r["width"]=="5"]
    pairs=[[r["code"],r["venue"],r["unit"],number(r["spot_ask"]),number(r["perp_bid"]),
            number(r["asynchronous_raw_entry"]),int(r["receive_gap_ms"])] for r in read_csv(base,"atlas_pairs")]
    if (len(monthly)!=33 or len(tape)!=1000 or len(timings)!=8 or len(pairs)!=2732 or
            [r[0] for r in timings]!=[0,1,5,15,30,60,300,900]):
        raise ValueError("changed input, revisit narrative")
    risks=collateral_grid(base)
    collateral_vectors(base,risks)
    return dict(months=monthly,tape=tape,timings=timings,pairs=pairs,risks=risks,book=size_ladder(base),
                alarms=warning_tradeoff(base))


def embed(obj):
    return (json.dumps(obj,ensure_ascii=False,separators=(",",":"),allow_nan=False)
            .replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026")
            .replace("\u2028","\\u2028").replace("\u2029","\\u2029"))


def render(base,report):
    when,entries=register()
    refs=references(entries,when)
    toc,body=article(report)
    model=data(base)
    model["refs"]=[[x["id"],x["title"],x["claim"],x["url"]] for x in entries]
    code=(PAGES/"reader.js").read_text(encoding="utf-8")
    js='"use strict";\nconst STUDY='+embed(model)+";\n"+code
    digest=base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
    css=(PAGES/"reader.css").read_text(encoding="utf-8")
    values=dict(JS=js,CSS=css,TOC=toc,BODY=body,HASH=digest,REFS=str(len(entries)),
                URLS=str(len({x["url"] for x in entries})))
    output=(PAGES/"reader.html").read_text(encoding="utf-8")
    return re.sub(r"@@([A-Z]+)@@",lambda m:values[m[1]],output),refs


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--results",type=Path,default=RESULTS)
    p.add_argument("--out",type=Path,default=ROOT)
    p.add_argument("--verify",action="store_true")
    a=p.parse_args()
    src=(ROOT/"V2-研究报告.md").read_text(encoding="utf-8")
    page,refs=render(a.results,src)
    for name,s in (("V2-先看这里.html",page),("V2-资料索引.md",refs)):
        target=a.out/name
        if a.verify:
            if target.read_bytes()!=s.encode("utf-8"):
                raise ValueError("reader drift "+name)
        else:
            target.write_bytes(s.encode("utf-8"))
        print(name,len(s.encode("utf-8")),"verified" if a.verify else "built")


if __name__=="__main__":
    main()
