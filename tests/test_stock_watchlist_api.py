# -*- coding: utf-8 -*-
"""Watchlist API regressions for stock-code variant matching."""

from fastapi import FastAPI
from fastapi.testclient import TestClient as HttpTestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from api.deps import get_db, get_system_config_service
from api.v1.endpoints.stocks import add_to_watchlist, get_watchlist, remove_from_watchlist, router
from api.v1.schemas.history import WatchlistRequest
from src.storage import WatchlistDetailsRecord


class FakeSystemConfigService:
    def __init__(self, stock_list: str) -> None:
        self.stock_list = stock_list
        self.config_version = "cfg-v1"
        self.update_calls: list[str] = []

    def get_config(self, include_schema: bool = False) -> dict:
        return {
            "config_version": self.config_version,
            "items": [{"key": "STOCK_LIST", "value": self.stock_list}],
        }

    def update(self, **kwargs) -> None:
        items = kwargs["items"]
        self.stock_list = items[0]["value"]
        self.update_calls.append(self.stock_list)


def test_watchlist_add_deduplicates_raw_hk_code_against_prefixed_variant() -> None:
    service = FakeSystemConfigService("00700")

    response = add_to_watchlist(
        WatchlistRequest(stock_code="HK00700"),
        service=service,
    )

    assert response.stock_codes == ["00700"]
    assert service.stock_list == "00700"
    assert service.update_calls == []


def test_watchlist_remove_deletes_raw_hk_code_from_prefixed_variant_request() -> None:
    service = FakeSystemConfigService("00700")

    response = remove_from_watchlist(
        WatchlistRequest(stock_code="HK00700"),
        service=service,
    )

    assert response.stock_codes == []
    assert service.stock_list == ""
    assert service.update_calls == [""]


def test_watchlist_matching_is_case_insensitive_for_us_tickers() -> None:
    service = FakeSystemConfigService("aapl")

    add_response = add_to_watchlist(
        WatchlistRequest(stock_code="AAPL"),
        service=service,
    )
    remove_response = remove_from_watchlist(
        WatchlistRequest(stock_code="AAPL"),
        service=service,
    )

    assert add_response.stock_codes == ["aapl"]
    assert remove_response.stock_codes == []
    assert service.update_calls == [""]


def test_watchlist_reads_common_copy_paste_separators() -> None:
    service = FakeSystemConfigService("600519，300750  AAPL")

    response = get_watchlist(service=service)

    assert response.stock_codes == ["600519", "300750", "AAPL"]


def test_watchlist_add_normalizes_existing_mixed_separators_on_write() -> None:
    service = FakeSystemConfigService("600519，300750")

    response = add_to_watchlist(
        WatchlistRequest(stock_code="AAPL"),
        service=service,
    )

    assert response.stock_codes == ["600519", "300750", "AAPL"]
    assert service.stock_list == "600519,300750,AAPL"
    assert service.update_calls == ["600519,300750,AAPL"]


def test_optional_annotations_share_the_existing_watchlist_contract(tmp_path) -> None:
    service = FakeSystemConfigService("600519,00700,HK00700,AAPL")
    engine = create_engine(f"sqlite:///{tmp_path / 'watchlist.sqlite'}")
    WatchlistDetailsRecord.__table__.create(engine)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_system_config_service] = lambda: service

    def database():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = database
    with HttpTestClient(app) as client:
        path = "/watchlist/details"
        rows = client.get(path).json()
        assert rows == [
            {"stock_code": code, "group_name": None, "note": ""}
            for code in ("600519", "HK00700", "AAPL")
        ]
        assert client.put(f"{path}/300750", json={"group_name": "观察"}).status_code == 404
        assert client.put(f"{path}/00700", json={"note": "x" * 241}).status_code == 422

        saved = client.put(f"{path}/00700.HK", json={"group_name": "  科技  ", "note": "  关注财报  "})
        assert saved.status_code == 200
        assert saved.json() == {"stock_code": "HK00700", "group_name": "科技", "note": "关注财报"}
        assert client.get(path).json()[1] == saved.json()
        assert client.get("/watchlist").json()["stock_codes"] == ["600519", "00700", "HK00700", "AAPL"]
        assert service.update_calls == []

        service.stock_list = "600519,AAPL"
        assert all(row["stock_code"] != "HK00700" for row in client.get(path).json())
        service.stock_list = "600519,HK00700,AAPL"
        assert client.get(path).json()[1] == saved.json()
        reset = client.put(f"{path}/HK00700", json={"group_name": " ", "note": ""})
        assert reset.json() == {"stock_code": "HK00700", "group_name": None, "note": ""}
    engine.dispose()


def test_quote_keeps_provider_timestamp_and_legacy_update_time_distinct(monkeypatch) -> None:
    from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote
    from src.services import stock_service

    quote = UnifiedRealtimeQuote(
        "600519", source=RealtimeSource.FALLBACK, price=1200.5,
        provider_timestamp="2026-11-30T07:00:00+00:00", is_stale=True,
    )
    monkeypatch.setattr("data_provider.base.DataFetcherManager.get_realtime_quote", lambda _self, _code: quote)
    monkeypatch.setattr(stock_service, "StockRepository", lambda: None)
    app = FastAPI()
    app.include_router(router)
    with HttpTestClient(app) as client:
        response = client.get("/600519/quote")
    assert response.status_code == 200
    row = response.json()
    assert row["provider_timestamp"] == quote.provider_timestamp
    assert row["update_time"] != row["provider_timestamp"]
    assert row["is_stale"] is True
    assert row["source"] == quote.source.value
