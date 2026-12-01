# -*- coding: utf-8 -*-
"""Real DataFetcherManager path: registration, priority, fallback, degradation.

Only the outbound network boundary (the child process) is stubbed. The manager,
its failover loop and its attempt recording all run for real.
"""
import importlib.util
import json
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from data_provider.base import BaseFetcher, DataFetchError, DataFetcherManager


@pytest.fixture(autouse=True)
def _reset_daily_source_health():
    """The daily source circuit breaker is class level state, so it is reset
    here to keep these tests independent of each other."""
    DataFetcherManager.reset_daily_source_health()
    yield
    DataFetcherManager.reset_daily_source_health()


def _row(day='2026-11-13'):
    return dict(stock_code='600519', trade_date=day, open=10, high=12, low=9,
                close=11, volume=100, amount=1100, change_pct=0)


def _payload():
    return dict(provider_version='2.9.5', upstream_source='eastmoney',
                upstream_host='push2his.eastmoney.com', adjustment='qfq',
                adjustment_passthrough=True, volume_multiplier=100,
                volume_unit='share', amount_multiplier=None, amount_unit='CNY',
                bars=[_row()])


def _missing_sdk_child():
    """The child reporting that the optional package is not installed."""
    return SimpleNamespace(stdout=json.dumps({'error': 'optional_dependency_missing'}),
                            stderr='', returncode=17)


class StubFetcher(BaseFetcher):
    """A source that never touches the network, used to observe routing."""

    allow_empty_daily_data = True

    def __init__(self, name, priority, rows=None, error=None):
        self.name = name
        self.priority = priority
        self._rows = rows if rows is not None else []
        self._error = error
        self.calls = []

    def _fetch_raw_data(self, stock_code, start_date, end_date):
        self.calls.append(stock_code)
        if self._error is not None:
            raise self._error
        return pd.DataFrame(self._rows)

    def _normalize_data(self, df, stock_code):
        frame = df.rename(columns={'trade_date': 'date'}).copy()
        frame.attrs['history_metadata'] = {'source': self.name, 'quality': 'unknown'}
        return frame


def test_default_manager_registers_adata_after_the_existing_sources():
    try:
        manager = DataFetcherManager()
    except ImportError as exc:
        pytest.skip('default provider packages are not installed here: %s' % exc)
    names = manager.available_fetchers
    core = ['EfinanceFetcher', 'AkshareFetcher', 'PytdxFetcher',
            'BaostockFetcher', 'YfinanceFetcher', 'TencentFetcher']
    assert 'ADataFetcher' in names
    assert names[-1] == 'ADataFetcher'
    assert [name for name in names if name in core] == core
    assert manager._get_fetchers_snapshot()[-1].priority == 99


def test_adata_is_not_attempted_when_a_higher_priority_source_succeeds():
    from data_provider.adata_fetcher import ADataFetcher
    stub = StubFetcher('StubFetcher', 0, rows=[_row()])
    manager = DataFetcherManager(fetchers=[stub, ADataFetcher()])
    with patch('data_provider.adata_fetcher.subprocess.run') as run:
        frame, source = manager.get_daily_data('600519')
    assert source == 'StubFetcher'
    assert len(frame) == 1
    run.assert_not_called()
    assert manager.get_last_daily_attempts() == [{'fetcher': 'StubFetcher', 'outcome': 'ok'}]


def test_manager_falls_back_to_adata_and_records_the_real_reason():
    from data_provider.adata_fetcher import ADataFetcher
    failing = StubFetcher('FailingFetcher', 0, error=TimeoutError('upstream timed out'))
    manager = DataFetcherManager(fetchers=[failing, ADataFetcher()])
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=SimpleNamespace(stdout=json.dumps(_payload()))):
        frame, source = manager.get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert source == 'ADataFetcher'
    assert len(frame) == 1
    attempts = manager.get_last_daily_attempts()
    assert attempts[0] == {'fetcher': 'FailingFetcher', 'outcome': 'TimeoutError'}
    assert attempts[-1] == {'fetcher': 'ADataFetcher', 'outcome': 'ok'}


def test_missing_optional_package_does_not_block_the_other_sources():
    with patch.dict(sys.modules, {'data_provider.adata_fetcher': None}):
        manager = DataFetcherManager()
    names = manager.available_fetchers
    assert 'ADataFetcher' not in names
    assert 'EfinanceFetcher' in names


def test_adata_timeout_is_bounded_and_the_reason_is_recorded():
    from data_provider.adata_fetcher import ADataFetcher
    failing = StubFetcher('FailingFetcher', 0, error=TimeoutError('boom'))
    manager = DataFetcherManager(fetchers=[failing, ADataFetcher()])
    with patch('data_provider.adata_fetcher.subprocess.run',
               side_effect=subprocess.TimeoutExpired('child', 20)):
        with pytest.raises(DataFetchError):
            manager.get_daily_data('600519')
    outcomes = {item['fetcher']: item['outcome']
                for item in manager.get_last_daily_attempts()}
    assert outcomes['FailingFetcher'] == 'TimeoutError'
    assert outcomes['ADataFetcher'] == 'TimeoutExpired'


