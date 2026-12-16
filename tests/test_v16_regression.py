"""Protect the restored v1.4 decision engine and fast-push separation."""
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from dashboard.config import Settings
from dashboard.feeds import AssetState
from dashboard.main import app
from dashboard.scalp import evaluate_scalp, tick_returns

NOW=10_000_000


def test_sparse_coinbase_ticks_no_longer_block_scanner_forever():
    s=AssetState('SOL')
    for t in range(NOW-90,NOW+1,2):
        price=100+0.002*(t-NOW+15) if t>=NOW-15 else 100
        s.ingest(price,t,t)
    x=evaluate_scalp('SOL',s,{'volatility_1m':.001},{'SOL':s},
                     None,None,NOW,8,{})
    # v1.5 required a trade near exactly 1s; real Coinbase timestamps can
    # be irregular. With the restored v1.4 windows, history is sufficient.
    assert x['status']!='WARMING UP',x
    assert x['returns']['15'] is not None
    assert 'v1.4' in x['scanner_basis']


def test_missing_minute_baseline_is_explained_not_permanent_warm():
    s=AssetState('SOL')
    for t in range(NOW-60,NOW+1,2):
        s.ingest(100+0.001*(t-NOW+60),t,t)
    x=evaluate_scalp('SOL',s,{'volatility_1m':None},{'SOL':s},
                     None,None,NOW,8,{})
    assert x['status']=='SCANNING',x
    assert any('volatility baseline unavailable' in t for t in x['blockers'])
    assert not x['early']


def test_v14_uses_5s_and_15s_observations_not_unvalidated_1s_entries():
    s=AssetState('SOL')
    for t in range(NOW-60,NOW+1):
        p=100 if t<NOW-15 else 100+(t-(NOW-15))*.005
        s.ingest(p,t,t)
    r=tick_returns(s.ticks,s.price,NOW)
    assert set(r)=={5,15,30,60}
    x=evaluate_scalp('SOL',s,{'volatility_1m':.001},{'SOL':s},
                     None,None,NOW,8,{})
    assert x['status'] in ('EARLY WATCH','MOVE UNDERWAY','SCANNING')
    assert x['status']!='FLASH WATCH'


def test_demo_prices_and_full_signals_continue_during_fast_update(tmp_path):
    with patch('dashboard.main.Settings', lambda:Settings(mode='demo',
        database=str(tmp_path/'test.sqlite3'),fast_push_seconds=.2,
        analysis_push_seconds=.5)):
        with TestClient(app) as client:
            with client.websocket_connect('/ws') as ws:
                first=ws.receive_json()
                assert first['mode']=='DEMO'
                assert first['fast_path']['signal_rules']=='v1.4 5s/15s (unchanged)'
                client.portal.call(client.app.state.changed.set)
                tick=ws.receive_json()
                assert tick['type']=='price_tick'
                full=next((message for _ in range(8) if (message:=ws.receive_json()).get('mode')=='DEMO'), None)
                assert full is not None
                assert full['fast_path']['analysis_interval_ms']==500
                assert all('scalp' in full['assets'][a] for a in ('BTC','ETH','SOL','XRP'))
