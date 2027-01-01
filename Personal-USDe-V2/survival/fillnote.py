"""Two-page follow-up to the fixed-time A4 summary, with data-driven graphics."""
from html import escape
import re
from .brief import chart,rect,text,rule,TEAL,ORANGE,INK
from .reader import read_csv,PAGES,register,RESULTS,ROOT
from .verify import findings


def contribution(base):
    data=read_csv(base,"reprice_ledger")
    if len(data)!=10:
        raise ValueError("ten trades required")
    axes=[text(2,13,"进入日期"),text(109,13,"代码"),text(638,13,"期末差额","end")]
    conv=lambda i:286+i*4.18
    for n in (-20,0,20,40,60):
        axes+=[text(conv(n),13,str(n),"middle"),rule(conv(n),21,conv(n),241)]
    axes.append(rule(conv(0),21,conv(0),241,INK))
    for i,q in enumerate(data):
        h=34+i*21.5
        v=float(q["delta_at_end"])
        axes.extend([text(2,h+4,q["entry"]),text(109,h+4,q["coin"]),
            rect(min(conv(v),conv(0)),h-6,abs(conv(v)-conv(0)),12,TEAL if v>=0 else ORANGE),
            text(635,h+4,f"{v:+.2f}".replace("-","−"),"end","key" if v>=0 else "ochre")])
    return chart("十笔相对现金的期末差额，有四笔正贡献。",axes,248)


def executions(base):
    rows=[r for r in read_csv(base,"reprice_cases") if r["method"]=="small100"
        and float(r["retained"])==1 and float(r["slip"])==.0005 and int(r["delay_ms"])==3000]
    priced=[r for r in rows if r["status"]=="PRICED"]
    if len(priced)!=7 or any(float(x["delta_at_end"])>=0 for x in priced):
        raise ValueError("recheck statement")
    block=[]
    for r in priced:
        label=r["coin"]+" "+r["entry"][5:7]+" 月" if r["coin"]=="TRIA" else r["coin"]
        n=[float(r[k]) for k in ("funding","basis","fees","net","delta_at_end")]
        n[2]*=-1
        values=[f"{v:+.3f}".replace("-","−") for v in n]
        block.append("<tr><td>"+escape(label)+"</td><td>"+"</td><td>".join(values)+"</td></tr>")
    return "".join(block)


def print_data(base):
    findings(base)
    _,refs=register()
    urls={r["id"]:r["url"] for r in refs}
    page=(PAGES/"fillnote.html").read_text("utf8")
    css=(PAGES/"brief.css").read_text("utf8")
    values={"CSS":css,"EXECUTIONS":executions(base),"CONTRIBUTION":contribution(base)}
    page=re.sub(r"@@([A-Z]+)@@",lambda m:values[m[1]],page)
    page=re.sub(r"\[\[([A-Z][0-9][0-9]) (.+?)\]\]",
          lambda m:'<a href="'+escape(urls[m[1]])+'">'+m[1]+" "+escape(m[2])+"</a>",page)
    if "@@" in page or "[[" in page or "]]" in page:
        raise ValueError("unresolved reference")
    return page


if __name__=="__main__":
    f=ROOT/"output/ui55/fillnote.html"
    f.parent.mkdir(exist_ok=True,parents=True)
    f.write_bytes(print_data(RESULTS).encode("utf8"))
    print("A4 supplement",f.name)
