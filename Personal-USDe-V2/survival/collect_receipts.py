"""Public, final funding events for the 2026-12-27 observation window."""
import asyncio
import argparse
from pathlib import Path
from lab.public import read, now, save
from .collect_history import load_range, History, CAPTURE, END, HOUR

EARLY=("INIT","SONIC","PIEVERSE","ZEREBRO","GMT","TA","ARX","APEX","BTC","ETH","SOL","FIGHT","SUI")


async def capture(dest,phase):
    stop=END+(12 if phase=="mid" else 16)*HOUR+2*60000
    if now()<stop:
        raise ValueError("wait until at least two minutes after this observed event")
    spec=read(CAPTURE/"pulse"/"spec.json.gz")
    api=History(pace=1.65)
    names=[(cat,c) for cat,allnames in [("linear",spec["linear"]["pairs"]),("inverse",spec["inverse"])]
           for c in sorted(allnames,key=lambda c:(c not in EARLY,c))]
    if phase=="mid":
        # Capture every instrument whose previously displayed schedule targeted noon.
        from .pulse import observations, time_span
        signal=[x for x in observations() if "error" not in x and time_span(x)[1]<=END+12*HOUR-900000][-1]
        names=[(cat,c) for cat,c in names if signal[cat].get(c) and signal[cat][c][7]
               and int(signal[cat][c][7])==END+12*HOUR]
    dest.mkdir(exist_ok=True,parents=True)
    gaps=[]
    for i,(cat,c) in enumerate(names):
        p=dest/(cat+"-"+c+".json.gz")
        if p.exists():
            continue
        try:
            data=await load_range(api,cat,c,"fund",HOUR,END+10*HOUR,stop)
            save(p,data)
            if i%50==0 or c in EARLY:
                print(i+1,len(names),cat,c,data["rows"][-1:],flush=True)
        except Exception as exc:
            gaps.append(dict(category=cat,coin=c,t=now(),error=repr(exc)[:160]))
            save(dest/("gaps-"+str(gaps[0]["t"])+".json"),gaps)
            if api.client.stop_hosts or "10006" in str(exc) or len(gaps)>=3:
                raise
    print("complete",len(names)-len(gaps),"gaps",len(gaps),flush=True)
    if gaps:
        raise SystemExit(2)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("phase",choices=("mid","full"))
    cli.add_argument("dest",type=Path)
    args=cli.parse_args()
    asyncio.run(capture(args.dest,args.phase))
