"""One and three calendar days after the T34 invitations. No re-selection."""
from .collect_ladder_ticks import (chosen,brief,DAY,START,END,CAPTURE,Archive,archive,job,local,read,save)


def deferred(r,lag):
    if lag not in (1,3):
        raise ValueError("one or three calendar days only")
    row=dict(r,entry=r["entry"]+lag*DAY)
    if not START<=r["entry"]<row["entry"]<=row["sale"]-300000-14*DAY<END:
        raise ValueError("calendar")
    return row


def items(out):
    allrows={}
    for x in chosen(out):
        for lag in (1,3):
            row=deferred(brief(x),lag)
            for kind in ("inverse","spot_entry"):
                key=job(row,kind)
                p=path(row,kind,lag)
                item=dict(row=row,kind=kind,lag=lag,file=p.name)
                if allrows.setdefault(key,item)!=item:
                    raise ValueError("duplicate route")
    if len(allrows)!=72 or len(set(x["file"] for x in allrows.values()))!=72:
        raise ValueError("invitation set")
    return list(allrows.values())


def path(row,kind,lag):
    if lag not in (1,3) or kind not in ("inverse","spot_entry"):
        raise ValueError("scope")
    return CAPTURE/"shift"/(str(lag)+"-"+local(CAPTURE,row,kind).name)


def fetch(out,root):
    if root.resolve()!=CAPTURE/"shift":
        raise ValueError("dedicated destination")
    root.mkdir(exist_ok=True,parents=True)
    plan=items(out)
    log=root/"plan.json"
    if log.exists() and read(log)!=plan:
        raise ValueError("changed dates")
    if not log.exists():
        save(log,plan)
    api=Archive(3.2)
    try:
        for i,y in enumerate(plan):
            dest=root/y["file"]
            if dest.exists():
                continue
            data=archive(api,y["kind"],y["row"])
            save(dest,data)
            print(i+1,dest.name,data["status"],len(data.get("rows",[])),flush=True)
    finally:
        api.stop()
        print("requests",api.total,flush=True)


if __name__=="__main__":
    from pathlib import Path
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("root",type=Path)
    a=p.parse_args()
    fetch(a.out,a.root)
