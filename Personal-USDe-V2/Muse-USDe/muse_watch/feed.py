"""Market input normalizer. Every reconnect discards the old book and partial tick state."""
from __future__ import annotations
from collections import Counter, deque
from .config import number, positive


def stamp(x):
    t=number(x,1_500_000_000_000,4_300_000_000_000)
    if int(t)!=t:
        raise ValueError("bad market clock")
    return int(t)


def bbo(b,a,bq,aq):
    bid,ask=positive(b),positive(a)
    if bid>=ask:
        raise ValueError("locked or crossed book")
    return dict(bid=bid,ask=ask,bid_qty=positive(bq),ask_qty=positive(aq))


def derivative(x):
    row=bbo(x["bid1Price"],x["ask1Price"],x["bid1Size"],x["ask1Size"])
    row.update(mark=positive(x["markPrice"]),index=positive(x["indexPrice"]),
               rate=number(x["fundingRate"],-1,1),next=stamp(x["nextFundingTime"]))
    for dst,src in (("oi","singleOpenInterest"),("period","fundingIntervalHour")):
        row[dst]=number(x[src],0) if x.get(src) not in (None,"") else None
    return row


class Feed:
    def __init__(self,cfg):
        self.cfg=cfg
        self.active=set()
        self.message_clock={}
        self.status={}
        self.count=Counter()
        self.last={}
        self.raw={}
        self.peak={}
        self.adl={}
        self.adl_time={}
        self.rest_pool={}
        self.rest_at=0
        self.pool_modes={}
        self.pool_status='WAITING'
        self.forbidden=False
        self.liq={}
        self.since={}
        self.missing=set()
        self.instruments={k:set() for k in cfg.sources}
        for kind,c,sym in cfg.pairs:
            self.instruments[kind].add(sym)
        self.instruments["spot"]={c+"USDT" for c in set(cfg.coins)|{"USDC","USDE"}}
        if cfg.reference:
            self.instruments["ref"]={c+"-USDT" for c in cfg.reference}
        self.sequence={}

    def clear(self,k,why="RECONNECTING"):
        self.active.discard(k)
        self.status[k]=why
        self.adl_time.pop(k,None)
        self.message_clock.pop(k,None)
        self.since.pop(k,None)
        for d in (self.last,self.raw,self.peak,self.adl,self.sequence,self.liq):
            for key in list(d):
                if key[0]==k:
                    d.pop(key)
        self.missing={key for key in self.missing if key[0]!=k}

    def connected(self,k,now):
        self.clear(k,"WAITING_SNAPSHOT")
        self.active.add(k)
        self.since[k]=now
        self.count[k+"_connections"]+=1

    def receive(self,k,obj,now):
        if k not in self.active:
            raise ValueError("inactive connection")
        if not isinstance(obj,dict):
            raise ValueError("message not a mapping")
        self.count[k+"_messages"]+=1
        if k=="ref":
            if obj.get("event")=="error":
                raise ValueError("reference subscription rejected")
            if "event" in obj:
                return
            if obj["arg"]["channel"]!="tickers":
                raise ValueError("reference topic")
            for x in obj["data"]:
                sym=x["instId"]
                if sym not in self.instruments[k] or obj["arg"]["instId"]!=sym:
                    raise ValueError("unexpected reference symbol")
                self._quote(k,sym,stamp(x["ts"]),now,bbo(x["bidPx"],x["askPx"],x["bidSz"],x["askSz"]))
            return
        if "topic" not in obj:
            if obj.get("success") is False:
                raise ValueError("subscription rejected")
            return
        topic=obj["topic"]
        ts=stamp(obj["ts"])
        typ=obj["type"]
        raw=obj["data"]
        if typ not in ("snapshot","delta"):
            raise ValueError("bad envelope")
        if ts>now+2000:
            raise ValueError("exchange clock ahead")
        if topic.startswith("adlAlert."):
            expected="adlAlert."+("inverse" if k=="inverse" else "USDT")
            if topic!=expected or k=="spot" or not isinstance(raw,list):
                raise ValueError("ADL topic")
            if ts<self.adl_time.get(k,0):
                raise ValueError("regressive pool update")
            if typ=="snapshot":
                self.adl={key:v for key,v in self.adl.items() if key[0]!=k}
            elif k not in self.adl_time:
                raise ValueError("partial pool before snapshot")
            for x in raw:
                if x["s"] in self.instruments[k]:
                    key=k,x["s"]
                    self.adl[key]={**self.adl.get(key,{}),**x}
            self.adl_time[k]=ts
            self.count["pool_frames"]+=1
            return
        sym=topic.rsplit(".",1)[-1]
        if sym not in self.instruments[k]:
            raise ValueError("unsolicited pair")
        key=k,sym
        if topic=="allLiquidation."+sym and k in ("linear","inverse"):
            buf=self.liq.setdefault(key,deque(maxlen=2000))
            for x in raw:
                t=stamp(x["T"])
                if x["s"]!=sym or x["S"] not in ("Buy","Sell") or not 0<=now-t+2000<65000:
                    continue
                # p is a reported bankruptcy price; this is a severity proxy only.
                size=positive(x["v"])*(positive(x["p"]) if k=="linear" else 1.)
                buf.append((t,x["S"],size))
                self.count["reported_liquidations"]+=1
            return
        if k=="spot" and topic=="orderbook.1."+sym:
            if typ!="snapshot" or raw["s"]!=sym:
                raise ValueError("not a complete L1")
            if not raw["a"] or not raw["b"]:
                self.last.pop(key,None)
                self.missing.add(key)
                return
            b,a=raw["b"][0],raw["a"][0]
            sample=bbo(b[0],a[0],b[1],a[1])
        elif k in ("inverse","linear") and topic=="tickers."+sym:
            if raw.get("symbol")!=sym:
                raise ValueError("ticker identity")
            seq=int(obj["cs"])
            if seq<self.sequence.get(key,0):
                raise ValueError("nonmonotone topic")
            if typ=="delta" and key not in self.raw:
                raise ValueError("delta without snapshot")
            if key in self.last and ts<self.last[key]["ts"]:
                raise ValueError("regressive ticker clock")
            self.sequence[key]=seq
            row=dict(raw) if typ=="snapshot" else {**self.raw[key],**raw}
            self.raw[key]=row
            try:
                sample=derivative(row)
            except (TypeError,KeyError,ArithmeticError,ValueError):
                self.last.pop(key,None)
                self.missing.add(key)
                return
        else:
            raise ValueError("unrecognized public feed")
        self._quote(k,sym,ts,now,sample)

    def _quote(self,k,sym,t,now,row):
        if t>now+2000:
            raise ValueError("clock ahead")
        key=k,sym
        old=self.last.get(key)
        if old and t<old["ts"]:
            raise ValueError("regressive quote")
        row.update(ts=t,received=now,mid=(row["ask"]+row["bid"])/2)
        self.last[key]=row
        self.message_clock[k]=now
        self.status[k]="PUBLIC_DATA"
        self.missing.discard(key)
        self.count[k+"_quotes"]+=1
        if "mark" in row:
            p=row["mark"]
            lo,hi=self.peak.get(key,(p,p))
            self.peak[key]=(min(p,lo),max(p,hi))

    def fresh(self,k,sym,now):
        row=self.last.get((k,sym))
        ttl={"ref":20000,"spot":12000,"linear":10000,"inverse":10000}[k]
        if (row and k in self.active and -2000<=now-row["ts"]<=ttl and
            0<=now-row["received"]<=ttl):
            return row
        return None
