# -*- coding: utf-8 -*-
"""
===================================
股票数据服务层
===================================

职责：
1. 封装股票数据获取逻辑
2. 提供实时行情和历史数据接口
"""

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Optional, Dict, Any, List, Tuple

import pandas as pd

from src.repositories.stock_repo import StockRepository

logger = logging.getLogger(__name__)


# 交易所时间统一按东八区判断；带时区的时钟让盘前、盘中与收盘后都可复现。
_MARKET_TIMEZONE = timezone(timedelta(hours=8))

# 尝试链里代表"可选依赖缺失"的冻结取值。缺包既不是空数据，也不是来源可用。
_DEPENDENCY_UNAVAILABLE_OUTCOMES = ("OptionalDependencyMissing", "dependency_unavailable")

# 尝试链里代表"来源不覆盖该证券"的冻结取值。它既不是缺包，也不是来源出错，
# 更不是停牌。
_UNSUPPORTED_SECURITY_OUTCOMES = ("skipped", "unsupported_security")


def _now() -> datetime:
    """当前时间（东八区，带时区）；测试里替换它以让时效判断可复现。"""
    return datetime.now(_MARKET_TIMEZONE)


def _read_daily_attempts(manager) -> List[Dict[str, Any]]:
    """读取管理器最近一次取数的尝试链；管理器未提供时返回空列表。"""
    if manager is None:
        return []
    getter = getattr(manager, "get_last_daily_attempts", None)
    if getter is None:
        return []
    try:
        attempts = getter()
    except Exception:
        return []
    return attempts if isinstance(attempts, list) else []


def _format_fallback_reason(attempts: List[Dict[str, Any]]) -> Optional[str]:
    """说明降级到当前数据源的真实原因。

    只暴露数据源名称与归一化后的结果类别（ok/empty/circuit_open/异常类名），
    不传递任何上游报文、凭据或内部消息。
    """
    parts = []
    for item in attempts:
        if not isinstance(item, dict):
            continue
        fetcher = item.get("fetcher")
        outcome = item.get("outcome")
        if not fetcher or not outcome or outcome == "ok":
            continue
        parts.append(f"{fetcher}:{outcome}")
    return ";".join(parts) or None


def _classify_empty_result(attempts: List[Dict[str, Any]]) -> str:
    """把"取到空结果"映射到受冻结的 unavailable_reason 取值。

    缺少可选依赖要单独暴露：它既不是空数据，也不是来源出错。
    """
    outcomes = [item.get("outcome") for item in attempts if isinstance(item, dict)]
    if any(outcome in _DEPENDENCY_UNAVAILABLE_OUTCOMES for outcome in outcomes):
        return "dependency_unavailable"
    if outcomes and all(outcome in _UNSUPPORTED_SECURITY_OUTCOMES for outcome in outcomes):
        return "unsupported_security"
    return "empty_or_provider_error"


def _classify_unavailable(attempts: List[Dict[str, Any]]) -> str:
    """把失败的尝试链映射到受冻结的 unavailable_reason 取值。

    缺少可选依赖单独成一类：它既不是空数据，也不是来源出错，原因要如实暴露。
    """
    if _classify_empty_result(attempts) == "dependency_unavailable":
        return "dependency_unavailable"
    outcomes = [item.get("outcome") for item in attempts if isinstance(item, dict)]
    if outcomes and all(outcome in _UNSUPPORTED_SECURITY_OUTCOMES for outcome in outcomes):
        return "unsupported_security"
    if outcomes and all(outcome == "empty" for outcome in outcomes):
        return "empty_or_provider_error"
    return "provider_error"


@lru_cache(maxsize=2)
def _get_exchange_calendar(exchange: str):
    try:
        import exchange_calendars

        return exchange_calendars.get_calendar(exchange)
    except Exception as calendar_error:
        logger.warning("%s 交易日历不可用，日线时效未知: %s", exchange, calendar_error)
        return None


def _get_xshg_calendar():
    return _get_exchange_calendar("XSHG")


