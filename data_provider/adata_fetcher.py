# -*- coding: utf-8 -*-
"""可选的 AData 日线数据源，固定放在既有数据源之后使用。

AData SDK 2.9.5 的网络层没有默认请求超时且会吞掉传输异常，因此日线读取放在
有界的独立子进程中执行。子进程回报它真正执行的调用路径（上游主机、复权参数
是否透传、量额换算倍数），本模块据此核对上游、复权与量额口径，而不是写死
一份声明。

上游与复权口径不写死：SDK 用装饰器包装了行情方法，直接读方法源码只会读到装
饰器本身，因此改为解析发行源码中的类体，取出真正发出请求的方法，再据此得出
主机、复权是否透传与量额换算倍数；读不到源码就按无法核对处理，不给猜测值。
"""
import ast
import importlib.metadata
import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from .base import BaseFetcher, DataFetchError, OptionalDependencyMissing

logger = logging.getLogger(__name__)

ADATA_VERSION = '2.9.5'

# The third party package adata is only imported inside the child process.
# The main process only checks whether the package is installed and whether the
# version matches, so a missing dependency is never reported as an empty result
# and never as an available source.
ADATA_MISSING_REASON = 'dependency_unavailable'


def adata_sdk_status() -> Dict[str, Any]:
    """Return the availability of the third party package adata.

    The package is not imported here, so probing it has no side effect on the
    host process.
    """
    try:
        if importlib.util.find_spec('adata') is None:
            return {'available': False, 'reason': ADATA_MISSING_REASON,
                    'detail': 'adata-not-installed', 'version': None}
    except Exception as exc:
        return {'available': False, 'reason': ADATA_MISSING_REASON,
                'detail': 'adata-not-inspectable:%s' % type(exc).__name__,
                'version': None}
    try:
        installed = importlib.metadata.version('adata')
    except Exception:
        installed = None
    if installed != ADATA_VERSION:
        return {'available': False, 'reason': ADATA_MISSING_REASON,
                'detail': 'adata-version-mismatch:%s' % installed,
                'version': installed}
    return {'available': True, 'reason': None, 'detail': None,
            'version': installed}
ADATA_TIMEOUT_SECONDS = 20

# 只接受沪深普通 A 股（60 沪主板、00 深主板、30 创业板）；科创板与其它市场不走本适配器。
_SUPPORTED_SECURITY = re.compile(r'^(?:00|30|60)\d{4}$')

# 来源核对写成独立源码片段：子进程与本模块共用同一份判断，避免两处口径不一致。
_PROVENANCE_PROBE = r'''
import ast
import contextlib
import inspect
import re
import sys


def probe_provenance():
    """从已安装的发行源码核对上游主机、复权透传与量额换算。

    读取的是真正发出请求的方法体（SDK 的装饰器会遮住方法源码），读不到就返回
    无法核对的结果，由调用方按失败处理。
    """
    with contextlib.redirect_stdout(sys.stderr):
        import adata

    market = adata.stock.market
    host = ''
    adjustment_passthrough = False
    volume_multiplier = None
    amount_multiplier = None
    try:
        template_src = inspect.getsource(type(market).get_market)
        match = re.search(r'self\.(\w+)\.get_market', template_src)
        delegate = getattr(market, match.group(1), None) if match else None
        if delegate is None:
            delegate = getattr(market, 'east_market', None)
        if delegate is not None and hasattr(delegate, 'get_market'):
            delegate_cls = type(delegate)
            segment = ''
            class_src = inspect.getsource(delegate_cls)
            for node in ast.walk(ast.parse(class_src)):
                if not isinstance(node, ast.ClassDef):
                    continue
                if node.name != delegate_cls.__name__:
                    continue
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name == 'get_market':
                        segment = ast.get_source_segment(class_src, item) or ''
            if not segment:
                segment = inspect.getsource(delegate_cls.get_market)
            hosts = re.findall(r'https?://([A-Za-z0-9.\-]+)', segment)
            host = hosts[0] if hosts else ''
            adjustment_passthrough = bool(
                re.search(r"['\"]fqt['\"]\s*:\s*adjust_type", segment))
            for line in segment.splitlines():
                multiplier = re.search(r'\*\s*(\d+)', line)
                if not multiplier:
                    continue
                if 'volume' in line and volume_multiplier is None:
                    volume_multiplier = int(multiplier.group(1))
                if 'amount' in line and amount_multiplier is None:
                    amount_multiplier = int(multiplier.group(1))
    except Exception:
        host = ''
        adjustment_passthrough = False
        volume_multiplier = None
        amount_multiplier = None

    upstream_source = 'eastmoney' if 'eastmoney' in host else (host or 'unknown')
    return {
        'upstream_source': upstream_source,
        'upstream_host': host,
        'adjustment_passthrough': adjustment_passthrough,
        'volume_multiplier': volume_multiplier,
        'amount_multiplier': amount_multiplier,
        'volume_unit': 'share' if volume_multiplier == 100 else 'unknown',
        'amount_unit': 'CNY' if amount_multiplier is None else 'unknown',
    }
'''

