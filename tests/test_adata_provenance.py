# -*- coding: utf-8 -*-
"""Provenance contracts read from the installed adata release source.

The optional SDK decorates its market methods, so inspecting the bound method
returns the decorator wrapper instead of the code that performs the request.
These contracts run the real child script against the installed SDK with the
network blocked and require the reported provenance to match the release
source.
"""
import json
import socket
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest


def _installed_adata():
    return pytest.importorskip('adata')


def test_installed_release_source_exposes_the_real_upstream_and_units():
    _installed_adata()
    from data_provider import adata_fetcher as provider

    provenance = provider.probe_installed_provenance()

    assert provenance['upstream_host'] == 'push2his.eastmoney.com'
    assert provenance['upstream_source'] == 'eastmoney'
    assert provenance['adjustment_passthrough'] is True
    assert provenance['volume_multiplier'] == 100
    assert provenance['volume_unit'] == 'share'
    assert provenance['amount_unit'] == 'CNY'


def test_child_script_reports_the_release_provenance_not_the_decorator(monkeypatch, capsys):
    _installed_adata()
    from data_provider import adata_fetcher as provider

    def _no_network(*args, **kwargs):
        raise RuntimeError('offline contract must not reach the network')

    monkeypatch.setattr(socket.socket, 'connect', _no_network)
    monkeypatch.setattr(sys, 'argv',
                        ['adata_child', '600519', '2026-11-01', '2026-11-13'])
    namespace = {'__name__': '__adata_child__'}

    try:
        exec(compile(provider._READ_DAILY, '<adata_child>', 'exec'), namespace)
    except Exception:
        pass

    payload = json.loads(capsys.readouterr().out)
    assert payload['upstream_source'] == 'eastmoney'
    assert payload['upstream_host'] == 'push2his.eastmoney.com'
    assert payload['adjustment_passthrough'] is True
    assert payload['volume_multiplier'] == 100
    assert payload['volume_unit'] == 'share'
    assert payload['amount_unit'] == 'CNY'


def test_daily_path_calls_the_provider_once_so_the_timeout_is_not_multiplied(monkeypatch):
    from data_provider.base import DataFetchError
    from data_provider.adata_fetcher import ADataFetcher

    calls = []

    def _boom(*args, **kwargs):
        calls.append(1)
        raise RuntimeError('upstream unavailable')

    monkeypatch.setattr(ADataFetcher, '_fetch_raw_data', _boom)
    with pytest.raises(DataFetchError):
        ADataFetcher().get_daily_data('600519')

    assert len(calls) == 1


def test_unverified_upstream_is_refused_instead_of_being_reported():
    from data_provider.base import DataFetchError
    from data_provider.adata_fetcher import ADataFetcher

    payload = dict(provider_version='2.9.5', upstream_source='unknown',
                   upstream_host='', adjustment='qfq', adjustment_passthrough=True,
                   volume_unit='share', amount_unit='CNY',
                   bars=[dict(stock_code='600519', trade_date='2026-11-12', open=10,
                              high=12, low=9, close=11, volume=100, amount=1100,
                              change_pct=0)])
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=SimpleNamespace(stdout=json.dumps(payload))):
        with pytest.raises(DataFetchError) as excinfo:
            ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert 'unknown_upstream' in str(excinfo.value)