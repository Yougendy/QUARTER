"""Target-aware reference is distinct from Kalshi settlement data."""
import asyncio
from datetime import datetime, timezone, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from dashboard.feeds import AssetState
from dashboard.target_model import opening_proxy, target_forecast
from dashboard.models import MarketContext
from dashboard.markets import KalshiReader, QUARTER_HOUR_SERIES, classify_contract_rules
from dashboard.main import app
from dashboard.config import Settings

UTC=timezone.utc
BASE=2_000_100  # start of 15m contract, multiple of 60
BASE = BASE//900*900
RULE=("If the simple average of the sixty seconds of CF Benchmarks' "
      "SOLUSDRTI before 7:30 AM is at least the simple average of the sixty "
      "seconds of CF Benchmarks' SOLUSDRTI before 7:15 AM then resolves Yes")


def contract(start=BASE, target=None, comparison="gte", asset="SOL"):
    return MarketContext(asset=asset,title="Kalshi auto 15m",target=target,
       start_at=datetime.fromtimestamp(start,UTC),
       cutoff_at=datetime.fromtimestamp(start+900,UTC),
       trading_close_at=datetime.fromtimestamp(start+900,UTC),
       comparator=comparison,settlement_method="paired_averages",
       market_ticker="KXSOL15M-EXAMPLE-30",source="kalshi_auto",
       settlement_source="CF Benchmarks SOLUSD_RTI",auto_follow=True)


def state_with_candle(price=100):
    s=AssetState("SOL")
    s.seed_candles([[BASE-60,price-1,price+1,price-.25,price+.25,10]], BASE+20)
    s.price=price+1
    s.price_text=str(s.price)
    return s


def feature(vol=.001,ret=.02):
    return {"volatility_1m":vol,"returns":{"60":ret}}


def test_opening_previous_minute_not_current_or_future():
    s=state_with_candle(100)
    s.candles[BASE]={"time":BASE,"open":700,"high":700,"low":700,"close":700}
    value,kind,description=opening_proxy(s,BASE)
    assert kind=="COARSE_COINBASE_PROXY"
    assert abs(value-100)<.000001
    assert 'not a 60s index average' in description
    assert value!=700


def test_live_second_samples_preferred_but_do_not_use_post_start():
    s=state_with_candle(100)
    # Historical observations covering 55s of opening reference minute.
    for i in range(55):
        s.ticks.append((BASE-58+i,100+i/1000,1))
    s.ticks.append((BASE+2,50000,1))  # massive post-start move must be ignored
    value,kind,_=opening_proxy(s,BASE)
    assert kind=='OBSERVED_COINBASE_PROXY'
    assert 100<value<101


def test_target_side_can_disagree_with_micro_direction_and_shrinks_with_time():
    s=state_with_candle(100)
    s.price=102
    # Technical DOWN: price currently above opening proxy; YES can remain more
    # plausible despite short-term declining momentum.
    long=target_forecast(contract(),s,feature(.001,-.03),BASE+100,True,"DOWN")
    short=target_forecast(contract(),s,feature(.001,-.03),BASE+800,True,"DOWN")
    assert long['side']=='YES' and long['price_direction']=='UP'
    assert short['side']=='YES' and short['price_direction']=='UP'
    assert short['seconds_left']==100
    assert long['expected_move_dollars']>short['expected_move_dollars']
    assert short['required_move_per_minute']!=long['required_move_per_minute']
    assert long['proxy'] and 'not a 60s index average' in long['reference_origin']


def test_ambiguous_near_target_wait_and_stale_wait():
    s=state_with_candle(100)
    s.price=100.005
    x=target_forecast(contract(),s,feature(.002),BASE+600,True,"UP")
    assert x['side']=='WAIT' and x['quality']=='AMBIGUOUS'
    x=target_forecast(contract(),s,feature(.002),BASE+600,False,"UP")
    assert x['side']=='WAIT' and 'stale' in x['reason'].lower()


def test_comparator_inverse_and_expired_windows():
    s=state_with_candle(100)
    s.price=103
    down_condition=target_forecast(contract(comparison='lte'),s,feature(),BASE+500,True,'UP')
    assert down_condition['side']=='NO' and down_condition['price_direction']=='UP'
    expired=target_forecast(contract(),s,feature(),BASE+901,True,'UP')
    assert expired['side']=='WAIT'


def test_missing_reference_does_not_invent_target():
    s=AssetState('SOL');s.price=100
    missing=target_forecast(contract(),s,feature(),BASE+500,True,'UP')
    assert missing['reference'] is None and missing['side']=='WAIT'