def _last_completed_session(calendar, now: datetime) -> Optional[date]:
    """返回最近一个已经收盘的交易日；无法确定时返回 None。

    当天是交易日并且已经收盘时，当天就是最近一个完成的交易日；否则是当天之前
    的最后一个交易日。交易日历不可用、日期超出日历范围时返回 None，由调用方按
    unknown 处理。
    """
    today = now.date()
    try:
        sessions = calendar.sessions_in_range(
            (today - timedelta(days=45)).isoformat(),
            (today + timedelta(days=1)).isoformat())
    except Exception:
        return None
    days = sorted({session.date() if hasattr(session, "date") else session
                   for session in sessions})
    if today in days:
        try:
            close = calendar.session_close(pd.Timestamp(today))
        except Exception:
            return None
        if getattr(close, "tzinfo", None) is None:
            close = close.tz_localize("UTC")
        try:
            if now >= close:
                return today
        except TypeError:
            return None
    earlier = [day for day in days if day < today]
    return earlier[-1] if earlier else None


def _evaluate_freshness(data_as_of: Optional[str], quality: Optional[str], *, market: str = "cn") -> str:
    """按交易日历判断数据时效。

    current 表示数据就在最近一个已经完成的交易日；stale 表示比它更早；unknown
    表示无法判断。判断依据是带时区的时钟与对应市场的交易日历，不再无条件宽限一个
    交易日：盘前与盘中最近完成的交易日是前一个交易日，收盘后是当天；未来日期、
    非交易日的数据以及日历不可用都返回 unknown，不冒充 current，也不据此宣称
    停牌。
    """
    if quality != "available" or not data_as_of:
        return "unknown"
    calendar = _get_exchange_calendar("XHKG") if market == "hk" else _get_xshg_calendar()
    if calendar is None:
        return "unknown"
    try:
        as_of = datetime.strptime(str(data_as_of)[:10], "%Y-%m-%d").date()
    except ValueError:
        return "unknown"
    now = _now()
    last_completed = _last_completed_session(calendar, now)
    if last_completed is None:
        return "unknown"
    if as_of > now.date():
        return "unknown"
    try:
        if not calendar.is_session(pd.Timestamp(as_of)):
            return "unknown"
    except Exception:
        return "unknown"
    if as_of == now.date():
        # 当天的交易日要收盘之后才算完成，收盘前只能算未知。
        return "current" if last_completed == as_of else "unknown"
    if as_of == last_completed:
        return "current"
    return "stale"


_REALTIME_QUOTE_CACHE_TTL_SECONDS = 25.0
_BATCH_QUOTE_MAX_WORKERS = 6

_SHARED_MANAGER_LOCK = threading.Lock()
_SHARED_MANAGER: Any = None
_ORIGINAL_MANAGER_CLS: Any = None
_ORIGINAL_GET_REALTIME_QUOTE: Any = None

_REALTIME_CACHE_LOCK = threading.Lock()
_REALTIME_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}

_INFLIGHT_LOCKS_GUARD = threading.Lock()
_INFLIGHT_LOCKS: Dict[str, threading.Lock] = {}

_BATCH_STOCK_CODE_RE = re.compile(
    r"^(?:\d{6}"
    r"|(?:SH|SZ|BJ)\d{6}"
    r"|\d{6}\.(?:SH|SZ|SS|BJ)"
    r"|\d{1,5}\.HK"
    r"|HK\d{1,5}"
    r"|\d{5}"
    r"|[A-Z]{1,5}(?:\.(?:US|[A-Z]))?"
    r")$",
    re.IGNORECASE,
)


def _get_inflight_lock(cache_key: str) -> threading.Lock:
    with _INFLIGHT_LOCKS_GUARD:
        lock = _INFLIGHT_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _INFLIGHT_LOCKS[cache_key] = lock
        return lock


def _realtime_cache_key(stock_code: str) -> str:
    stripped = str(stock_code).strip()
    try:
        from data_provider.base import normalize_stock_code
        normalized = normalize_stock_code(stripped)
    except Exception:
        normalized = stripped
    if re.fullmatch(r"\d{5}", normalized):
        return f"HK{normalized}"
    return normalized.upper()


def _is_valid_stock_code_format(stock_code: str) -> bool:
    stripped = str(stock_code).strip()
    return bool(stripped and _BATCH_STOCK_CODE_RE.match(stripped))


