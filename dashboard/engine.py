import math
import time
from datetime import datetime, timezone
from collections import deque
from decimal import Decimal

from .config import ASSETS
from .features import rolling_features, cross_asset_features
from .models import MarketContext
from .scalp import evaluate_scalp
from .target_model import target_forecast

MODEL_VERSION = "v1.7-target-context-v1.4-signals"


def fmt_ts(ts):
    return datetime.fromtimestamp(ts,timezone.utc).isoformat()


def context_key(ctx):
    return f"{ctx.asset}|{ctx.market_ticker or ctx.title}|{ctx.cutoff_at.isoformat()}|{ctx.target}"


class AnalysisEngine:
    def __init__(self,settings,db,states):
        self.settings=settings
        self.db=db
        self.states=states
        self.contexts={a:c for a,c in db.contexts().items()
                       if settings.mode=="demo" or c.source!="demo"}
        self.last_record={}
        self.demo_targets={}
        self.candidates={}
        self.quotes={}
        self.quote_history={a:deque(maxlen=45) for a in ASSETS}
        self.scalp_onsets={}
        self.last_scalp_record={}
        self.market_sync={a:"Awaiting Kalshi contract discovery" for a in ASSETS}

    def set_context(self,ctx):
        old=self.contexts.get(ctx.asset)
        self.db.save_context(ctx)
        self.contexts[ctx.asset]=ctx
        if old is None or old.market_ticker!=ctx.market_ticker:
            # Never carry old quote/onset timing to a successor 15m contract.
            self.scalp_onsets.pop(ctx.asset,None)
            self.quotes.pop(ctx.asset,None)
            self.quote_history[ctx.asset].clear()
        self.last_record.pop(ctx.asset,None)

    def remove_context(self,asset):
        self.db.delete_context(asset)
        self.contexts.pop(asset,None)
        self.quotes.pop(asset,None)
        self.quote_history[asset].clear()
        self.scalp_onsets.pop(asset,None)
        self.last_record.pop(asset,None)

    def _current_context(self,asset,now,price):
        ctx=self.contexts.get(asset)
        if ctx and ctx.cutoff_at.timestamp() > now:
            return ctx
        # Expired contexts remain saved for review/rollover but never appear as active targets.
        if ctx:
            return None
        if self.settings.mode!="demo" or price is None:
            return None
        window=int(now//900)*900
        key=(asset,window)
        if key not in self.demo_targets:
            self.demo_targets={k:v for k,v in self.demo_targets.items() if k[1]>=window-900}
            self.demo_targets[key]=Decimal(str(price))
        return MarketContext(asset=asset,title=f"DEMO — 15-minute {asset} hypothetical target",
                             target=self.demo_targets[key],start_at=datetime.fromtimestamp(window,timezone.utc),
                             cutoff_at=datetime.fromtimestamp(window+900,timezone.utc),
                             comparator="gt",settlement_source="Synthetic/demo Coinbase-style prices",
                             source="demo",verified_rules=True)

    def calculate(self):
        now = time.time() if self.settings.mode!="replay" else max((s.last_exchange_ts or 0 for s in self.states.values()),default=0)
        for s in self.states.values():
            s.now=now
        corr=cross_asset_features(self.states)
        feat={}
        for a,s in self.states.items():
            feat[a]=rolling_features(list(s.candles.values()),list(s.ticks),s.price or 0,now)
        returns={a:feat[a]["returns"].get("60") for a in ASSETS}
        valid_returns=[v for v in returns.values() if v is not None]
        breadth=(sum(1 if v>0 else -1 if v<0 else 0 for v in valid_returns)/len(valid_returns)) if valid_returns else None
        vol_strength={}
        for a in ASSETS:
            v=feat[a]["volatility_1m"]
            r=feat[a]["returns"].get("300")
            vol_strength[a]=round(r/(100*v*math.sqrt(5)),3) if v and r is not None else None
        assets={}
        for a,s in self.states.items():
            f=feat[a]
            age=(round(max(0,now-s.last_receipt_ts,now-(s.last_exchange_ts or 0)),2)
                 if s.last_receipt_ts else None)
            freshness=(s.status=="LIVE" and age is not None and age<=self.settings.stale_seconds)
            ctx=self._current_context(a,now,s.price)
            seconds_left=max(0,(ctx.cutoff_at.timestamp()-now)) if ctx else None
            supports=[]
            conflicts=[]
            groups={}
            ret60=f["returns"].get("60")
            ret180=f["returns"].get("180")
            # Each feature family contributes at most once: correlated indicators don't double count.
            if ret60 is not None:
                momentum=1 if ret60>0.015 else -1 if ret60 < -0.015 else 0
                if ret180 is not None and (ret60>0) == (ret180>0) and abs(ret180)>0.03:
                    supports.append("1m and 3m momentum agree")
                groups["momentum"]=momentum*30
            if f["ema8"] is not None and f["ema21"] is not None:
                trend=1 if s.price > f["ema8"] > f["ema21"] else -1 if s.price < f["ema8"] < f["ema21"] else 0
                groups["trend"]=trend*28
                if trend:
                    supports.append("Price and 8/21 EMAs aligned" if trend>0 else "Price below 8/21 EMAs")
            if f["vwap20"] is not None:
                groups["vwap"]= (1 if s.price>f["vwap20"] else -1 if s.price < f["vwap20"] else 0)*10
            if f["rsi14"] is not None:
                # Extremes reduce conviction, not automatically reverse direction.
                groups["exhaustion"] = -4 if f["rsi14"]>75 else 4 if f["rsi14"]<25 else 0
                if f["rsi14"]>75 or f["rsi14"]<25:
                    conflicts.append("RSI extreme; continuation less reliable")
            peers=[returns[b] for b in ASSETS if b!=a and returns[b] is not None]
            if len(peers)>=2:
                consensus=sum(1 if x>0 else -1 if x<0 else 0 for x in peers)
                groups["cross_market"]=(1 if consensus>=2 else -1 if consensus<=-2 else 0)*24
                if abs(consensus)>=2:
                    supports.append("Peers broadly rising" if consensus>0 else "Peers broadly falling")
                else:
                    conflicts.append("Other assets disagree")
            if f["volume_ratio"] is not None and f["volume_ratio"]<0.5:
                conflicts.append("Recent closed-minute volume below baseline")
            score=sum(groups.values())
            direction="UP" if score>=12 else "DOWN" if score<=-12 else "NEUTRAL"
            strength=min(100,int(round(abs(score))))
            # Rolling 15-minute *price direction* is separate from Kalshi settlement.
            # Show the transparent directional evidence even without a verified contract.
            outlook_ready=(s.status=="LIVE" and freshness and f["n_closed_candles"]>=25
                           and ret60 is not None and len(valid_returns)>=3)
            outlook=direction if outlook_ready else "UNAVAILABLE"
            outlook_quality=("STRONG" if strength>=self.settings.min_evidence else "WEAK") if outlook_ready and direction!="NEUTRAL" else "INSUFFICIENT"
            preference="UNAVAILABLE"
            action="WAIT"
            why=None
            normalized_gap=None
            mismatch=False
            baseline=None
            if ctx is not None and ctx.target is not None and s.price_text is not None:
                current_yes=ctx.comparison(Decimal(s.price_text))
                baseline="YES" if current_yes else "NO"
                if f["volatility_1m"] and seconds_left:
                    sigma = s.price*f["volatility_1m"]*math.sqrt(max(1,seconds_left)/60)
                    normalized_gap=round(float(abs(Decimal(s.price_text)-ctx.target))/sigma,3) if sigma else None
                # Never infer feed identity from source names; e.g. "NOT Coinbase".
                mismatch=not ctx.reference_feed_matches_chart and ctx.source!="demo"
            # Gates ordered from hard failures to weaker evidence.
            if s.price is None:
                why="No market data received"
            elif s.status!="LIVE":
                why=f"Feed status: {s.status}; signals disabled"
            elif not freshness:
                why=f"Stale feed ({age}s old)" if age is not None else "Awaiting feed"
            elif f["n_closed_candles"]<25:
                why="Waiting for at least 25 completed 1-minute candles"
            elif ret60 is None:
                why="Waiting for 60 seconds of real tick history"
            elif len(valid_returns)<3:
                why="Cross-asset feeds not yet warmed up"
            elif ctx is None:
                why=("Previous 15-minute contract expired; waiting for a verified new target"
                     if self.contexts.get(a) else "No verified Kalshi target/cutoff configured")
            elif not ctx.start_at.timestamp()<=now<ctx.cutoff_at.timestamp():
                why="Market not in active observation window"
            elif ctx.target is None:
                why="No fixed strike: opening 60-second CF Benchmarks average not available; market call disabled"
            elif not ctx.verified_rules:
                why="New Kalshi market needs settlement-rule review" if ctx.source=="kalshi_auto" else "Settlement rules not confirmed by user"
            elif ctx.settlement_method!="spot":
                why="Official CF Benchmarks averaging not available; only price-direction outlook is supported"
            elif seconds_left < self.settings.min_seconds_left:
                why="Too little time remaining for a practical signal"
            elif normalized_gap is None:
                why="Insufficient volatility history to assess target distance"
            elif mismatch and normalized_gap<1.0:
                why="Settlement reference differs from Coinbase near threshold"
            elif normalized_gap<0.45:
                why="Price too close to target relative to remaining volatility"
            elif strength < self.settings.min_evidence:
                why=f"Evidence below {self.settings.min_evidence}/100 threshold"
            elif direction=="NEUTRAL":
                why="No coherent directional trend"
            elif (direction=="UP")!=(s.price > float(ctx.target)):
                why="Price position and directional trend disagree"
            else:
                # The YES/NO comparison can be strict or inclusive; precision is Decimal.
                preference="YES" if ctx.comparison(Decimal(s.price_text)) else "NO"
                action=direction
                why="Directional bias confirms current target side (not a calibrated probability)"
            raw_action=action
            if action!="WAIT":
                candidate=(context_key(ctx),action,preference)
                old=self.candidates.get(a)
                count=(old[1]+1) if old and old[0]==candidate else 1
                self.candidates[a]=(candidate,count)
                if count<3:
                    action="WAIT"
                    preference="UNAVAILABLE"
                    why=f"Signal stabilizing ({count}/3 consecutive updates)"
            else:
                self.candidates.pop(a,None)
            if score>0:
                sign=1
            elif score<0:
                sign=-1
            else:
                sign=0
            opposing=[name for name,value in groups.items() if value*sign < 0]
            if opposing:
                conflicts.append("Conflicting feature groups: "+", ".join(opposing))
            if not supports:
                supports=["Limited aligned evidence"]
            if not conflicts:
                conflicts=["Live signals remain uncertain; no probability calibration"]
            scalp=evaluate_scalp(a,s,f,self.states,ctx,self.quotes.get(a),now,
                                  self.settings.stale_seconds,self.scalp_onsets)
            target_analysis=target_forecast(ctx,s,f,now,freshness,direction)
            assets[a]={"scalp":scalp,"target_analysis":target_analysis,"asset":a,"pair":s.pair,"provider":"Coinbase Exchange" if self.settings.mode=="live" else self.settings.mode.upper(),
                       "price":s.price,"price_text":s.price_text,"bid":s.bid,"ask":s.ask,
                       "data_age":age,"status":"STALE" if not freshness and s.price is not None else s.status,
                       "last_update":fmt_ts(s.last_receipt_ts) if s.last_receipt_ts else None,
                       "last_exchange_update":fmt_ts(s.last_exchange_ts) if s.last_exchange_ts else None,
                       "direction":direction,"outlook":outlook,"outlook_quality":outlook_quality,
                       "raw_action":raw_action,"action":action,"preference":preference,
                       "strength":strength,"score":score,"evidence_groups":groups,"features":f,
                       "target":str(ctx.target) if ctx and ctx.target is not None else None,"seconds_left":round(seconds_left,1) if seconds_left is not None else None,
                       "normalized_gap":normalized_gap,"settlement_mismatch":mismatch,
                       "market":ctx.model_json() if ctx else None,
                       "supporting":supports[:4],"conflicting":conflicts[:4],"reason":why,
                       "integrity_gap":s.integrity_gap,"ticks_processed":s.accepted,"ticks_rejected":s.rejected,
                       "baseline_preference":baseline}
        leading=sorted((x for x in assets.values() if x["action"]!="WAIT"),key=lambda x:x["strength"],reverse=True)
        outlook_leading=sorted((x for x in assets.values() if x["outlook"] in ("UP","DOWN")
             and x["outlook_quality"]=="STRONG"),key=lambda x:x["strength"],reverse=True)
        return {"timestamp":fmt_ts(now),"mode":self.settings.mode.upper(),
                "provider":"Coinbase Exchange" if self.settings.mode=="live" else "Synthetic" if self.settings.mode=="demo" else "Recorded Coinbase ticks",
                "model_version":MODEL_VERSION,"stale_seconds":self.settings.stale_seconds,
                "assets":assets,"cross_market":{"correlations":corr,"relative_strength":vol_strength,"breadth":breadth},
                "clearest":leading[0]["asset"] if leading else None,
                "outlook_leader":outlook_leading[0]["asset"] if outlook_leading else None,
                "market_sync":self.market_sync,
                "methodology":"Evidence score 0–100, NOT calibrated win probability. WAIT on missing rules, stale data, or weak/contradictory signals."}

    def record(self,snapshot):
        # Demo/replay NEVER enter reported live prediction history.
        if self.settings.mode!="live":
            return
        now=time.time()
        for asset,a in snapshot["assets"].items():
            scalp=a.get('scalp') or {}
            if (scalp.get('early') and scalp.get('status') in ('FLASH WATCH','EARLY WATCH','ENTRY CANDIDATE')
                    and a.get('price') is not None):
                status=scalp['status']
                signature=(scalp.get('bias'),scalp.get('market_ticker'))
                last=self.last_scalp_record.get((asset,status))
                if last is None or last[0]!=signature or now-last[1]>=90:
                    self.db.insert_scalp_event({
                        'recorded_at':now,'asset':asset,'ticker':scalp.get('market_ticker'),
                        'status':status,'direction':scalp['bias'],'price':a['price'],
                        'strength':scalp['strength'],'side':scalp.get('side'),
                        'entry_ask':scalp.get('buy_ask'),
                        'trigger_age':scalp.get('trigger_age_seconds')})
                    self.last_scalp_record[(asset,status)]=(signature,now)
        for asset,a in snapshot["assets"].items():
            if not a["market"] or a["price"] is None:
                continue
            key=context_key(self.contexts[asset]) if asset in self.contexts else ""
            if not key or a["seconds_left"]<=0:
                continue
            signature=(key,a["action"],a["preference"],(a["reason"] or "").split(" (")[0])
            prev=self.last_record.get(asset)
            if prev and prev[0]==signature and now-prev[1]<self.settings.snapshot_seconds:
                continue
            event={"timestamp":snapshot["timestamp"],"mode":"live","asset":asset,
                   "market_ticker":a["market"].get("market_ticker"),"window_key":key,
                   "seconds_left":a["seconds_left"],"action":a["action"],
                   "preference":a["preference"],"strength":a["strength"],"score":a["score"],
                   "model_version":MODEL_VERSION,"price":a["price_text"],"target":a["target"],
                   "features":a["features"],"evidence_groups":a["evidence_groups"],
                   "provider":a["provider"],"data_age":a["data_age"],"reason":a["reason"],
                   "baseline_preference":a["baseline_preference"]}
            self.db.insert_prediction(event)
            self.last_record[asset]=(signature,now)
