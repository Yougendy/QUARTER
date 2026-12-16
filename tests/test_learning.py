import json
import math
import random
from collections import deque
from pathlib import Path
from types import SimpleNamespace

from dashboard.db import Database
from dashboard.config import Settings
from dashboard.learning import (AdaptiveLearner, HORIZONS, VERSION,
                                extract_features, chronological_train,
                                fit_logistic, score_model)


def test_labels_are_future_only_and_original_features_immutable(tmp_path):
    path=str(tmp_path/'learning.sqlite3')
    db=Database(path)
    origin=1000.0
    features=[.2,-.3,.4,-.5,0.2,.1,-.2,.7]
    id1=db.learning_insert_sample('SOL',origin,origin,89.5,features,'TEST-SOL')
    assert id1
    # No earlier tick is an allowed label; a read at the original price
    # is not an example of positive follow-through.
    state=SimpleNamespace(ticks=deque([(1014.9,98.0,1)]))
    db.learning_resolve_samples({'SOL':state},1015.1)
    assert db.conn.execute('SELECT COUNT(*) FROM learning_labels').fetchone()[0]==0
    state.ticks.append((1015.8,90.0,1))
    db.learning_resolve_samples({'SOL':state},1016.0)
    row=db.conn.execute('SELECT * FROM learning_labels WHERE sample_id=? AND horizon=15',(id1,)).fetchone()
    assert row['status']=='OBSERVED' and row['direction']==1
    assert row['end_ts']>=origin+15
    assert db.conn.execute('SELECT features_json FROM learning_samples WHERE id=?',(id1,)).fetchone()[0]==json.dumps(features,separators=(',',':'))
    # No time travel: later ticks cannot rewrite an earlier forward result.
    state.ticks.append((1017,79.0,1))
    db.learning_resolve_samples({'SOL':state},1025)
    assert db.conn.execute('SELECT end_price FROM learning_labels WHERE sample_id=? AND horizon=15',(id1,)).fetchone()[0]==90.0
    db.close()
    reopened=Database(path)
    assert reopened.learning_recent_samples()['SOL']==origin
    assert reopened.learning_stats()['labels']['OBSERVED']==1
    reopened.close()


def test_missing_future_tick_is_explicit_and_not_trainable(tmp_path):
    db=Database(str(tmp_path/'missing.sqlite3'))
    id1=db.learning_insert_sample('BTC',1000,1000,100000,[0]*8)
    bad=SimpleNamespace(ticks=deque([(1014,99,1),(1024,101,1)]))
    db.learning_resolve_samples({'BTC':bad},1024)
    result=db.conn.execute('SELECT status FROM learning_labels WHERE sample_id=? AND horizon=15',(id1,)).fetchone()[0]
    assert result=='MISSING'
    assert db.learning_training_data()==[]
    db.close()


def test_flat_price_is_excluded_not_counted_as_win(tmp_path):
    db=Database(str(tmp_path/'flat.sqlite3'))
    id1=db.learning_insert_sample('BTC',1000,1000,100,[0]*8)
    db.learning_resolve_samples({'BTC':SimpleNamespace(ticks=deque([(1016,100.00001,1)]))},1017)
    row=db.conn.execute('SELECT status,direction FROM learning_labels WHERE sample_id=? AND horizon=15',(id1,)).fetchone()
    assert row['status']=='FLAT' and row['direction'] is None
    assert db.learning_training_data()==[]
    db.close()


def sample_rows():
    r=random.Random(2468)
    rows=[]
    # 24 chronologically distinct 15-minute blocks, spread across 4 assets.
    # Synthetic predictive relationship uses PEER 15s, not own momentum 15s.
    for block in range(24):
        for minute in range(12):
            for asset in ('BTC','ETH','SOL','XRP'):
                lead=r.choice((-1,1))
                feats=[r.uniform(-1,1),r.uniform(-1,1),r.uniform(-1,1),r.uniform(-1,1),
                       r.uniform(-1,1),lead*r.uniform(.6,2),r.uniform(-1,1),0.1]
                rows.append({'asset':asset,'origin_ts':block*900+minute*60+30,
                             'window_id':block,'horizon':30,'features':feats,'label':int(lead>0)})
    return rows


def test_chronological_holdout_only_uses_past_training_data():
    samples=sample_rows()
    fit=chronological_train(samples,30)
    assert fit['status']=='QUALIFIED',fit
    assert fit['validation_windows']==8 and fit['train_n']>=160
    assert fit['validation_n']==32  # one independently sampled asset × block
    assert fit['accuracy']>fit['momentum_baseline_accuracy']
    assert fit['brier']<fit['majority_baseline_brier']
    # Modify only future validation outcomes; coefficients must remain identical.
    changed=[dict(x,label=1-x['label']) if x['window_id']>=16 else x for x in samples]
    second=chronological_train(changed,30)
    assert second['model']==fit['model']
    assert second['accuracy']!=fit['accuracy']


