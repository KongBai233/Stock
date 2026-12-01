from dataclasses import asdict
from datetime import date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient as ApiClient
from sqlalchemy import select, text

from api.app import create_app
from src.config import Config
from src.services.paper_account_service import PaperAccountService
from src.services.portfolio_reconciliation_service import PortfolioReconciliationService
from src.services.portfolio_service import PortfolioService
from src.storage import DatabaseManager, PaperFeeProfileRecord, PaperFillRecord, PaperOrderRecord, PaperQuoteEventRecord
from tests.test_paper_fill_ledger import _submit_with_quotes
from tests.test_trading_context_service import AS_OF, _setup_full_cn_world


@pytest.fixture
def paper_client(tmp_path, monkeypatch):
    env_file = tmp_path / "paper.env"
    env_file.write_text("ADMIN_AUTH_ENABLED=false\n", encoding="utf-8")
    monkeypatch.setenv("ENV_FILE", str(env_file))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "paper.db"))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    try:
        yield ApiClient(create_app(static_dir=tmp_path / "static"), base_url="http://127.0.0.1"), PortfolioService()
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_paper_account_api_clones_only_a_reconciled_source_once(paper_client):
    client, portfolio = paper_client
    source_id = portfolio.create_account(
        name="Synthetic source", broker="synthetic", market="cn", base_currency="CNY"
    )["id"]
    snapshot_date = date(2026, 1, 5)
    portfolio.record_opening_cash(
        account_id=source_id, currency="CNY", effective_date=snapshot_date, amount=5000
    )
    payload = {"source_account_id": source_id, "as_of": snapshot_date.isoformat()}

    refused = client.post("/api/v1/paper/accounts", json=payload)
    assert refused.status_code == 400, refused.text
    assert client.get("/api/v1/paper/accounts").json() == {"accounts": []}

    reconciliation = PortfolioReconciliationService().compare(
        account_id=source_id,
        observation={
            "as_of": datetime(2026, 1, 5, 15),
            "cash_by_currency": {"CNY": 5000},
            "positions": {},
        },
    )
    assert reconciliation["status"] == "matched"
    first = client.post("/api/v1/paper/accounts", json=payload)
    retry = client.post("/api/v1/paper/accounts", json=payload)
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert first.json() == retry.json()
    paper_id = first.json()["account_id"]
    assert paper_id != source_id
    assert client.get("/api/v1/paper/accounts").json() == {
        "accounts": [{
            "id": paper_id,
            "name": "Paper Synthetic source",
            "market": "cn",
            "base_currency": "CNY",
            "source_account_id": source_id,
            "snapshot_date": snapshot_date.isoformat(),
        }],
    }
    assert client.post(
        "/api/v1/paper/accounts", json={**payload, "source_account_id": paper_id}
    ).status_code == 400
    assert client.post(
        "/api/v1/paper/accounts", json={**payload, "broker": "live"}
    ).status_code == 422
    assert portfolio.list_opening_cash(account_id=source_id)[0]["amount"] == 5000
    assert portfolio.list_opening_cash(account_id=paper_id)[0]["amount"] == 5000


def test_portfolio_snapshot_can_exclude_paper_cash(paper_client):
    client, _ = paper_client
    paper_id, _ = _setup_full_cn_world(DatabaseManager.get_instance())
    path = "/api/v1/portfolio/snapshot"
    params = {"as_of": AS_OF.date().isoformat(), "include_realtime": "false"}

    combined = client.get(path, params=params).json()
    source_only = client.get(path, params={**params, "include_paper": "false"}).json()
    assert len(combined["accounts"]) == 2
    assert len(source_only["accounts"]) == 1
    assert source_only["accounts"][0]["account_id"] != paper_id
    assert source_only["total_cash"] > 0
    assert combined["total_cash"] == 2 * source_only["total_cash"]


def test_portfolio_account_endpoints_cannot_forge_a_paper_account(paper_client):
    client, portfolio = paper_client
    source_id = portfolio.create_account(
        name="Synthetic source", broker="synthetic", market="cn", base_currency="CNY"
    )["id"]
    new_account = client.post(
        "/api/v1/portfolio/accounts", json={"name": "Forged paper", "broker": "paper"}
    )
    converted = client.put(
        f"/api/v1/portfolio/accounts/{source_id}", json={"broker": "paper"}
    )

    assert new_account.status_code == 400, new_account.text
    assert converted.status_code == 400, converted.text
    assert [row["broker"] for row in portfolio.list_accounts()] == ["synthetic"]