def test_all_sources_returning_empty_is_recorded_as_empty():
    empty = StubFetcher('EmptyFetcher', 0, rows=[])
    manager = DataFetcherManager(fetchers=[empty])
    with pytest.raises(DataFetchError):
        manager.get_daily_data('600519')
    assert [item['outcome'] for item in manager.get_last_daily_attempts()] == ['empty']


def test_missing_sdk_is_not_reported_as_empty_or_as_available():
    from data_provider.adata_fetcher import ADataFetcher
    failing = StubFetcher('FailingFetcher', 0, error=TimeoutError('boom'))
    manager = DataFetcherManager(fetchers=[failing, ADataFetcher()])
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=_missing_sdk_child()):
        with pytest.raises(DataFetchError):
            manager.get_daily_data('600519')
    outcomes = {item['fetcher']: item['outcome']
                for item in manager.get_last_daily_attempts()}
    assert outcomes['ADataFetcher'] == 'OptionalDependencyMissing'
    assert outcomes['ADataFetcher'] != 'empty'


def test_the_other_sources_still_succeed_when_the_optional_sdk_is_missing():
    from data_provider.adata_fetcher import ADataFetcher
    working = StubFetcher('WorkingFetcher', 0, rows=[_row()])
    manager = DataFetcherManager(fetchers=[working, ADataFetcher()])
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=_missing_sdk_child()) as run:
        frame, source = manager.get_daily_data('600519')
    assert source == 'WorkingFetcher'
    assert len(frame) == 1
    run.assert_not_called()


def test_api_exposes_the_missing_optional_dependency_reason():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.v1.endpoints.stocks import router
    from data_provider.adata_fetcher import ADataFetcher
    app = FastAPI()
    app.include_router(router, prefix='/api/v1/stocks')
    failing = StubFetcher('FailingFetcher', 0, error=TimeoutError('boom'))
    manager = DataFetcherManager(fetchers=[failing, ADataFetcher()])
    manager.get_stock_name = lambda code, *args, **kwargs: 'fixture'
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=_missing_sdk_child()), \
            patch('data_provider.base.DataFetcherManager', return_value=manager), \
            patch('src.services.stock_service.StockRepository'):
        body = TestClient(app).get('/api/v1/stocks/600519/history').json()
    assert body['data'] == []
    assert body['metadata']['quality'] == 'unavailable'
    assert body['metadata']['unavailable_reason'] == 'dependency_unavailable'
    assert body['metadata']['fallback_reason'] == \
        'FailingFetcher:TimeoutError;ADataFetcher:OptionalDependencyMissing'

def _without_installed_adata_sdk(monkeypatch):
    """Simulate that the third party package adata is not installed.

    The SDK is only imported inside the child process, so the absence of the
    package has to be simulated on the package lookup itself.
    """
    real_find_spec = importlib.util.find_spec

    def fake_find_spec(name, *args, **kwargs):
        if name == 'adata':
            return None
        return real_find_spec(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, 'find_spec', fake_find_spec)


@contextmanager
def _stubbed_existing_sources(error=TimeoutError('boom')):
    """Replace the outbound boundary of the existing sources only.

    The manager, its failover loop, its attempt recording and the API layer all
    stay real; only the existing provider classes are replaced by stubs that
    fail without touching the network.
    """
    specs = (
        ('efinance_fetcher', 'EfinanceFetcher', 0),
        ('akshare_fetcher', 'AkshareFetcher', 1),
        ('pytdx_fetcher', 'PytdxFetcher', 2),
        ('baostock_fetcher', 'BaostockFetcher', 3),
        ('yfinance_fetcher', 'YfinanceFetcher', 4),
        ('tencent_fetcher', 'TencentFetcher', 5),
    )
    with ExitStack() as stack:
        for module_name, class_name, priority in specs:
            stack.enter_context(patch(
                'data_provider.%s.%s' % (module_name, class_name),
                return_value=StubFetcher(class_name, priority, error=error)))
        yield


def test_missing_third_party_sdk_is_not_registered_as_an_available_source(monkeypatch):
    """The optional source must not be advertised when its package is missing."""
    _without_installed_adata_sdk(monkeypatch)
    try:
        manager = DataFetcherManager()
    except ImportError as exc:
        pytest.skip('default provider packages are not installed here: %s' % exc)
    names = manager.available_fetchers
    assert 'ADataFetcher' not in names
    for core in ('EfinanceFetcher', 'AkshareFetcher', 'PytdxFetcher',
                 'BaostockFetcher', 'YfinanceFetcher', 'TencentFetcher'):
        assert core in names
    assert manager.get_unavailable_optional_sources() == {
        'ADataFetcher': 'dependency_unavailable'}


