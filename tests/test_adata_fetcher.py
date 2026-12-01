# -*- coding: utf-8 -*-
"""Offline contracts for the optional AData daily provider.

Only the SDK boundary (the child process) is stubbed: normalisation, the
provenance checks and the metadata all run for real.
"""
import json
import os
import pathlib
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from data_provider.base import DataFetchError

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def bars():
    return [dict(stock_code='600519', trade_date='2026-11-12', open=10, high=12,
                 low=9, close=11, volume=100, amount=1100, change_pct=0)]


def envelope(records=None, **overrides):
    payload = dict(
        provider_version='2.9.5',
        upstream_source='eastmoney',
        upstream_host='push2his.eastmoney.com',
        adjustment='qfq',
        adjustment_passthrough=True,
        volume_multiplier=100,
        volume_unit='share',
        amount_multiplier=None,
        amount_unit='CNY',
        bars=bars() if records is None else records,
    )
    payload.update(overrides)
    return payload


def child_result(payload):
    return SimpleNamespace(stdout=json.dumps(payload))


def test_pinned_daily_adapter_preserves_shares_and_provenance():
    from data_provider.adata_fetcher import ADataFetcher
    with patch('data_provider.adata_fetcher.subprocess.run', return_value=child_result(envelope())):
        frame = ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert frame.iloc[0]['volume'] == 100
    assert frame.attrs['history_metadata']['upstream_source'] == 'eastmoney'
    assert frame.attrs['history_metadata']['adjustment'] == 'qfq'


@pytest.mark.parametrize('mutation', ['symbol', 'unit', 'adjustment', 'nonfinite', 'duplicate'])
def test_conflicting_or_invalid_data_is_rejected(mutation):
    from data_provider.adata_fetcher import ADataFetcher
    data = bars()
    if mutation == 'symbol':
        data[0]['stock_code'] = '000001'
    if mutation == 'unit':
        data[0]['volume_unit'] = 'lot'
    if mutation == 'adjustment':
        data[0]['adjustment'] = 'none'
    if mutation == 'nonfinite':
        data[0]['close'] = float('nan')
    if mutation == 'duplicate':
        data += data
    with patch('data_provider.adata_fetcher.subprocess.run', return_value=child_result(envelope(data))):
        with pytest.raises(DataFetchError):
            ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')


def test_unsupported_security_never_starts_sdk():
    from data_provider.adata_fetcher import ADataFetcher
    with patch('data_provider.adata_fetcher.subprocess.run') as run:
        with pytest.raises(DataFetchError):
            ADataFetcher().get_daily_data('hk00700')
        run.assert_not_called()


@pytest.mark.parametrize('result', ['empty', 'timeout'])
def test_unavailable_sdk_is_bounded_and_not_success(result):
    from data_provider.adata_fetcher import ADataFetcher
    with patch('data_provider.adata_fetcher.subprocess.run') as run:
        if result == 'timeout':
            run.side_effect = subprocess.TimeoutExpired('fixture', 20)
        else:
            run.return_value = SimpleNamespace(stdout='[]')
        with pytest.raises(DataFetchError):
            ADataFetcher().get_daily_data('600519')
        assert run.call_args.kwargs['timeout'] == 20


@pytest.mark.parametrize('overrides,reason', [
    ({'adjustment': 'none'}, 'conflicting_adjustment'),
    ({'adjustment_passthrough': False}, 'conflicting_adjustment'),
    ({'volume_unit': 'lot'}, 'conflicting_volume_unit'),
    ({'amount_unit': 'wan'}, 'conflicting_amount_unit'),
    ({'provider_version': '2.9.6'}, 'provider_version_mismatch'),
])
def test_provider_reported_contract_conflicts_are_refused(overrides, reason):
    from data_provider.adata_fetcher import ADataFetcher
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=child_result(envelope(**overrides))):
        with pytest.raises(DataFetchError) as excinfo:
            ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert reason in str(excinfo.value)


def test_a_reported_upstream_that_is_not_the_installed_one_is_refused():
    """The upstream is the one read from the installed release source, so a
    report naming another host must not be able to relabel the data."""
    from data_provider.adata_fetcher import ADataFetcher
    payload = envelope(upstream_source='push2his.example.com',
                       upstream_host='push2his.example.com')
    with patch('data_provider.adata_fetcher.subprocess.run', return_value=child_result(payload)):
        with pytest.raises(DataFetchError) as excinfo:
            ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert 'conflicting_upstream_host' in str(excinfo.value)


