# -*- coding: utf-8 -*-
"""Offline history contracts; no configured providers or database are constructed."""
import datetime
import json
from types import SimpleNamespace
from unittest.mock import patch, Mock

import pandas as pd
import pytest

from src.services.stock_service import StockService

CST = datetime.timezone(datetime.timedelta(hours=8))


@pytest.fixture(autouse=True)
def _reset_daily_source_health():
    """The daily source circuit breaker is class level state, so it is reset
    here to keep these tests independent of each other."""
    from data_provider.base import DataFetcherManager
    DataFetcherManager.reset_daily_source_health()
    yield
    DataFetcherManager.reset_daily_source_health()


def _freeze_clock(monkeypatch, moment):
    """Fix the clock the freshness judgement reads, so it stays reproducible."""
    from src.services import stock_service
    monkeypatch.setattr(stock_service, '_now', lambda: moment)


def _freshness(data_as_of, quality='available'):
    from src.services import stock_service
    return stock_service._evaluate_freshness(data_as_of, quality)


def test_history_preserves_provider_provenance():
    frame = pd.DataFrame([dict(date='2026-11-12', open=10, high=12, low=9,
                               close=11, volume=100, amount=1100, pct_chg=0)])
    frame.attrs['history_metadata'] = dict(source='ADataFetcher', upstream_source='eastmoney',
        adjustment='qfq', volume_unit='share', amount_unit='CNY', quality='available',
        fetched_at='2026-11-14T12:00:00+00:00')
    manager = Mock()
    manager.get_daily_data.return_value = (frame, 'ADataFetcher')
    manager.get_stock_name.return_value = 'fixture'
    with patch('data_provider.base.DataFetcherManager', return_value=manager), \
            patch('src.services.stock_service.StockRepository'):
        result = StockService().get_history_data('600519')
    assert result['metadata']['upstream_source'] == 'eastmoney'
    assert result['metadata']['data_as_of'] == '2026-11-12'
    assert result['data'][0]['volume'] == 100
    assert result['data'][0]['change_percent'] == 0


def test_http_history_serializes_unknown_and_unavailable_quality():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.v1.endpoints.stocks import router
    app = FastAPI()
    app.include_router(router, prefix='/api/v1/stocks')
    manager = Mock()
    frame = pd.DataFrame([dict(date='2026-11-13', open=10, high=10, low=10,
                              close=10, volume=0, amount=0, pct_chg=0)])
    manager.get_daily_data.side_effect = [(frame, 'LegacySource'), (pd.DataFrame(), 'LegacySource'),
                                         RuntimeError('private provider diagnostic')]
    manager.get_stock_name.return_value = 'fixture'
    with patch('data_provider.base.DataFetcherManager', return_value=manager), \
            patch('src.services.stock_service.StockRepository'):
        client = TestClient(app)
        first = client.get('/api/v1/stocks/600519/history').json()
        assert first['metadata']['source'] == 'LegacySource'
        assert first['metadata']['quality'] == 'unknown'
        assert first['metadata']['adjustment'] == 'unknown'
        assert first['metadata']['upstream_source'] == 'unknown'
        assert first['metadata']['freshness'] == 'unknown'
        assert first['data'][0]['volume'] == 0
        for _ in range(2):
            result = client.get('/api/v1/stocks/600519/history').json()
            assert result['metadata']['quality'] == 'unavailable'
            assert result['data'] == []
            assert 'private' not in str(result)
        assert client.get('/api/v1/stocks/600519/history?period=weekly').status_code == 422


def test_freshness_uses_the_last_completed_session(monkeypatch):
    """2026-11-15 is a Sunday, so the last completed session is Friday 2026-11-13."""
    _freeze_clock(monkeypatch, datetime.datetime(2026, 11, 15, 10, 0, tzinfo=CST))
    assert _freshness('2026-11-13') == 'current'
    # Missing Friday must not read as current just because Thursday is one day back.
    assert _freshness('2026-11-12') == 'stale'
    assert _freshness('2026-11-06') == 'stale'


def test_freshness_after_close_requires_the_session_of_that_day(monkeypatch):
    _freeze_clock(monkeypatch, datetime.datetime(2026, 11, 13, 15, 30, tzinfo=CST))
    assert _freshness('2026-11-13') == 'current'
    assert _freshness('2026-11-12') == 'stale'


def test_hong_kong_history_uses_its_own_closing_session(monkeypatch):
    _freeze_clock(monkeypatch, datetime.datetime(2026, 11, 13, 15, 30, tzinfo=CST))
    frame = pd.DataFrame([dict(date='2026-11-12', open=10, high=12, low=9, close=11)])
    frame.attrs['history_metadata'] = {"quality": "available"}
    with patch('data_provider.base.DataFetcherManager') as manager, \
            patch('src.services.stock_service.StockRepository'):
        manager.return_value.get_daily_data.return_value = (frame, 'fixture')
        result = StockService().get_history_data('00700.HK')
    assert result['metadata']['freshness'] == 'current'
    assert _freshness('2026-11-12') == 'stale'