def test_kalshi_series_stable_and_actual_response_required():
    assert QUARTER_HOUR_SERIES=={'BTC':'KXBTC15M','ETH':'KXETH15M','SOL':'KXSOL15M','XRP':'KXXRP15M'}
    assert classify_contract_rules(RULE,'')['settlement_method_hint']=='paired_averages'
    async def run():
        async def handler(req):
            assert req.url.params['series_ticker']=='KXSOL15M'
            assert req.url.params['status']=='open'
            return httpx.Response(200,json={'markets':[
             {'ticker':'KXSOL15M-SAMPLE-30','status':'open','close_time':'2026-11-07T12:30:00Z',
              'rules_primary':RULE},
             {'ticker':'KXBTC15M-WRONG-30','status':'open','close_time':'2026-11-07T12:30:00Z'}]})
        reader=KalshiReader()
        await reader.client.aclose()
        reader.client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try: return await reader.open_series_markets('KXSOL15M')
        finally: await reader.close()
    rows=asyncio.run(run())
    assert len(rows)==1 and rows[0]['ticker']=='KXSOL15M-SAMPLE-30'
    assert rows[0]['series_ticker']=='KXSOL15M'


def test_target_panel_is_served_and_simulated_mode_does_not_write_live(tmp_path,monkeypatch):
    with pytest.MonkeyPatch.context() as mock:
        mock.setattr('dashboard.main.Settings',lambda:Settings(mode='demo',database=str(tmp_path/'test.sqlite3')))
        with TestClient(app) as client:
            html=client.get('/').text
            assert '15M Target Radar' in html
            assert '/app.js?v=1.7.0' in html
            state=client.get('/api/state').json()
            assert 'target_analysis' in state['assets']['SOL']
            assert state['mode']=='DEMO'


def test_live_auto_follows_all_four_series_without_manual_entry(tmp_path,monkeypatch):
    """Regression: public series discovery isn't dependent on an old configured ticker."""
    import time as wallclock
    from unittest.mock import patch
    from dashboard.db import Database
    close=(int(wallclock.time()//900)+1)*900
    close_iso=datetime.fromtimestamp(close,UTC).isoformat()
    class FakeReader:
        def __init__(self):
            self.calls=[]
        async def open_series_markets(self,series):
            self.calls.append(series)
            return [{"ticker":series+"-FAKE-30","title":series+" next 15m", "status":"open",
                "close_time":close_iso,"rules_primary":RULE,"rules_secondary":"",
                "settlement_method_hint":"paired_averages","comparison_hint":"gte",
                "settlement_source_hint":"CF Benchmarks SAMPLE", "series_ticker":series}]
        async def get_ticker(self,ticker):
            return {"ticker":ticker,"status":"open", "yes_bid_dollars":"0.33",
                     "yes_ask_dollars":"0.35", "no_bid_dollars":"0.65", "no_ask_dollars":"0.67"}
        async def discover(self,*a,**k):
            raise AssertionError('Broad discovery should not be needed for auto rollover')
        async def close(self): pass
    async def no_feed(states,stop,*other):
        await stop.wait()
    async def no_warm_start(states):
        return
    dbpath=str(tmp_path/'learn.db')
    db=Database(dbpath)
    previous=MarketContext(asset='SOL',title='Old expired contract',target=None,
        start_at=datetime.fromtimestamp(close-1800,UTC),cutoff_at=datetime.fromtimestamp(close-900,UTC),
        settlement_method='paired_averages',market_ticker='KXSOL15M-PREVIOUS-30',
        settlement_source='CF Benchmarks',source='kalshi_auto')
    db.save_context(previous);db.close()
    fake=FakeReader()
    with patch('dashboard.main.Settings',lambda:Settings(mode='live',database=dbpath)):
      with patch('dashboard.main.KalshiReader',lambda:fake):
       with patch('dashboard.main.warm_start',no_warm_start),patch('dashboard.main.coinbase_stream',no_feed):
        with TestClient(app) as client:
            # Lifespan awaits start and schedules the auto market task.
            import time
            for _ in range(50):
                rows=client.get('/api/markets').json()
                if len(rows)==4 and all(x['source']=='kalshi_auto' for x in rows.values()) and rows['SOL']['market_ticker']!='KXSOL15M-PREVIOUS-30':
                    break
                time.sleep(.02)
            assert len(rows)==4,rows
            assert all(row['target'] is None for row in rows.values())
            assert all(row['auto_follow'] for row in rows.values())
            assert all(datetime.fromisoformat(row['cutoff_at'].replace('Z','+00:00')).timestamp()==close for row in rows.values())
            assert set(fake.calls)==set(QUARTER_HOUR_SERIES.values())
            snap=client.get('/api/state').json()
            assert all(snap['assets'][a]['target_analysis']['reference_kind']=='UNAVAILABLE' for a in QUARTER_HOUR_SERIES)
