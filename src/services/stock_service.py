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
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Optional, Dict, Any, List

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


class StockService:
    """
    股票数据服务
    
    封装股票数据获取的业务逻辑
    """
    
    def __init__(self):
        """初始化股票数据服务"""
        self.repo = StockRepository()
    
    def get_realtime_quote(self, stock_code: str) -> Optional[Dict[str, Any]]:
        """
        获取股票实时行情
        
        Args:
            stock_code: 股票代码
            
        Returns:
            实时行情数据字典
        """
        try:
            # 调用数据获取器获取实时行情
            from data_provider.base import DataFetcherManager
            
            manager = DataFetcherManager()
            quote = manager.get_realtime_quote(stock_code)
            
            if quote is None:
                logger.warning(f"获取 {stock_code} 实时行情失败")
                return None
            
            # UnifiedRealtimeQuote 是 dataclass，使用 getattr 安全访问字段
            # 字段映射: UnifiedRealtimeQuote -> API 响应
            # - code -> stock_code
            # - name -> stock_name
            # - price -> current_price
            # - change_amount -> change
            # - change_pct -> change_percent
            # - open_price -> open
            # - high -> high
            # - low -> low
            # - pre_close -> prev_close
            # - volume -> volume
            # - amount -> amount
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
            
        except ImportError:
            logger.warning("DataFetcherManager 未找到，使用占位数据")
            return self._get_placeholder_quote(stock_code)
        except Exception as e:
            logger.error(f"获取实时行情失败: {e}", exc_info=True)
            return None
    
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
            from data_provider.base import DataFetcherManager, _is_hk_market, normalize_stock_code

            manager = DataFetcherManager()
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