def test_paper_acceptance_api_persists_failed_report_and_scopes_reads(paper_client):
    client, portfolio = paper_client
    source_id = portfolio.create_account(
        name="Report source", broker="synthetic", market="cn", base_currency="CNY"
    )["id"]
    snapshot_date = date(2026, 1, 5)
    portfolio.record_opening_cash(
        account_id=source_id, currency="CNY", effective_date=snapshot_date, amount=5000
    )
    PortfolioReconciliationService().compare(
        account_id=source_id,
        observation={
            "as_of": datetime(2026, 1, 5, 15),
            "cash_by_currency": {"CNY": 5000},
            "positions": {},
        },
    )
    account_id = PaperAccountService().create_from_snapshot(source_id, snapshot_date)
    path = "/api/v1/paper/acceptance-reports"
    assert client.get(path, params={"account_id": account_id}).status_code == 404

    response = client.post(path, json={"account_id": account_id})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["account_id"] == account_id
    assert report["passed"] is False
    assert report["qualifying_counts"] == {"cn": 0}
    assert report["rule_results"]["restart_idempotency_drill"]["status"] == "missing_evidence"
    assert len(report["report_hash"]) == 64
    assert client.get(path, params={"account_id": account_id}).json() == report
    assert client.get(path, params={"account_id": account_id, "report_id": report["id"]}).json() == report
    assert client.get(path, params={"account_id": source_id, "report_id": report["id"]}).status_code == 404
    assert client.post(path, json={"account_id": account_id, "passed": True}).status_code == 422

    with DatabaseManager.get_instance().get_session() as session:
        session.execute(text("DROP TRIGGER trg_acceptance_report_immutable_update"))
        session.execute(
            text("UPDATE paper_acceptance_reports SET window_end = '2000-01-01' WHERE id = :report_id"),
            {"report_id": report["id"]},
        )
        session.commit()
    assert client.get(path, params={"account_id": account_id}).status_code == 409


def test_paper_proposal_api_requires_confirmation_and_submits_idempotently(paper_client, monkeypatch):
    client, portfolio = paper_client
    db = DatabaseManager.get_instance()
    paper_id, proposal = _setup_full_cn_world(db)
    source_id = next(row["id"] for row in portfolio.list_accounts() if row["id"] != paper_id)
    monkeypatch.setattr("src.services.order_application_service._utc_now", lambda: AS_OF)
    payload = {
        **asdict(proposal),
        "proposal_id": "api-paper-proposal",
        "source": "manual",
        "expires_at": (AS_OF + timedelta(minutes=10)).isoformat(),
    }
    path = "/api/v1/paper/proposals"
    assert client.post(path, json={**payload, "account_id": source_id}).status_code == 400
    assert client.post(path, json={**payload, "market": "hk"}).status_code == 400
    created = client.post(path, json=payload)
    assert created.status_code == 200, created.text
    assert created.json() == {"proposal_id": payload["proposal_id"]}

    preview_path = f"{path}/{payload['proposal_id']}/preview"
    preview = client.get(preview_path)
    assert preview.status_code == 200, preview.text
    assert preview.json()["allowed"] is False
    assert "MISSING_QUOTE" in [item["code"] for item in preview.json()["reasons"]]
    rejected_id = "api-rejected-proposal"
    assert client.post(path, json={**payload, "proposal_id": rejected_id}).status_code == 200
    rejected = client.post(f"{path}/{rejected_id}/submit", json={"confirm_paper": True}).json()
    assert rejected["status"] == "rejected" and "MISSING_QUOTE" in rejected["reason_codes"]
    persisted = client.get(path, params={"account_id": paper_id}).json()["proposals"]
    rejected_entry = next(item for item in persisted if item["proposal_id"] == rejected_id)
    assert "MISSING_QUOTE" in rejected_entry["reason_codes"]
    submit_path = f"{path}/{payload['proposal_id']}/submit"
    assert client.post(submit_path, json={}).status_code == 422
    assert client.post(submit_path, json={"confirm_paper": "true"}).status_code == 422
    assert client.post(submit_path, json={"confirm_paper": False}).status_code == 400
    with db.get_session() as session:
        assert session.execute(select(PaperOrderRecord)).scalars().all() == []
        session.add(PaperQuoteEventRecord(
            event_id="api-test-quote",
            market="cn",
            symbol=proposal.symbol,
            source="synthetic-test",
            event_at=(AS_OF - timedelta(seconds=10)).replace(tzinfo=None),
            available_at=(AS_OF - timedelta(seconds=9)).replace(tzinfo=None),
            bid=9.48,
            ask=9.49,
            limit_down=8.55,
            limit_up=10.45,
            quality="good",
        ))
        session.commit()

    assert client.get(preview_path).json()["allowed"] is True
    result = client.post(submit_path, json={"confirm_paper": True})
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "submitted"
    assert client.post(submit_path, json={"confirm_paper": True}).json() == result.json()
    listed = client.get(path, params={"account_id": paper_id}).json()["proposals"]
    submitted_entry = next(item for item in listed if item["proposal_id"] == payload["proposal_id"])
    assert submitted_entry["status"] == "submitted"
    assert client.get(path, params={"account_id": source_id}).json() == {"proposals": []}
    with db.get_session() as session:
        stored = session.execute(select(PaperOrderRecord)).scalar_one()
        assert stored.order_id == result.json()["order_id"]


