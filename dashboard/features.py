"""Deterministic causal features: all functions use samples available by `now`."""
import math
from statistics import pstdev


def ema(values, period):
    if len(values) < period:
        return None
    k = 2 / (period + 1)
    out = sum(values[:period]) / period
    for x in values[period:]:
        out = x * k + out * (1 - k)
    return out


def rsi(closes, period=14):
    if len(closes) < period + 1:
        return None
    changes = [closes[i] - closes[i-1] for i in range(len(closes)-period,len(closes))]
    gains = sum(max(x,0) for x in changes)/period
    losses = sum(max(-x,0) for x in changes)/period
    if losses == 0:
        return 100.0 if gains else 50.0
    return 100 - 100/(1+gains/losses)


def correlation(xs, ys):
    if len(xs) != len(ys) or len(xs) < 20:
        return None
    mx = sum(xs)/len(xs)
    my = sum(ys)/len(ys)
    numerator = sum((x-mx)*(y-my) for x,y in zip(xs,ys))
    denom = math.sqrt(sum((x-mx)**2 for x in xs)*sum((y-my)**2 for y in ys))
    return round(numerator/denom,3) if denom > 0 else None


def rolling_features(candles, ticks, current_price, now):
    completed = [c for c in candles if c["time"]+60 <= now]
    closes = [float(c["close"]) for c in completed]
    volumes = [float(c.get("volume") or 0) for c in completed]
    out = {"returns":{}, "ema8":None,"ema21":None,"rsi14":None,"vwap20":None,
           "volatility_1m":None,"atr14":None,"volume_ratio":None,
           "high20":None,"low20":None,"n_closed_candles":len(completed)}
    ticks = [t for t in ticks if t[0] <= now]
    for seconds in (15,30,60,180,300,900):
        if not ticks or ticks[0][0] > now-seconds:
            out["returns"][str(seconds)] = None
            continue
        previous = next((p for ts,p,*_ in reversed(ticks) if ts <= now-seconds),None)
        out["returns"][str(seconds)] = round((current_price/previous-1)*100,5) if previous else None
    if len(closes) < 25:
        return out
    out["ema8"] = ema(closes,8)
    out["ema21"] = ema(closes,21)
    out["rsi14"] = rsi(closes)
    if len(completed)>=20:
        batch = completed[-20:]
        vtot = sum(float(c.get("volume") or 0) for c in batch)
        if vtot:
            out["vwap20"] = sum(float(c["close"])*float(c.get("volume") or 0) for c in batch)/vtot
        out["high20"] = max(float(c["high"]) for c in batch)
        out["low20"] = min(float(c["low"]) for c in batch)
    logreturns = [math.log(closes[i]/closes[i-1]) for i in range(max(1,len(closes)-40),len(closes)) if closes[i-1]>0]
    if len(logreturns)>=20:
        out["volatility_1m"] = pstdev(logreturns)
    trs = [max(float(c["high"])-float(c["low"]),
               abs(float(c["high"])-float(completed[i-1]["close"])),
               abs(float(c["low"])-float(completed[i-1]["close"])))
           for i,c in enumerate(completed) if i>0]
    if len(trs)>=14:
        out["atr14"] = sum(trs[-14:])/14
    trailing = [v for v in volumes[-21:-1] if v > 0]
    # Coinbase ticker batches matches: locally aggregated ticker volume is partial.
    # Compare volume only for REST candles, never mixed local/REST bars.
    reliable_volume = all(c.get("source")=="REST" for c in completed[-21:])
    if reliable_volume and len(trailing)>=8 and volumes[-1] > 0:
        out["volume_ratio"] = round(volumes[-1]/(sum(trailing)/len(trailing)),3)
    for k in ("ema8","ema21","rsi14","vwap20","volatility_1m","atr14","high20","low20"):
        if out[k] is not None:
            out[k]=round(out[k],9)
    return out


def cross_asset_features(states):
    assets=list(states)
    minute_returns={}
    for a,s in states.items():
        c = [x for x in s.candles.values() if x["time"]+60 <= s.now]
        c.sort(key=lambda x:x["time"])
        minute_returns[a] = {c[i]["time"]:math.log(c[i]["close"]/c[i-1]["close"])
                             for i in range(1,len(c)) if c[i-1]["time"]==c[i]["time"]-60 and c[i-1]["close"]>0}
    corr = {}
    for a in assets:
        corr[a]={}
        for b in assets:
            common=sorted(set(minute_returns[a]) & set(minute_returns[b]))[-60:]
            corr[a][b] = (1.0 if a==b and len(common)>=20 else None if a==b else correlation([minute_returns[a][x] for x in common],
                                                          [minute_returns[b][x] for x in common]))
    return corr
