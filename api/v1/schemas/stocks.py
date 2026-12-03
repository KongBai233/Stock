# -*- coding: utf-8 -*-
"""
===================================
股票数据相关模型
===================================

职责：
1. 定义股票实时行情模型
2. 定义历史 K 线数据模型
"""

from typing import Annotated, Dict, Optional, List

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class WatchlistDetailsUpdate(BaseModel):
    group_name: Optional[Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)]] = None
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=240)] = ""


class WatchlistDetailsItem(WatchlistDetailsUpdate):
    stock_code: str


class StockQuote(BaseModel):
    """股票实时行情"""
    
    stock_code: str = Field(..., description="股票代码")
    stock_name: Optional[str] = Field(None, description="股票名称")
    current_price: float = Field(..., description="当前价格")
    change: Optional[float] = Field(None, description="涨跌额")
    change_percent: Optional[float] = Field(None, description="涨跌幅 (%)")
    open: Optional[float] = Field(None, description="开盘价")
    high: Optional[float] = Field(None, description="最高价")
    low: Optional[float] = Field(None, description="最低价")
    prev_close: Optional[float] = Field(None, description="昨收价")
    volume: Optional[float] = Field(None, description="成交量（股）")
    amount: Optional[float] = Field(None, description="成交额（元）")
    update_time: Optional[str] = Field(None, description="更新时间")
    provider_timestamp: Optional[str] = Field(None, description="数据源提供的行情时间")
    is_stale: Optional[bool] = Field(None, description="行情是否超过数据源时效阈值")
    source: Optional[str] = Field(None, description="行情来源")

    
    model_config = ConfigDict(json_schema_extra={
        "example": {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "current_price": 1800.00,
            "change": 15.00,
            "change_percent": 0.84,
            "open": 1785.00,
            "high": 1810.00,
            "low": 1780.00,
            "prev_close": 1785.00,
            "volume": 10000000,
            "amount": 18000000000,
            "update_time": "2024-01-01T15:00:00"
        }
    })


class BatchStockQuotesRequest(BaseModel):
    """批量实时行情请求"""

    stock_codes: List[str] = Field(
        ...,
        min_length=1,
        max_length=50,
        description="股票代码列表（单次最多50只，自动去重保序）",
    )
    force_refresh: bool = Field(
        False,
        description="是否跳过短时缓存强制刷新",
    )


class BatchStockQuotesResponse(BaseModel):
    """批量实时行情响应"""

    quotes: Dict[str, StockQuote] = Field(
        default_factory=dict,
        description="成功获取的行情映射，键为原样传入的 stock_code",
    )
    errors: Dict[str, str] = Field(
        default_factory=dict,
        description="失败标的错误原因映射，键为原样传入的 stock_code",
    )


class KLineData(BaseModel):
    """K 线数据点"""
    
    date: str = Field(..., description="日期")
    open: float = Field(..., description="开盘价")
    high: float = Field(..., description="最高价")
    low: float = Field(..., description="最低价")
    close: float = Field(..., description="收盘价")
    volume: Optional[float] = Field(None, description="成交量")
    amount: Optional[float] = Field(None, description="成交额")
    change_percent: Optional[float] = Field(None, description="涨跌幅 (%)")
    
    model_config = ConfigDict(json_schema_extra={
        "example": {
            "date": "2024-01-01",
            "open": 1785.00,
            "high": 1810.00,
            "low": 1780.00,
            "close": 1800.00,
            "volume": 10000000,
            "amount": 18000000000,
            "change_percent": 0.84
        }
    })


class ExtractItem(BaseModel):
    """单条提取结果（代码、名称、置信度）"""

    code: Optional[str] = Field(None, description="股票代码，None 表示解析失败")
    name: Optional[str] = Field(None, description="股票名称（如有）")
    confidence: str = Field("medium", description="置信度：high/medium/low")


class ExtractFromImageResponse(BaseModel):
    """图片股票代码提取响应"""

    codes: List[str] = Field(..., description="提取的股票代码（已去重，向后兼容）")
    items: List[ExtractItem] = Field(default_factory=list, description="提取结果明细（代码+名称+置信度）")
    raw_text: Optional[str] = Field(None, description="原始 LLM 响应（调试用）")


class HistoryMetadata(BaseModel):
    """Availability is structural, not a trading freshness guarantee."""
    source: Optional[str] = None
    upstream_source: str = "unknown"
    provider_version: Optional[str] = None
    data_as_of: Optional[str] = None
    fetched_at: Optional[str] = None
    adjustment: str = "unknown"
    volume_unit: str = "unknown"
    amount_unit: str = "unknown"
    quality: str = "unknown"
    freshness: str = "unknown"
    unavailable_reason: Optional[str] = None
    fallback_reason: Optional[str] = None


class StockHistoryResponse(BaseModel):
    """股票历史行情响应"""
    
    stock_code: str = Field(..., description="股票代码")
    stock_name: Optional[str] = Field(None, description="股票名称")
    period: str = Field(..., description="K 线周期")
    data: List[KLineData] = Field(default_factory=list, description="K 线数据列表")
    metadata: HistoryMetadata = Field(default_factory=HistoryMetadata)
    
    model_config = ConfigDict(json_schema_extra={
        "example": {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "period": "daily",
            "data": []
        }
    })
