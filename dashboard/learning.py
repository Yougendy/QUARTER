"""Prospective adaptive research: learn from *future* Coinbase outcomes, never Kalshi fills.

No order execution. Features are frozen at observation time; labels are inserted only
when a subsequent exchange tick at/after the fixed horizon is actually observed.
Models are chronologically fitted with a non-overlapping final-block validation period.
All score outputs are UNCALIBRATED model scores, never win probabilities.
"""
import json
import math
import time
from datetime import datetime, timezone

from .config import ASSETS
from .scalp import tick_returns

HORIZONS = (15, 30, 60)
FEATURE_NAMES = ("r5", "r15", "r30", "r60", "accel", "peer_r15", "peer_breadth", "vol_regime")
VERSION = "online-logit-v1.4-research"


def clamp(v, limit=4.0):
    return max(-limit, min(limit, v))


def extract_features(asset, states, snapshot, now, stale_seconds):
    """Feature vectors use only exchange ticks timestamped <= now."""
    s = states[asset]
    x = snapshot['assets'][asset]
    if (s.status != 'LIVE' or s.price is None or not s.last_exchange_ts or
        not s.last_receipt_ts or now-s.last_receipt_ts>stale_seconds or
        now-s.last_exchange_ts>stale_seconds or s.last_exchange_ts > now or
        s.last_receipt_ts > now):
        return None
    vol = x['features'].get('volatility_1m')
    if vol is None or not math.isfinite(vol) or vol < 0.000001:
        return None
    r = tick_returns(s.ticks, s.price, now, periods=(5, 15, 30, 60))
    if any(r[n] is None for n in (5,15,30,60)):
        return None
    z = {n: clamp(r[n]/(100*vol*math.sqrt(n/60))) for n in (5,15,30,60)}
    acceleration = clamp((r[5]-(r[15]-r[5])/2)/(100*vol*math.sqrt(5/60)))
    peers=[]
    for other in ASSETS:
        if other==asset: continue
        p=states[other]
        if (p.status!='LIVE' or p.price is None or not p.last_exchange_ts or
            not p.last_receipt_ts or now-p.last_exchange_ts>stale_seconds or
            now-p.last_receipt_ts>stale_seconds or p.last_exchange_ts>now or
            p.last_receipt_ts>now):
            continue
        rpeer=tick_returns(p.ticks,p.price,now,periods=(15,))[15]
        pvol=snapshot['assets'][other]['features'].get('volatility_1m')
        if rpeer is not None and pvol and pvol>=0.000001:
            peers.append(clamp(rpeer/(100*pvol*math.sqrt(15/60))))
    # Require at least 2 independent peer feeds; otherwise features could silently
    # change meaning as exchanges disconnect.
    if len(peers)<2: return None
    values=[z[5],z[15],z[30],z[60],acceleration,
            clamp(sum(peers)/len(peers)),sum(1 if p>0 else -1 if p<0 else 0 for p in peers)/len(peers),
            clamp(math.log10(max(vol,0.000001)/0.001),3.0)]
    if not all(math.isfinite(v) for v in values):return None
    return [round(v,7) for v in values]


def sigmoid(z):
    return 1.0/(1.0+math.exp(-max(-35,min(35,z))))


def fit_logistic(rows, *, iterations=180):
    """Small deterministic L2 logistic baseline (no external ML libraries)."""
    n=len(rows)
    d=len(FEATURE_NAMES)
    means=[sum(row['features'][j] for row in rows)/n for j in range(d)]
    scales=[max(0.25,(sum((row['features'][j]-means[j])**2 for row in rows)/n)**0.5) for j in range(d)]
    w=[0.0]*d
    prevalence=min(.95,max(.05,sum(r['label'] for r in rows)/n))
    intercept=math.log(prevalence/(1-prevalence))
    lr=0.35
    for _ in range(iterations):
        g=[0.0]*d
        gb=0.0
        for r in rows:
            xs=[(a-b)/c for a,b,c in zip(r['features'],means,scales)]
            p=sigmoid(intercept+sum(v*t for v,t in zip(w,xs)))
            err=p-r['label'];gb+=err
            for j in range(d):g[j]+=err*xs[j]
        intercept-=lr*gb/n
        for j in range(d):
            w[j]-=lr*(g[j]/n+0.075*w[j])
    return {'means':means,'scales':scales,'weights':w,'intercept':intercept}


