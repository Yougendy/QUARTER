"""Early micro-shift SCANNER, not a calibrated predictor or trading instruction.

The detector uses only past exchange ticks. A valid Kalshi quote is required
before any conditional entry *candidate* can be displayed. NO orders are sent.
"""
import math


def tick_returns(ticks, price, now, periods=(5, 15, 30, 60)):
    """Return percent changes, or None when genuine lookback ticks are absent."""
    seen = [x for x in ticks if x[0] <= now]
    result = {}
    for seconds in periods:
        earlier = next((p for ts, p, *_ in reversed(seen) if ts <= now-seconds), None)
        result[seconds] = round((price / earlier - 1) * 100, 6) if earlier and price else None
    return result


def fresh_quote(quote, ticker, now, max_age=9):
    return bool(quote and ticker and quote.get('ticker') == ticker and
                quote.get('status') == 'open' and
                0 <= now - quote.get('received_at', -1e10) <= max_age)


def _float_or_none(value):
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def evaluate_scalp(asset, state, features, peer_states, ctx, quote, now, stale_seconds, onsets):
    """Explain early 5s/15s confirmation and Kalshi quote friction.

    Outcomes are research heuristics without forward-tested accuracy. An early
    candidate is NOT an estimated positive expected-value bet.
    """
    ret = tick_returns(state.ticks, state.price, now)
    ticker = ctx.market_ticker if ctx and ctx.cutoff_at.timestamp() > now else None
    left = ctx.cutoff_at.timestamp() - now if ticker else None
    q = quote if fresh_quote(quote, ticker, now) else None
    q_age = round(now-quote['received_at'],1) if quote and 'received_at' in quote else None
    base = {'asset':asset,'status':'SCANNING','bias':'NEUTRAL','strength':0,
            'stage':'NO SHIFT','reasons':[], 'blockers':[], 'risks':[], 'returns':{str(k):v for k,v in ret.items()},
            'acceleration':None,'trigger_age_seconds':None,'early':False,
            'market_ticker':ticker,'seconds_left':round(left,1) if left is not None else None,
            'quote_age':q_age,'quote':None,'side':None,'buy_ask':None,'sell_bid':None,
            'spread_cents':None,'quote_source':'Kalshi public GET /markets/{ticker}',
            'note':'Leading-price heuristic only; no calibrated hit rate or fee-adjusted edge.',
            'scanner_basis':'v1.4 rules (5/15/30-second observed ticks)',
            'tick_history_seconds':round(max(0, now-state.ticks[0][0]),1) if state.ticks else 0}
    if q:
        base['quote']={'yes_bid':_float_or_none(q.get('yes_bid_dollars')),
                       'yes_ask':_float_or_none(q.get('yes_ask_dollars')),
                       'no_bid':_float_or_none(q.get('no_bid_dollars')),
                       'no_ask':_float_or_none(q.get('no_ask_dollars')),
                       'yes_bid_size':_float_or_none(q.get('yes_bid_size_fp')),
                       'no_bid_size':_float_or_none(q.get('no_bid_size_fp')),
                       'yes_ask_size':_float_or_none(q.get('yes_ask_size_fp')),
                       'no_ask_size':_float_or_none(q.get('no_ask_size_fp')),
                       'age':round(now-q['received_at'],1),'ticker':ticker}
    if state.price is None or state.status != 'LIVE':
        base['status']='DATA UNAVAILABLE';base['blockers'].append('Underlying feed offline');return base
    age = max(now-(state.last_receipt_ts or 0),now-(state.last_exchange_ts or 0))
    if age > stale_seconds:
        base['status']='DATA STALE';base['blockers'].append('Underlying feed too old');return base
    if ret[5] is None or ret[15] is None or ret[30] is None:
        has_history=bool(state.ticks and now-state.ticks[0][0] >= 30)
        base['status']='SCANNING' if has_history else 'WARMING UP'
        base['blockers'].append('Awaiting reliable 5s, 15s and 30s trades; ' +
                                f'{base["tick_history_seconds"]:.0f}s observed so far')
        return base
    if not features.get('volatility_1m'):
        # Do not spin on "warming up" for hours when provider REST bootstrap failed.
        base['status']='SCANNING'
        base['blockers'].append('Completed-minute volatility baseline unavailable; no directional candidate until restored')
        return base
    vol = features['volatility_1m']  # log-return standard deviation per completed minute
    z5=abs(ret[5])/max(1e-9,100*vol*math.sqrt(5/60))
    z15=abs(ret[15])/max(1e-9,100*vol*math.sqrt(15/60))
    sign = 1 if ret[5] > 0 else -1 if ret[5] < 0 else 0
    aligned = sign != 0 and sign*ret[15]>0
    # Both magnitude and directional acceleration; no 1m/EMA confirmation needed.
    threshold = aligned and z5 >= .13 and z15 >= .29
    accel = sign*(ret[5]-(ret[15]-ret[5])/2) if sign else 0
    base['acceleration']=round(accel,6)
    if not threshold:
        onsets.pop(asset,None)
        base['reasons']=['Watching 5s and 15s changes for a new same-direction shift']
        return base
    bias='UP' if sign>0 else 'DOWN'
    base['bias']=bias;base['stage']='MICRO SHIFT'
    old=onsets.get(asset)
    if old is None or old[0]!=sign or now-old[1]>90:
        onsets[asset]=(sign,now)
    trigger_age=max(0,now-onsets[asset][1]);base['trigger_age_seconds']=round(trigger_age,1)
    base['reasons'].append(f'5s {ret[5]:+.4f}% and 15s {ret[15]:+.4f}% align')
    if accel>0:base['reasons'].append('Last 5 seconds faster than the previous 10-second pace')
    else:base['blockers'].append('Short-term momentum is no longer accelerating')
    peers=[]
    for a,s in peer_states.items():
        if a==asset or s.status!='LIVE' or not s.last_receipt_ts or now-s.last_receipt_ts>stale_seconds:
            continue
        p=tick_returns(s.ticks,s.price,now,periods=(15,)).get(15)
        if p is not None:peers.append(p)
    aligned_peers=sum(1 for p in peers if sign*p>0)
    if aligned_peers>=2:base['reasons'].append(f'{aligned_peers} of {len(peers)} peer 15s moves confirm')
    elif len(peers)>=2 and aligned_peers==0:
        base['blockers'].append('Two or more cross-asset feeds move opposite to this shift')
    else:base['risks'].append(f'Peer confirmation limited ({aligned_peers}/{len(peers)} peers): early independent shifts are less reliable')
    base['strength']=min(100,max(0,round(40+min(20,z15*15)+min(12,z5*12)
                                      +(12 if accel>0 else -8)+(12 if aligned_peers>=2 else -8))))
    # The 60s EMA/RSI waits for confirmation; this intentionally does NOT. But
    # we refuse to label a runaway or old move as a new early entry.
    already_large=(ret[60] is not None and sign*ret[60] > max(.09,100*vol*1.4))
    if trigger_age>25 or already_large:
        base['status']='MOVE UNDERWAY';base['stage']='CHASE RISK';base['blockers'].append(
            'Shift started earlier or 60s move is extended; do not mistake it for an early signal')
        return base
    base['early']=True;base['status']='EARLY WATCH';base['stage']='FIRST 5–15 SECONDS'
    if not ctx or not ticker:
        base['blockers'].append('No current Kalshi contract ticker; price outlook only')
        return base
    if not ctx.verified_rules:
        base['risks'].append('Settlement rules not user-verified; quote scalp is NOT a settlement prediction')
    if not ctx.rules.strip() and not ctx.verified_rules:
        base['blockers'].append('Market rules not available for review')
        return base
    if left is None or left<90:
        base['blockers'].append('Less than 90 seconds left to enter AND exit')
        return base
    if quote is None or not q:
        base['blockers'].append('Live Kalshi bid/ask unavailable or older than 9s')
        return base
    # Upward price direction generally raises a standard greater-than YES
    # outcome; reverse for less-than contracts. This is *not* a settlement model.
    bullish_yes=ctx.comparator in ('gt','gte')
    side='YES' if (sign>0)==bullish_yes else 'NO'
    ask=_float_or_none(quote.get(f'{side.lower()}_ask_dollars'))
    bid=_float_or_none(quote.get(f'{side.lower()}_bid_dollars'))
    size=_float_or_none(quote.get(f'{side.lower()}_ask_size_fp'))
    if ask is None or bid is None or not (0<bid<=ask<1):
        base['blockers'].append(f'{side} executable-side bid/ask missing or inconsistent')
        return base
    spread=round(100*(ask-bid),2)
    base.update({'side':side,'buy_ask':ask,'sell_bid':bid,'spread_cents':spread,
        'quote':{'yes_bid':_float_or_none(quote.get('yes_bid_dollars')),
                 'yes_ask':_float_or_none(quote.get('yes_ask_dollars')),
                 'no_bid':_float_or_none(quote.get('no_bid_dollars')),
                 'no_ask':_float_or_none(quote.get('no_ask_dollars')),
                 'yes_bid_size':_float_or_none(quote.get('yes_bid_size_fp')),
                 'no_bid_size':_float_or_none(quote.get('no_bid_size_fp')),
                 'yes_ask_size':_float_or_none(quote.get('yes_ask_size_fp')),
                 'no_ask_size':_float_or_none(quote.get('no_ask_size_fp')),
                 'age':round(now-q['received_at'],1),'ticker':ticker}})
    if spread>6:
        base['blockers'].append(f'Kalshi {side} spread {spread:.1f}¢ exceeds 6¢ cap')
    if ask>.83 or ask<.10:
        base['blockers'].append(f'Kalshi {side} ask {ask*100:.1f}¢ outside 10–83¢ scouting range')
    if size is not None and size<1:
        base['blockers'].append('Less than one contract shown at best ask')
    if accel<=0:
        base['blockers'].append('No fresh acceleration; setup requires acceleration for entry candidate')
    if base['blockers']:
        return base
    base['status']='ENTRY CANDIDATE';base['reasons'].append(
        f'Kalshi {side} ask {ask*100:.1f}¢, bid {bid*100:.1f}¢, spread {spread:.1f}¢')
    return base
