import json
import math
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from pathlib import Path
import pytest
from pydantic import ValidationError

from dashboard.config import ASSETS, Settings
from dashboard.db import Database
from dashboard.engine import AnalysisEngine
from dashboard.feeds import AssetState, iso_ts
from dashboard.features import ema,rsi,correlation,rolling_features,cross_asset_features
from dashboard.markets import market_preview,safe_ticker
from dashboard.models import MarketContext

UTC=timezone.utc
NOW=datetime(2026,11,7,11,0,tzinfo=UTC)

def ctx(**kw):
    values=dict(asset='BTC',title='Sample BTC contract',target='100.00',
        start_at=NOW,cutoff_at=NOW+timedelta(minutes=15),comparator='gt',
        settlement_source='Coinbase (test only)',verified_rules=True)
    values.update(kw)
    return MarketContext(**values)


def test_exact_target_comparison():
    base=ctx()
    assert not base.comparison(Decimal('100.00'))
    assert base.comparison(Decimal('100.000000001'))
    assert ctx(comparator='gte').comparison(Decimal('100.00'))
    assert ctx(comparator='lt').comparison(Decimal('99.99'))
    assert ctx(comparator='lte').comparison(Decimal('100.00'))


def test_validation_rejects_unsafe_and_naive_inputs():
    with pytest.raises(ValidationError): ctx(market_url='http://evil.com/private')
    with pytest.raises(ValidationError): ctx(cutoff_at=NOW-timedelta(seconds=1))
    with pytest.raises(ValidationError): ctx(start_at=datetime.now())
    with pytest.raises(ValidationError): ctx(settlement_method='average')
    with pytest.raises(ValueError): safe_ticker('bad/path')


def test_sequence_duplicate_out_of_order_and_future():
    s=AssetState('BTC')
    assert s.ingest('100',1000,1000,seq=1,trade_id=1)
    assert not s.ingest('101',1000,1000,seq=1,trade_id=1)
    assert not s.ingest('101',999,1001,seq=2,trade_id=2)
    assert not s.ingest('0',1002,1002,seq=2,trade_id=2)
    assert not s.ingest('100',1112,1000,seq=2,trade_id=2)
    assert s.rejected==4
    assert s.ingest('102',1005,1005,seq=4,trade_id=3)
    assert s.integrity_gap


def test_candle_boundary_and_five_minute_aggregation():
    s=AssetState('SOL')
    assert s.ingest('100',60,60,size='1')
    assert s.ingest('103',61,61,size='3')
    assert s.ingest('98',120,120,size='2')
    candles=s.recent_candles()
    assert len(candles)==2 and candles[0]['time']==60
    assert candles[0]['open']==100 and candles[0]['close']==103
    assert candles[0]['high']==103 and candles[0]['low']==100
    assert not candles[0]['partial'] and candles[1]['partial']
    aggregated=s.recent_candles(300)
    assert len(aggregated)==1 and aggregated[0]['high']==103
    assert aggregated[0]['low']==98


def test_rest_bars_discard_partial_and_do_not_count_twice():
    s=AssetState('ETH')
    s.seed_candles([[60,90,110,100,105,15],[120,100,105,101,104,22]], now=150)
    assert 60 in s.candles and 120 not in s.candles
    assert s.ingest('106',130,130,size='1')
    assert s.candles[120]['volume']==1
    assert s.candles[120]['source']=='LOCAL'


def test_indicators_and_low_sample_guard():
    assert ema([2,4,6],3)==4
    assert ema([1],5) is None
    assert rsi(list(range(15)))==100.0
    assert correlation([1,2,3],[4,5,6]) is None
    assert correlation(list(range(25)),list(reversed(range(25)))) == -1.0
    assert rolling_features([],[],0,100)['returns']['15'] is None


def test_correlation_only_aligned_completed_minutes():
    states={a:AssetState(a) for a in ASSETS}
    for a,s in states.items():
        s.now=10000
        prices=[100+i*0.12 for i in range(40)]
        s.seed_candles([[60*i,x-1,x+1,x,x,10] for i,x in enumerate(prices)],now=10000)
    corr=cross_asset_features(states)
    assert corr['BTC']['ETH']==1.0
    # No shared timestamps => correlation unavailable.
    states['XRP'].candles={}
    assert cross_asset_features(states)['BTC']['XRP'] is None


def test_market_kalshi_preview_does_not_invent_comparison():
    m=market_preview({'ticker':'MARKET-123','floor_strike':100,'strike_type':'greater',
                      'close_time':'2026-11-07T12:00:00Z','rules_primary':'Check external reference'})
    assert m['ticker']=='MARKET-123'
    assert m['rules_primary']=='Check external reference'
    assert 'comparator' not in m and 'settlement_price' not in m


def test_db_prediction_immutability_and_official_evaluation(tmp_path):
    db=Database(str(tmp_path/'test.db'))
    def event(lead,signal='UP',pref='YES'):
        return dict(timestamp=NOW.isoformat(),mode='live',asset='BTC',market_ticker='BTC-TICKER',
                    window_key='BTC-TICKER|2026-11-07T11:15:00+00:00|100',seconds_left=lead,action=signal,
                    preference=pref,strength=70,score=70,model_version='v1',price='101',target='100',
                    baseline_preference='YES',features={})
    for x in (603,602,601,299,61): db.insert_prediction(event(x))
    db.insert_prediction(event(605,'WAIT','UNAVAILABLE'))
    assert db.evaluation()['official_evaluated_windows']==0
    db.set_outcome(event(0)['window_key'],'yes','official_kalshi')
    eval=db.evaluation()
    assert eval['official_evaluated_windows']==1
    assert eval['evaluated_lead_samples']==3
    assert eval['accuracy']==1.0
    assert len(db.list_predictions())==6
    with pytest.raises(ValueError):db.set_outcome(event(0)['window_key'],'no','manual_observed')
    db.close()