# 子进程：只执行一次 SDK 调用，并回报它真正走通的调用路径。
_READ_DAILY = _PROVENANCE_PROBE + r'''
import contextlib
import json
import sys
from importlib.metadata import version

EXPECTED_VERSION = '2.9.5'
ADJUSTMENT_BY_TYPE = {0: 'none', 1: 'qfq', 2: 'hfq'}


def emit(payload):
    """把结果写到标准输出；子进程只输出这一段 JSON。"""
    sys.stdout.write(json.dumps(payload))
    sys.stdout.flush()


def abort(error, detail=None, provenance=None):
    """工具链本身不可用（缺包、版本不符）：写明原因后以非零状态退出。"""
    payload = dict(provenance or {})
    payload['error'] = error
    if detail:
        payload['detail'] = detail
    emit(payload)
    raise SystemExit(1)


try:
    provider_version = version('adata')
except Exception:
    abort('optional_dependency_missing', 'adata-not-installed')

if provider_version != EXPECTED_VERSION:
    abort('provider_version_mismatch', provider_version)

try:
    provenance = probe_provenance()
except ImportError:
    abort('optional_dependency_missing', 'adata-not-importable')
except Exception as exc:
    abort('provider_failed', type(exc).__name__)

try:
    with contextlib.redirect_stdout(sys.stderr):
        import adata
        market = adata.stock.market
        frame = market.get_market(stock_code=sys.argv[1], start_date=sys.argv[2],
                                   end_date=sys.argv[3], k_type=1, adjust_type=1)
except ImportError:
    abort('optional_dependency_missing', 'adata-not-importable', provenance)
except Exception as exc:
    # 上游调用失败要说清是失败，不能当成"没有数据"。退出码只表示工具链是否可用，
    # 来源自己的失败用载荷里的 error 字段报告。
    payload = dict(provenance)
    payload['error'] = 'provider_failed'
    payload['detail'] = type(exc).__name__
    emit(payload)
    raise SystemExit(0)

payload = {
    'provider_version': provider_version,
    'upstream_source': provenance['upstream_source'],
    'upstream_host': provenance['upstream_host'],
    'adjustment': ADJUSTMENT_BY_TYPE[1],
    'adjustment_passthrough': provenance['adjustment_passthrough'],
    'volume_multiplier': provenance['volume_multiplier'],
    'volume_unit': provenance['volume_unit'],
    'amount_multiplier': provenance['amount_multiplier'],
    'amount_unit': provenance['amount_unit'],
    'bars': [],
}
if frame is not None and not frame.empty:
    try:
        payload['bars'] = json.loads(frame.to_json(orient='records'))
    except Exception as exc:
        payload['error'] = 'provider_failed'
        payload['detail'] = type(exc).__name__
        emit(payload)
        raise SystemExit(0)
emit(payload)
'''


# 父进程只按已安装的发行源码（文本）核对：不导入可选包、不发请求、不额外起子进程。
_SOURCE_CONTRACT_CACHE: Dict[str, Any] = {}

# 子进程回报完整调用路径所需的字段：缺一个就无法与发行源码逐项核对。
_FULL_CALL_PATH_FIELDS = (
    'provider_version', 'upstream_source', 'upstream_host',
    'adjustment', 'adjustment_passthrough',
    'volume_multiplier', 'volume_unit',
    'amount_multiplier', 'amount_unit',
)


