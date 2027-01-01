"""Offline printable overview. Open the generated file in Chromium and print A4 at 100% with backgrounds."""
from __future__ import annotations

import argparse
from collections import Counter
from html import escape
from pathlib import Path
import re

from .reader import register,read_csv,ROOT,RESULTS,PAGES
from .verify import findings

TEAL="#00786d"
INK="#153744"
BLUE="#4b6f9d"
ORANGE="#b44b20"
LIGHT="#d9e3e1"


def text(x,y,s,anchor="start",cls=""):
    return f'<text x="{x:.2f}" y="{y:.2f}" class="{cls}" text-anchor="{anchor}">{escape(str(s))}</text>'


def rule(a,b,c,d,col=LIGHT,dashed=False):
    dash=' stroke-dasharray="4 3"' if dashed else ""
    return f'<line x1="{a:.2f}" y1="{b:.2f}" x2="{c:.2f}" y2="{d:.2f}" stroke="{col}"{dash}/>'


def rect(x,y,w,h,col,rx=2):
    return f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" rx="{rx}" fill="{col}"/>'


def poly(points,col,width=2.2):
    pts=" ".join(f"{x:.2f},{y:.2f}" for x,y in points)
    return f'<polyline points="{pts}" fill="none" stroke="{col}" stroke-linejoin="round" stroke-width="{width}"/>'


def dot(x,y,col,r):
    return f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{r}" fill="{col}" stroke="white" stroke-width="1"/>'


def chart(title,children,h):
    return '<svg role="img" aria-label="'+escape(title)+'" viewBox="0 0 640 '+str(h)+'">'+''.join(children)+'</svg>'


def years(base):
    art=[]
    periods=read_csv(base,"realized_periods")[:3]
    x=lambda z:122+z*2830
    for j in (0,5,10,15):
        v=x(j/100)
        art.append(rule(v,21,v,170))
        art.append(text(v,14,str(j)+"%","middle"))
    for i,r in enumerate(periods):
        y=29+i*50
        art.append(text(2,y+12,["2024 年 3—12 月","2025 年","2026 年内"][i]))
        art.append(text(2,y+29,["306 天","365 天","截至 12 月 26 日"][i]))
        for j,(key,color) in enumerate([("holder_apy",TEAL),("bill_apy",ORANGE)]):
            z=float(r[key])
            end=x(z)
            art.extend([rect(x(0),y+j*17,end-x(0),12,color,1),
                    text(end+7,y+11+j*17,f"{z:.2%}","start","key" if not j else "ochre")])
    return chart("三个区间的份额与短券折年",art,177)


def months(base):
    vals=read_csv(base,"realized_months")
    x=lambda i:47+17.75*i
    y=lambda v:165-v*456
    art=[]
    for level in [0,.05,.10,.20,.30]:
        art+=[text(32,y(level)+4,f"{level:.0%}","end"),rule(38,y(level),625,y(level))]
    for n,r in enumerate(vals):
        b=float(r["holder_apy"])
        art.append(rect(x(n)-5.3,y(b),10.6,y(0)-y(b),"#006f64" if b>=.13 else "#83bcb1",1))
    for n in (9.5,21.5):
        art.append(rule(x(n),18,x(n),172,LIGHT,True))
    art.append(rule(38,y(.13),625,y(.13),INK,True))
    art.append(text(620,y(.13)-5,"13%","end"))
    art.append(poly([(x(i),y(float(v["bill_apy"]))) for i,v in enumerate(vals)],ORANGE,2.5))
    for n in (23,24):
        art.append(dot(x(n),y(float(vals[n]["holder_apy"])),ORANGE,3.7))
    for n,label in [(4.5,"2024.03 — 12"),(15.5,"2025.01 — 12"),(27,"2026.01 — 11")]:
        art.append(text(x(n),188,label,"middle"))
    art.append(text(59,22,"29.55%","start","key"))
    return chart("三十三个月度回报折年与相邻短券回报",art,194)