def test_saved_model_and_shadow_output_do_not_pretend_proven_probability(tmp_path):
    db=Database(str(tmp_path/'models.sqlite3'))
    base={'version':VERSION,'status':'SHADOW','models':{'30':{'status':'SHADOW',
          'model':{'means':[0]*8,'scales':[1]*8,'weights':[0,0,0,0,0,3,0,0],
                   'intercept':0}}},'data_count':100}
    id1=db.learning_save_model(base)
    assert id1
    obj=db.learning_latest_model()
    assert obj['id']==id1 and obj['status']=='SHADOW'
    learner=AdaptiveLearner(db,Settings(mode='live',database=str(tmp_path/'models.sqlite3')))
    pred=learner.predict([0,0,0,0,0,1,0,0],now=obj['created_at']+1)
    assert pred['status']=='SHADOW' and pred['bias']=='UP'
    assert pred['horizons']['30']['validated'] is False
    # A shadow forecast may be recorded prospectively for validation, but
    # cannot be promoted into a Kalshi entry recommendation.
    sample=db.learning_insert_sample('BTC',1000,1000,100,[0]*8)
    db.learning_insert_forecasts(sample,pred)
    assert db.conn.execute('SELECT COUNT(*) FROM learning_forecasts').fetchone()[0]==1
    db.close()


def test_demo_never_uses_or_records_live_training_data(tmp_path):
    path=str(tmp_path/'demo.sqlite3')
    db=Database(path)
    learner=AdaptiveLearner(db,Settings(mode='demo',database=path))
    learner.observe({}, {'assets':{}},now=12345)
    assert db.learning_stats()['samples']==0
    assert learner.train() is None
    db.close()


def test_feature_extractor_rejects_stale_and_future_source_events():
    # Prevent including peer data received after the forecast timestamp.
    states={}
    snapshot={'assets':{}}
    for symbol in ('BTC','ETH','SOL','XRP'):
        state=SimpleNamespace(status='LIVE',price=100, last_exchange_ts=100,
            last_receipt_ts=100,ticks=deque([(i,100+0.01*i,None) for i in range(30,101)]))
        states[symbol]=state
        snapshot['assets'][symbol]={'features':{'volatility_1m':0.001}}
    assert extract_features('SOL',states,snapshot,100,8) is not None
    states['SOL'].last_exchange_ts=100.5
    assert extract_features('SOL',states,snapshot,100,8) is None
    states['SOL'].last_exchange_ts=100
    states['ETH'].last_exchange_ts=100.5
    states['XRP'].last_exchange_ts=100.5
    assert extract_features('SOL',states,snapshot,100,8) is None


def test_live_observation_and_future_label_pipeline(tmp_path):
    path=str(tmp_path/'live_pipeline.sqlite3')
    db=Database(path)
    learner=AdaptiveLearner(db,Settings(mode='live',database=path))
    now=1000.0
    states={}
    snapshot={'assets':{}}
    for j,asset in enumerate(('BTC','ETH','SOL','XRP')):
        ticks=deque([(now-90+i,100+j+0.003*i,None) for i in range(91)])
        states[asset]=SimpleNamespace(status='LIVE',price=ticks[-1][1],
                    last_exchange_ts=now,last_receipt_ts=now,ticks=ticks)
        snapshot['assets'][asset]={'features':{'volatility_1m':0.001},'market':None}
    learner.observe(states,snapshot,now)
    assert db.learning_stats()['samples']==4
    assert db.learning_stats()['labels']=={}
    # Only after time advances with new exchange events can labels appear.
    for s in states.values():
        s.last_exchange_ts=now+16
        s.last_receipt_ts=now+16
        s.price+=1
        s.ticks.append((now+16,s.price,None))
    learner.observe(states,snapshot,now+16)
    assert db.learning_stats()['samples']==4
    assert db.learning_stats()['labels']['OBSERVED']==4
    db.close()
    reopened=Database(path)
    learner2=AdaptiveLearner(reopened,Settings(mode='live',database=path))
    assert learner2.last_samples=={a:now for a in states}
    reopened.close()