def test_missing_third_party_sdk_is_never_attempted_by_the_manager(monkeypatch):
    """A missing package must not spend a child process on every request."""
    from data_provider.adata_fetcher import ADataFetcher
    _without_installed_adata_sdk(monkeypatch)
    failing = StubFetcher('FailingFetcher', 0, error=TimeoutError('boom'))
    manager = DataFetcherManager(fetchers=[failing, ADataFetcher()])
    with patch('data_provider.adata_fetcher.subprocess.run') as run:
        with pytest.raises(DataFetchError):
            manager.get_daily_data('600519')
    run.assert_not_called()
    outcomes = {item['fetcher']: item['outcome']
                for item in manager.get_last_daily_attempts()}
    assert 'ADataFetcher' not in outcomes


def test_api_reports_the_missing_optional_sdk_as_dependency_unavailable(monkeypatch):
    """The API must expose the real reason instead of an empty result."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.v1.endpoints.stocks import router

    _without_installed_adata_sdk(monkeypatch)
    app = FastAPI()
    app.include_router(router, prefix='/api/v1/stocks')
    with _stubbed_existing_sources():
        manager = DataFetcherManager()
        manager.get_stock_name = lambda code, *args, **kwargs: 'fixture'
        with patch('data_provider.base.DataFetcherManager', return_value=manager), \
                patch('src.services.stock_service.StockRepository'):
            body = TestClient(app).get('/api/v1/stocks/600519/history').json()
    assert body['data'] == []
    assert body['metadata']['quality'] == 'unavailable'
    assert body['metadata']['unavailable_reason'] == 'dependency_unavailable'
    assert 'ADataFetcher:dependency_unavailable' in body['metadata']['fallback_reason']


def test_unsupported_securities_are_skipped_and_not_counted_as_a_source_failure():
    """A security the optional source does not cover is skipped: the child
    process is never started and the attempt chain says it was skipped."""
    from data_provider.adata_fetcher import ADataFetcher
    manager = DataFetcherManager(fetchers=[ADataFetcher()])
    with patch('data_provider.adata_fetcher.subprocess.run') as run:
        with pytest.raises(DataFetchError):
            manager.get_daily_data('688981')
    run.assert_not_called()
    attempts = manager.get_last_daily_attempts()
    assert [item['outcome'] for item in attempts] == ['skipped']


def test_unsupported_securities_do_not_open_the_circuit_breaker_for_supported_ones():
    """Three unsupported codes must not cool the optional source down: a
    supported code still reaches the child process afterwards."""
    from data_provider.adata_fetcher import ADataFetcher
    manager = DataFetcherManager(fetchers=[ADataFetcher()])
    for code in ('688981', '830001', '920748'):
        with patch('data_provider.adata_fetcher.subprocess.run') as run:
            with pytest.raises(DataFetchError):
                manager.get_daily_data(code)
            run.assert_not_called()
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=SimpleNamespace(stdout=json.dumps(_payload()))) as run:
        frame, source = manager.get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert source == 'ADataFetcher'
    assert len(frame) == 1
    assert run.called


def test_a_failing_source_falls_through_to_adata_which_skips_the_unsupported_code():
    from data_provider.adata_fetcher import ADataFetcher
    failing = StubFetcher('FailingFetcher', 0, error=TimeoutError('boom'))
    manager = DataFetcherManager(fetchers=[failing, ADataFetcher()])
    with patch('data_provider.adata_fetcher.subprocess.run') as run:
        with pytest.raises(DataFetchError):
            manager.get_daily_data('688981')
    run.assert_not_called()
    attempts = manager.get_last_daily_attempts()
    assert attempts[0] == {'fetcher': 'FailingFetcher', 'outcome': 'TimeoutError'}
    assert attempts[-1]['fetcher'] == 'ADataFetcher'
    assert attempts[-1]['outcome'] == 'skipped'


def test_hk_and_us_codes_never_reach_the_optional_source():
    from data_provider.adata_fetcher import ADataFetcher
    manager = DataFetcherManager(fetchers=[ADataFetcher()])
    for code in ('HK00700', 'AAPL'):
        with patch('data_provider.adata_fetcher.subprocess.run') as run:
            with pytest.raises(DataFetchError):
                manager.get_daily_data(code)
            run.assert_not_called()
    assert all(item['outcome'] != 'ok'
               for item in manager.get_last_daily_attempts())


def test_a_real_provider_error_still_opens_the_circuit_breaker():
    """Only an unsupported security is skipped: a genuine provider failure keeps
    its old behaviour and cools the source down."""
    from data_provider.adata_fetcher import ADataFetcher
    manager = DataFetcherManager(fetchers=[ADataFetcher()])
    failed = SimpleNamespace(stdout=json.dumps({'error': 'provider_failed'}))
    for _ in range(3):
        with patch('data_provider.adata_fetcher.subprocess.run', return_value=failed):
            with pytest.raises(DataFetchError):
                manager.get_daily_data('600519')
    with patch('data_provider.adata_fetcher.subprocess.run') as run:
        with pytest.raises(DataFetchError):
            manager.get_daily_data('600519')
    run.assert_not_called()
    outcomes = [item['outcome'] for item in manager.get_last_daily_attempts()]
    assert 'circuit_open' in outcomes
