"""Local post-run receipt summary, without market text, credentials or account amounts."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from .config import dumps,iso
from .receipt import lines,read_shift,MODE,CHANNELS

PRIVATE=frozenset(("Binance","Bybit","OKX","Coinbase","Robinhood","Hyperliquid","Local"))
ALLOWED=sorted(x for x in CHANNELS if x!="session" and not x.endswith("_vs_mark"))


def merged_ms(pairs):
    """Duration of the union of the half-open time intervals, in milliseconds."""
    total=0
    right=None
    for a,b in sorted(pairs):
        if not (type(a) is int and type(b) is int and a<=b):
            raise ValueError("interval")
        total+=b-a if right is None else max(0,b-max(a,right))
        right=b if right is None else max(right,b)
    return total


def info(p):
    s=p.stat()
    return s.st_size,s.st_mtime_ns,s.st_ino


def handover(path,*,hours=24.,expected=(),now=None):
    path=Path(path)
    if not 0<hours<=48 or not set(expected)<=set(ALLOWED):
        raise ValueError("bounds")
    before=info(path)
    proof=read_shift(path,hours=hours,now=now,limit=1)
    start={}
    finish={}
    pending={}
    durations=[]
    by_lane={}
    starts=None
    first=None
    urgent=Counter()
    uncertain=Counter()
    latest=[]
    issues=set(proof["issues"])
    for i,(r,t) in enumerate(lines(path),1):
        tag,name=r["kind"],r["channel"]
        if i==1:
            if tag!="START" or name!="session" or not r["lanes"]:
                raise ValueError("receipt header")
            first=t
            starts=set(r["lanes"])
            by_lane={c:[] for c in starts}
            continue
        if r["priority"]==3:
            urgent[name]+=1
            latest.append(dict(seq=i,utc=iso(t),lane=name,origin=r["origin"],tags=r["tags"]))
            latest=latest[-8:]
        if set(r["tags"])&{"CHECK_DATA_GAP","LABEL_UNAVAILABLE","ACCOUNT_VISIBILITY_UNCERTAIN",
                           "UNKNOWN_THRESHOLD","UNOBSERVED_MARK","UNKNOWN_SPREAD"}:
            uncertain[name]+=1
        if tag=="START":
            start[name]=t
        if tag=="ENDED":
            finish[name]=t
        if tag in ("STALE","RECEIVING_AGAIN") and (name not in start or name in finish):
            raise ValueError("outside component interval")
        if tag=="STALE":
            for key in r["missing"]:
                pending[name,key]=t
        elif tag=="RECEIVING_AGAIN":
            for key in r["receiving"]:
                interval=(pending.pop((name,key)),t)
                by_lane[name].append(interval)
                durations.append(interval)
    if not starts or before!=info(path) or proof["records"]!=i:
        raise ValueError("receipt changed")
    for (name,key),timestamp in pending.items():
        interval=(timestamp,finish.get(name,t))
        durations.append(interval)
        by_lane[name].append(interval)
    if pending:
        issues.add("NO_RECORDED_RECOVERY")
    if uncertain:
        issues.add("REVIEW_UNCERTAIN_ROWS")
    if set(expected)-starts:
        issues.add("REQUESTED_LANE_ABSENT")
    if set(finish)!=starts or set(start)!=starts:
        issues.add("LIFECYCLE_INCOMPLETE")
    lanes=[]
    for name in sorted(starts):
        end=proof["ended"].get(name,{})
        duration=finish[name]-start[name] if name in start and name in finish else None
        lanes.append(dict(channel=name,elapsed_s=duration/1000 if duration is not None else None,
              ended=name in finish,exit_code=end.get("exit_code"),observed_rows=end.get("observed_rows"),
              stale_union_ms=merged_ms(by_lane[name]),unknown_rows=uncertain[name],level3_rows=urgent[name]))
    if starts&PRIVATE and not proof.get("ended"):
        issues.add("ACCOUNT_LANES_UNVERIFIED")
    if urgent:
        issues.add("REVIEW_PRIORITY_3")
    span=merged_ms(durations)
    if not 0<=span<=t-first:
        raise ValueError("gap bounds")
    return dict(first=proof["first"],last=proof["last"],target_hours=hours,
                elapsed_s=proof["elapsed_s"],records=proof["records"],terminal=proof["terminal"],
                exit_code=proof["session_exit"],last_heartbeat=proof["last_heartbeat"],
                largest_heartbeat_span_ms=proof["largest_heartbeat_span_ms"],
                stale_union_ms=span,source_sum_ms=sum(b-a for a,b in durations),
                stale_intervals=len(durations),unrecovered_sources=len(pending),
                missing_requested=sorted(set(expected)-starts),account_lanes=sorted(starts&PRIVATE),
                level3_rows=sum(urgent.values()),latest_level3=latest,uncertain_rows=sum(uncertain.values()),
                issues=sorted(issues),lanes=lanes,coverage_confirmed=False,
                delivery_confirmed=False,liquidation_confirmed=False,**MODE)


def markdown(v):
    def fmt(x):
        return str(x) if x is not None else "未知"
    def labels(x):
        return "、".join(x) if x else "无"
    def seconds(x):
        return f"{x/1000:.3f}"
    title="需要复核" if v["issues"] else "记录已核对"
    account="本轮计划的账户通道为 "+labels(v["account_lanes"]) if v["account_lanes"] else "本轮没有账户通道"
    notes=[
        "# Muse 观察交接 · "+title,
        v["first"]+" 至 "+v["last"]+"，按 UTC。目标 "+str(v["target_hours"])+" 小时，记录跨度 "+
        str(v["elapsed_s"])+" 秒。共 "+str(v["records"])+" 行，终态 "+fmt(v["terminal"])+
        "，程序返回码 "+fmt(v["exit_code"])+"。",
        "**优先查验**　三级记录 "+str(v["level3_rows"])+" 行，带不确定性标签的记录 "+
        str(v["uncertain_rows"])+" 行。两类可能重叠，均不能视作独立事故数。",
        "**已记录的信号过期**　按来源相加 "+seconds(v["source_sum_ms"])+" 秒，合并重叠时段后 "+
        seconds(v["stale_union_ms"])+" 秒。没有记录恢复的来源 "+str(v["unrecovered_sources"])+" 个。",
        "最后心跳 "+fmt(v["last_heartbeat"])+"，最长心跳间隔（含首尾） "+
        seconds(v["largest_heartbeat_span_ms"])+" 秒。"+account+
        "。"+("未记录的指定通道有 "+labels(v["missing_requested"])+"。" if v["missing_requested"] else ""),
        "复核项　"+labels(v["issues"]),
        "| 通道 | 进程跨度（秒） | 核对行数 | 已报过期（秒） | 三级记录 | 返回码 |\n"
        "|---|---:|---:|---:|---:|---:|\n"+
        "\n".join("| "+" | ".join(map(fmt,(r["channel"],r["elapsed_s"],r["observed_rows"],
           seconds(r["stale_union_ms"]),r["level3_rows"],r["exit_code"])))+" |" for r in v["lanes"])]
    if v["latest_level3"]:
        notes.append("## 最近的三级记录（最多八条）")
        notes.append("\n".join("- 记录 "+str(a["seq"])+"　"+a["utc"]+"　"+a["lane"]+"　"+
                          a["origin"]+"　"+labels(a["tags"]) for a in v["latest_level3"]))
    notes.append("过期时长只统计明确标记 STALE 到记录恢复的区间。未恢复时截在通道停止或记录末尾。"
                 "无标记时段和心跳缺口可能另有失联，不能据此计算可用率。进程时长无法证明真实行情或账户覆盖。"
                 "请另核原始状态、账户与双腿、逐分钟记录、消息送达及尚未解除的事件。这里没有确认清算、解除风险或发送通知。")
    return "\n\n".join(notes)


def main(argv=None):
    p=argparse.ArgumentParser(description="汇总一次已结束的本地观察，仅核对元数据")
    p.add_argument("file",type=Path)
    p.add_argument("--hours",type=float,default=24.)
    p.add_argument("--expect",nargs="+",choices=ALLOWED,default=[])
    p.add_argument("--json",action="store_true")
    a=p.parse_args(argv)
    try:
        result=handover(a.file,hours=a.hours,expected=a.expect)
        print(dumps(result) if a.json else markdown(result))
        return 2 if result["issues"] else 0
    except (OSError,ValueError,KeyError,TypeError,OverflowError,RecursionError):
        print(dumps(dict(status="RECEIPT_UNVERIFIED",**MODE)) if a.json else
              "交接记录无法验证。请检查文件、时钟和观察进程是否仍在写入，不能推断账户状态。")
        return 2


if __name__=="__main__":
    raise SystemExit(main())