def test_freshness_before_the_open_accepts_the_previous_completed_session(monkeypatch):
    _freeze_clock(monkeypatch, datetime.datetime(2026, 11, 13, 8, 30, tzinfo=CST))
    assert _freshness('2026-11-12') == 'current'
    # Today's session has not closed yet, so today cannot be certified.
    assert _freshness('2026-11-13') == 'unknown'


def test_freshness_during_the_session_does_not_certify_today(monkeypatch):
    _freeze_clock(monkeypatch, datetime.datetime(2026, 11, 13, 10, 0, tzinfo=CST))
    assert _freshness('2026-11-12') == 'current'
    assert _freshness('2026-11-13') == 'unknown'


def test_freshness_on_a_weekend_uses_the_last_session(monkeypatch):
    _freeze_clock(monkeypatch, datetime.datetime(2026, 11, 14, 10, 0, tzinfo=CST))
    assert _freshness('2026-11-13') == 'current'
    assert _freshness('2026-11-12') == 'stale'


def test_freshness_on_a_legal_holiday_uses_the_last_session_before_the_break(monkeypatch):
    """2026-10-01 to 2026-10-07 is the National Day break, so 2026-09-30 is the last session."""
    _freeze_clock(monkeypatch, datetime.datetime(2026, 10, 5, 10, 0, tzinfo=CST))
    assert _freshness('2026-09-30') == 'current'
    assert _freshness('2026-09-29') == 'stale'


def test_freshness_refuses_future_and_non_session_dates(monkeypatch):
    _freeze_clock(monkeypatch, datetime.datetime(2026, 11, 15, 10, 0, tzinfo=CST))
    assert _freshness('2026-11-20') == 'unknown'
    assert _freshness('2026-11-14') == 'unknown'


def test_freshness_is_unknown_without_a_calendar(monkeypatch):
    from src.services import stock_service
    monkeypatch.setattr(stock_service, '_get_xshg_calendar', lambda: None)
    _freeze_clock(monkeypatch, datetime.datetime(2026, 11, 15, 10, 0, tzinfo=CST))
    assert _freshness('2026-11-13') == 'unknown'


def test_freshness_is_unknown_for_unverified_quality(monkeypatch):
    _freeze_clock(monkeypatch, datetime.datetime(2026, 11, 15, 10, 0, tzinfo=CST))
    assert _freshness('2026-11-13', 'unknown') == 'unknown'
    assert _freshness('2026-11-13', None) == 'unknown'
    assert _freshness(None, 'available') == 'unknown'


def _stub_fetcher(name, priority, rows=None, error=None):
    from data_provider.base import BaseFetcher
    class StubFetcher(BaseFetcher):
        allow_empty_daily_data = True

        def __init__(self):
            self.name = name
            self.priority = priority
            self._rows = rows if rows is not None else []
            self._error = error

        def _fetch_raw_data(self, stock_code, start_date, end_date):
            if self._error is not None:
                raise self._error
            return pd.DataFrame(self._rows)

        def _normalize_data(self, df, stock_code):
            frame = df.rename(columns={'trade_date': 'date'}).copy()
            frame.attrs['history_metadata'] = {'source': self.name, 'quality': 'unknown'}
            return frame
    return StubFetcher()


def _payload():
    return dict(provider_version='2.9.5', upstream_source='eastmoney',
                upstream_host='push2his.eastmoney.com', adjustment='qfq',
                adjustment_passthrough=True, volume_multiplier=100,
                volume_unit='share', amount_multiplier=None, amount_unit='CNY',
                bars=[dict(stock_code='600519', trade_date='2026-11-13', open=10, high=12,
                           low=9, close=11, volume=100, amount=1100, change_pct=0)])


def _client(manager):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.v1.endpoints.stocks import router
    app = FastAPI()
    app.include_router(router, prefix='/api/v1/stocks')
    return TestClient(app)