def score_model(model, features):
    return sigmoid(model['intercept']+sum(w*(v-m)/s for w,v,m,s in zip(
        model['weights'],features,model['means'],model['scales'])))


def chronological_train(rows, horizon, *, min_train_windows=16, min_valid_windows=8):
    """Train older windows only; validate one observation per asset per later window.

    Embargo: training samples must finish labeling strictly before the first
    validation sample. Windows are UTC 15m blocks across ALL four assets.
    """
    data=[r for r in rows if r['horizon']==horizon and r['label'] in (0,1)
          and len(r['features'])==len(FEATURE_NAMES)]
    data.sort(key=lambda r:(r['origin_ts'],r['asset']))
    windows=sorted(set(r['window_id'] for r in data))
    if len(windows)<min_train_windows+min_valid_windows:
        return {'status':'COLLECTING','why':f'Need {min_train_windows+min_valid_windows} distinct 15-minute time blocks; have {len(windows)}',
                'windows':len(windows),'observations':len(data)}
    windows=windows[-80:]
    validation=set(windows[-min_valid_windows:])
    first_valid_start=min(validation)*900
    training=[r for r in data if r['window_id'] in set(windows[:-min_valid_windows])
              and r['origin_ts']+horizon<first_valid_start]
    validation_all=[r for r in data if r['window_id'] in validation]
    # One prospective observation per independent time block and asset. Samples
    # from adjacent seconds within a block do NOT inflate validation counts.
    validation_items={}
    for r in validation_all:
        validation_items.setdefault((r['asset'],r['window_id']),r)
    held=list(validation_items.values())
    if len(training)<160 or len(held)<24 or min(sum(r['label'] for r in training),
                                                 sum(1-r['label'] for r in training))<25:
        return {'status':'COLLECTING','why':'Insufficient balanced training examples or independent held-out windows',
                'windows':len(windows),'train_n':len(training),'validation_n':len(held)}
    model=fit_logistic(training)
    probs=[score_model(model,r['features']) for r in held]
    labels=[r['label'] for r in held]
    preds=[int(p>=0.5) for p in probs]
    acc=sum(p==y for p,y in zip(preds,labels))/len(held)
    brier=sum((p-y)**2 for p,y in zip(probs,labels))/len(held)
    train_prevalence=sum(r['label'] for r in training)/len(training)
    baseline_acc=sum(int(train_prevalence>=0.5)==y for y in labels)/len(held)
    baseline_brier=sum((train_prevalence-y)**2 for y in labels)/len(held)
    mom_acc=sum(int(r['features'][1]>=0)==r['label'] for r in held)/len(held)
    # Predeclared conservative promotion criteria; still not a guarantee of
    # profitability and not probability calibration.
    promoted=acc>=max(baseline_acc,mom_acc)+0.03 and brier<=baseline_brier-0.005 and acc>=0.55
    return {'status':'QUALIFIED' if promoted else 'SHADOW','why':('Passed' if promoted else 'Did not beat simple held-out baselines'),
            'windows':len(windows),'train_n':len(training),'validation_n':len(held),
            'validation_windows':len(validation),'accuracy':round(acc,4),'brier':round(brier,5),
            'majority_baseline_accuracy':round(baseline_acc,4),
            'momentum_baseline_accuracy':round(mom_acc,4),
            'majority_baseline_brier':round(baseline_brier,5),
            'trained_through':first_valid_start,
            'model':model}


