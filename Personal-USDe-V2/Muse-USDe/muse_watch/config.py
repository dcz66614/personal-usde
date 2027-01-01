"""Hard-coded public destinations and a closed, unprivileged configuration schema."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import json
import math
import time
import re

VERSION="2.1"
URL={"spot":"wss://stream.bybit.com/v5/public/spot",
     "linear":"wss://stream.bybit.com/v5/public/linear",
     "inverse":"wss://stream.bybit.com/v5/public/inverse",
     "ref":"wss://ws.okx.com/ws/v5/public"}
BASE=Path(__file__).resolve().parents[1]
CONFIG=BASE/"watch.json"
WATCH_LIST=frozenset(("inverse","linear","reference"))
FROZEN=dict(paper_only=True,live=False,broker_submission=False,account_known=False,
            permission="PUBLIC_READ_ONLY",orders_allowed=False)
LIMITS={"basis":(.0001,.10),"mark_index":(.0001,.10),"stablecoin":(.0005,.05),
        "rise_5s":(.002,.3),"rise_60s":(.003,.5),"oi_5m":(.01,1.),
        "wide_bp":(1.,500.),"negative_rate":(-.1,-.000001),"near_funding_minutes":(5,180)}


def ms():
    return time.time_ns()//1000000


def iso(t):
    return datetime.fromtimestamp(t/1000,timezone.utc).isoformat(timespec="milliseconds")


def number(v,lo=-1.e25,hi=1.e25):
    if isinstance(v,bool) or v is None:
        raise ValueError("missing number")
    z=float(v)
    if not math.isfinite(z) or not lo<=z<=hi:
        raise ValueError("invalid numeric range")
    return z


def positive(v):
    return number(v,1.e-20)


def reject_dup(pairs):
    m={}
    for k,v in pairs:
        if k in m:
            raise ValueError("duplicate field")
        m[k]=v
    return m


def dumps(data):
    return json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":"))


def code(c):
    if not isinstance(c,str) or not re.fullmatch("[A-Z0-9]{1,16}",c):
        raise ValueError("invalid coin")
    return c


@dataclass(frozen=True)
class Config:
    inverse:tuple
    linear:tuple
    reference:tuple
    thresholds:dict
    paper:tuple
    acknowledged_news:tuple

    @property
    def coins(self):
        return tuple(sorted(set(self.inverse)|set(self.linear)))

    @property
    def sources(self):
        return tuple(v for v in URL if v=="spot" or v=="ref" and self.reference
                     or v=="linear" and self.linear or v=="inverse" and self.inverse)

    @property
    def pairs(self):
        return tuple([("inverse",c,c+"USD") for c in self.inverse]+
                     [("linear",c,c+"USDT") for c in self.linear])

    def topics(self,k):
        if k not in self.sources:
            raise ValueError("source not enabled")
        if k=="spot":
            return ["orderbook.1."+c+"USDT" for c in sorted(set(self.coins)|{"USDC","USDE"})]
        if k=="ref":
            return [dict(channel="tickers",instId=c+"-USDT") for c in self.reference]
        contracts=[sym for kind,c,sym in self.pairs if kind==k]
        return (["tickers."+x for x in contracts]+["allLiquidation."+x for x in contracts]+
                ["adlAlert."+("inverse" if k=="inverse" else "USDT")])


def parse(raw):
    if not isinstance(raw,dict) or set(raw)!=WATCH_LIST|{"thresholds","paper","acknowledged_news"}:
        raise ValueError("configuration fields not permitted")
    names={}
    for k in WATCH_LIST:
        x=raw[k]
        if not isinstance(x,list) or len(x)>24 or len(set(x))!=len(x):
            raise ValueError("invalid watch list")
        names[k]=tuple(code(c) for c in x)
    coins=set(names["inverse"])|set(names["linear"])
    if not 1<=len(coins)<=30 or not set(names["reference"])<=coins:
        raise ValueError("missing or excessive coverage")
    rates=raw["thresholds"]
    if not isinstance(rates,dict) or set(rates)!=set(LIMITS):
        raise ValueError("threshold schema")
    limits={key:number(rates[key],*limits) for key,limits in LIMITS.items()}
    paper=raw["paper"]
    reviewed=raw["acknowledged_news"]
    if not isinstance(reviewed,list) or any(not isinstance(h,str) or
            not re.fullmatch(r"[0-9a-f]{20}",h) for h in reviewed):
        raise ValueError("invalid reviewed bulletin key")
    if not isinstance(paper,list) or len(paper)>48:
        raise ValueError("paper scenario count")
    scenarios=[]
    for p in paper:
        if not isinstance(p,dict) or set(p)!={"kind","coin","entry","posted","debit","mm","close"}:
            raise ValueError("invalid scenario fields")
        if p["kind"] not in ("linear","inverse") or p["coin"] not in names[p["kind"]]:
            raise ValueError("scenario market not observed")
        s=dict(kind=p["kind"],coin=p["coin"],entry=positive(p["entry"]),
               posted=number(p["posted"],.001,100),debit=number(p["debit"],0,100),
               mm=number(p["mm"],.0001,.4),close=number(p["close"],0,.1))
        scenarios.append(s)
    if len({(x["kind"],x["coin"]) for x in scenarios})!=len(scenarios):
        raise ValueError("duplicate scenario")
    return Config(**names,thresholds=limits,paper=tuple(scenarios),acknowledged_news=tuple(reviewed))


def load(path=CONFIG):
    if Path(path).stat().st_size>60000:
        raise ValueError("excessive config")
    return parse(json.loads(Path(path).read_text(encoding="utf-8-sig"),object_pairs_hook=reject_dup))