def tape(base):
    series=read_csv(base,"unwind_seconds_tut")
    x=lambda i:42+580*i/999
    y=lambda p:170-(p-.08)*638
    art=[]
    for level in [.1,.15,.20,.25,.30]:
        art+=[text(32,y(level)+4,f"{level:.2f}","end"),rule(40,y(level),625,y(level))]
    last=[]
    for t,r in enumerate(series):
        if r["seller_price"]:
            last.append((x(t),y(float(r["seller_price"]))))
        else:
            if last:
                art.append(poly(last,TEAL,1.5) if len(last)>1 else dot(*last[0],TEAL,1.8))
            last=[]
    if last:
        art.append(poly(last,TEAL,1.5))
    for t,s in [(60,"07:11"),(120,"07:12"),(360,"07:16"),(660,"07:21"),(960,"07:26")]:
        art.append(text(x(t),188,s,"middle"))
    for t,s in [(60,"0.2803"),(120,"0.2298"),(360,"0.1652"),(960,"0.1263")]:
        point=next(r for r in read_csv(base,"unwind_seconds_timing")
              if r["symbol"]=="TUTUSDT" and r["time"].startswith("2026-08-09T07:10:")
              and float(r["margin"])==1.55 and r["width"]=="5" and int(r["delay"])==t-60)
        value=float(point["later_price"])
        if f"{value:.4f}"!=s:
            raise ValueError("check marker")
        art.extend([rule(x(t),y(value),x(t),171,"#ce8868",True),dot(x(t),y(value),ORANGE,4.4),
              text(x(t)+5 if t<900 else x(t)-5,y(value)-10,s,"start" if t<900 else "end","ochre")])
    return chart("TUT 现货主动卖成交均价与五秒窗口",art,194)


def bridge(base):
    vals=read_csv(base,"m15_summary")
    def lookup(setting):
        return next(r for r in vals if r["policy"]=="safe28" and r["setting"]=="rise30_15m_margin1.55_"+setting)
    r=lookup("slip5_idle")
    checks=[("候选，单腿滑点 5 bp",float(r["cagr"]),TEAL),
            ("短券代理",float(r["benchmark"]),BLUE),
            ("单腿滑点改为 20 bp",float(lookup("slip20_idle")["cagr"]),ORANGE),
            ("闲钱不计利息，5 bp",float(lookup("slip5_flat")["cagr"]),ORANGE)]
    x=lambda z:163+z*7800
    art=[]
    for i,(s,b,c) in enumerate(checks):
        y=8+31*i
        art += [text(2,y+13,s),rect(x(0),y,x(b)-x(0),15,c),
                 text(620,y+12,f"{b:.2%}","end","key" if not i else "")]
    art.append(rule(x(checks[1][1]),0,x(checks[1][1]),124,INK,True))
    return chart("相同研究方案的费用和利息敏感度",art,126)


def grid(base):
    values=[r for r in read_csv(base,"capital_grid") if float(r["capital"])==5000]
    rows=[]
    for r in values:
        highlight=' class="bad"' if float(r["mark"])==5 else ""
        rows.append(f'<tr{highlight}><td>{float(r["mark"]):g} 倍</td><td>{float(r["posted_ratio"]):.3f} 倍</td>'
                    f'<td>${float(r["bound_face"]):,.0f}</td><td>{float(r["carry_if_13pct_gross_no_cost"]):.2%}</td></tr>')
    return "".join(rows)


def render(base):
    findings(base)
    _,refs=register()
    urls={r["id"]:r["url"] for r in refs}
    template=(PAGES/"brief.html").read_text("utf-8")
    css=(PAGES/"brief.css").read_text("utf-8")
    logo=('<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M3 9h8l3 4 4-9 4 16 3-6h4'
          'M3 23h8l3-4 4 7 4-8 3 5h4" fill="none" stroke="currentColor" stroke-width="2.5"'
          ' stroke-linejoin="round"/></svg>')
    charts={"MONTHS":months(base),"YEARS":years(base),"TAPE":tape(base),"BRIDGE":bridge(base),
            "BUDGET":grid(base),"CSS":css,"LOGO":logo}
    text=re.sub(r"@@([A-Z]+)@@",lambda m:charts[m[1]],template)
    text=re.sub(r"\[\[([A-Z][0-9][0-9]) (.+?)\]\]",
         lambda m:'<a href="'+escape(urls[m[1]])+'">'+m[1]+" "+escape(m[2])+"</a>",text)
    if "@@" in text or "[[" in text or "]]" in text:
        raise ValueError("unresolved link")
    return text


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument("--out",type=Path,default=ROOT/"output/ui55/brief.html")
    a=cli.parse_args()
    a.out.parent.mkdir(exist_ok=True,parents=True)
    text=render(RESULTS)
    a.out.write_bytes(text.encode("utf8"))
    print("Print A4",text.count("<section "),a.out.name)


if __name__=="__main__":
    main()
