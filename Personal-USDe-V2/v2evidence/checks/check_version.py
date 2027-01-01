from survival.intraday import read,CAPTURE,load,schedule,signals,pages,rates
from collections import Counter
plan=read(CAPTURE/"m15"/"plan.json.gz")
dates=plan["tickets"]
markets,_=load("Bybit","linear")
recompute=schedule(signals(markets),rates())
print(len(dates),len(recompute),[list(a) for a in pages(recompute)]==plan["pages"])
if len(dates)==len(recompute):
 diff=[(k,x[k],y[k]) for x,y in zip(dates,recompute) for k in x if x[k]!=y[k]]
 print('differences',Counter(x[0] for x in diff),str(diff[:1])[:205])
 print(max((abs(x-y) for k,x,y in diff if isinstance(x,float)),default=None))
