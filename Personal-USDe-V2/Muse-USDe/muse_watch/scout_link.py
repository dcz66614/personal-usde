"""Private-VM snapshot source. No ability to send anything to the public collector."""
from __future__ import annotations
import argparse
import asyncio
from pathlib import Path
import time
from .account_stream import Monitor,send_local
from .binance_link import exposure
from .account_risk import BOUNDS
from .config import iso,ms
from .scout import VENUES


async def linked(args,emit=send_local):
    venue=args.venues[0]
    args.products=("UM","CM")
    args.focus=()
    args.reserve=.02
    args.limit=.03
    args.debit_low=.05
    args.payments=1
    args.interval=30
    failed=False

    def output(row):
        nonlocal failed
        if row.get("phase")=="SNAPSHOT":
            if row["state"]=="DATA_GAP":
                failed=True
            else:
                row=dict(row,mark_ref=exposure(m.tracker.last,venue))
        emit(row)

    m=Monitor(venue,args,output)
    end=time.monotonic()+args.seconds
    if args.poll_only:
        await m.read_account(end)
    else:
        failed=await m.run(end) or failed
    return 2 if failed else 0


def main(argv=None):
    p=argparse.ArgumentParser(description="在受信任的 VM 上合并同平台账户和公开行情")
    p.add_argument("--venues",nargs=1,choices=VENUES,required=True)
    p.add_argument("--seconds",type=int,required=True)
    p.add_argument("--details",action="store_true")
    p.add_argument("--poll-only",action="store_true")
    p.add_argument("--public-root",type=Path)
    a=p.parse_args(argv)
    if not 30<=a.seconds<=86400 or a.public_root and (a.venues!=["Bybit"] or a.poll_only):
        p.error("check observer mode")
    try:
        return asyncio.run(linked(a))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        send_local(dict(utc=iso(ms()),source="GET",phase="SNAPSHOT",venue=a.venues[0],
                        state="DATA_GAP",priority=3,issue="UNAVAILABLE",error=type(exc).__name__,**BOUNDS))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