def test_provider_to_manager_to_service_to_api_contract_over_the_real_manager(monkeypatch):
    from src.services import stock_service
    from data_provider.base import DataFetcherManager
    from data_provider.adata_fetcher import ADataFetcher
    _freeze_clock(monkeypatch, datetime.datetime(2026, 11, 15, 10, 0, tzinfo=CST))
    failing = _stub_fetcher('FailingFetcher', 0, error=TimeoutError('upstream timed out'))
    manager = DataFetcherManager(fetchers=[failing, ADataFetcher()])
    manager.get_stock_name = lambda code, *args, **kwargs: 'fixture'
    with patch('data_provider.base.DataFetcherManager', return_value=manager), \
            patch('src.services.stock_service.StockRepository'), \
            patch('data_provider.adata_fetcher.subprocess.run',
                  return_value=SimpleNamespace(stdout=json.dumps(_payload()))):
        response = _client(manager).get('/api/v1/stocks/600519/history')
    assert response.status_code == 200
    body = response.json()
    assert body['stock_code'] == '600519'
    assert body['period'] == 'daily'
    assert body['metadata']['source'] == 'ADataFetcher'
    assert body['metadata']['upstream_source'] == 'eastmoney'
    assert body['metadata']['provider_version'] == '2.9.5'
    assert body['metadata']['adjustment'] == 'qfq'
    assert body['metadata']['volume_unit'] == 'share'
    assert body['metadata']['amount_unit'] == 'CNY'
    assert body['metadata']['quality'] == 'available'
    assert body['metadata']['freshness'] == 'current'
    assert body['metadata']['data_as_of'] == '2026-11-13'
    assert body['metadata']['fallback_reason'] == 'FailingFetcher:TimeoutError'
    assert body['metadata']['unavailable_reason'] is None
    assert body['data'][0]['volume'] == 100
    assert body['data'][0]['change_percent'] == 0


def test_all_sources_empty_is_reported_as_empty_or_provider_error():
    from data_provider.base import DataFetcherManager
    empty = _stub_fetcher('EmptyFetcher', 0, rows=[])
    manager = DataFetcherManager(fetchers=[empty])
    manager.get_stock_name = lambda code, *args, **kwargs: 'fixture'
    with patch('data_provider.base.DataFetcherManager', return_value=manager), \
            patch('src.services.stock_service.StockRepository'):
        body = _client(manager).get('/api/v1/stocks/600519/history').json()
    assert body['data'] == []
    assert body['metadata']['quality'] == 'unavailable'
    assert body['metadata']['unavailable_reason'] == 'empty_or_provider_error'


def test_empty_result_branch_reports_the_missing_optional_dependency():
    """The empty-result branch of the service must use the same reason
    classification as the failure branch: a chain that says the optional
    dependency is missing cannot be reported as a vague empty result.

    This is a service-branch probe with a stub manager. The real manager
    raises when every source fails, so the empty branch is only reached by a
    manager that hands back an empty frame.
    """
    import pandas as pd

    class StubManager:
        def get_daily_data(self, stock_code, days=30):
            return pd.DataFrame(), 'ADataFetcher'

        def get_last_daily_attempts(self):
            return [{'fetcher': 'ADataFetcher', 'outcome': 'dependency_unavailable'}]

        def get_stock_name(self, stock_code):
            return 'fixture'

    manager = StubManager()
    with (patch('data_provider.base.DataFetcherManager', return_value=manager),
          patch('src.services.stock_service.StockRepository')):
        body = _client(manager).get('/api/v1/stocks/600519/history').json()
    assert body['data'] == []
    assert body['metadata']['quality'] == 'unavailable'
    assert body['metadata']['unavailable_reason'] == 'dependency_unavailable'
    assert body['metadata']['fallback_reason'] == 'ADataFetcher:dependency_unavailable'


def test_provider_failure_does_not_leak_internal_messages():
    from data_provider.base import DataFetcherManager
    failing = _stub_fetcher('FailingFetcher', 0,
                             error=RuntimeError('private provider diagnostic'))
    manager = DataFetcherManager(fetchers=[failing])
    manager.get_stock_name = lambda code, *args, **kwargs: 'fixture'
    with patch('data_provider.base.DataFetcherManager', return_value=manager), \
            patch('src.services.stock_service.StockRepository'):
        body = _client(manager).get('/api/v1/stocks/600519/history').json()
    assert body['data'] == []
    assert body['metadata']['quality'] == 'unavailable'
    assert body['metadata']['unavailable_reason'] == 'provider_error'
    assert body['metadata']['fallback_reason'] == 'FailingFetcher:RuntimeError'
    assert 'private' not in str(body)



def test_an_unsupported_security_is_reported_as_skipped_not_as_a_missing_dependency():
    """An unsupported security is not a missing dependency and not a suspended
    stock: the reason says that the source skipped it."""
    from data_provider.base import DataFetcherManager
    from data_provider.adata_fetcher import ADataFetcher
    manager = DataFetcherManager(fetchers=[ADataFetcher()])
    manager.get_stock_name = lambda code, *args, **kwargs: 'fixture'
    with patch('data_provider.base.DataFetcherManager', return_value=manager), \
            patch('src.services.stock_service.StockRepository'):
        body = _client(manager).get('/api/v1/stocks/688981/history').json()
    assert body['data'] == []
    assert body['metadata']['quality'] == 'unavailable'
    assert body['metadata']['unavailable_reason'] == 'unsupported_security'
    assert body['metadata']['fallback_reason'] == 'ADataFetcher:skipped'
