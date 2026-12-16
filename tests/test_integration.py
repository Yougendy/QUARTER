from datetime import datetime,timedelta,timezone
from fastapi.testclient import TestClient
from unittest.mock import patch

from dashboard.config import ASSETS,Settings
from dashboard.main import app


def test_demo_http_websocket_market_settings_and_delete(tmp_path):
    # Same public API/UI served by the actual FastAPI application, without external network.
    with patch('dashboard.main.Settings', lambda: Settings(mode='demo',database=str(tmp_path/'test.sqlite3'))):
        with TestClient(app) as client:
            assert client.get('/').status_code == 200
            assert client.get('/app.js').status_code == 200
            assert client.get('/style.css').status_code == 200
            assert client.get('/health').json()['mode'] == 'demo'
            snapshot=client.get('/api/state').json()
            assert snapshot['mode']=='DEMO'
            assert set(snapshot['assets'])==set(ASSETS)
            assert all(snapshot['assets'][a]['price'] is not None for a in ASSETS)
            assert len(client.get('/api/candles/BTC?interval=60').json()['candles'])>=100
            assert client.get('/api/candles/BTC?interval=1').status_code == 422
            with client.websocket_connect('/ws') as ws:
                live=ws.receive_json()
                assert live['mode']=='DEMO'
                assert set(live['assets'])==set(ASSETS)
            now=datetime.now(timezone.utc)
            market={'asset':'ETH','title':'Manual test 15m','target':'100',
                    'start_at':(now-timedelta(minutes=3)).isoformat(),
                    'cutoff_at':(now+timedelta(minutes=12)).isoformat(),
                    'comparator':'gt','settlement_source':'Unverified',
                    'verified_rules':False,'source':'manual'}
            r=client.post('/api/market',json=market)
            assert r.status_code == 200,r.text
            assert client.get('/api/markets').json()['ETH']['target']=='100'
            # A manually entered target without confirmed rules must not emit a call.
            res=client.app.state.engine.calculate()['assets']['ETH']
            assert res['action']=='WAIT' and res['preference']=='UNAVAILABLE'
            bad={**market,'market_url':'http://example.com/private'}
            assert client.post('/api/market',json=bad).status_code == 422
            cfg=client.post('/api/settings',json={'min_evidence':60,'stale_seconds':9,'min_seconds_left':30})
            assert cfg.status_code == 200 and cfg.json()['min_evidence']==60
            assert client.delete('/api/market/ETH').status_code==200
            assert 'ETH' not in client.get('/api/markets').json()
            assert client.get('/api/evaluation').json()['official_evaluated_windows']==0
            assert client.get('/api/scalp/history').status_code==200
            assert client.get('/api/scalp/evaluation').json()['events']==0
            assert 'Scalp Radar' in client.get('/').text
            assert client.get('/api/predictions').json()['predictions']==[]


def test_paired_average_context_via_api_stays_wait_without_reference(tmp_path):
    with patch('dashboard.main.Settings', lambda: Settings(mode='demo',database=str(tmp_path/'pair.sqlite3'))):
        with TestClient(app) as client:
            start=datetime.fromisoformat('2026-11-07T12:15:00+00:00')
            cutoff=datetime.fromisoformat('2026-11-07T12:30:00+00:00')
            payload={'asset':'SOL','title':'SOL price up in next 15 mins?',
                'market_ticker':'KXSOL15M-26NOV070730-30','target':None,
                'start_at':start.isoformat(),'cutoff_at':cutoff.isoformat(),
                'trading_close_at':cutoff.isoformat(),'comparator':'gte',
                'settlement_method':'paired_averages',
                'settlement_source':'CF Benchmarks SOLUSDRTI',
                'rules':'Opening and closing 60-second CF Benchmarks averages',
                'source':'kalshi_review','verified_rules':False}
            result=client.post('/api/market',json=payload)
            assert result.status_code==200,result.text
            assert client.get('/api/markets').json()['SOL']['target'] is None
            wrong={**payload,'cutoff_at':start.isoformat()}
            result=client.post('/api/market',json=wrong)
            assert result.status_code==422 and 'Cutoff must be after market start' in result.text


def test_live_auto_rollover_tracks_kalshi_paired_average_without_fabricated_target(tmp_path):
    import asyncio
    import time
    from dashboard.db import Database
    from dashboard.models import MarketContext
    old_end=datetime.now(timezone.utc)-timedelta(minutes=1)
    db_path=str(tmp_path/'auto.sqlite3')
    db=Database(db_path)
    db.save_context(MarketContext(asset='SOL',title='Expired SOL window',target='89.8598',
        start_at=old_end-timedelta(minutes=15),cutoff_at=old_end,
        market_ticker='KXSOL15M-OLD',series_ticker='KXSOL15M',
        comparator='gte',settlement_method='paired_averages',
        settlement_source='CF Benchmarks SOLUSDRTI',verified_rules=False))
    db.close()
    end=datetime.now(timezone.utc)+timedelta(minutes=9)
    candidate={
        'asset':'SOL','status':'open', 'ticker':'KXSOL15M-NEW',
        'title':'SOL price up in next 15 mins?', 'series_ticker':'KXSOL15M',
        'close_time':end.isoformat(),'floor_strike':None,
        'rules_primary':"If the simple average of the sixty seconds of CF Benchmarks' SOLUSDRTI before closing is at least the simple average of the sixty seconds of CF Benchmarks' SOLUSDRTI before opening, the market resolves Yes.",
        'rules_secondary':'The reference is CF Benchmarks.',
        'settlement_method_hint':'paired_averages','comparison_hint':'gte',
        'settlement_source_hint':'CF Benchmarks SOLUSDRTI'}
    class Reader:
        async def discover(self,force=False): return [candidate]
        async def open_series_markets(self, series_ticker): return [candidate]
        async def get_ticker(self,ticker): return {'status':'open'}
        async def close(self): pass
    async def dummy_warm_start(states): pass
    async def dummy_stream(states,stop,on_tick): await stop.wait()
    with (patch('dashboard.main.Settings',lambda:Settings(mode='live',database=db_path,kalshi_refresh_seconds=45)),
          patch('dashboard.main.KalshiReader',Reader),
          patch('dashboard.main.warm_start',dummy_warm_start),
          patch('dashboard.main.coinbase_stream',dummy_stream)):
        with TestClient(app) as client:
            data=client.get('/api/markets').json()
            # Lifespan background work can run after the first REST call.
            for _ in range(20):
                if data['SOL']['market_ticker']=='KXSOL15M-NEW': break
                time.sleep(.025)
                data=client.get('/api/markets').json()
            assert data['SOL']['market_ticker']=='KXSOL15M-NEW',data
            assert data['SOL']['target'] is None  # MUST NOT carry $89.8598 forward.
            assert data['SOL']['comparator']=='gte'
            assert data['SOL']['settlement_method']=='paired_averages'
            snapshot=client.get('/api/state').json()['assets']['SOL']
            assert snapshot['action']=='WAIT' and snapshot['target'] is None
