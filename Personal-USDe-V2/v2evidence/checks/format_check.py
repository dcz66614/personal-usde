"""Integrity checks on released research artifacts only, no credentials or network."""
import csv,gzip,json,sys
from pathlib import Path
from collections import Counter
from hashlib import sha256
csv.field_size_limit(100000000)
def stats(p):
    out=sha256()
    count=0
    with gzip.open(p,'rb') as fh:
        while b:=fh.read(1024*1024):
            out.update(b)
            count+=len(b)
    if not count: raise ValueError("empty "+p.name)
    return count
def verify_rows(p):
    with p.open('r',encoding='utf-8-sig',newline='') as f:
        rows=csv.reader(f,strict=True)
        line=next(rows)
        n=len(line)
        if n==0 or not all(line) or len(set(line))!=n: raise ValueError("header "+p.name)
        j=0
        for j,r in enumerate(rows,1):
            if len(r)!=n: raise ValueError((p.name,j,n,len(r)))
        return j
def reject(k):
    raise ValueError(k)
counts=Counter()
errors=[]
def audit(base,mode):
    for f in sorted(base.rglob("*")):
        if base.name=="v2data" and (f.parts[1] in ("muse","sentinel")) != (mode=="last"):
            continue
        if f.suffix not in ('.gz','.json','.csv') or not f.is_file():
            continue
        counts[f.suffix]+=1
        try:
            if f.suffix==".gz": counts["uncompressed"]+=stats(f)
            elif f.suffix==".csv": counts["data_rows"]+=verify_rows(f)
            else:
                json.loads(f.read_text(encoding="utf-8-sig"),parse_constant=reject)
                counts["parsed"]+=1
        except (ValueError, StopIteration, OSError, csv.Error) as ex:
            errors.append([f.name,type(ex).__name__,str(ex)[:110]])
if sys.argv[1]=="inputs": audit(Path("v2data"),"closed")
elif sys.argv[1]=="interim": audit(Path("v2results"),"interim")
elif sys.argv[1]=="last":
    audit(Path("v2data"),"last")
    audit(Path("v2results"),"last")
    audit(Path("v2evidence"),"last")
else: raise ValueError("check name")
print(dict(counts),"exceptions",len(errors),errors[:8])
sys.exit(2 if errors else 0)