class AdaptiveLearner:
    def __init__(self, db, settings):
        self.db=db
        self.settings=settings
        self.latest=db.learning_latest_model()
        self.last_samples=db.learning_recent_samples()
        self.last_mark=0
        self._summary_cache=None
        self._summary_at=0

    def predict(self, features, *, now):
        report={'status':'COLLECTING','bias':'WAIT','model_score':None,
                'horizons':{},'model_id':None,'reason':'Collecting forward-only observations. No model trained yet.',
                'disclaimer':'Coinbase price direction, not Kalshi YES/NO settlement or net scalp profit.'}
        if features is None:
            report['reason']='Waiting for fresh Coinbase tick history, completed-minute volatility and peers'
            return report
        if not self.latest or not self.latest.get('models'):
            return report
        trained_at=self.latest['created_at']
        age=now-trained_at
        is_qualified=age<=86400 and self.latest['status']=='QUALIFIED'
        report['status']='QUALIFIED' if is_qualified else 'SHADOW'
        report['model_id']=self.latest['id']
        scores={}
        for h in HORIZONS:
            item=self.latest['models'].get(str(h))
            if not item or not item.get('model'):continue
            p=score_model(item['model'],features)
            bias='UP' if p>=.55 else 'DOWN' if p<=.45 else 'WAIT'
            # This is an uncalibrated score. Do not label it "probability".
            scores[str(h)]={'bias':bias,'model_score':round(100*p,1),'validated':is_qualified and item['status']=='QUALIFIED'}
        report['horizons']=scores
        # Predeclared fastest-qualified horizon, otherwise fastest shadow preview.
        validated_horizons=[h for h in HORIZONS if scores.get(str(h),{}).get('validated')]
        primary=(scores[str(validated_horizons[0])] if validated_horizons else
                 scores.get('15') or scores.get('30') or scores.get('60'))
        if primary:
            report['bias']=primary['bias']
            report['model_score']=primary['model_score']
            report['reason']=('Validated against later, unseen time blocks; live forward results remain important.'
                              if is_qualified else
                             'Experimental learned lean only: held-out evaluation has not passed or model is older than 24h.')
        return report

    def observe(self, states, snapshot, now, quotes=None):
        """Run in LIVE only. Prediction must precede the observed future label."""
        if self.settings.mode!='live':return
        for asset in ASSETS:
            vector=extract_features(asset,states,snapshot,now,self.settings.stale_seconds)
            if vector is None:continue
            s=states[asset]
            # All feature feeds are visible by the wall-clock observation time.
            # Using an earlier single-asset exchange time could accidentally
            # include peer events that happened *after* that timestamp.
            origin=now
            if origin-self.last_samples.get(asset,-float('inf')) < self.settings.learn_sample_seconds:
                continue
            model_snapshot=self.predict(vector,now=now)
            sample_id=self.db.learning_insert_sample(asset,origin,now,s.price,vector,
                snapshot['assets'][asset].get('market',{}).get('market_ticker') if snapshot['assets'][asset].get('market') else None)
            if sample_id:
                self.last_samples[asset]=origin
                ctx=snapshot['assets'][asset].get('market')
                if ctx and ctx.get('market_ticker'):
                    self.db.learning_insert_quote(sample_id,asset,ctx['market_ticker'],
                        ctx.get('comparator','gt'),(quotes or {}).get(asset),now)
                if model_snapshot['model_id']:
                    self.db.learning_insert_forecasts(sample_id,model_snapshot)
        if now-self.last_mark>=2.0:
            self.db.learning_resolve_samples(states,now)
            self.db.learning_resolve_quote_marks(quotes,now)
            self.last_mark=now

    def train(self):
        if self.settings.mode!='live':return None
        rows=self.db.learning_training_data()
        models={str(h):chronological_train(rows,h) for h in HORIZONS}
        qualified=any(x['status']=='QUALIFIED' for x in models.values())
        # Models are recorded in shadow even if not promoted; no cherry-picked
        # horizons or post-hoc threshold tuning to call them "qualified".
        result={'version':VERSION,'status':'QUALIFIED' if qualified else 'SHADOW',
                'models':models,'data_count':len({(r['sample_id']) for r in rows}),
                'policy':'Chronological 15m-block holdout; 1 observation/asset/block for validation; no DEMO or REPLAY data'}
        if any('model' in item for item in models.values()):
            result['id']=self.db.learning_save_model(result)
            result['created_at']=time.time()
            self.latest=result
        return result

    def summary(self):
        now=time.time()
        if self._summary_cache is not None and now-self._summary_at<8:
            return self._summary_cache
        stats=self.db.learning_stats()
        latest=self.latest
        horizon_reports={}
        if latest:
            for h,item in latest.get('models',{}).items():
                horizon_reports[h]={k:v for k,v in item.items() if k!='model'}
        payload={**stats,'mode':self.settings.mode.upper(),
                'model_status':latest['status'] if latest else 'COLLECTING',
                'model_id':latest['id'] if latest else None,
                'model_age_seconds':round(time.time()-latest['created_at']) if latest else None,
                'version':VERSION,'horizon_validation':horizon_reports,
                'forward':self.db.learning_forward_results(),
                'quote_forward':self.db.learning_quote_forward_results(),
                'note':'Predictions are for future Coinbase spot direction only, conditional on non-flat outcomes. Not Kalshi fill or settlement prediction. Scores are uncalibrated; model promotion is no guarantee of trading performance.'}
        self._summary_cache=payload
        self._summary_at=now
        return payload
