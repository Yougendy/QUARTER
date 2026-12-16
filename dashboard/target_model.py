"""Transparent, UNCALIBRATED 15-minute target-side *scenario* model.

Kalshi 15-minute crypto contracts use CF Benchmarks index averages. Without
licensed/reference access, Coinbase historical opening-minute OHLC and live
trades are ONLY proxies, not the official strike or settlement index.

No order or account access. No estimated win probabilities.
"""
import math
from collections import defaultdict
from decimal import Decimal


def opening_proxy(state, start_ts):
    """Return (value, quality, origin), never claiming a Coinbase sample is CF RTI.

    Take one sample per observed second of the *60 seconds before market start*.
    On restart/late joining, use the complete Coinbase OHLC minute as a coarse
    estimate. No fabricated ticks and no smoothing from future prices.
    """
    floor = int(start_ts // 60) * 60
    begin = start_ts-60
    by_second = defaultdict(list)
    for ts, price, *_ in state.ticks:
        if begin <= ts < start_ts:
            by_second[int(ts)].append(float(price))
    seconds = sorted(by_second)
    # At least 20 distinct seconds with meaningful spread over the minute.
    if len(seconds) >= 20 and seconds[-1]-seconds[0] >= 40:
        mean = sum(sum(by_second[x])/len(by_second[x]) for x in seconds)/len(seconds)
        return (mean, "OBSERVED_COINBASE_PROXY", "Coinbase 1-second-observation mean (not CF Benchmarks)")
    # The minute immediately preceding market start must be completed.
    candle = state.candles.get(floor-60)
    if candle and candle["time"]+60 <= start_ts:
        o, h, l, c = (float(candle[k]) for k in ("open","high","low","close"))
        return ((o+h+l+c)/4, "COARSE_COINBASE_PROXY", "Coinbase preceding-minute OHLC4 estimate (not a 60s index average)")
    return (None,"UNAVAILABLE", "No opening-minute Coinbase observations")


def target_forecast(ctx, state, feature, now, fresh, technical_direction):
    """Estimate which side a contract *might* finish on; never official YES/NO.

    Drift is deliberately bounded by realized volatility. Z is a volatility-
    normalized separation, NOT a z-score-derived probability. Handles paired
    minute-average contracts with live partial closing-minute observations.
    """
    result = {"side":"WAIT","price_direction":"WAIT", "quality":"UNAVAILABLE",
              "reference":None,"reference_kind":"UNAVAILABLE","reference_origin":None,
              "seconds_left":None,"gap_dollars":None,"required_move_per_minute":None,
              "expected_move_dollars":None,"projected_close":None,"margin_in_volatility":None,
              "final_minute_observed_seconds":0,"reason":"No current market contract", "proxy":False}
    if not ctx or not state.price:
        return result
    remaining = ctx.cutoff_at.timestamp()-now
    result["seconds_left"]=round(max(0.0,remaining),1)
    if remaining <= 0 or now < ctx.start_at.timestamp():
        result["reason"]="The contract is outside its observation window"
        return result
    if ctx.target is not None:
        ref=float(ctx.target)
        kind="CONTRACT_STRIKE"
        origin="Explicit configured strike; chart feed may differ from settlement feed"
    elif ctx.settlement_method=="paired_averages":
        ref,kind,origin=opening_proxy(state,ctx.start_at.timestamp())
    else:
        result["reason"]="Contract has no usable strike or reference"
        return result
    result.update(reference=round(ref,8) if ref is not None else None,
                  reference_kind=kind,reference_origin=origin,
                  proxy=kind in ("COARSE_COINBASE_PROXY","OBSERVED_COINBASE_PROXY"))
    if ref is None:
        result["reason"]="Opening 60-second reference unavailable; no previous-minute Coinbase candle"
        return result
    current=state.price
    gap=current-ref
    result["gap_dollars"]=round(gap,8)
    result["required_move_per_minute"]=round((ref-current)*60/max(remaining,.01),8)
    if not fresh:
        result["reason"]="Price feed stale; target-side forecast paused"
        return result
    vol=feature.get("volatility_1m")
    if vol is None or not math.isfinite(vol) or vol<=0:
        result["reason"]="Waiting for completed-candle volatility baseline"
        return result
    sigma=max(current*vol*math.sqrt(max(remaining,1)/60),current*0.00002)
    result["expected_move_dollars"]=round(sigma,8)
    ret60=feature.get("returns",{}).get("60")
    drift=0.0
    if ret60 is not None and math.isfinite(ret60):
        drift_raw=current*(ret60/100)*min(remaining,180)/60*.12
        drift=max(-.45*sigma,min(.45*sigma,drift_raw))
    forecast=current+drift
    observed=0
    # Paired average: in the final minute blend observed Coinbase proxy minute
    # with the future remaining portion. Exact CF settlement is NEVER inferred.
    if ctx.settlement_method=="paired_averages" and remaining < 60:
        close_start=ctx.cutoff_at.timestamp()-60
        by_second=defaultdict(list)
        for ts,price,*_ in state.ticks:
            if close_start < ts <= now:
                by_second[int(ts)].append(float(price))
        observed=len(by_second)
        if observed>=3:
            observed_mean=sum(sum(v)/len(v) for v in by_second.values())/observed
            elapsed=60-remaining
            coverage=observed/max(elapsed,1)
            if coverage>=.25:
                forecast=(observed_mean*elapsed+(current+drift)*remaining)/60
                # Less time for the future to alter the observed closing minute.
                sigma=max(sigma*remaining/60,current*.00001)
    result["final_minute_observed_seconds"]=observed
    result["projected_close"]=round(forecast,8)
    # YES comparison inversion: 'greater' and 'less' contracts have opposite
    # underlying-price direction. Strict/inclusive ties differ only at threshold.
    yes_is_higher=ctx.comparator in ("gt","gte")
    signed_margin=(forecast-ref)*(1 if yes_is_higher else -1)
    z=signed_margin/sigma
    result["margin_in_volatility"]=round(z,3)
    result["price_direction"]=("UP" if z>0 else "DOWN") if yes_is_higher else ("DOWN" if z>0 else "UP")
    if abs(z)<.65:
        result.update(side="WAIT",price_direction="WAIT",quality="AMBIGUOUS",
            reason="Forecast too close to reference after allowing for remaining-time volatility")
        return result
    result["side"]="YES" if z>0 else "NO"
    # This denotes the underlying market-side direction, not momentum direction.
    result["price_direction"] = ("UP" if z>0 else "DOWN") if yes_is_higher else ("DOWN" if z>0 else "UP")
    result["quality"]="PROXY ONLY" if result["proxy"] else "UNVERIFIED SETTLEMENT"
    direction_note = ("supporting" if technical_direction == result["price_direction"] else
                      "conflicting" if technical_direction in ("UP","DOWN") else "neutral")
    caveat=(" Coinbase opening-average approximation differs from CF Benchmarks."
            if result["proxy"] else " Check settlement-source alignment.")
    result["reason"]=(f"Current price is {'above' if gap>0 else 'below' if gap<0 else 'at'} reference by "
       f"${abs(gap):.5g}; {int(remaining)}s remain; expected movement scale ~${sigma:.5g}; "
       f"technical {technical_direction} bias is {direction_note}." + caveat)
    return result