def test_paper_match_api_uses_persisted_quotes_and_scopes_orders(paper_client, monkeypatch):
    client, portfolio = paper_client
    db = DatabaseManager.get_instance()
    account_id, _, submitted = _submit_with_quotes(db)
    source_id = next(row["id"] for row in portfolio.list_accounts() if row["id"] != account_id)
    order_id = submitted["order_id"]
    monkeypatch.setattr("src.trading.market_replay._utc_now", lambda: AS_OF + timedelta(seconds=12))

    orders_path = "/api/v1/paper/orders"
    match_path = "/api/v1/paper/run-match"
    assert client.get(orders_path, params={"account_id": source_id}).json() == {"orders": []}
    assert client.get(orders_path, params={"account_id": account_id}).json()["orders"][0]["status"] == "submitted"
    assert client.post(match_path, json={"account_id": source_id}).status_code == 400
    assert client.post(match_path, json={"account_id": account_id, "quotes": []}).status_code == 422

    result = client.post(match_path, json={"account_id": account_id})
    assert result.status_code == 200, result.text
    with db.get_session() as session:
        fill = session.execute(select(PaperFillRecord)).scalar_one()
        assert fill.quote_event_id == "after"
        assert result.json() == {"orders": [{"order_id": order_id, "status": "filled", "fill_id": fill.fill_id}]}
    assert client.get(orders_path, params={"account_id": account_id}).json()["orders"][0]["status"] == "filled"
    assert client.post(match_path, json={"account_id": account_id}).json() == {"orders": []}
    assert client.post(
        f"{orders_path}/{order_id}/cancel", json={"account_id": account_id}
    ).status_code == 409


def test_paper_cancel_api_is_account_scoped_and_survives_retry(paper_client, monkeypatch):
    client, portfolio = paper_client
    db = DatabaseManager.get_instance()
    account_id, _, submitted = _submit_with_quotes(db)
    source_id = next(row["id"] for row in portfolio.list_accounts() if row["id"] != account_id)
    order_id = submitted["order_id"]
    now = AS_OF + timedelta(seconds=12)
    monkeypatch.setattr("src.services.order_application_service._utc_now", lambda: now)
    monkeypatch.setattr("src.trading.market_replay._utc_now", lambda: now)
    path = f"/api/v1/paper/orders/{order_id}/cancel"
    assert client.post(path, json={"account_id": source_id}).status_code == 404

    response = client.post(path, json={"account_id": account_id})
    assert response.status_code == 200, response.text
    assert response.json() == {"order_id": order_id, "status": "cancelled"}
    assert client.post(path, json={"account_id": account_id}).json() == response.json()
    assert client.post("/api/v1/paper/run-match", json={"account_id": account_id}).json() == {"orders": []}
    with db.get_session() as session:
        assert session.execute(select(PaperFillRecord)).scalars().all() == []
        assert session.execute(
            text("SELECT count(*) FROM paper_trading_audit WHERE event_key = :key"),
            {"key": f"paper-cancel:{order_id}"},
        ).scalar_one() == 1


