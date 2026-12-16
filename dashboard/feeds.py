"""Coinbase Exchange public ticker adapter and replay/demo feed."""
import asyncio
from collections import deque
from datetime import datetime, timezone
import json
import logging
import random
import time

import httpx
import websockets

from .config import ASSETS, PAIRS

logger = logging.getLogger(__name__)
WS_URL = "wss://ws-feed.exchange.coinbase.com"
REST_URL = "https://api.exchange.coinbase.com"


def iso_ts(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


class AssetState:
    def __init__(self, asset):
        self.asset = asset
        self.pair = PAIRS[asset]
        self.now = 0.0
        self.price = None
        self.price_text = None
        self.bid = None
        self.ask = None
        self.last_exchange_ts = None
        self.last_receipt_ts = None
        self.last_sequence = None
        self.last_trade_id = None
        self.size = None
        self.candles = {}  # UTC minute-start -> OHLCV; REST completed bars and locally aggregated live bars
        self.ticks = deque(maxlen=20000) # (exchange timestamp, price, size)
        self.accepted = 0
        self.rejected = 0
        self.status = "CONNECTING"
        self.initialized = False
        self.integrity_gap = False
        self.candle_source = "Coinbase 1m REST + local tick aggregation"
        self.last_sample_ts = 0

    def seed_candles(self, rows, now):
        for row in rows:
            ts, low, high, opn, cls, *tail = row
            ts = int(ts)
            # Do not merge partially completed REST buckets with live ticks.
            if ts+60 > now:
                continue
            self.candles[ts]={"time":ts,"open":float(opn),"high":float(high),"low":float(low),
                              "close":float(cls),"volume":float(tail[0]) if tail else 0,"partial":False,"source":"REST"}
        self._trim_candles()
        self.initialized=True

    def _trim_candles(self):
        if len(self.candles)>350:
            for t in sorted(self.candles)[:-320]:
                del self.candles[t]

    def ingest(self, price, event_ts, receipt_ts, size=None, seq=None, trade_id=None, bid=None, ask=None):
        try:
            p=float(price)
            if p<=0 or not (p < float('inf')) or event_ts > receipt_ts+10:
                raise ValueError("Invalid trade")
            if self.last_exchange_ts is not None and event_ts < self.last_exchange_ts-0.01:
                raise ValueError("Out-of-order timestamp")
            if seq is not None and self.last_sequence is not None and seq <= self.last_sequence:
                raise ValueError("Duplicate/out-of-order sequence")
            if trade_id is not None and self.last_trade_id is not None and trade_id <= self.last_trade_id:
                raise ValueError("Duplicate/out-of-order trade")
        except (ValueError,TypeError,OverflowError):
            self.rejected+=1
            return False
        if seq is not None and self.last_sequence is not None and seq > self.last_sequence+1:
            # Ticker feeds may batch matches; this flags the gap but does not prove missing trades.
            self.integrity_gap=True
        self.price=p
        self.price_text=str(price)
        self.size=float(size) if size not in (None,"") else None
        self.last_exchange_ts=event_ts
        self.last_receipt_ts=receipt_ts
        self.last_sequence=seq if seq is not None else self.last_sequence
        self.last_trade_id=trade_id if trade_id is not None else self.last_trade_id
        self.bid=float(bid) if bid else None
        self.ask=float(ask) if ask else None
        self.status="LIVE"
        self.accepted+=1
        self.now=receipt_ts
        self.ticks.append((event_ts,p,self.size))
        bucket=int(event_ts//60)*60
        c=self.candles.get(bucket)
        if c is None:
            self.candles[bucket]={"time":bucket,"open":p,"high":p,"low":p,
                                  "close":p,"volume":self.size or 0,"partial":True,"source":"LOCAL"}
        elif c["source"]=="LOCAL":
            c["high"]=max(c["high"],p)
            c["low"]=min(c["low"],p)
            c["close"]=p
            c["volume"]+=self.size or 0
        # REST history is never modified; starts at new UTC minute.
        for t in self.candles:
            if t < bucket:
                self.candles[t]["partial"]=False
        self._trim_candles()
        return True

    def recent_candles(self, interval=60, limit=200):
        data=sorted(self.candles.values(),key=lambda c:c["time"])
        if interval==60:
            return data[-limit:]
        agg={}
        for c in data:
            bucket=c["time"]//interval*interval
            if bucket not in agg:
                agg[bucket]={**c,"time":bucket}
            else:
                d=agg[bucket]
                d["high"]=max(d["high"],c["high"])
                d["low"]=min(d["low"],c["low"])
                d["close"]=c["close"]
                d["volume"]+=c["volume"]
                d["partial"] = c["partial"] or d["partial"]
                d["source"]="Aggregated"
        return list(agg.values())[-limit:]


async def warm_start(states):
    async with httpx.AsyncClient(timeout=12.0,headers={"User-Agent":"ReadOnly-Crypto-Signal-Dashboard/1.0"}) as client:
        async def bootstrap(a):
            try:
                r = await client.get(f"{REST_URL}/products/{PAIRS[a]}/candles",params={"granularity":60})
                r.raise_for_status()
                rows=r.json()
                if not isinstance(rows,list):
                    raise ValueError("Malformed candles")
                states[a].seed_candles(rows,time.time())
                logger.info("Seeded %s with %s completed candles",a,len(states[a].candles))
            except (httpx.HTTPError,ValueError) as exc:
                logger.warning("Warm start failed for %s: %s",a,exc)
        await asyncio.gather(*(bootstrap(a) for a in ASSETS))


async def coinbase_stream(states, stop: asyncio.Event, on_tick):
    delay=1.0
    while not stop.is_set():
        try:
            async with websockets.connect(WS_URL,ping_interval=20,ping_timeout=20,max_size=2**20) as ws:
                await ws.send(json.dumps({"type":"subscribe","product_ids":[PAIRS[a] for a in ASSETS],
                                          "channels":["ticker","heartbeat"]}))
                delay=1.0
                for state in states.values():
                    state.status="CONNECTING"
                async for raw in ws:
                    if stop.is_set():
                        break
                    try:
                        msg=json.loads(raw)
                        if msg.get("type")=="ticker":
                            pair=msg.get("product_id","")
                            asset=pair.split("-")[0]
                            if asset not in states or pair!=PAIRS[asset]:
                                continue
                            ok=states[asset].ingest(msg.get("price"),iso_ts(msg["time"]),time.time(),
                                                     msg.get("last_size"),msg.get("sequence"),
                                                     msg.get("trade_id"),msg.get("best_bid"),msg.get("best_ask"))
                            if ok:
                                on_tick(asset)
                        elif msg.get("type")=="error":
                            logger.warning("Coinbase websocket error: %s",msg.get("message"))
                    except (KeyError,TypeError,ValueError) as exc:
                        logger.debug("Rejected provider message: %s",exc)
        except (OSError,websockets.exceptions.WebSocketException,asyncio.TimeoutError) as exc:
            logger.warning("Coinbase feed reconnecting: %s",exc)
        for state in states.values():
            state.status="RECONNECTING"
        try:
            await asyncio.wait_for(stop.wait(),timeout=delay + random.random()*0.5)
        except asyncio.TimeoutError:
            pass
        delay=min(45,delay*2)


async def demo_stream(states,stop,on_tick):
    rng=random.Random(912)
    base={"BTC":72000.0,"ETH":3100.0,"SOL":145.0,"XRP":2.25}
    # DEMO is synthetic and uses a seeded history only in demo mode.
    t0=time.time()
    for a in ASSETS:
        price=base[a]
        rows=[]
        for i in range(150,0,-1):
            price*=1+rng.gauss(0,0.0008)
            ts=int((t0//60-i)*60)
            rows.append([ts,price*0.999,price*1.001,price*0.9995,price,100*rng.random()+1])
        states[a].seed_candles(rows,t0)
    last={a:base[a] for a in ASSETS}
    while not stop.is_set():
        now=time.time()
        broad=rng.gauss(0,0.0002)
        for a in ASSETS:
            last[a]*=1+broad+rng.gauss(0,0.00013)
            if states[a].ingest(round(last[a],6),now,now,size=rng.random(),seq=None):
                on_tick(a)
        try:
            await asyncio.wait_for(stop.wait(),timeout=1.0)
        except asyncio.TimeoutError:
            pass


async def replay_stream(states,stop,on_tick,db,speed):
    ticks=db.replay_ticks()
    if not ticks:
        for s in states.values():
            s.status="NO_REPLAY_DATA"
        await stop.wait()
        return
    prev=None
    for row in ticks:
        if stop.is_set():
            break
        if prev is not None:
            delay=max(0,(row["event_ts"]-prev)/speed)
            try:
                await asyncio.wait_for(stop.wait(),timeout=delay)
                if stop.is_set(): break
            except asyncio.TimeoutError:
                pass
        prev=row["event_ts"]
        s=states[row["asset"]]
        if s.ingest(row["price"],row["event_ts"],row["receipt_ts"],row["size"]):
            on_tick(row["asset"])
    for s in states.values():
        s.status="REPLAY_END"
    await stop.wait()