def test_unit_calibers_come_from_the_source_contract_not_from_the_value_shape():
    """The child reports the multiplier it read from the installed release
    source, so the unit labels are source derived. A share count that is not a
    whole number of lots and an extreme traded average price therefore say
    nothing about the caliber and must not be refused."""
    from data_provider.adata_fetcher import ADataFetcher
    records = [dict(stock_code='600519', trade_date='2026-11-12', open=10, high=12,
                    low=9, close=11, volume=1, amount=1000100, change_pct=0)]
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=child_result(envelope(records))):
        frame = ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert len(frame) == 1
    assert frame.iloc[0]['volume'] == 1
    assert frame.iloc[0]['amount'] == 1000100


def test_a_source_reported_unit_conflict_is_still_refused():
    """When the installed source no longer converts lots into shares the child
    reports an unknown volume unit, and that conflict must be refused."""
    from data_provider.adata_fetcher import ADataFetcher
    payload = envelope(volume_multiplier=None, volume_unit='unknown')
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=child_result(payload)):
        with pytest.raises(DataFetchError) as excinfo:
            ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert 'conflicting_volume_unit' in str(excinfo.value)


def test_non_positive_adjusted_prices_are_not_refused_without_a_source_contract():
    """The release source forwards the adjusted series unchanged and does not
    validate positivity, so a negative adjusted bar cannot be refused as bad
    data. Only the OHLC structure is checked."""
    from data_provider.adata_fetcher import ADataFetcher
    records = [dict(stock_code='600519', trade_date='2026-11-12', open=-5, high=-3,
                    low=-6, close=-4, volume=100, amount=1100, change_pct=0)]
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=child_result(envelope(records))):
        frame = ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert len(frame) == 1
    assert frame.iloc[0]['close'] == -4


def test_legitimate_zero_volume_and_amount_are_kept():
    from data_provider.adata_fetcher import ADataFetcher
    records = [dict(stock_code='600519', trade_date='2026-11-12', open=10, high=10,
                    low=10, close=10, volume=0, amount=0, change_pct=0)]
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=child_result(envelope(records))):
        frame = ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert len(frame) == 1
    assert frame.iloc[0]['volume'] == 0
    assert frame.iloc[0]['amount'] == 0


def test_qfq_bars_are_not_rejected_by_the_trade_caliber_price_ratio():
    """amount/volume is the traded price, which is not the same caliber as the
    adjusted close. Dividing the two cannot prove a unit conflict, so a real
    adjusted bar must not be refused for that reason."""
    from data_provider.adata_fetcher import ADataFetcher
    records = [dict(stock_code='600519', trade_date='2026-11-13', open=10, high=12,
                    low=9, close=10, volume=100, amount=50000, change_pct=0)]
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=child_result(envelope(records))):
        frame = ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert len(frame) == 1
    assert frame.iloc[0]['close'] == 10
    assert frame.iloc[0]['amount'] == 50000


def test_empty_provider_result_is_not_reported_as_data():
    from data_provider.adata_fetcher import ADataFetcher
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=child_result(envelope(bars=[]))):
        frame = ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert frame.empty


def test_missing_sdk_in_the_child_is_a_provider_failure():
    from data_provider.adata_fetcher import ADataFetcher
    with patch('data_provider.adata_fetcher.subprocess.run') as run:
        run.side_effect = subprocess.CalledProcessError(1, 'child',
                                                         stderr='ModuleNotFoundError: adata')
        with pytest.raises(DataFetchError):
            ADataFetcher().get_daily_data('600519')


def test_child_process_is_isolated_and_bounded():
    from data_provider.adata_fetcher import ADataFetcher
    with patch('data_provider.adata_fetcher.subprocess.run') as run:
        run.side_effect = subprocess.TimeoutExpired('child', 20)
        with pytest.raises(DataFetchError):
            ADataFetcher().get_daily_data('600519')
        command = run.call_args.args[0]
        assert command[1] == '-I'
        assert run.call_args.kwargs['timeout'] == 20


def test_optional_sdk_is_not_imported_by_the_provider_module():
    """The optional package must not be needed at import time, or a missing
    package would stop the already working sources from starting."""
    code = ('import sys; import data_provider.adata_fetcher; '
            "print('adata' in sys.modules)")
    result = subprocess.run([sys.executable, '-c', code], capture_output=True,
                            text=True, cwd=REPO_ROOT)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'False'


