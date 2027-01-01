"""Four public Treasury XML years. Keep quotation dates and maturities together."""
from pathlib import Path
import time
from .collect_rates import BILL,get,END,ElementTree
from .common import CAPTURE,save,read


def collect():
    root=CAPTURE/"curve"
    root.mkdir(exist_ok=True)
    cached=read(CAPTURE/"macro"/"t_bill.json.gz")
    for y in (2026,2025,2024,2023):
        p=root/(str(y)+".json.gz")
        if not p.exists():
            raw,meta=get(BILL+str(y))
            data={}
            for x in ElementTree.fromstring(raw).findall(".//{*}properties"):
                day=x.findtext("{*}INDEX_DATE")[:10]
                if day>=str(END):
                    continue
                if day in data:
                    raise ValueError("duplicate date")
                data[day]={r.tag.split("}")[-1]:r.text for r in x if r.text}
            save(p,dict(rows=data,source=meta))
            time.sleep(.8)
        z=read(p)
        year={d:r["ROUND_B1_YIELD_13WK_2"] for d,r in z["rows"].items()
              if "2023-12-20"<=d and r.get("ROUND_B1_YIELD_13WK_2")}
        prior={d:v for d,v in cached["rows"].items() if d[:4]==str(y)}
        if year!=prior:
            raise ValueError("13w source revision")
        print(y,len(year),min(year),max(year))


if __name__=="__main__":
    collect()