def _read_installed_release_sources() -> Optional[Dict[str, str]]:
    """Read the installed adata release source as text.

    The package is located through the import system but never imported, so
    the parent process executes no third party code and needs no network. Only
    the .py files are read; nothing in them is run.
    """
    try:
        spec = importlib.util.find_spec('adata')
    except Exception:
        return None
    if spec is None or not spec.submodule_search_locations:
        return None
    sources: Dict[str, str] = {}
    for location in spec.submodule_search_locations:
        for dirpath, _dirnames, filenames in os.walk(location):
            for filename in filenames:
                if not filename.endswith('.py'):
                    continue
                path = os.path.join(dirpath, filename)
                try:
                    with open(path, encoding='utf-8', errors='replace') as handle:
                        sources[os.path.relpath(path, location)] = handle.read()
                except OSError:
                    continue
    return sources or None


def _source_classes(source: str):
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    return [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]


def _source_method(class_node, name: str):
    for item in class_node.body:
        if isinstance(item, ast.FunctionDef) and item.name == name:
            return item
    return None


def _contract_from_request_segment(segment: str) -> Optional[Dict[str, Any]]:
    """Derive the upstream and the unit calibers from the request method body.

    The same rules the child process uses are applied here, so both sides read
    the installed release source the same way and cannot disagree by accident.
    """
    hosts = re.findall(r'https?://([A-Za-z0-9.\-]+)', segment)
    host = hosts[0] if hosts else ''
    if not host:
        return None
    adjustment_passthrough = bool(re.search(r"['\"]fqt['\"]\s*:\s*adjust_type", segment))
    volume_multiplier = None
    amount_multiplier = None
    for line in segment.splitlines():
        multiplier = re.search(r'\*\s*(\d+)', line)
        if not multiplier:
            continue
        if 'volume' in line and volume_multiplier is None:
            volume_multiplier = int(multiplier.group(1))
        if 'amount' in line and amount_multiplier is None:
            amount_multiplier = int(multiplier.group(1))
    return {
        'upstream_source': 'eastmoney' if 'eastmoney' in host else (host or 'unknown'),
        'upstream_host': host,
        'adjustment_passthrough': adjustment_passthrough,
        'volume_multiplier': volume_multiplier,
        'amount_multiplier': amount_multiplier,
        'volume_unit': 'share' if volume_multiplier == 100 else 'unknown',
        'amount_unit': 'CNY' if amount_multiplier is None else 'unknown',
    }