def test_engine_wait_unknown_context_and_demo_never_logged(tmp_path):
    db=Database(str(tmp_path/'test.db'))
    states={a:AssetState(a) for a in ASSETS}
    eng=AnalysisEngine(Settings(mode='demo',database=str(tmp_path/'test.db')),db,states)
    snapshot=eng.calculate()
    assert all(x['action']=='WAIT' for x in snapshot['assets'].values())
    eng.record(snapshot)
    assert not db.list_predictions()
    db.close()


def test_coinbase_recorded_provider_message():
    fixture=Path(__file__).parent/'fixtures'/'coinbase_ticker.json'
    msg=json.loads(fixture.read_text())
    s=AssetState('ETH')
    ts=iso_ts(msg['time'])
    assert s.ingest(msg['price'],ts,ts+.1,msg['last_size'],msg['sequence'],msg['trade_id'],msg['best_bid'],msg['best_ask'])
    assert s.price_text=='1285.22' and s.bid==1285.04 and s.ask==1285.27
    assert s.candles[int(ts//60)*60]['close']==1285.22


def test_no_order_execution_code_paths():
    source=Path(__file__).resolve().parents[1]/'dashboard'
    text='\n'.join(p.read_text() for p in source.glob('*.py'))
    assert 'def place_order' not in text
    assert '/portfolio/orders' not in text
    assert 'POST /orders' not in text


def test_model_signal_requires_stability_and_honors_feed_loss(tmp_path):
    from unittest.mock import patch
    now=10_000_000
    db=Database(str(tmp_path/'eng.db'))
    states={a:AssetState(a) for a in ASSETS}
    for s in states.values():
        seed=[]
        base=(now//60-90)*60
        for i in range(85):
            ts=base+60*i;p=90+i*.11
            seed.append([ts,p-.03,p+.03,p-.01,p,100+i])
        s.seed_candles(seed,now)
        for i in range(150):
            t=now-149+i
            s.ingest(99+i*.02,t,t,size=2)
    eng=AnalysisEngine(Settings(mode='live',database=str(tmp_path/'eng.db')),db,states)
    eng.set_context(MarketContext(asset='BTC',title='Signal test',target='95',
             start_at=datetime.fromtimestamp(now-600,UTC),cutoff_at=datetime.fromtimestamp(now+300,UTC),
             settlement_source='Coinbase testing',verified_rules=True))
    with patch('dashboard.engine.time.time',return_value=now):
        first=eng.calculate()['assets']['BTC']
        second=eng.calculate()['assets']['BTC']
        third=eng.calculate()['assets']['BTC']
        assert first['action']=='WAIT' and '1/3' in first['reason']
        assert second['action']=='WAIT' and '2/3' in second['reason']
        assert third['action']=='UP' and third['preference']=='YES'
        states['BTC'].status='RECONNECTING'
        stale=eng.calculate()['assets']['BTC']
        assert stale['action']=='WAIT' and 'RECONNECTING' in stale['reason']
        assert stale['preference']=='UNAVAILABLE'
    db.close()

SOL_15M_RULE = (
    "If the simple average of the sixty seconds of CF Benchmarks' SOLUSDRTI "
    "before 7:30 AM EST on Nov 7, 2026 is at least the simple average of "
    "the sixty seconds of CF Benchmarks' SOLUSDRTI before 7:15 AM EST "
    "on November 7, 2026, then the market resolves to Yes."
)


def test_user_reported_15_minute_kalshi_rules_are_paired_average_not_spot():
    from dashboard.markets import classify_contract_rules
    parsed = classify_contract_rules(SOL_15M_RULE, "Not all cryptocurrency price data is the same.", "custom")
    assert parsed['settlement_method_hint'] == 'paired_averages'
    assert parsed['comparison_hint'] == 'gte'  # "at least" includes equality.
    assert parsed['settlement_source_hint'] == 'CF Benchmarks SOLUSDRTI'
    assert parsed['rule_review_required']


def test_15_minute_relative_market_accepts_null_target_but_never_compares_price():
    start=datetime.fromisoformat('2026-11-07T12:15:00+00:00')
    end=datetime.fromisoformat('2026-11-07T12:30:00+00:00')
    reference=ctx(asset='SOL',title='SOL price up in next 15 mins?',
            market_ticker='KXSOL15M-26NOV070730-30',target=None,
            start_at=start,cutoff_at=end,trading_close_at=end,
            comparator='gte',settlement_method='paired_averages',
            settlement_source='CF Benchmarks SOLUSDRTI',verified_rules=False,
            rules=SOL_15M_RULE)
    assert reference.target is None
    assert reference.cutoff_at > reference.start_at
    with pytest.raises(ValueError,match='starting-average'):
        reference.comparison(Decimal('89.8598'))
    with pytest.raises(ValidationError,match='Cutoff must be after'):
        ctx(asset='SOL',title='Bad imported times',
            start_at=start,cutoff_at=start,target='89.8598')


def test_paired_average_cannot_be_invented_for_non_kalshi_markets():
    with pytest.raises(ValidationError):
        ctx(settlement_method='paired_averages',target=None,market_ticker=None)