def _interpreter_without_adata():
    """An interpreter that really has no adata installed, or None."""
    candidate = pathlib.Path(sys.base_prefix) / ('python.exe' if os.name == 'nt' else 'python')
    if not candidate.exists():
        return None
    probe = subprocess.run([str(candidate), '-c', 'import adata'],
                           capture_output=True, text=True, timeout=120)
    if probe.returncode == 0:
        return None
    return candidate


def test_child_reports_the_missing_sdk_instead_of_an_empty_result():
    """The real missing package boundary: the child runs on an interpreter
    that has no adata, and has to say so rather than return nothing."""
    from data_provider import adata_fetcher as provider
    interpreter = _interpreter_without_adata()
    if interpreter is None:
        pytest.skip('no interpreter without adata is available here')
    result = subprocess.run([str(interpreter), '-I', '-c', provider._READ_DAILY,
                             '600519', '2026-11-01', '2026-11-13'],
                            capture_output=True, text=True, timeout=180)
    assert result.returncode != 0
    payload = json.loads(result.stdout)
    assert payload['error'] == 'optional_dependency_missing'


def test_provider_reports_a_missing_sdk_as_a_dependency_problem(monkeypatch):
    from data_provider.adata_fetcher import ADataFetcher
    from data_provider.base import OptionalDependencyMissing
    interpreter = _interpreter_without_adata()
    if interpreter is None:
        pytest.skip('no interpreter without adata is available here')
    monkeypatch.setattr(sys, 'executable', str(interpreter))
    with pytest.raises(OptionalDependencyMissing):
        ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')



def test_a_reported_host_that_contradicts_the_installed_source_is_refused():
    """The parent process re-reads the installed release source and compares it
    with the call path the child reported: a self reported host that is not the
    installed one must be refused instead of being published as the upstream."""
    from data_provider.adata_fetcher import ADataFetcher
    payload = envelope(upstream_source='eastmoney', upstream_host='evil.example.com')
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=child_result(payload)):
        with pytest.raises(DataFetchError) as excinfo:
            ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert 'conflicting_upstream_host' in str(excinfo.value)


def test_a_reported_amount_multiplier_that_contradicts_the_installed_source_is_refused():
    """The installed source converts lots into shares and does not convert the
    amount, so a reported amount multiplier of 10000 contradicts the source
    even though the reported amount unit still says CNY."""
    from data_provider.adata_fetcher import ADataFetcher
    payload = envelope(amount_multiplier=10000)
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=child_result(payload)):
        with pytest.raises(DataFetchError) as excinfo:
            ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert 'conflicting_amount_multiplier' in str(excinfo.value)


def test_a_reported_volume_multiplier_that_contradicts_the_installed_source_is_refused():
    from data_provider.adata_fetcher import ADataFetcher
    payload = envelope(volume_multiplier=1)
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=child_result(payload)):
        with pytest.raises(DataFetchError) as excinfo:
            ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert 'conflicting_volume_multiplier' in str(excinfo.value)


def test_an_incomplete_call_path_is_not_certified():
    """A payload that does not report the whole call path cannot be checked
    against the installed source, so it must not be certified."""
    from data_provider.adata_fetcher import ADataFetcher
    payload = envelope()
    payload.pop('amount_multiplier')
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=child_result(payload)):
        with pytest.raises(DataFetchError) as excinfo:
            ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    assert 'unverified_provenance' in str(excinfo.value)


def test_the_calibers_are_not_certified_when_the_installed_source_cannot_be_read(monkeypatch):
    """When the installed release source cannot be read the calibers cannot be
    verified, so the result must not be certified as available."""
    from data_provider import adata_fetcher as provider
    from data_provider.adata_fetcher import ADataFetcher
    monkeypatch.setattr(provider, 'installed_source_contract', lambda: None,
                        raising=False)
    with patch('data_provider.adata_fetcher.subprocess.run',
               return_value=child_result(envelope())):
        frame = ADataFetcher().get_daily_data('600519', '2026-11-01', '2026-11-13')
    metadata = frame.attrs['history_metadata']
    assert metadata['quality'] == 'unknown'
    assert metadata['upstream_source'] == 'unknown'
    assert metadata['volume_unit'] == 'unknown'
    assert metadata['amount_unit'] == 'unknown'
