"""Create a self-contained, offline Chinese dashboard from the shipped data."""
import argparse
import csv
import html
import json
import re
from pathlib import Path

from lab.public import DATA, VENUES, read
from lab.risk import tables
from .analyze import ROOT


def rich(s):
    s = html.escape(s)
    s = re.sub(r"\[([^\]]+)\]\((https://[^)]+)\)", r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>', s)
    return re.sub(r"\*\*(.*?)\*\*", r"<strong>\1</strong>", s)


def article():
    """Only the small subset used in the local, authored report."""
    out, group, count = [], "", 0
    for line in (ROOT / "研究报告.md").read_text(encoding="utf-8").splitlines() + [""]:
        if line.startswith("# "):
            continue
        if group == "table" and not line.startswith("|"):
            out.append("</tbody></table></div>")
            group = ""
        if group == "list" and not line.startswith("- "):
            out.append("</ul>")
            group = ""
        if not line:
            continue
        if line.startswith("## "):
            if count:
                out.append("</section>")
            count += 1
            out.append(f'<section id="ch{count}"><h2>{rich(line[3:])}</h2>')
        elif line.startswith("### "):
            out.append("<h3>" + rich(line[4:]) + "</h3>")
        elif line.startswith("|"):
            if line.startswith("|---"):
                continue
            tag = "td" if group else "th"
            if not group:
                out.append('<div class="scroll"><table><thead>')
            cells = [rich(x.strip()) for x in line[1:-1].split("|")]
            out.append("<tr>" + "".join(f"<{tag}>{x}</{tag}>" for x in cells) + "</tr>")
            if not group:
                out.append("</thead><tbody>")
            group = "table"
        elif line.startswith("- "):
            if not group:
                out.append("<ul>")
            group = "list"
            out.append("<li>" + rich(line[2:]) + "</li>")
        else:
            out.append("<p>" + rich(line) + "</p>")
    return "\n".join(out) + "</section>"


def csvdata(path):
    with path.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def number(x):
    return None if x is None else round(float(x),8)


def content(evidence):
    r = read(evidence / "results.json")
    instruments = []
    tier_data = {}
    for v in VENUES[:2]:
        t = tables(v,read(DATA / "panel" / (v+"-tiers.json.gz"))["result"])
        tier_data[v] = {c: [[number(lo),number(hi),number(w)] for lo,hi,w in seq]
                        for c,seq in t.items() if seq}
    for row in csvdata(evidence / "wide_weekly.csv"):
        if row["reason"] == "OK":
            instruments.append([row["venue"],row["coin"],*[number(row[f"W{i}_bp"]) for i in range(1,5)],
                                number(row["total_bp"])])
    shock = read(DATA / "catalog/event-USDE.json.gz")["n_sc"]["ohlc"]
    return dict(universe=instruments, tiers=tier_data, paths=r["paths"],
                core=r["tape"]["depth"], tail=r["tail"]["depth"], cases=r["tail"]["rows"],
                lows=[number(i[3]) for i in shock], closes=[number(i[4]) for i in shock],
                begin=r["tape"]["start"][11:19], end=r["tape"]["end"][11:19],
                rounds=r["tape"]["rounds"])


def render(evidence, dest):
    payload = json.dumps(content(Path(evidence)),ensure_ascii=False,separators=(",",":")).replace("<","\\u003c")
    template = Path(__file__).with_name("view.html.in").read_text(encoding="utf-8")
    rendered = template.replace("<!--ARTICLE-->",article()).replace("/*DATA*/",payload)
    Path(dest).write_text(rendered,encoding="utf-8",newline="\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("evidence",nargs="?",default="evidence")
    p.add_argument("dest",nargs="?",default="先看这里.html")
    a = p.parse_args()
    render(a.evidence,a.dest)
