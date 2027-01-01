from pathlib import Path
from hashlib import sha256
from itertools import zip_longest
import csv,json,math,sys
from decimal import Decimal,InvalidOperation
csv.field_size_limit(20_000_000)
base=Path("v2results")
port=Path("output/portFixed")
files=sorted(p.name for p in base.iterdir() if p.is_file() and not p.name.startswith("sentinel"))
mine=sorted(p.name for p in port.iterdir() if p.is_file())
if files!=mine or len(files)!=416:
    raise ValueError((len(files),len(mine),sorted(set(files)^set(mine))[:10]))
different=[]
hard=[]
count=0
peak=(0,"","")
marker=object()
def compare(x,y,field):
    global count,peak
    if x==y: return
    if type(x)==type(y) and isinstance(x,(list,dict)):
        keys=sorted(set(x)|set(y)) if isinstance(x,dict) else range(max(len(x),len(y)))
        for k in keys:
            try: a,b=x[k],y[k]
            except (KeyError,IndexError):
                hard.append([name,field+"."+str(k),"missing"])
                return
            compare(a,b,field+"."+str(k))
        return
    if isinstance(x,str) and isinstance(y,str) and x[:1] in ('[','{') and x[:1]==y[:1]:
        try: a,b=json.loads(x),json.loads(y)
        except ValueError: pass
        else:
            compare(a,b,field)
            return
    if type(x)==type(y) and type(x) in (float,str,int):
        try:
            a,b=Decimal(str(x)),Decimal(str(y))
            if a.is_finite() and b.is_finite() and ('.' in str(x) or '.' in str(y) or 'e' in str(x).lower() or 'e' in str(y).lower()):
                count+=1
                err=float(abs(a-b)/max(1,abs(a),abs(b)))
                if err>peak[0]: peak=(err,name,field)
                if err<=1.e-8: return
        except (ValueError,InvalidOperation): pass
    hard.append((name,field,str(x)[:65],str(y)[:65]))
for name in files:
    a,b=base/name,port/name
    if sha256(a.read_bytes()).digest()==sha256(b.read_bytes()).digest(): continue
    different.append(name)
    with a.open("r",encoding="utf-8-sig",newline="") as fa,b.open("r",encoding="utf-8-sig",newline="") as fb:
        if a.suffix==".csv":
            for i,(x,y) in enumerate(zip_longest(csv.reader(fa),csv.reader(fb),fillvalue=None)):
                if x!=y: compare(x,y,str(i+1))
        elif a.suffix==".json": compare(json.load(fa),json.load(fb),"")
        else: hard.append((name,"other"))
        if len(hard)>1000: break
print("files",len(files),"unequal",len(different),different[:6],"numeric differences",count,"peak",peak,"material",len(hard),hard[:4])
if hard: sys.exit(2)