def _contract_from_release_sources(sources: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """Follow the installed call path: market entry -> delegate -> request body.

    The entry class only forwards the call, so the request itself lives in the
    delegate class. When that chain is not unambiguous nothing is certified.
    """
    delegate_attrs = set()
    for _rel, source in sorted(sources.items()):
        for class_node in _source_classes(source):
            method = _source_method(class_node, 'get_market')
            if method is None:
                continue
            segment = ast.get_source_segment(source, method) or ''
            match = re.search(r'self\.(\w+)\.get_market', segment)
            if match:
                delegate_attrs.add(match.group(1))
    if len(delegate_attrs) != 1:
        return None
    delegate_attr = delegate_attrs.pop()
    delegate_class = None
    for _rel, source in sorted(sources.items()):
        for class_node in _source_classes(source):
            for item in class_node.body:
                if not (isinstance(item, ast.FunctionDef) and item.name == '__init__'):
                    continue
                for statement in ast.walk(item):
                    if not isinstance(statement, ast.Assign):
                        continue
                    for target in statement.targets:
                        if (isinstance(target, ast.Attribute)
                                and target.attr == delegate_attr
                                and isinstance(statement.value, ast.Call)
                                and isinstance(statement.value.func, ast.Name)):
                            delegate_class = statement.value.func.id
    if delegate_class is None:
        return None
    for _rel, source in sorted(sources.items()):
        for class_node in _source_classes(source):
            if class_node.name != delegate_class:
                continue
            method = _source_method(class_node, 'get_market')
            if method is None:
                continue
            segment = ast.get_source_segment(source, method) or ''
            return _contract_from_request_segment(segment)
    return None


def installed_source_contract() -> Optional[Dict[str, Any]]:
    """The upstream and the unit calibers the installed release source uses.

    None means the installed source could not be read. The caller then reports
    the calibers as unverified instead of guessing them from the labels.
    """
    if 'contract' not in _SOURCE_CONTRACT_CACHE:
        try:
            sources = _read_installed_release_sources()
            contract = _contract_from_release_sources(sources) if sources else None
        except Exception:
            contract = None
        _SOURCE_CONTRACT_CACHE['contract'] = contract
    return _SOURCE_CONTRACT_CACHE['contract']


def _reports_full_call_path(payload: Dict[str, Any]) -> bool:
    """Whether the child reported every field the source contract consists of.

    A payload that does not report the whole call path cannot be compared with
    the installed release source, so it is not certified.
    """
    if not isinstance(payload, dict):
        return False
    return all(field in payload for field in _FULL_CALL_PATH_FIELDS)


def probe_installed_provenance() -> Optional[Dict[str, Any]]:
    """按已安装的发行源码核对上游与口径，不发出任何请求。

    父进程按发行源码的文本核对，不导入可选包，因此不会在父进程里执行第三方
    代码；子进程回报的内容再由父进程用同一份源码事实逐项复核。
    """
    return installed_source_contract()


class ADataFetcher(BaseFetcher):
    """通过 AData 2.9.5 读取沪深普通 A 股日线（可选来源，最后尝试）。"""

    name = 'ADataFetcher'
    priority = 99

    def is_available_for_request(self, capability: str = "") -> bool:
        """Pre-request self check.

        A missing third party package skips the source instead of spending a
        child process and the timeout budget on every request.
        """
        return bool(adata_sdk_status().get('available'))

    def supports_security(self, stock_code: str) -> bool:
        """Whether this provider covers the given security.

        The provider only covers the Shanghai and Shenzhen main board and the
        ChiNext (00/30/60). A security outside that range is skipped by the
        manager: it is not called, not counted as a source failure and it does
        not trip the circuit breaker.
        """
        return bool(_SUPPORTED_SECURITY.match(stock_code or ''))

    allow_empty_daily_data = True

    def _fetch_raw_data(self, stock_code, start_date, end_date):
        if not _SUPPORTED_SECURITY.match(stock_code or ''):
            raise DataFetchError('unsupported_security')
        try:
            result = subprocess.run(
                [sys.executable, '-I', '-c', _READ_DAILY, stock_code, start_date, end_date],
                capture_output=True, text=True, encoding='utf-8',
                timeout=ADATA_TIMEOUT_SECONDS, check=True,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except subprocess.TimeoutExpired as exc:
            # 超时是来源自身的问题，保留原始异常类型让上层如实记录。
            raise DataFetchError('provider_timeout') from exc
        except subprocess.CalledProcessError as exc:
            failure = self._child_failure(exc.stdout, exc.stderr)
        else:
            failure = None
        if failure is None:
            failure = self._child_failure(result.stdout, None)
        if failure is not None:
            raise failure
        try:
            payload = json.loads(result.stdout)
        except (TypeError, ValueError) as exc:
            raise DataFetchError('invalid_provider_payload') from exc
        if not isinstance(payload, dict) or not isinstance(payload.get('bars'), list):
            raise DataFetchError('invalid_provider_payload')
        frame = pd.DataFrame(payload['bars'])
        frame.attrs['adata_payload'] = payload
        return frame

    @staticmethod
    def _child_failure(stdout, stderr):
        """把子进程回报的失败翻译成受控的失败类型。

        子进程只回报它真正遇到的问题：缺包、版本不符、上游失败。未识别的错误
        不一律归空，保持为来源失败，缺包也绝不报成空数据或来源可用。
        """
        code = None
        if isinstance(stdout, str) and stdout.strip():
            try:
                parsed = json.loads(stdout)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                code = parsed.get('error')
        if not code:
            text = stderr if isinstance(stderr, str) else ''
            if 'ModuleNotFoundError' in text and 'adata' in text:
                code = 'optional_dependency_missing'
            elif 'unsupported adata version' in text:
                code = 'provider_version_mismatch'
        if not code:
            return None
        if code == 'optional_dependency_missing':
            return OptionalDependencyMissing('optional_dependency_missing')
        if code == 'provider_version_mismatch':
            return DataFetchError('provider_version_mismatch')
        return DataFetchError('provider_failed')

    def _normalize_data(self, df, stock_code):
        payload = df.attrs.get('adata_payload') or {}
        required = {'stock_code', 'trade_date', 'open', 'high', 'low', 'close',
                    'volume', 'amount', 'change_pct'}
        if not required.issubset(df.columns):
            raise DataFetchError('invalid_daily_contract')
        if not df['stock_code'].eq(stock_code).all():
            raise DataFetchError('symbol_mismatch')
        for field, expected in (('adjustment', 'qfq'), ('volume_unit', 'share'),
                                ('amount_unit', 'CNY')):
            if field in df.columns and not df[field].eq(expected).all():
                raise DataFetchError('conflicting_' + field)
        if payload.get('provider_version') != ADATA_VERSION:
            raise DataFetchError('provider_version_mismatch')
        if payload.get('upstream_source') in (None, '', 'unknown'):
            raise DataFetchError('unknown_upstream')
        # 来源与口径以已安装的发行源码为准：子进程自报的内容必须与源码一致。
        # 报不全就不认证（不凭标签猜），源码读不到就只报未核对，不给猜测值。
        if not _reports_full_call_path(payload):
            raise DataFetchError('unverified_provenance')
        if payload.get('adjustment') != 'qfq' or not payload.get('adjustment_passthrough'):
            raise DataFetchError('conflicting_adjustment')
        if payload.get('volume_unit') != 'share':
            raise DataFetchError('conflicting_volume_unit')
        if payload.get('amount_unit') != 'CNY':
            raise DataFetchError('conflicting_amount_unit')
        contract = installed_source_contract()
        if contract is not None:
            if payload.get('upstream_host') != contract.get('upstream_host'):
                raise DataFetchError('conflicting_upstream_host')
            if payload.get('upstream_source') != contract.get('upstream_source'):
                raise DataFetchError('conflicting_upstream_host')
            if not contract.get('adjustment_passthrough'):
                raise DataFetchError('conflicting_adjustment')
            if payload.get('volume_multiplier') != contract.get('volume_multiplier'):
                raise DataFetchError('conflicting_volume_multiplier')
            if payload.get('amount_multiplier') != contract.get('amount_multiplier'):
                raise DataFetchError('conflicting_amount_multiplier')

        frame = df.rename(columns={'trade_date': 'date', 'change_pct': 'pct_chg'}).copy()
        frame.attrs.pop('adata_payload', None)
        frame['date'] = pd.to_datetime(frame['date'], errors='raise')
        numeric = ['open', 'high', 'low', 'close', 'volume', 'amount', 'pct_chg']
        frame[numeric] = frame[numeric].apply(pd.to_numeric, errors='raise')
        if (frame['date'].isna().any() or frame['date'].duplicated().any()
                or not np.isfinite(frame[numeric]).all().all()):
            raise DataFetchError('invalid_daily_values')
        if ((frame[['volume', 'amount']] < 0).any().any()
                or (frame['high'] < frame[['open', 'close', 'low']].max(axis=1)).any()
                or (frame['low'] > frame[['open', 'close', 'high']].min(axis=1)).any()):
            raise DataFetchError('invalid_daily_prices')
        # 量额口径不由数值形状推断：子进程按已安装的发行源码回报换算倍数，
        # volume_unit 只有在源码确实把手数乘 100 时才是 share，amount_unit 只有
        # 在源码没有换算时才是 CNY（见 _PROVENANCE_PROBE）。因此这里只保留来源
        # 明确声明的冲突、有限数值、量额非负与 OHLC 结构校验，不再用整百成交量
        # 或均价上下限这类没有来源依据的推断阈值拒数据。
        # 复权价同样不做正值断言：发行源码原样转发上游的 fqt=1 序列，既不做换算
        # 也不做正值校验，非正的复权序列不能据此被判成坏数据。
        if contract is None:
            # 读不到已安装的发行源码，口径就无从核对：不标可用，也不凭自报标签猜。
            upstream_source = 'unknown'
            adjustment = 'unknown'
            volume_unit = 'unknown'
            amount_unit = 'unknown'
            quality = 'unknown'
        else:
            upstream_source = contract.get('upstream_source') or 'unknown'
            adjustment = 'qfq'
            volume_unit = contract.get('volume_unit') or 'unknown'
            amount_unit = contract.get('amount_unit') or 'unknown'
            quality = 'available'
        frame.attrs['history_metadata'] = {
            'source': self.name,
            'upstream_source': upstream_source,
            'provider_version': payload.get('provider_version'),
            'adjustment': adjustment,
            'volume_unit': volume_unit,
            'amount_unit': amount_unit,
            'fetched_at': datetime.now(timezone.utc).isoformat(),
            'quality': quality,
        }
        logger.info("AData 读取完成: %s 上游=%s 版本=%s", stock_code,
                    payload.get('upstream_source'), payload.get('provider_version'))
        return frame
