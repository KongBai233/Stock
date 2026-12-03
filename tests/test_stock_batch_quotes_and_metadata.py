# -*- coding: utf-8 -*-
"""Unit tests for P0-1 (batch quotes, manager reuse, TTL cache, ETF routing)
and P0-2 (provider_timestamp, intraday/after-hours is_stale, history adjustment & freshness)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pandas as pd
import pytest

from api.v1.endpoints.stocks import router
from data_provider.akshare_fetcher import AkshareFetcher
from data_provider.base import DataFetcherManager
from data_provider.efinance_fetcher import EfinanceFetcher
from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote, get_realtime_circuit_breaker
from src.services import stock_service
from src.services.stock_service import StockService

CST = timezone(timedelta(hours=8))


@pytest.fixture(autouse=True)
def _clean_state():
    StockService.clear_realtime_cache()
    StockService.reset_shared_manager()
    get_realtime_circuit_breaker().reset()
    yield
    StockService.clear_realtime_cache()
    StockService.reset_shared_manager()
    get_realtime_circuit_breaker().reset()


def _make_quote(
    code: str,
    price: float = 10.5,
    *,
    name: str = "测试标的",
    source: RealtimeSource = RealtimeSource.TENCENT,
    provider_timestamp: str | None = "2026-12-03T15:00:00+08:00",
    is_stale: bool | None = False,
) -> UnifiedRealtimeQuote:
    return UnifiedRealtimeQuote(
        code=code,
        name=name,
        source=source,
        price=price,
        change_amount=0.1,
        change_pct=0.96,
        open_price=10.4,
        high=10.6,
        low=10.3,
        pre_close=10.4,
        volume=100000,
        amount=1050000.0,
        provider_timestamp=provider_timestamp,
        is_stale=is_stale,
    )


def test_batch_quotes_endpoint_dedup_partial_failure_and_limits(monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/stocks")

    manager = Mock()
    manager.get_realtime_quotes_batch.return_value = {
        "600172": _make_quote("600172", price=5.12, name="黄河旋风"),
        "512480": _make_quote("512480", price=0.841, name="半导体ETF"),
        "hk00700": _make_quote("hk00700", price=341.8, name="腾讯控股"),
    }
    manager.get_realtime_quote.return_value = None

    monkeypatch.setattr(stock_service, "StockRepository", lambda: None)
    with patch("data_provider.base.DataFetcherManager", return_value=manager):
        client = TestClient(app)

        # Normal mixed batch: duplicates + invalid code + missing code
        resp = client.post(
            "/api/v1/stocks/quotes/batch",
            json={
                "stock_codes": ["600172", "512480", "600172", "hk00700", "BAD$$CODE", "999999"],
                "force_refresh": False,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert list(body["quotes"].keys()) == ["600172", "512480", "hk00700"]
        assert body["quotes"]["512480"]["current_price"] == 0.841
        assert body["quotes"]["512480"]["provider_timestamp"] == "2026-12-03T15:00:00+08:00"
        assert body["quotes"]["512480"]["is_stale"] is False
        assert "BAD$$CODE" in body["errors"]
        assert "999999" in body["errors"]
        # Deduped request passed to batch fetcher should not contain duplicates or invalid codes
        called_codes = manager.get_realtime_quotes_batch.call_args[0][0]
        assert called_codes == ["600172", "512480", "hk00700", "999999"]

        # Over 50 codes -> 422
        too_many = client.post(
            "/api/v1/stocks/quotes/batch",
            json={"stock_codes": [f"{600000 + i}" for i in range(51)]},
        )
        assert too_many.status_code == 422

        # Empty list -> 422
        empty_resp = client.post(
            "/api/v1/stocks/quotes/batch",
            json={"stock_codes": []},
        )
        assert empty_resp.status_code == 422


def test_stock_service_reuses_manager_caches_valid_quotes_and_skips_failures(monkeypatch):
    calls = {"count": 0}
    fake_manager = Mock()

    def _fake_quote(code: str):
        calls["count"] += 1
        if code == "000001":
            return None
        return _make_quote(code, price=10.0 + calls["count"])

    fake_manager.get_realtime_quote.side_effect = _fake_quote
    monkeypatch.setattr(stock_service, "StockRepository", lambda: None)
    monkeypatch.setattr(stock_service, "_resolve_fetcher_manager", lambda: (fake_manager, True))

    svc = StockService()
    q1 = svc.get_realtime_quote("512480")
    q2 = svc.get_realtime_quote("512480")
    assert q1 is not None and q2 is not None
    assert q1["current_price"] == q2["current_price"]
    assert calls["count"] == 1  # Second call served from TTL cache

    # force_refresh bypasses cache and updates it
    q3 = svc.get_realtime_quote("512480", force_refresh=True)
    assert q3 is not None and q3["current_price"] != q1["current_price"]
    assert calls["count"] == 2

    # Failure (None) must NOT be cached
    assert svc.get_realtime_quote("000001") is None
    assert svc.get_realtime_quote("000001") is None
    assert calls["count"] == 4


def test_stock_service_concurrent_same_symbol_deduplicates_upstream(monkeypatch):
    calls = {"count": 0}
    lock = threading.Lock()
    fake_manager = Mock()

    def _slow_quote(code: str):
        time.sleep(0.05)
        with lock:
            calls["count"] += 1
        return _make_quote(code, price=1.234)

    fake_manager.get_realtime_quote.side_effect = _slow_quote
    monkeypatch.setattr(stock_service, "StockRepository", lambda: None)
    monkeypatch.setattr(stock_service, "_resolve_fetcher_manager", lambda: (fake_manager, True))

    svc = StockService()
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: svc.get_realtime_quote("159995"), range(6)))

    assert all(r is not None and r["current_price"] == 1.234 for r in results)
    assert calls["count"] == 1


def test_etf_routes_to_tencent_and_sina_and_skips_slow_valuation_supplement():
    fetcher = AkshareFetcher()
    expected_tx = _make_quote("512480", price=0.841, source=RealtimeSource.TENCENT)
    expected_sina = _make_quote("159995", price=0.917, source=RealtimeSource.AKSHARE_SINA)

    with patch.object(fetcher, "_get_stock_realtime_quote_tencent", return_value=expected_tx) as mock_tx,             patch.object(fetcher, "_get_stock_realtime_quote_sina", return_value=expected_sina) as mock_sina,             patch.object(fetcher, "_get_etf_realtime_quote") as mock_em:
        assert fetcher.get_realtime_quote("512480", source="tencent") is expected_tx
        assert fetcher.get_realtime_quote("159995", source="sina") is expected_sina
        mock_tx.assert_called_once_with("512480")
        mock_sina.assert_called_once_with("159995")
        mock_em.assert_not_called()

    # ETF quote with price should not trigger slow valuation supplement
    etf_quote = UnifiedRealtimeQuote(code="512480", name="半导体ETF", source=RealtimeSource.TENCENT, price=0.841)
    assert DataFetcherManager._quote_needs_supplement(etf_quote) is False


def test_tencent_batch_parses_etf_ashare_and_hk_with_cst_timestamps():
    fetcher = AkshareFetcher()
    payload = "\n".join([
        'v_sh512480="1~半导体ETF国联安~512480~0.841~0.853~0.850~123456~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~20261203161500~-0.012~-1.41~0.855~0.838~0.841/123456/10380000~123456~1038~1.25~~~0.855~0.838~2.00~~~~~0.98~0.80";',
        'v_hk00700="100~腾讯控股~00700~341.800~345.000~344.000~200000~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~2026/12/03 16:08:26~-3.200~-0.93~346.000~340.000~341.8/200000/68360000~200000~68360000~~~~~~~~~~~";',
    ])
    fake_resp = SimpleNamespace(status_code=200, text=payload, encoding="gbk")
    with patch("data_provider.akshare_fetcher.requests.get", return_value=fake_resp):
        result = fetcher.get_realtime_quotes_batch(["512480", "hk00700"])

    assert set(result.keys()) == {"512480", "hk00700"}
    assert result["512480"].price == 0.841
    assert result["512480"].provider_timestamp == "2026-12-03T16:15:00+08:00"
    assert result["hk00700"].price == 341.8
    assert result["hk00700"].provider_timestamp == "2026-12-03T16:08:26+08:00"


def test_enrich_realtime_quote_intraday_vs_after_hours_staleness():
    manager = DataFetcherManager(fetchers=[])

    # 1) After hours on Thursday 2026-12-03 22:00 CST -> today's 15:00 closing snapshot is NOT stale
    with patch.object(manager, "_utc_now_iso", return_value="2026-12-03T14:00:00+00:00"):
        q_close = _make_quote("600030", provider_timestamp="2026-12-03T15:00:00+08:00", is_stale=None)
        enriched = manager._enrich_realtime_quote(q_close, realtime_cache_ttl=600)
        assert enriched.provider_timestamp == "2026-12-03T15:00:00+08:00"
        assert enriched.is_stale is False

        # Previous day's snapshot at 22:00 on a trading day IS stale
        q_old = _make_quote("600030", provider_timestamp="2026-12-02T15:00:00+08:00", is_stale=None)
        enriched_old = manager._enrich_realtime_quote(q_old, realtime_cache_ttl=600)
        assert enriched_old.is_stale is True

    # 2) Intraday on Thursday 2026-12-03 10:30 CST (02:30 UTC)
    with patch.object(manager, "_utc_now_iso", return_value="2026-12-03T02:30:00+00:00"):
        q_fresh = _make_quote("600030", provider_timestamp="2026-12-03T10:29:00+08:00", is_stale=None)
        assert manager._enrich_realtime_quote(q_fresh, realtime_cache_ttl=600).is_stale is False

        q_stale = _make_quote("600030", provider_timestamp="2026-12-03T10:00:00+08:00", is_stale=None)
        assert manager._enrich_realtime_quote(q_stale, realtime_cache_ttl=600).is_stale is True

    # 3) No upstream timestamp -> keep None, never fabricate
    q_none = _make_quote("600030", provider_timestamp=None, is_stale=None)
    enriched_none = manager._enrich_realtime_quote(q_none, realtime_cache_ttl=600)
    assert enriched_none.provider_timestamp is None
    assert enriched_none.is_stale is None


def test_efinance_daily_history_exposes_qfq_adjustment_and_current_freshness(monkeypatch):
    fetcher = EfinanceFetcher()
    raw_df = pd.DataFrame([
        {
            "日期": "2026-12-03",
            "开盘": 25.62,
            "最高": 25.70,
            "最低": 25.46,
            "收盘": 25.62,
            "成交量": 581078,
            "成交额": 1484886390.0,
            "涨跌幅": -0.31,
        }
    ])

    with patch.object(fetcher, "_fetch_stock_data", return_value=raw_df):
        df = fetcher.get_daily_data("600030", start_date="2026-12-01", end_date="2026-12-03")

    assert df.attrs.get("history_metadata", {}).get("adjustment") == "qfq"
    assert df.attrs.get("history_metadata", {}).get("quality") == "available"

    manager = Mock()
    manager.get_daily_data.return_value = (df, "EfinanceFetcher")
    manager.get_stock_name.return_value = "中信证券"
    monkeypatch.setattr(stock_service, "_now", lambda: datetime(2026, 12, 3, 22, 0, tzinfo=CST))
    monkeypatch.setattr(stock_service, "StockRepository", lambda: None)

    with patch("data_provider.base.DataFetcherManager", return_value=manager):
        result = StockService().get_history_data("600030", days=10)

    assert result["metadata"]["source"] == "EfinanceFetcher"
    assert result["metadata"]["adjustment"] == "qfq"
    assert result["metadata"]["quality"] == "available"
    assert result["metadata"]["freshness"] == "current"