def _resolve_fetcher_manager() -> Tuple[Any, bool]:
    """Return (DataFetcherManager instance, can_use_shared_cache).

    Reuses a thread-safe singleton DataFetcherManager in production while
    preserving full compatibility when tests patch DataFetcherManager or its
    get_realtime_quote method.
    """
    global _SHARED_MANAGER, _ORIGINAL_MANAGER_CLS, _ORIGINAL_GET_REALTIME_QUOTE
    from data_provider import base as dp_base

    manager_cls = dp_base.DataFetcherManager
    if _ORIGINAL_MANAGER_CLS is None and isinstance(manager_cls, type) and manager_cls.__name__ == "DataFetcherManager":
        _ORIGINAL_MANAGER_CLS = manager_cls
        _ORIGINAL_GET_REALTIME_QUOTE = getattr(manager_cls, "get_realtime_quote", None)

    is_real_cls = manager_cls is _ORIGINAL_MANAGER_CLS
    if not is_real_cls:
        return manager_cls(), False

    with _SHARED_MANAGER_LOCK:
        if _SHARED_MANAGER is None:
            _SHARED_MANAGER = manager_cls()
        manager = _SHARED_MANAGER

    method_unpatched = getattr(manager_cls, "get_realtime_quote", None) is _ORIGINAL_GET_REALTIME_QUOTE
    return manager, method_unpatched


def _serialize_realtime_quote(quote: Any, stock_code: str) -> Dict[str, Any]:
    """Convert UnifiedRealtimeQuote dataclass to API response dictionary."""
    source = getattr(quote, "source", None)
    return {
        "stock_code": getattr(quote, "code", stock_code),
        "stock_name": getattr(quote, "name", None),
        "current_price": getattr(quote, "price", 0.0) or 0.0,
        "change": getattr(quote, "change_amount", None),
        "change_percent": getattr(quote, "change_pct", None),
        "open": getattr(quote, "open_price", None),
        "high": getattr(quote, "high", None),
        "low": getattr(quote, "low", None),
        "prev_close": getattr(quote, "pre_close", None),
        "volume": getattr(quote, "volume", None),
        "amount": getattr(quote, "amount", None),
        "update_time": datetime.now().isoformat(),
        "provider_timestamp": getattr(quote, "provider_timestamp", None),
        "is_stale": getattr(quote, "is_stale", None),
        "source": getattr(source, "value", source),
    }


def _get_cached_quote(cache_key: str, *, ttl: float = _REALTIME_QUOTE_CACHE_TTL_SECONDS) -> Optional[Dict[str, Any]]:
    now = time.monotonic()
    with _REALTIME_CACHE_LOCK:
        entry = _REALTIME_CACHE.get(cache_key)
        if entry is None:
            return None
        cached_at, payload = entry
        if now - cached_at >= ttl:
            _REALTIME_CACHE.pop(cache_key, None)
            return None
        return dict(payload)


def _set_cached_quote(cache_key: str, payload: Dict[str, Any]) -> None:
    with _REALTIME_CACHE_LOCK:
        _REALTIME_CACHE[cache_key] = (time.monotonic(), dict(payload))