def test_live_api_learning_status_and_forecasts_are_exposed_in_demo_without_data_leak(tmp_path):
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from dashboard.main import app
    path=str(tmp_path/'api.sqlite3')
    with patch('dashboard.main.Settings',lambda:Settings(mode='demo',database=path)):
        with TestClient(app) as client:
            j=client.get('/api/state').json()
            assert 'learning' in j
            assert j['learning']['mode']=='DEMO'
            assert j['learning']['samples']==0
            assert all(j['assets'][a]['learned']['status']=='DISABLED' for a in j['assets'])
            assert client.get('/api/learning/stats').json()['model_status']=='COLLECTING'
            assert 'Early Forecast Lab' in client.get('/').text
            assert 'renderLearning' in client.get('/app.js').text
    check=Database(path)
    assert check.learning_stats()['samples']==0
    check.close()


def _fake_kalshi_quote(ticker='KXSOL-ONE', at=1000.0, yes_ask=.40, yes_bid=.37):
    return {'ticker':ticker,'status':'open','received_at':at,
            'yes_ask_dollars':str(yes_ask),'no_ask_dollars':'.64',
            'yes_bid_dollars':str(yes_bid),'no_bid_dollars':'.60',
            'yes_bid_size_fp':'40','no_bid_size_fp':'30',
            'yes_ask_size_fp':'30','no_ask_size_fp':'20'}


def test_kalshi_quote_learning_is_ticker_specific_and_forward_only(tmp_path):
    db=Database(str(tmp_path/'quote.sqlite3'))
    x=db.learning_insert_sample('SOL',1000,1000,100,[0]*8,'KXSOL-ONE')
    assert not db.learning_insert_quote(x,'SOL','KXSOL-ONE','gte',_fake_kalshi_quote('OTHER'),1000)
    assert db.learning_insert_quote(x,'SOL','KXSOL-ONE','gte',_fake_kalshi_quote(),1000)
    entry=db.conn.execute('SELECT * FROM learning_entry_quotes').fetchone()
    assert entry['yes_ask']==.4
    forecast={'model_id':7,'status':'SHADOW',
              'horizons':{'15':{'bias':'UP','model_score':62.0,'validated':False}}}
    db.learning_insert_forecasts(x,forecast)
    # A quote from the previous contract cannot be used after rollover.
    assert db.learning_resolve_quote_marks({'SOL':_fake_kalshi_quote('OTHER',1016)},1016)==0
    assert db.learning_quote_forward_results()['15']['n']==0
    good=_fake_kalshi_quote('KXSOL-ONE',1016,yes_bid=.48)
    assert db.learning_resolve_quote_marks({'SOL':good},1017)==2
    observed=db.conn.execute("SELECT * FROM learning_quote_marks WHERE sample_id=? AND horizon=15 AND side='YES'",(x,)).fetchone()
    assert observed['status']=='OBSERVED'
    assert abs(observed['gross_edge_per_contract']-.08)<.000001
    summary=db.learning_quote_forward_results()['15']
    assert summary['n']==1 and summary['gross_bid_above_entry_ask_fraction']==1
    # A later quote does not overwrite the first future mark.
    db.learning_resolve_quote_marks({'SOL':_fake_kalshi_quote('KXSOL-ONE',1018,yes_bid=.2)},1019)
    assert db.conn.execute("SELECT sell_bid FROM learning_quote_marks WHERE sample_id=? AND horizon=15 AND side='YES'",(x,)).fetchone()[0]==.48
    db.close()


def test_missing_fresh_quote_is_not_a_successful_sell(tmp_path):
    db=Database(str(tmp_path/'quote_expired.sqlite3'))
    x=db.learning_insert_sample('SOL',1000,1000,100,[0]*8,'KXSOL-ONE')
    db.learning_insert_quote(x,'SOL','KXSOL-ONE','gte',_fake_kalshi_quote(),1000)
    # Still receiving a cached quote from before the target horizon: MISSING.
    assert db.learning_resolve_quote_marks({'SOL':_fake_kalshi_quote(at=1000)},1024)==2
    assert db.conn.execute("SELECT status FROM learning_quote_marks WHERE sample_id=? AND horizon=15 AND side='YES'",(x,)).fetchone()[0]=='MISSING'
    assert db.learning_quote_forward_results()['15']['n']==0
    db.close()


def test_saved_learning_history_visible_via_read_only_api(tmp_path):
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from dashboard.main import app
    path=str(tmp_path/'history.sqlite3')
    store=Database(path)
    store.learning_insert_sample('SOL',1000,1000,89.0,[0]*8,'TEST-MARKET')
    store.close()
    with patch('dashboard.main.Settings',lambda:Settings(mode='demo',database=path)):
        with TestClient(app) as client:
            r=client.get('/api/learning/history?limit=5')
            assert r.status_code==200
            original=r.json()['observations'][0]
            assert original['asset']=='SOL'
            assert original['features']==[0]*8
            assert original['labels']['15']=='PENDING'
            assert client.get('/api/learning/history?limit=999').status_code==422