def test_paper_history_endpoints_scope_intents_fills_and_audit(paper_client, monkeypatch):
    client, portfolio = paper_client
    db = DatabaseManager.get_instance()
    account_id, proposal, submitted = _submit_with_quotes(db)
    source_id = next(row["id"] for row in portfolio.list_accounts() if row["id"] != account_id)
    monkeypatch.setattr("src.trading.market_replay._utc_now", lambda: AS_OF + timedelta(seconds=12))
    match = client.post("/api/v1/paper/run-match", json={"account_id": account_id}).json()["orders"][0]
    assert match["status"] == "filled"
    for resource in ("intents", "fills", "audit"):
        path = f"/api/v1/paper/{resource}"
        assert client.get(path, params={"account_id": source_id}).json() == {resource: []}
        response = client.get(path, params={"account_id": account_id})
        assert response.status_code == 200, response.text

    def records(resource):
        return client.get(f"/api/v1/paper/{resource}", params={"account_id": account_id}).json()[resource]

    [intent] = records("intents")
    assert intent["intent_id"] == submitted["intent_id"] and intent["proposal_id"] == proposal.proposal_id
    [fill] = records("fills")
    assert fill["fill_id"] == match["fill_id"] and fill["order_id"] == submitted["order_id"]
    events = records("audit")
    assert {event["action"] for event in events} >= {"create", "submit", "fill"}
    assert all("after_json" not in event and "before_json" not in event for event in events)


def test_paper_fee_api_validates_and_versions_explicit_policy(paper_client):
    client, portfolio = paper_client
    db = DatabaseManager.get_instance()
    account_id, _ = _setup_full_cn_world(db)
    source_id = next(row["id"] for row in portfolio.list_accounts() if row["id"] != account_id)
    path = f"/api/v1/paper/accounts/{account_id}/fee-profile"
    payload = {
        "effective_date": "2026-08-14",
        "currency": "CNY",
        "tick": "0.01",
        "currency_places": 2,
        "commission_rate": "0.0003",
        "min_commission": "5",
        "transfer_fee_rate": "0.00001",
        "levy_rate": "0",
        "stamp_duty_buy_rate": "0",
        "stamp_duty_sell_rate": "0.0005",
        "fixed_fee": "0",
    }
    assert client.put(f"/api/v1/paper/accounts/{source_id}/fee-profile", json=payload).status_code == 404
    assert client.put(path, json={**payload, "currency": "HKD"}).status_code == 400
    assert client.put(path, json={**payload, "tick": "0.001"}).status_code == 400
    created = client.put(path, json=payload)
    assert created.status_code == 200, created.text
    assert client.get(path).json() == created.json()
    assert client.put(path, json={**payload, "min_commission": "5.0"}).json() == created.json()
    revised = client.put(path, json={**payload, "min_commission": "6"}).json()
    assert revised["version_hash"] != created.json()["version_hash"]
    with db.get_session() as session:
        profiles = list(session.scalars(select(PaperFeeProfileRecord).order_by(PaperFeeProfileRecord.id)))
        assert len(profiles) == 3
        assert [profile.active for profile in profiles] == [False, False, True]


@pytest.mark.asyncio
async def test_paper_safety_api_requires_local_operator_and_keeps_manual_recovery(paper_client):
    client, _ = paper_client
    account_id, _ = _setup_full_cn_world(DatabaseManager.get_instance())
    path = "/api/v1/paper/safety"
    scope = {"account_id": account_id}
    request = {**scope, "reason": "isolated safety test"}

    # Use the actual ASGI app with two peer addresses and no network listener.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=client.app, client=("192.0.2.21", 1234)),
        base_url="http://127.0.0.1",
    ) as remote:
        response = await remote.post(f"{path}/halt", json=request, headers={"X-Forwarded-For": "127.0.0.1"})
    assert response.status_code == 403

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=client.app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1",
    ) as local:
        assert (await local.get(path, params=scope)).json()["state"]["mode"] == "PAPER_VALIDATION"
        assert (await local.post(f"{path}/halt", json=request, headers={"Origin": "https://example.com"})).status_code == 403
        assert (await local.post(path, json={**request, "action": "promote"})).status_code == 409
        halt = await local.post(f"{path}/halt", json=request)
        assert halt.status_code == 200 and halt.json()["after"]["mode"] == "HALTED"
        assert (await local.post(path, json={**request, "action": "enable_validation"})).status_code == 409
        assert (await local.post(f"{path}/reset", json={**request, "actor": "system"})).status_code == 422
        reset = await local.post(f"{path}/reset", json=request)
        assert reset.status_code == 200 and reset.json()["after"]["mode"] == "LIVE_DISABLED"
