"""Sequoia-X import and review through the screening API."""

from datetime import date, datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient as HttpTestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from api.deps import get_config_dep, get_db
from api.v1.endpoints import screening, screening_sequoia
from src.services.sequoia_candidates import MARKET_TIMEZONE
from src.storage import SequoiaCandidate, StockDaily

BASE = "/screening/sequoia/candidates"
ROWS = (
    "run_date,symbol,name,market,strategy,score,reason,source\n"
    '2026-11-28,000001.SZ,样例一,A股,RpsBreakout,86,"理由,说明",fixture\n'
    "2026-11-28,SZ000001,重复名称,CN,RpsBreakout,90,重复,other\n"
    "2026-11-28,1,样例一,CN,MaVolume,,另一个策略,fixture\n"
)


class FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 2, 15, 30, tzinfo=MARKET_TIMEZONE)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(screening_sequoia, "datetime", FixedClock)
    engine = create_engine(f"sqlite:///{(tmp_path / 'stock.sqlite').as_posix()}")
    StockDaily.__table__.create(engine)
    SequoiaCandidate.__table__.create(engine)
    config = SimpleNamespace(screening_enabled=True)
    app = FastAPI()
    app.include_router(screening.router, prefix="/screening")

    def database():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_config_dep] = lambda: config
    with HttpTestClient(app) as client:
        yield client, engine, config
    engine.dispose()


def _upload(client, data):
    return client.post(f"{BASE}/import", files={"file": ("sequoia.csv", data, "text/csv")})


def test_import_is_transactional_and_preserves_ignored_state(setup):
    client, _, config = setup
    imported = _upload(client, ROWS.encode("utf-8-sig"))
    assert imported.status_code == 200
    assert imported.json() == {"imported": 2, "duplicates": 1}

    listed = client.get(BASE, params={"limit": 1}).json()
    assert listed["has_more"] is True
    sample = listed["items"][0]
    assert (sample["code"], sample["reason"], sample["score"]) == ("000001", "理由,说明", 86)
    assert client.patch(f"{BASE}/{sample['id']}", json={"ignored": "true"}).status_code == 422
    assert client.patch(f"{BASE}/{sample['id']}", json={"ignored": True}).json()["ignored"] is True
    assert _upload(client, ROWS.encode("utf-8")).json() == {"imported": 0, "duplicates": 3}
    assert len(client.get(BASE).json()["items"]) == 1
    assert client.get(BASE, params={"status": "ignored"}).json()["items"][0]["id"] == sample["id"]
    assert client.patch(f"{BASE}/{sample['id']}", json={"ignored": False}).json()["ignored"] is False

    invalid = (
        "日期,股票代码,策略,市场\n20261128,300750,RpsBreakout,A股\n"
        "2026-11-29,00700.HK,RpsBreakout,港股\n"
    )
    assert _upload(client, invalid.encode("gb18030")).status_code == 422
    assert len(client.get(BASE).json()["items"]) == 2
    assert _upload(client, invalid.splitlines()[0].encode("gb18030")).status_code == 422
    valid = "\n".join(invalid.splitlines()[:2])
    assert _upload(client, valid.encode("gb18030")).json() == {"imported": 1, "duplicates": 0}
    assert client.get(f"{BASE}/999/review").status_code == 404
    config.screening_enabled = False
    assert client.get(BASE).status_code == 403


def test_review_uses_completed_calendar_sessions_and_requires_contiguous_bars(setup):
    client, engine, _ = setup
    _upload(client, ROWS.encode("utf-8"))
    candidate_id = client.get(BASE).json()["items"][0]["id"]

    with Session(engine) as db:
        for day, close in (
            ("2026-11-27", 100), ("2026-11-30", 110), ("2026-12-01", 104),
            ("2026-12-02", 105), ("2026-12-03", 120), ("2026-12-04", 999),
        ):
            db.add(StockDaily(code="000001", date=date.fromisoformat(day), close=close, data_source="same"))
        db.commit()

    review = client.get(f"{BASE}/{candidate_id}/review").json()
    assert review["anchor_date"] == "2026-11-27"
    assert review["outcomes"] == [
        {"days": 1, "target_date": "2026-11-30", "return_pct": 10.0, "pending_reason": None},
        {"days": 3, "target_date": "2026-12-02", "return_pct": 5.0, "pending_reason": None},
        {"days": 5, "target_date": "2026-12-04", "return_pct": None, "pending_reason": "window_not_closed"},
    ]
    with Session(engine) as db:
        row = db.scalar(select(StockDaily).where(StockDaily.date == date(2026, 12, 1)))
        row.data_source = "other"
        db.commit()
    result = client.get(f"{BASE}/{candidate_id}/review").json()["outcomes"]
    assert result[0]["return_pct"] == 10
    assert result[1]["pending_reason"] == "mixed_daily_sources"
    with Session(engine) as db:
        db.delete(db.scalar(select(StockDaily).where(StockDaily.date == date(2026, 12, 1))))
        db.commit()
    result = client.get(f"{BASE}/{candidate_id}/review").json()["outcomes"]
    assert result[1]["pending_reason"] == "missing_daily_bars"