class StockService:
    """
    股票数据服务
    
    封装股票数据获取的业务逻辑
    """
    
    def __init__(self):
        """初始化股票数据服务"""
        self.repo = StockRepository()

    @staticmethod
    def clear_realtime_cache() -> None:
        """清空进程内短时实时行情缓存（用于测试或手动刷新）。"""
        with _REALTIME_CACHE_LOCK:
            _REALTIME_CACHE.clear()

    @staticmethod
    def reset_shared_manager() -> None:
        """重置共享 DataFetcherManager 单例（用于测试）。"""
        global _SHARED_MANAGER
        with _SHARED_MANAGER_LOCK:
            _SHARED_MANAGER = None

    def get_realtime_quote(
        self,
        stock_code: str,
        *,
        force_refresh: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """
        获取股票实时行情（复用 DataFetcherManager + 短时内存缓存 + 同标的并发锁）
        
        Args:
            stock_code: 股票代码
            force_refresh: 是否跳过短时缓存强制刷新
            
        Returns:
            实时行情数据字典
        """
        try:
            manager, can_use_cache = _resolve_fetcher_manager()
            cache_key = _realtime_cache_key(stock_code)

            if can_use_cache and not force_refresh:
                cached = _get_cached_quote(cache_key)
                if cached is not None:
                    return cached

            inflight_lock = _get_inflight_lock(cache_key)
            with inflight_lock:
                if can_use_cache and not force_refresh:
                    cached = _get_cached_quote(cache_key)
                    if cached is not None:
                        return cached

                quote = manager.get_realtime_quote(stock_code)
                if quote is None:
                    logger.warning(f"获取 {stock_code} 实时行情失败")
                    return None

                payload = _serialize_realtime_quote(quote, stock_code)
                if can_use_cache:
                    _set_cached_quote(cache_key, payload)
                return dict(payload)

        except ImportError:
            logger.warning("DataFetcherManager 未找到，使用占位数据")
            return self._get_placeholder_quote(stock_code)
        except Exception as e:
            logger.error(f"获取实时行情失败: {e}", exc_info=True)
            return None

    def get_realtime_quotes_batch(
        self,
        stock_codes: List[str],
        *,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """
        批量获取股票实时行情（去重保序，优先批量接口，单只失败不阻断其他标的）

        Returns:
            {"quotes": {raw_code: quote_dict}, "errors": {raw_code: reason}}
        """
        quotes: Dict[str, Dict[str, Any]] = {}
        errors: Dict[str, str] = {}

        if not stock_codes:
            return {"quotes": quotes, "errors": errors}

        # 去重保序，保留原样 key
        unique_codes: List[str] = []
        seen_raw: set[str] = set()
        for raw in stock_codes:
            raw_str = str(raw)
            if raw_str in seen_raw:
                continue
            seen_raw.add(raw_str)
            unique_codes.append(raw_str)

        try:
            manager, can_use_cache = _resolve_fetcher_manager()
        except ImportError:
            for raw_code in unique_codes:
                if not _is_valid_stock_code_format(raw_code):
                    errors[raw_code] = f"'{raw_code.strip()}' 不是合法的股票代码格式"
                else:
                    quotes[raw_code] = self._get_placeholder_quote(raw_code)
            return {"quotes": quotes, "errors": errors}
        except Exception as e:
            logger.error(f"批量获取实时行情初始化失败: {e}", exc_info=True)
            for raw_code in unique_codes:
                errors[raw_code] = "行情服务初始化失败"
            return {"quotes": quotes, "errors": errors}

        # Step 1: 校验格式 + 查短 TTL 缓存
        missing_by_key: Dict[str, List[str]] = {}
        missing_representative: List[Tuple[str, str]] = []
        for raw_code in unique_codes:
            if not _is_valid_stock_code_format(raw_code):
                errors[raw_code] = f"'{raw_code.strip()}' 不是合法的股票代码格式"
                continue
            cache_key = _realtime_cache_key(raw_code)
            if can_use_cache and not force_refresh:
                cached = _get_cached_quote(cache_key)
                if cached is not None:
                    quotes[raw_code] = cached
                    continue
            if cache_key not in missing_by_key:
                missing_by_key[cache_key] = []
                missing_representative.append((cache_key, raw_code.strip()))
            missing_by_key[cache_key].append(raw_code)

        if not missing_representative:
            return {"quotes": quotes, "errors": errors}

        # Step 2: 优先调用 manager.get_realtime_quotes_batch，否则受控线程池并发
        rep_codes = [rep_code for _, rep_code in missing_representative]
        fetched_quotes: Dict[str, Any] = {}

        batch_fn = getattr(manager, "get_realtime_quotes_batch", None)
        if callable(batch_fn):
            try:
                fetched_quotes = batch_fn(rep_codes) or {}
            except Exception as e:
                logger.warning(f"批量拉取行情异常，回退单只并发查询: {e}")
                fetched_quotes = {}

        # 对未命中的标的回退受控线程池单只查询
        remaining_reps = [code for code in rep_codes if code not in fetched_quotes or fetched_quotes[code] is None]
        if len(remaining_reps) == 1:
            code = remaining_reps[0]
            try:
                q = manager.get_realtime_quote(code)
                if q is not None:
                    fetched_quotes[code] = q
            except Exception as e:
                logger.warning(f"批量回退获取 {code} 实时行情失败: {e}")
        elif len(remaining_reps) > 1:
            workers = max(1, min(_BATCH_QUOTE_MAX_WORKERS, len(remaining_reps)))
            with ThreadPoolExecutor(max_workers=workers) as executor:
                future_map = {
                    executor.submit(manager.get_realtime_quote, code): code
                    for code in remaining_reps
                }
                for future in as_completed(future_map):
                    code = future_map[future]
                    try:
                        q = future.result()
                        if q is not None:
                            fetched_quotes[code] = q
                    except Exception as e:
                        logger.warning(f"批量回退获取 {code} 实时行情失败: {e}")

        # Step 3: 组装返回并仅缓存有效行情
        for cache_key, rep_code in missing_representative:
            quote = fetched_quotes.get(rep_code)
            raw_list = missing_by_key[cache_key]
            if quote is None:
                for raw_code in raw_list:
                    errors[raw_code] = f"未找到股票 {raw_code} 的行情数据"
                continue
            payload = _serialize_realtime_quote(quote, rep_code)
            if can_use_cache:
                _set_cached_quote(cache_key, payload)
            for raw_code in raw_list:
                quotes[raw_code] = dict(payload)

        return {"quotes": quotes, "errors": errors}
    
    def get_history_data(
        self,
        stock_code: str,
        period: str = "daily",
        days: int = 30
    ) -> Dict[str, Any]:
        """
        获取股票历史行情

        Args:
            stock_code: 股票代码
            period: K 线周期 (daily/weekly/monthly)
            days: 获取天数

        Returns:
            历史行情数据字典，metadata 带上来源、时效与质量信息
        """
        # 验证 period 参数，只支持 daily
        if period != "daily":
            raise ValueError(
                f"暂不支持 '{period}' 周期，目前仅支持 'daily'。"
                "weekly/monthly 聚合功能将在后续版本实现。"
            )

        manager = None
        try:
            # 调用数据获取器获取历史数据
            from data_provider.base import _is_hk_market, normalize_stock_code

            manager, _ = _resolve_fetcher_manager()
            df, source = manager.get_daily_data(stock_code, days=days)
            attempts = _read_daily_attempts(manager)

            if df is None or df.empty:
                logger.warning(f"获取 {stock_code} 历史数据失败")
                return {"stock_code": stock_code, "period": period, "data": [],
                        "metadata": {"source": source, "quality": "unavailable",
                                     "unavailable_reason": _classify_empty_result(attempts),
                                     "fallback_reason": _format_fallback_reason(attempts)}}

            # 获取股票名称（名称查询失败不影响已取到的行情）
            try:
                stock_name = manager.get_stock_name(stock_code)
            except Exception as name_error:
                logger.warning(f"获取 {stock_code} 名称失败: {name_error}")
                stock_name = None

            # 转换为响应格式
            data = []
            for _, row in df.iterrows():
                date_val = row.get("date")
                if hasattr(date_val, "strftime"):
                    date_str = date_val.strftime("%Y-%m-%d")
                else:
                    date_str = str(date_val)

                data.append({
                    "date": date_str,
                    "open": float(row.get("open", 0)),
                    "high": float(row.get("high", 0)),
                    "low": float(row.get("low", 0)),
                    "close": float(row.get("close", 0)),
                    "volume": float(row["volume"]) if row.get("volume") is not None else None,
                    "amount": float(row["amount"]) if row.get("amount") is not None else None,
                    "change_percent": float(row["pct_chg"]) if row.get("pct_chg") is not None else None,
                })

            metadata = {
                **df.attrs.get("history_metadata", {}),
                "source": source,
                "data_as_of": max(item["date"] for item in data),
                "fallback_reason": _format_fallback_reason(attempts),
            }
            metadata["freshness"] = _evaluate_freshness(
                metadata.get("data_as_of"), metadata.get("quality"),
                market="hk" if _is_hk_market(normalize_stock_code(stock_code)) else "cn",
            )

            return {
                "stock_code": stock_code,
                "stock_name": stock_name,
                "period": period,
                "data": data,
                "metadata": metadata,
            }

        except ImportError:
            logger.warning("DataFetcherManager 未找到，返回空数据")
            return {"stock_code": stock_code, "period": period, "data": [],
                    "metadata": {"quality": "unavailable", "unavailable_reason": "dependency_unavailable"}}
        except Exception as e:
            logger.error(f"获取历史数据失败: {e}", exc_info=True)
            attempts = _read_daily_attempts(manager)
            return {"stock_code": stock_code, "period": period, "data": [],
                    "metadata": {"quality": "unavailable",
                                 "unavailable_reason": _classify_unavailable(attempts),
                                 "fallback_reason": _format_fallback_reason(attempts)}}

    def _get_placeholder_quote(self, stock_code: str) -> Dict[str, Any]:
        """
        获取占位行情数据（用于测试）
        
        Args:
            stock_code: 股票代码
            
        Returns:
            占位行情数据
        """
        return {
            "stock_code": stock_code,
            "stock_name": f"股票{stock_code}",
            "current_price": 0.0,
            "change": None,
            "change_percent": None,
            "open": None,
            "high": None,
            "low": None,
            "prev_close": None,
            "volume": None,
            "amount": None,
            "update_time": datetime.now().isoformat(),
        }
