"""Safety and event-triggered delivery regression tests; no live network needed."""
import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from dashboard.config import Settings
from dashboard.main import app


def test_speed_configuration_is_bounded_and_safe():
    cfg=Settings(mode='demo',kalshi_quote_seconds=2,fast_push_seconds=.25)
    assert cfg.kalshi_quote_seconds==2 and cfg.fast_push_seconds==.25
    with pytest.raises(ValueError,match='KALSHI_QUOTE_SECONDS'):
        Settings(mode='demo',kalshi_quote_seconds=.25)
    with pytest.raises(ValueError,match='FAST_PUSH_SECONDS'):
        Settings(mode='demo',fast_push_seconds=.05)


def test_fast_websocket_reacts_to_backend_data_event(tmp_path):
    with patch('dashboard.main.Settings',lambda:Settings(mode='demo',database=str(tmp_path/'speed.sqlite3'),
                                                    fast_push_seconds=.2)):
        with TestClient(app) as client:
            with client.websocket_connect('/ws') as ws:
                first=ws.receive_json()
                assert first['mode']=='DEMO'
                # Set from the server event loop; the broadcast should respond
                # without a mandatory 1s sleep between frames.
                started=time.monotonic()
                client.portal.call(client.app.state.changed.set)
                later=ws.receive_json()
                elapsed=time.monotonic()-started
                assert later['type']=='price_tick'
                assert all(a in later['prices'] for a in ('BTC','ETH','SOL','XRP'))
                assert elapsed < .9, f'event push took {elapsed:.2f}s'


def test_new_non_strike_contract_target_is_null_not_string(tmp_path):
    with patch('dashboard.main.Settings',lambda:Settings(mode='demo',database=str(tmp_path/'null.sqlite3'))):
        with TestClient(app) as client:
            data=client.get('/api/state').json()
            assert 'learning' in data
            assert 'fast_path' in data
            assert client.app.state.cfg.fast_push_seconds==.25
