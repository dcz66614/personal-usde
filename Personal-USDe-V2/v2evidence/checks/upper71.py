from pathlib import Path
from survival.sentinel import evaluate,LINES,census,timing,nonhit,EPS,read,DIRECTORY,export_csv
from survival.reproduce import offline
with offline():
    records=read(DIRECTORY/"inventory.json.gz")["records"]
    high=[evaluate(x) for x in records if x["group"]=="allhigh"]
    assert len(high)==1005
    stats=census()
    rows=[]
    for rule in ("height130","height150","height150_pace"):
        for line,k in LINES.items():
            hit=[x for x in high if x["ratio"]>=k-EPS]
            assert len(hit)==stats[line]
            row=dict(rule=rule,line=line,level=k,events=len(hit),other_days=stats["N"]-len(hit),
                     **timing(hit,rule,line),**nonhit(rule,line,[],high,stats))
            rows.append(row)
            print(rule,line,*(row[y] for y in ("events","gaps","strict_1","strict_5","strict_15","false_low","false_high")))
    folder=Path("output/upper71")
    folder.mkdir()
    export_csv(folder/"sentinel_summary.csv",rows)
