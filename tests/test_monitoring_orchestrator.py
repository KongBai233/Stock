# -*- coding: utf-8 -*-
"""Tests for the restart-safe Stock Desk monitoring orchestrator."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from types import SimpleNamespace
import unittest

import pytest
from sqlalchemy import select, text

from src.config import Config
from src.repositories.monitoring_repo import MonitoringRepository
from src.services.market_monitor_schedule import MarketMonitorSchedule, MonitorSlot
from src.services.monitoring_orchestrator import (
    AnalysisDirective,
    InstrumentRef,
    MonitoringFetchResult,
    MonitoringOrchestrator,
    resolve_monitored_instruments,
)
from src.services.paper_acceptance_service import (
    InvalidAcceptanceSessionError,
    PaperAcceptanceService,
)
from src.storage import (
    DatabaseManager,
    MonitorRunRecord,
    OrderIntentRecord,
    PaperFillRecord,
    PaperOrderRecord,
    PaperValidationDayRecord,
    PortfolioAccount,
    PortfolioReconciliationSnapshot,
    PortfolioTrade,
    TradeProposalRecord,
    TradingAuditRecord,
)


NOW = datetime(2026, 8, 13, 2, 0, tzinfo=timezone.utc)


class _Repository:
    def __init__(self) -> None:
        self.claimed = set()
        self.finished = []
        self.rows = []

    def claim_slot(self, slot, *, now):
        identity = (slot.lane, slot.market, slot.target, slot.scheduled_slot)
        if identity in self.claimed:
            return None
        self.claimed.add(identity)
        return SimpleNamespace(id=len(self.claimed))

    def finish_run(self, run_id, *, status, diagnostics):
        self.finished.append((run_id, status, diagnostics))
        self.rows.append(SimpleNamespace(
            id=run_id,
            status=status,
            scheduled_slot=NOW,
            diagnostics_json=json.dumps(diagnostics),
        ))

    def list_recent_runs(self, *, limit=100):
        return list(reversed(self.rows[-limit:]))


class _Budget:
    def __init__(self) -> None:
        self.reserved = []
        self.finalized = []
        self.cancelled = []

    def reserve(self, **kwargs):
        self.reserved.append(kwargs)
        return SimpleNamespace(id=len(self.reserved), estimated_cny=Decimal("0"))

    def finalize(self, reservation_id, *, actual_cny=None):
        self.finalized.append((reservation_id, actual_cny))

    def cancel(self, reservation_id):
        self.cancelled.append(reservation_id)


class _DeniedBudget(_Budget):
    def reserve(self, **kwargs):
        from src.services.analysis_budget_service import BudgetExceededError

        self.reserved.append(kwargs)
        raise BudgetExceededError("exhausted")


class _Provider:
    provider_id = "fake"

    def __init__(self, payload, *, purpose) -> None:
        self.payload = payload
        self.purpose = purpose
        self.calls = []

    def fetch(self, instrument, *, now):
        self.calls.append(instrument)
        return MonitoringFetchResult(
            provider_id=self.provider_id,
            payload=self.payload,
            fetched_at=now,
            source_timestamp=now,
            actual_cny=Decimal("0"),
        )


class _Evidence:
    def __init__(self) -> None:
        self.packs = []

    def freeze(self, pack, *, monitor_run_id=None):
        self.packs.append((pack, monitor_run_id))
        index = len(self.packs)
        return SimpleNamespace(record_id=index, sha256=f"{index:064x}", pack=pack)


class _Consensus:
    def __init__(self) -> None:
        self.requests = []

    def run(self, request):
        self.requests.append(request)
        return SimpleNamespace(run_id=len(self.requests), status="complete")


def _slot(lane: str, *, minutes: int = 0) -> MonitorSlot:
    return MonitorSlot(
        lane=lane,
        market="cn",
        target="market",
        session_date=date(2026, 8, 13),
        scheduled_slot=NOW + timedelta(minutes=minutes),
    )


def _orchestrator(*, alert_evaluator=lambda _instrument, _quote: None, quote=None, news=None):
    repo = _Repository()
    budget = _Budget()
    evidence = _Evidence()
    consensus = _Consensus()
    service = MonitoringOrchestrator(
        repository=repo,
        budget_service=budget,
        holdings_provider=lambda: [InstrumentRef("cn", "600519", "holding")],
        watchlist_provider=lambda: [],
        quote_provider=quote,
        news_provider=news,
        context_builder=lambda instrument, **kwargs: {
            "market": instrument.market,
            "symbol": instrument.symbol,
            "mode": kwargs["mode"],
        },
        evidence_service=evidence,
        alert_evaluator=alert_evaluator,
        consensus_service=consensus,
        consensus_request_factory=lambda instrument, frozen, **kwargs: {
            "market": instrument.market,
            "symbol": instrument.symbol,
            "hash": frozen.sha256,
            "mode": kwargs["mode"],
            "event_key": kwargs.get("event_key"),
        },
        clock=lambda: NOW,
    )
    return service, repo, budget, evidence, consensus


class MonitoringOrchestratorTestCase(unittest.TestCase):
    def test_v1_rejects_faster_cadence_or_larger_scope(self) -> None:
        cases = (
            ("stock_desk_intraday_interval_minutes", 5, "INTRADAY_INTERVAL_MINUTES=10"),
            ("stock_desk_news_interval_minutes", 15, "NEWS_INTERVAL_MINUTES=30"),
            ("stock_desk_close_delay_minutes", 10, "CLOSE_DELAY_MINUTES=20"),
            ("stock_desk_llm_symbol_cooldown_minutes", 60, "SYMBOL_COOLDOWN_MINUTES=120"),
            ("stock_desk_max_instruments", 21, "MAX_INSTRUMENTS=20"),
        )
        for field_name, value, message in cases:
            with self.subTest(field_name=field_name), self.assertRaisesRegex(ValueError, message):
                Config(**{field_name: value})

    def test_holdings_precede_watchlist_and_duplicates_are_removed(self) -> None:
        result = resolve_monitored_instruments(
            holdings=[("cn", "600519"), ("hk", "00700")],
            watchlist=["600519", "hk00700", "000001"],
            max_instruments=20,
        )

        self.assertEqual(
            [(item.market, item.symbol, item.source) for item in result],
            [
                ("cn", "600519", "holding"),
                ("hk", "00700", "holding"),
                ("cn", "000001", "watchlist"),
            ],
        )

    def test_more_than_twenty_combined_instruments_is_visible_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "STOCK_DESK_MAX_INSTRUMENTS=20"):
            resolve_monitored_instruments(
                holdings=[],
                watchlist=[f"{index:06d}" for index in range(21)],
                max_instruments=20,
            )

    def test_quote_lane_fetches_and_evaluates_without_automatic_llm(self) -> None:
        quote = _Provider({"price": 10.5}, purpose="quote")
        evaluated = []
        service, repo, budget, evidence, consensus = _orchestrator(
            quote=quote,
            alert_evaluator=lambda instrument, result: evaluated.append((instrument, result)),
        )

        result = service.run_slot(_slot("quote_10m"))

        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(len(quote.calls), 1)
        self.assertEqual(len(evaluated), 1)
        self.assertEqual(len(budget.reserved), 1)
        self.assertEqual(len(budget.finalized), 1)
        self.assertEqual(len(evidence.packs), 1)
        self.assertEqual(consensus.requests, [])
        self.assertEqual(repo.finished[-1][1], "succeeded")

    def test_routine_analysis_obeys_symbol_cooldown(self) -> None:
        quote = _Provider({"price": 10.5}, purpose="quote")
        directive = AnalysisDirective(reason="routine")
        service, _repo, _budget, _evidence, consensus = _orchestrator(
            quote=quote,
            alert_evaluator=lambda _instrument, _result: directive,
        )

        service.run_slot(_slot("quote_10m"))
        service.run_slot(_slot("quote_10m", minutes=10))

        self.assertEqual(len(consensus.requests), 1)

    def test_material_event_bypasses_cooldown_once_by_event_key(self) -> None:
        quote = _Provider({"price": 10.5}, purpose="quote")
        directives = iter([
            AnalysisDirective(reason="routine"),
            AnalysisDirective(reason="signal_transition", event_key="ma-cross:600519:1"),
            AnalysisDirective(reason="signal_transition", event_key="ma-cross:600519:1"),
        ])
        service, _repo, _budget, _evidence, consensus = _orchestrator(
            quote=quote,
            alert_evaluator=lambda _instrument, _result: next(directives),
        )

        service.run_slot(_slot("quote_10m"))
        service.run_slot(_slot("quote_10m", minutes=10))
        service.run_slot(_slot("quote_10m", minutes=20))

        self.assertEqual(len(consensus.requests), 2)
        self.assertEqual(consensus.requests[-1]["event_key"], "ma-cross:600519:1")

    def test_critical_portfolio_risk_bypasses_cooldown_once(self) -> None:
        quote = _Provider({"price": 10.5}, purpose="quote")
        directives = iter([
            AnalysisDirective(reason="routine"),
            AnalysisDirective(
                reason="critical_portfolio_risk",
                event_key="drawdown:account-1:v2",
            ),
        ])
        service, _repo, _budget, _evidence, consensus = _orchestrator(
            quote=quote,
            alert_evaluator=lambda _instrument, _result: next(directives),
        )

        service.run_slot(_slot("quote_10m"))
        service.run_slot(_slot("quote_10m", minutes=10))

        self.assertEqual(len(consensus.requests), 2)
        self.assertEqual(consensus.requests[-1]["event_key"], "drawdown:account-1:v2")

    def test_material_news_triggers_only_once(self) -> None:
        news = _Provider(
            {"items": [{"id": "news-1", "title": "material"}], "material_event_keys": ["news-1"]},
            purpose="news",
        )
        service, _repo, _budget, _evidence, consensus = _orchestrator(news=news)

        service.run_slot(_slot("news_30m"))
        service.run_slot(_slot("news_30m", minutes=30))

        self.assertEqual(len(consensus.requests), 1)
        self.assertEqual(consensus.requests[0]["event_key"], "news-1")

    def test_failure_records_diagnostics_without_success(self) -> None:
        quote = _Provider({"price": 10.5}, purpose="quote")

        def fail(_instrument, **_kwargs):
            raise RuntimeError("builder failed")

        service, repo, _budget, _evidence, _consensus = _orchestrator(quote=quote)
        service.context_builder = fail

        result = service.run_slot(_slot("quote_10m"))

        self.assertEqual(result["status"], "failed")
        self.assertEqual(repo.finished[-1][1], "failed")
        self.assertEqual(repo.finished[-1][2]["error_code"], "instrument_work_failed")

    def test_budget_denial_skips_without_calling_provider(self) -> None:
        quote = _Provider({"price": 10.5}, purpose="quote")
        service, repo, _budget, evidence, consensus = _orchestrator(quote=quote)
        denied = _DeniedBudget()
        service.budget_service = denied

        result = service.run_slot(_slot("quote_10m"))

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["diagnostics"]["error_code"], "budget_exhausted")
        self.assertEqual(len(denied.reserved), 1)
        self.assertEqual(quote.calls, [])
        self.assertEqual(evidence.packs, [])
        self.assertEqual(consensus.requests, [])
        self.assertEqual(repo.finished[-1][1], "skipped")

    def test_close_deep_is_claimed_once_per_session(self) -> None:
        service, _repo, _budget, _evidence, consensus = _orchestrator()
        slot = _slot("close_deep")

        first = service.run_slot(slot)
        second = service.run_slot(slot)

        self.assertEqual(first["status"], "succeeded")
        self.assertEqual(second["status"], "already_claimed")
        self.assertEqual(len(consensus.requests), 1)
        self.assertEqual(consensus.requests[0]["mode"], "close_deep")

    def test_run_due_uses_only_schedule_latest_catch_up_slots(self) -> None:
        class _Schedule:
            def __init__(self):
                self.calls = []

            def due_slots(self, *, market, now, target):
                self.calls.append((market, now, target))
                if market == "cn":
                    return (_slot("quote_10m"),)
                return ()

        quote = _Provider({"price": 10.5}, purpose="quote")
        service, _repo, _budget, _evidence, _consensus = _orchestrator(quote=quote)
        schedule = _Schedule()
        service.schedule = schedule

        first = service.run_due(now=NOW)
        second = service.run_due(now=NOW)

        self.assertEqual([item["status"] for item in first], ["succeeded"])
        self.assertEqual([item["status"] for item in second], ["already_claimed"])
        self.assertEqual(len(quote.calls), 1)
        self.assertEqual([call[0] for call in schedule.calls], ["cn", "hk", "cn", "hk"])

    def test_successful_slot_is_not_duplicated_after_restart(self) -> None:
        quote = _Provider({"price": 10.5}, purpose="quote")
        service, repo, budget, evidence, consensus = _orchestrator(quote=quote)
        slot = _slot("quote_10m")

        first = service.run_slot(slot)
        restarted = MonitoringOrchestrator(
            repository=repo,
            budget_service=budget,
            holdings_provider=lambda: [InstrumentRef("cn", "600519", "holding")],
            watchlist_provider=lambda: [],
            quote_provider=quote,
            context_builder=service.context_builder,
            evidence_service=evidence,
            alert_evaluator=service.alert_evaluator,
            consensus_service=consensus,
            consensus_request_factory=service.consensus_request_factory,
            clock=lambda: NOW,
        )
        second = restarted.run_slot(slot)

        self.assertEqual(first["status"], "succeeded")
        self.assertEqual(second["status"], "already_claimed")
        self.assertEqual(len(quote.calls), 1)


# ---------------------------------------------------------------------------
# Task 7: close-lane validation-day wiring against an isolated SQLite database.
#
# The close lane is the production entry point. A validation day may only be
# recorded when the persisted paper evidence proves that every order due for
# the official session has settled and that each fill is projected into the
# ledger. Everything else is refused with a persisted, traceable reason.
# ---------------------------------------------------------------------------

_TZ8 = timezone(timedelta(hours=8))


def _local_naive(value: datetime) -> datetime:
    return value.astimezone(_TZ8).replace(tzinfo=None)


def _iso_db(tmp_path, monkeypatch, name: str = "stock_close_wiring.db"):
    db_path = tmp_path / name
    monkeypatch.setenv("ENV_FILE", str(tmp_path / f"{name}.empty.env"))
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    DatabaseManager.reset_instance()
    Config.reset_instance()
    return DatabaseManager.get_instance()


def _close_slot_for(now: datetime) -> MonitorSlot:
    slots = MarketMonitorSchedule().due_slots(market="cn", now=now, lanes=["close_deep"])
    assert slots, "expected one due close_deep slot for cn"
    return slots[-1]


def _session_close_local(slot: MonitorSlot) -> datetime:
    return _local_naive(slot.scheduled_slot - timedelta(minutes=20))


def _seed_paper_account(db, *, market: str = "cn", name: str = "paper-close") -> int:
    with db.get_session() as session:
        account = PortfolioAccount(
            name=name,
            broker="paper",
            market=market,
            base_currency="CNY" if market == "cn" else "HKD",
            is_active=True,
        )
        session.add(account)
        session.flush()
        account_id = int(account.id)
        session.commit()
    return account_id


def _seed_reconciliation(
    db, *, account_id: int, as_of_local: datetime, status: str = "matched"
) -> int:
    with db.get_session() as session:
        row = PortfolioReconciliationSnapshot(
            account_id=account_id,
            as_of=as_of_local,
            broker_snapshot_json="{}",
            calculated_snapshot_json="{}",
            differences_json="[]",
            status=status,
            created_at=as_of_local,
        )
        session.add(row)
        session.flush()
        snapshot_id = int(row.id)
        session.commit()
    return snapshot_id


def _seed_filled_paper_order(
    db,
    *,
    account_id: int,
    market: str,
    symbol: str,
    proposal_id: str,
    created_local: datetime,
    expires_local: datetime,
    close_local: datetime,
) -> dict[str, str]:
    currency = "CNY" if market == "cn" else "HKD"
    side = "buy"
    quantity = 100.0
    price = 10.0
    fees = 5.0
    taxes = 0.0
    proposal_payload = {
        "proposal_id": proposal_id,
        "account_id": account_id,
        "symbol": symbol,
        "market": market,
        "side": side,
        "quantity": quantity,
        "limit_price": price,
    }
    decision_payload = {
        "proposal": proposal_payload,
        "decision": {
            "allowed": True,
            "reasons": [],
            "worst_case_cny": quantity * price + fees + taxes,
        },
        "context": {"as_of": created_local.isoformat()},
    }
    digest = hashlib.sha256(
        json.dumps(
            decision_payload,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    intent_id = f"intent-{proposal_id}"
    order_id = f"order-{proposal_id}"
    client_order_id = f"paper:{proposal_id}"
    fill_id = f"fill-{proposal_id}"
    with db.get_session() as session:
        session.add(
            TradeProposalRecord(
                proposal_id=proposal_id,
                account_id=account_id,
                source="consensus",
                payload_json=json.dumps(
                    proposal_payload, sort_keys=True, separators=(",", ":")
                ),
                status="submitted",
                expires_at=expires_local,
                created_at=created_local,
                updated_at=created_local,
            )
        )
        session.add(
            OrderIntentRecord(
                intent_id=intent_id,
                proposal_id=proposal_id,
                client_order_id=client_order_id,
                payload_json=json.dumps(
                    proposal_payload, sort_keys=True, separators=(",", ":")
                ),
                risk_decision_hash=digest,
                worst_case_cny_notional=float(quantity * price + fees + taxes),
                created_at=created_local,
            )
        )
        session.add(
            PaperOrderRecord(
                order_id=order_id,
                client_order_id=client_order_id,
                intent_id=intent_id,
                status="filled",
                submitted_at=created_local,
                expires_at=expires_local,
                created_at=created_local,
                updated_at=created_local,
            )
        )
        trade = PortfolioTrade(
            account_id=account_id,
            trade_uid=f"paper:{fill_id}",
            symbol=symbol,
            market=market,
            currency=currency,
            trade_date=close_local.date(),
            side=side,
            quantity=quantity,
            price=price,
            fee=fees,
            tax=taxes,
            created_at=close_local,
        )
        session.add(trade)
        session.flush()
        session.add(
            PaperFillRecord(
                fill_id=fill_id,
                order_id=order_id,
                quote_event_id=f"quote-{proposal_id}",
                quantity=quantity,
                price=price,
                fees=fees,
                taxes=taxes,
                ledger_trade_id=trade.id,
                effective_at=close_local,
                created_at=close_local,
            )
        )
        session.add(
            TradingAuditRecord(
                event_key=f"proposal-decision:{proposal_id}",
                actor="paper",
                entity=proposal_id,
                action="submit",
                after_json=json.dumps(
                    {
                        "result": {"status": "submitted", "proposal_id": proposal_id},
                        "decision_hash": digest,
                        "decision_payload": decision_payload,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ),
                created_at=created_local,
            )
        )
        session.commit()
    return {"order_id": order_id, "proposal_id": proposal_id, "intent_id": intent_id}


def _seed_pending_paper_order(
    db,
    *,
    account_id: int,
    market: str,
    symbol: str,
    proposal_id: str,
    created_local: datetime,
    expires_local: datetime,
) -> dict[str, str]:
    proposal_payload = {
        "proposal_id": proposal_id,
        "account_id": account_id,
        "symbol": symbol,
        "market": market,
        "side": "buy",
        "quantity": 100,
        "limit_price": 10.0,
    }
    intent_id = f"intent-{proposal_id}"
    order_id = f"order-{proposal_id}"
    with db.get_session() as session:
        session.add(
            TradeProposalRecord(
                proposal_id=proposal_id,
                account_id=account_id,
                source="consensus",
                payload_json=json.dumps(
                    proposal_payload, sort_keys=True, separators=(",", ":")
                ),
                status="submitted",
                expires_at=expires_local,
                created_at=created_local,
                updated_at=created_local,
            )
        )
        session.add(
            OrderIntentRecord(
                intent_id=intent_id,
                proposal_id=proposal_id,
                client_order_id=f"paper:{proposal_id}",
                payload_json=json.dumps(
                    proposal_payload, sort_keys=True, separators=(",", ":")
                ),
                risk_decision_hash="0" * 64,
                worst_case_cny_notional=1000.0,
                created_at=created_local,
            )
        )
        session.add(
            PaperOrderRecord(
                order_id=order_id,
                client_order_id=f"paper:{proposal_id}",
                intent_id=intent_id,
                status="submitted",
                submitted_at=created_local,
                expires_at=expires_local,
                created_at=created_local,
                updated_at=created_local,
            )
        )
        session.commit()
    return {"order_id": order_id, "proposal_id": proposal_id, "intent_id": intent_id}


def _iso_orchestrator(db, acceptance, *, now: datetime, context_builder=None):
    def _builder(instrument, **kwargs):
        return {
            "market": instrument.market,
            "symbol": instrument.symbol,
            "mode": kwargs["mode"],
        }

    return MonitoringOrchestrator(
        repository=MonitoringRepository(db),
        budget_service=_Budget(),
        holdings_provider=lambda: [InstrumentRef("cn", "600519", "holding")],
        watchlist_provider=lambda: [],
        context_builder=context_builder or _builder,
        evidence_service=_Evidence(),
        alert_evaluator=lambda _instrument, _result: None,
        consensus_service=_Consensus(),
        consensus_request_factory=lambda instrument, frozen, **kwargs: {
            "market": instrument.market,
            "symbol": instrument.symbol,
            "hash": frozen.sha256,
            "mode": kwargs["mode"],
            "event_key": kwargs.get("event_key"),
        },
        clock=lambda: now,
        acceptance_service=acceptance,
    )


def _validation_days(db, *, account_id=None, market=None, session_date=None):
    with db.get_session() as session:
        query = select(PaperValidationDayRecord)
        if account_id is not None:
            query = query.where(PaperValidationDayRecord.account_id == account_id)
        if market is not None:
            query = query.where(PaperValidationDayRecord.market == market)
        if session_date is not None:
            query = query.where(PaperValidationDayRecord.session_date == session_date)
        return list(session.execute(query).scalars().all())


def test_monitor_quote_is_available_for_paper_risk_preview(tmp_path, monkeypatch):
    from unittest.mock import patch

    from src.services.order_application_service import OrderApplicationService
    from tests.test_trading_context_service import AS_OF, _setup_full_cn_world

    db = _iso_db(tmp_path, monkeypatch)
    _, proposal = _setup_full_cn_world(db)
    monitor = _iso_orchestrator(db, None, now=AS_OF)
    monitor.quote_provider = _Provider(
        {"price": 9.49, "bid": 9.48, "ask": 9.49, "limit_down": 8.55, "limit_up": 10.45},
        purpose="quote",
    )
    result = monitor.run_slot(_slot("quote_10m"), now=AS_OF)
    assert result["status"] == "succeeded"
    with patch("src.services.order_application_service._utc_now", return_value=AS_OF):
        decision = OrderApplicationService(db).preview_paper_submission(proposal.proposal_id)
    assert decision.allowed, decision.reasons


def test_first_quote_rolls_forward_verified_opening_baseline(tmp_path, monkeypatch):
    from unittest.mock import patch

    from src.services.order_application_service import OrderApplicationService
    from tests.test_trading_context_service import AS_OF, _setup_full_cn_world

    db = _iso_db(tmp_path, monkeypatch)
    account_id, proposal = _setup_full_cn_world(db)
    with db.get_session() as session:
        for baseline in session.scalars(select(PortfolioReconciliationSnapshot).where(
            PortfolioReconciliationSnapshot.account_id == account_id,
        )):
            if baseline.as_of.date() == AS_OF.date():
                session.delete(baseline)
            else:
                baseline.created_at = baseline.as_of + timedelta(hours=17)
        session.commit()
    monitor = _iso_orchestrator(db, None, now=AS_OF)
    monitor.quote_provider = _Provider(
        {"bid": 9.48, "ask": 9.49, "limit_down": 8.55, "limit_up": 10.45}, purpose="quote",
    )
    assert monitor.run_slot(_slot("quote_10m"), now=AS_OF)["status"] == "succeeded"
    with patch("src.services.order_application_service._utc_now", return_value=AS_OF):
        decision = OrderApplicationService(db).preview_paper_submission(proposal.proposal_id)
    assert decision.allowed, decision.reasons


def test_after_close_monitor_catchup_cannot_publish_paper_quotes(tmp_path, monkeypatch):
    from src.storage import PaperQuoteEventRecord
    from tests.test_trading_context_service import AS_OF

    db = _iso_db(tmp_path, monkeypatch)
    now = AS_OF.replace(hour=16)
    monitor = _iso_orchestrator(db, None, now=now)
    monitor.quote_provider = _Provider(
        {"bid": 9.48, "ask": 9.49, "limit_down": 8.55, "limit_up": 10.45}, purpose="quote",
    )
    assert monitor.run_slot(_slot("quote_10m"), now=now)["status"] == "succeeded"
    with db.get_session() as session:
        assert session.scalar(select(PaperQuoteEventRecord.id)) is None


@pytest.mark.parametrize("age_seconds", [0, 120, 121])
def test_monitor_only_matches_fresh_quotes(tmp_path, monkeypatch, age_seconds):
    from src.storage import PaperQuoteEventRecord
    from tests.test_paper_fill_ledger import _submit_with_quotes
    from tests.test_trading_context_service import AS_OF
    from src.services.order_application_service import OrderApplicationService

    db = _iso_db(tmp_path, monkeypatch)
    account_id, _, submitted = _submit_with_quotes(db, include_followup=False)
    next_quote_at = AS_OF + timedelta(minutes=10)
    monitor = _iso_orchestrator(db, None, now=next_quote_at)
    monitor.quote_provider = _Provider(
        {"bid": 9.48, "ask": 9.49, "limit_down": 8.55, "limit_up": 10.45}, purpose="quote",
    )
    fetch = monitor.quote_provider.fetch
    monkeypatch.setattr(monitor.quote_provider, "fetch", lambda instrument, *, now: replace(
        fetch(instrument, now=now), source_timestamp=now - timedelta(seconds=age_seconds),
    ))
    assert monitor.run_slot(_slot("quote_10m", minutes=40), now=next_quote_at)["status"] == "succeeded"
    orders = OrderApplicationService(db).list_orders(account_id, limit=10, offset=0)
    expected_status = "submitted" if age_seconds > 120 else "filled"
    assert [(row["order_id"], row["status"]) for row in orders] == [(submitted["order_id"], expected_status)]
    with db.get_session() as session:
        monitored_quote = session.scalar(select(PaperQuoteEventRecord.id).where(
            PaperQuoteEventRecord.event_id.like("monitor:%"),
        ))
        assert (monitored_quote is not None) == (age_seconds <= 120)
        assert (session.scalar(select(PaperFillRecord.id)) is not None) == (age_seconds <= 120)
    close_at = AS_OF.replace(hour=15, minute=23)
    close_monitor = _iso_orchestrator(db, PaperAcceptanceService(db_manager=db), now=close_at)
    close = close_monitor.run_slot(_close_slot_for(close_at), now=close_at)
    assert close["acceptance_day"]["status"] == "recorded", close
    assert _validation_days(db, account_id=account_id)[0].integrity_status == "ok"


@pytest.mark.parametrize(("delayed_write", "crosses_lunch"), [
    (1, True), (3, True), (3, False),
], ids=["quote_write_lunch", "fill_write_lunch", "fill_write_expiry"])
def test_monitor_checks_time_after_waiting_for_write_lock(tmp_path, monkeypatch, delayed_write, crosses_lunch):
    from src.repositories.portfolio_repo import PortfolioRepository
    from src.storage import PaperQuoteEventRecord
    from tests.test_paper_fill_ledger import _submit_with_quotes
    from tests.test_trading_context_service import AS_OF

    db = _iso_db(tmp_path, monkeypatch)
    _, _, submitted = _submit_with_quotes(db, include_followup=False)
    if crosses_lunch:
        before_wait = AS_OF.replace(hour=11, minute=29, second=59)
        after_wait = AS_OF.replace(hour=11, minute=30, second=1)
    else:
        before_wait = AS_OF.replace(hour=14, minute=56, second=59)
        after_wait = AS_OF.replace(hour=15, minute=0, second=1)
    current_time = before_wait
    monitor = _iso_orchestrator(db, None, now=before_wait)
    monitor._clock = lambda: current_time
    monitor.quote_provider = _Provider(
        {"bid": 9.48, "ask": 9.49, "limit_down": 8.55, "limit_up": 10.45}, purpose="quote",
    )
    original = PortfolioRepository.portfolio_write_session
    writes = 0

    @contextmanager
    def delayed_acquisition(repository):
        nonlocal current_time, writes
        with original(repository) as session:
            writes += 1
            if writes == delayed_write:
                current_time = after_wait
            yield session

    monkeypatch.setattr(PortfolioRepository, "portfolio_write_session", delayed_acquisition)
    slot = _slot("quote_10m", minutes=80 if crosses_lunch else 290)
    assert monitor.run_slot(slot, now=before_wait)["status"] == "succeeded"
    assert writes >= delayed_write
    with db.get_session() as session:
        assert session.scalar(select(PaperFillRecord.id)) is None
        order = session.scalar(select(PaperOrderRecord).where(
            PaperOrderRecord.order_id == submitted["order_id"],
        ))
        assert order.status == ("submitted" if crosses_lunch else "expired")
        if not crosses_lunch:
            assert order.updated_at == _local_naive(after_wait)
        quote_exists = session.scalar(select(PaperQuoteEventRecord.id).where(
            PaperQuoteEventRecord.event_id.like("monitor:%"),
        )) is not None
        assert quote_exists == (delayed_write == 3)


def test_close_lane_expires_due_orders_and_counts_session_once(tmp_path, monkeypatch):
    from src.services.order_application_service import OrderApplicationService
    from tests.test_paper_fill_ledger import _submit_with_quotes
    from tests.test_trading_context_service import AS_OF

    db = _iso_db(tmp_path, monkeypatch)
    account_id, _, submitted = _submit_with_quotes(db, include_followup=False)
    now = AS_OF.replace(hour=15, minute=23)
    slot = _close_slot_for(now)
    monitor = _iso_orchestrator(db, PaperAcceptanceService(db_manager=db), now=now)

    result = monitor.run_slot(slot, now=now)
    orders = OrderApplicationService(db).list_orders(account_id, limit=10, offset=0)
    assert [(row["order_id"], row["status"]) for row in orders] == [(submitted["order_id"], "expired")]
    assert result["acceptance_day"]["status"] == "recorded", result
    report_at = datetime.now(timezone.utc)
    report = monitor.acceptance_service.build_report(account_id, report_at, persist=False)
    assert report.qualifying_counts == {"cn": 1}
    assert monitor.run_slot(slot, now=now)["status"] == "already_claimed"
    repeated = monitor.acceptance_service.build_report(account_id, report_at, persist=False)
    assert repeated.qualifying_counts == {"cn": 1}


def test_close_lane_does_not_count_when_paper_validation_is_disabled(tmp_path, monkeypatch):
    from src.storage import TradingSafetyStateRecord
    from tests.test_paper_fill_ledger import _submit_with_quotes
    from tests.test_trading_context_service import AS_OF

    db = _iso_db(tmp_path, monkeypatch)
    account_id, _, _ = _submit_with_quotes(db, include_followup=False)
    with db.get_session() as session:
        state = session.scalar(select(TradingSafetyStateRecord).where(
            TradingSafetyStateRecord.scope_key == f"account:{account_id}",
        ))
        state.mode = "LIVE_DISABLED"
        session.commit()
    now = AS_OF.replace(hour=15, minute=23)
    _seed_reconciliation(db, account_id=account_id, as_of_local=_local_naive(now - timedelta(minutes=1)))
    slot = _close_slot_for(now)
    monitor = _iso_orchestrator(db, PaperAcceptanceService(db_manager=db), now=now)

    result = monitor.run_slot(slot, now=now)
    assert result["acceptance_day"]["status"] == "refused"
    assert result["acceptance_day"]["refused"][0]["code"] == "validation_not_enabled"
    with pytest.raises(InvalidAcceptanceSessionError) as direct_retry:
        monitor.acceptance_service.record_close_validation_day(
            account_id=account_id, market="cn", session_date=slot.session_date,
            monitor_run_id=result["run_id"], as_of=datetime.now(timezone.utc),
        )
    assert direct_retry.value.code == "validation_not_enabled"
    assert _validation_days(db, account_id=account_id) == []


def test_close_lane_does_not_count_unexplained_cash_movement(tmp_path, monkeypatch):
    from src.storage import PortfolioCashLedger
    from tests.test_paper_fill_ledger import _submit_with_quotes
    from tests.test_trading_context_service import AS_OF

    db = _iso_db(tmp_path, monkeypatch)
    account_id, _, _ = _submit_with_quotes(db, include_followup=False)
    with db.get_session() as session:
        session.add(PortfolioCashLedger(
            account_id=account_id, event_date=AS_OF.date(), direction="in", amount=100,
            currency="CNY", created_at=_local_naive(AS_OF + timedelta(hours=1)),
        ))
        session.commit()
    now = AS_OF.replace(hour=15, minute=23)
    monitor = _iso_orchestrator(db, PaperAcceptanceService(db_manager=db), now=now)
    result = monitor.run_slot(_close_slot_for(now), now=now)
    assert result["acceptance_day"]["refused"][0]["code"] == "reconciliation_not_settled"
    assert _validation_days(db, account_id=account_id) == []


def _acceptance_audits(db):
    with db.get_session() as session:
        rows = (
            session.execute(
                select(TradingAuditRecord).where(
                    TradingAuditRecord.action == "acceptance_day"
                )
            )
            .scalars()
            .all()
        )
        return list(rows)


def _settled_close_world(tmp_path, monkeypatch, *, market: str = "cn"):
    """Seed one fully settled paper session and return the wiring context."""
    db = _iso_db(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc)
    slot = _close_slot_for(now)
    close_local = _session_close_local(slot)
    account_id = _seed_paper_account(db, market=market)
    _seed_reconciliation(
        db, account_id=account_id, as_of_local=close_local + timedelta(hours=1)
    )
    _seed_filled_paper_order(
        db,
        account_id=account_id,
        market="cn",
        symbol="600519",
        proposal_id="settled-1",
        created_local=close_local - timedelta(hours=2),
        expires_local=close_local,
        close_local=close_local,
    )
    acceptance = PaperAcceptanceService(db_manager=db)
    return db, now, slot, close_local, account_id, acceptance


def test_close_lane_records_one_validation_day_for_a_settled_session(tmp_path, monkeypatch):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )
    service = _iso_orchestrator(db, acceptance, now=now)

    result = service.run_slot(slot, now=now)

    assert result["status"] == "succeeded"
    days = _validation_days(
        db, account_id=account_id, market="cn", session_date=slot.session_date
    )
    assert len(days) == 1
    assert days[0].integrity_status == "ok"
    assert days[0].ledger_reconciliation_status == "matched"
    assert days[0].monitor_run_id == result["run_id"]
    outcome = result["acceptance_day"]
    assert outcome["status"] == "recorded"
    assert [item["account_id"] for item in outcome["recorded"]] == [account_id]
    assert outcome["recorded"][0]["deduplicated"] is False


def test_close_lane_refuses_when_persisted_finish_time_is_missing(tmp_path, monkeypatch):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )
    service = _iso_orchestrator(db, acceptance, now=now)
    called = []

    original_finish_run = service.repository.finish_run

    def _finish_without_persisted_time(run_id, *, status, diagnostics):
        original_finish_run(run_id, status=status, diagnostics=diagnostics)
        with db.get_session() as session:
            run = session.get(MonitorRunRecord, run_id)
            run.finished_at = None
            session.commit()

    monkeypatch.setattr(service.repository, "finish_run", _finish_without_persisted_time)
    monkeypatch.setattr(
        acceptance,
        "record_close_validation_day",
        lambda **kwargs: called.append(kwargs),
    )

    result = service.run_slot(slot, now=now)

    assert result["status"] == "succeeded"
    assert called == []
    assert result["acceptance_day"]["status"] == "refused"
    assert result["acceptance_day"]["refused"][0]["code"] == "monitor_run_timing_invalid"
    assert _validation_days(
        db, account_id=account_id, market="cn", session_date=slot.session_date
    ) == []


def test_strict_close_uses_persisted_sqlite_utc_cutoff_for_all_callers(tmp_path, monkeypatch):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )
    orchestrator = _iso_orchestrator(db, None, now=now)
    result = orchestrator.run_slot(slot, now=now)
    assert result["status"] == "succeeded"

    with db.get_session() as session:
        stored = session.execute(
            text("SELECT finished_at FROM monitor_runs WHERE id = :run_id"),
            {"run_id": result["run_id"]},
        ).scalar_one()
        finished_at = session.get(MonitorRunRecord, result["run_id"]).finished_at
    raw_finish = datetime.fromisoformat(stored)
    assert raw_finish.tzinfo is None
    assert finished_at == raw_finish.replace(tzinfo=timezone.utc)

    with db.get_session() as session:
        snapshot = session.execute(
            select(PortfolioReconciliationSnapshot).where(
                PortfolioReconciliationSnapshot.account_id == account_id
            )
        ).scalar_one()
        snapshot.created_at = _local_naive(finished_at) + timedelta(minutes=1)
        session.commit()

    with pytest.raises(InvalidAcceptanceSessionError) as error:
        acceptance.record_close_validation_day(
            account_id=account_id,
            market="cn",
            session_date=slot.session_date,
            monitor_run_id=result["run_id"],
            as_of=finished_at + timedelta(days=1),
        )
    assert error.value.code == "reconciliation_not_settled"
    assert _validation_days(db, account_id=account_id) == []
    assert len(_acceptance_audits(db)) == 1


def test_close_lane_records_nothing_more_on_rerun_and_after_restart(tmp_path, monkeypatch):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )
    first_cutoffs = []
    original_record = acceptance.record_close_validation_day

    def _record_first(**kwargs):
        first_cutoffs.append(kwargs["as_of"])
        return original_record(**kwargs)

    monkeypatch.setattr(acceptance, "record_close_validation_day", _record_first)
    service = _iso_orchestrator(db, acceptance, now=now)

    first = service.run_slot(slot, now=now)
    with db.get_session() as session:
        persisted_finished_at = session.get(MonitorRunRecord, first["run_id"]).finished_at

    DatabaseManager.reset_instance()
    Config.reset_instance()
    reopened_db = DatabaseManager.get_instance()
    retry_acceptance = PaperAcceptanceService(db_manager=reopened_db)
    retry_cutoffs = []
    retry_record = retry_acceptance.record_close_validation_day

    def _record_retry(**kwargs):
        retry_cutoffs.append(kwargs["as_of"])
        return retry_record(**kwargs)

    monkeypatch.setattr(retry_acceptance, "record_close_validation_day", _record_retry)
    retry_now = persisted_finished_at + timedelta(days=1)
    restarted = _iso_orchestrator(reopened_db, retry_acceptance, now=retry_now)
    second = restarted.run_slot(slot, now=retry_now)

    assert first["status"] == "succeeded"
    assert second["status"] == "already_claimed"
    assert persisted_finished_at is not None
    assert persisted_finished_at.tzinfo is not None
    assert now != retry_now
    assert now != persisted_finished_at
    assert retry_now != persisted_finished_at
    assert first_cutoffs == [persisted_finished_at]
    assert retry_cutoffs == [persisted_finished_at]
    days = _validation_days(
        reopened_db, account_id=account_id, market="cn", session_date=slot.session_date
    )
    assert len(days) == 1
    assert second["acceptance_day"]["recorded"][0]["deduplicated"] is True
    assert len(_acceptance_audits(reopened_db)) == 1


def test_close_lane_refuses_timezone_naive_repository_finish_time(
    tmp_path, monkeypatch
):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )
    service = _iso_orchestrator(db, acceptance, now=now)
    list_recent_runs = service.repository.list_recent_runs

    def _list_with_naive_finish(*, limit=1000):
        rows = list_recent_runs(limit=limit)
        for row in rows:
            if (
                row.lane == slot.lane
                and row.market == slot.market
                and row.finished_at is not None
            ):
                row.finished_at = row.finished_at.replace(tzinfo=None)
        return rows

    monkeypatch.setattr(service.repository, "list_recent_runs", _list_with_naive_finish)

    result = service.run_slot(slot, now=now)

    assert result["status"] == "succeeded"
    assert result["acceptance_day"]["status"] == "refused"
    assert result["acceptance_day"]["refused"][0]["code"] == "monitor_run_timing_invalid"
    assert _validation_days(
        db, account_id=account_id, market="cn", session_date=slot.session_date
    ) == []
    with db.get_session() as session:
        run = session.get(MonitorRunRecord, result["run_id"])
        assert run.status == "succeeded"
        assert run.finished_at is not None
        assert run.finished_at.tzinfo is not None


def test_close_lane_refuses_to_record_while_an_earlier_due_order_is_unsettled(
    tmp_path, monkeypatch
):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )
    stale = _seed_pending_paper_order(
        db,
        account_id=account_id,
        market="cn",
        symbol="600519",
        proposal_id="stale-1",
        created_local=close_local - timedelta(days=3),
        expires_local=close_local - timedelta(days=3),
    )
    service = _iso_orchestrator(db, acceptance, now=now)

    first = service.run_slot(slot, now=now)

    assert first["status"] == "succeeded"
    assert (
        _validation_days(
            db, account_id=account_id, market="cn", session_date=slot.session_date
        )
        == []
    )
    outcome = first["acceptance_day"]
    assert outcome["status"] == "refused"
    assert [item["account_id"] for item in outcome["refused"]] == [account_id]
    assert outcome["refused"][0]["code"] == "pending_order_not_settled"
    audits = _acceptance_audits(db)
    assert len(audits) == 1
    assert "pending_order_not_settled" in audits[0].event_key

    with db.get_session() as session:
        row = session.execute(
            select(PaperOrderRecord).where(PaperOrderRecord.order_id == stale["order_id"])
        ).scalar_one()
        row.status = "expired"
        row.updated_at = row.expires_at + timedelta(minutes=1)
        session.commit()

    restarted = _iso_orchestrator(db, acceptance, now=now)
    second = restarted.run_slot(slot, now=now)

    assert second["status"] == "already_claimed"
    days = _validation_days(
        db, account_id=account_id, market="cn", session_date=slot.session_date
    )
    assert len(days) == 1
    assert days[0].integrity_status == "ok"
    assert len(_acceptance_audits(db)) == 2


def test_close_lane_does_not_use_order_state_written_after_run_finished_at(
    tmp_path, monkeypatch
):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )
    stale = _seed_pending_paper_order(
        db,
        account_id=account_id,
        market="cn",
        symbol="600519",
        proposal_id="late-settlement",
        created_local=close_local - timedelta(days=3),
        expires_local=close_local - timedelta(days=3),
    )
    service = _iso_orchestrator(db, acceptance, now=now)

    first = service.run_slot(slot, now=now)

    assert first["status"] == "succeeded"
    with db.get_session() as session:
        run = session.get(MonitorRunRecord, first["run_id"])
        assert run.finished_at is not None
        settled_after_run = _local_naive(run.finished_at) + timedelta(minutes=1)
        row = session.execute(
            select(PaperOrderRecord).where(PaperOrderRecord.order_id == stale["order_id"])
        ).scalar_one()
        row.status = "expired"
        row.updated_at = settled_after_run
        session.commit()

    second = _iso_orchestrator(db, acceptance, now=now).run_slot(slot, now=now)

    assert second["status"] == "already_claimed"
    assert (
        _validation_days(
            db, account_id=account_id, market="cn", session_date=slot.session_date
        )
        == []
    )
    assert second["acceptance_day"]["status"] == "refused"
    assert second["acceptance_day"]["refused"][0]["code"] == "pending_order_not_settled"


def test_close_acceptance_write_failure_is_audited_and_same_run_can_retry(
    tmp_path, monkeypatch
):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )
    record_close_validation_day = acceptance.record_close_validation_day
    attempts = []

    def _fail_once(**kwargs):
        if not attempts:
            attempts.append(kwargs)
            raise RuntimeError("temporary write failure")
        return record_close_validation_day(**kwargs)

    monkeypatch.setattr(acceptance, "record_close_validation_day", _fail_once)
    service = _iso_orchestrator(db, acceptance, now=now)

    first = service.run_slot(slot, now=now)

    assert first["status"] == "succeeded"
    assert first["acceptance_day"]["status"] == "failed"
    assert (
        _validation_days(
            db, account_id=account_id, market="cn", session_date=slot.session_date
        )
        == []
    )
    audits = _acceptance_audits(db)
    assert len(audits) == 1
    diagnostic = json.loads(audits[0].after_json)
    assert diagnostic["status"] == "failed"
    assert diagnostic["monitor_run_id"] == first["run_id"]
    assert diagnostic["account_id"] == account_id
    assert diagnostic["market"] == "cn"

    retry = _iso_orchestrator(db, acceptance, now=now).run_slot(slot, now=now)

    assert retry["status"] == "already_claimed"
    assert retry["acceptance_day"]["status"] == "recorded"
    assert retry["acceptance_day"]["recorded"][0]["deduplicated"] is False
    assert len(
        _validation_days(
            db, account_id=account_id, market="cn", session_date=slot.session_date
        )
    ) == 1


def test_intraday_lane_records_no_validation_day(tmp_path, monkeypatch):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )
    service = _iso_orchestrator(db, acceptance, now=now)
    intraday = MonitorSlot(
        lane="quote_10m",
        market="cn",
        target="market",
        session_date=slot.session_date,
        scheduled_slot=now - timedelta(minutes=5),
    )

    result = service.run_slot(intraday, now=now)

    assert result["status"] == "succeeded"
    assert "acceptance_day" not in result
    assert (
        _validation_days(
            db, account_id=account_id, market="cn", session_date=slot.session_date
        )
        == []
    )
    assert _acceptance_audits(db) == []


def test_failed_close_run_records_no_validation_day(tmp_path, monkeypatch):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )

    def _fail(_instrument, **_kwargs):
        raise RuntimeError("context builder failed")

    service = _iso_orchestrator(db, acceptance, now=now, context_builder=_fail)

    result = service.run_slot(slot, now=now)

    assert result["status"] == "failed"
    assert (
        _validation_days(
            db, account_id=account_id, market="cn", session_date=slot.session_date
        )
        == []
    )
    assert _acceptance_audits(db) == []


def test_close_lane_does_not_record_an_empty_successful_run(tmp_path, monkeypatch):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )
    service = _iso_orchestrator(db, acceptance, now=now)
    service.holdings_provider = lambda: []

    result = service.run_slot(slot, now=now)

    assert result["status"] == "succeeded"
    assert (
        _validation_days(
            db, account_id=account_id, market="cn", session_date=slot.session_date
        )
        == []
    )
    assert result["acceptance_day"]["status"] == "refused"
    assert result["acceptance_day"]["refused"][0]["code"] == "close_run_without_evidence"


def test_close_lane_leaves_other_markets_and_accounts_untouched(tmp_path, monkeypatch):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )
    hk_account_id = _seed_paper_account(db, market="hk", name="paper-close-hk")
    _seed_filled_paper_order(
        db,
        account_id=hk_account_id,
        market="hk",
        symbol="00700",
        proposal_id="hk-1",
        created_local=close_local - timedelta(hours=2),
        expires_local=close_local,
        close_local=close_local,
    )
    service = _iso_orchestrator(db, acceptance, now=now)

    result = service.run_slot(slot, now=now)

    assert result["status"] == "succeeded"
    cn_days = _validation_days(
        db, account_id=account_id, market="cn", session_date=slot.session_date
    )
    assert len(cn_days) == 1
    assert _validation_days(db, account_id=hk_account_id) == []
    assert [item["account_id"] for item in result["acceptance_day"]["recorded"]] == [
        account_id
    ]


def test_close_lane_records_and_audits_same_market_accounts_independently(
    tmp_path, monkeypatch
):
    db, now, slot, close_local, account_id, acceptance = _settled_close_world(
        tmp_path, monkeypatch
    )
    other_account_id = _seed_paper_account(
        db, market="cn", name="paper-close-cn-without-close-evidence"
    )

    result = _iso_orchestrator(db, acceptance, now=now).run_slot(slot, now=now)

    assert result["status"] == "succeeded"
    assert {item["account_id"] for item in result["acceptance_day"]["recorded"]} == {
        account_id
    }
    assert {item["account_id"] for item in result["acceptance_day"]["refused"]} == {
        other_account_id
    }
    assert result["acceptance_day"]["refused"][0]["code"] == "reconciliation_not_settled"
    assert len(
        _validation_days(
            db, account_id=account_id, market="cn", session_date=slot.session_date
        )
    ) == 1
    assert _validation_days(
        db, account_id=other_account_id, market="cn", session_date=slot.session_date
    ) == []

    audits = {
        payload["account_id"]: payload
        for payload in (json.loads(row.after_json) for row in _acceptance_audits(db))
    }
    assert audits[account_id]["status"] == "recorded"
    assert audits[other_account_id]["status"] == "refused"
    assert audits[other_account_id]["code"] == "reconciliation_not_settl"


def test_configured_consensus_route_pairs_supports_distinct_openai_compatible_channels():
    from types import SimpleNamespace
    from src.config import get_configured_llm_models
    from src.services.monitoring_orchestrator import _configured_consensus_route_pairs

    cfg = SimpleNamespace(
        llm_channels=[
            {
                "name": "deepseek",
                "protocol": "deepseek",
                "base_url": "https://api.deepseek.com",
                "enabled": True,
                "models": ["deepseek/deepseek-flash"],
            },
            {
                "name": "minimax",
                "protocol": "openai",
                "base_url": "https://api.minimax.cn/v1",
                "enabled": True,
                "models": ["openai/MiniMax-M4"],
            },
            {
                "name": "xiaole",
                "protocol": "openai",
                "base_url": "https://api.xiaoleai.team/v1",
                "enabled": True,
                "models": ["openai/gpt-6.2-sol", "openai/gpt-6.2-astra"],
            },
            {
                "name": "grok",
                "protocol": "openai",
                "base_url": "https://api.tokai.cc/v1",
                "enabled": True,
                "models": ["openai/grok-4.7"],
            },
        ],
        llm_model_list=[],
        litellm_model="",
        litellm_fallback_models=[],
    )

    pairs = _configured_consensus_route_pairs(cfg, get_configured_llm_models)
    assert pairs == (
        ("deepseek", "deepseek/deepseek-flash"),
        ("minimax", "openai/MiniMax-M4"),
        ("xiaole", "openai/gpt-6.2-sol"),
        ("grok", "openai/grok-4.7"),
    )


def test_configured_consensus_route_pairs_deduplicates_identical_endpoints():
    from types import SimpleNamespace
    from src.config import get_configured_llm_models
    from src.services.monitoring_orchestrator import _configured_consensus_route_pairs

    cfg = SimpleNamespace(
        llm_channels=[
            {
                "name": "deepseek",
                "protocol": "deepseek",
                "base_url": "https://api.deepseek.com",
                "enabled": True,
                "models": ["deepseek/deepseek-flash"],
            },
            {
                "name": "gw_a",
                "protocol": "openai",
                "base_url": "https://api.same-gateway.example/v1/",
                "enabled": True,
                "models": ["openai/model-a"],
            },
            {
                "name": "gw_b",
                "protocol": "openai",
                "base_url": "https://api.same-gateway.example/v1",
                "enabled": True,
                "models": ["openai/model-b"],
            },
            {
                "name": "grok",
                "protocol": "openai",
                "base_url": "https://api.tokai.cc/v1",
                "enabled": True,
                "models": ["openai/grok-4.7"],
            },
        ],
        llm_model_list=[],
        litellm_model="",
        litellm_fallback_models=[],
    )

    pairs = _configured_consensus_route_pairs(cfg, get_configured_llm_models)
    assert len(pairs) == 3
    assert [p for p, _ in pairs] == ["deepseek", "gw_a", "grok"]


def test_configured_consensus_route_pairs_legacy_fallback_without_channels():
    from types import SimpleNamespace
    from src.config import get_configured_llm_models
    from src.services.monitoring_orchestrator import _configured_consensus_route_pairs

    cfg = SimpleNamespace(
        llm_channels=[],
        llm_model_list=[
            {"model_name": "deepseek/deepseek-chat"},
            {"model_name": "deepseek/deepseek-reasoner"},
            {"model_name": "openai/gpt-4o"},
            {"model_name": "gemini/gemini-2.5-pro"},
            {"model_name": "anthropic/claude-sonnet-4-6"},
        ],
        litellm_model="",
        litellm_fallback_models=[],
    )

    pairs = _configured_consensus_route_pairs(cfg, get_configured_llm_models)
    assert pairs == (
        ("deepseek", "deepseek/deepseek-chat"),
        ("openai", "openai/gpt-4o"),
        ("gemini", "gemini/gemini-2.5-pro"),
        ("anthropic", "anthropic/claude-sonnet-4-6"),
    )


def test_call_litellm_impl_honors_explicit_model_without_fallback(monkeypatch):
    from types import SimpleNamespace
    from src.analyzer import GeminiAnalyzer

    cfg = SimpleNamespace(
        litellm_model="openai/primary-model",
        litellm_fallback_models=["openai/fallback-model"],
        llm_model_list=[
            {"model_name": "openai/primary-model", "litellm_params": {"model": "openai/primary-model"}},
            {"model_name": "openai/pinned-model", "litellm_params": {"model": "openai/pinned-model"}},
            {"model_name": "openai/fallback-model", "litellm_params": {"model": "openai/fallback-model"}},
        ],
        llm_channels=[{"name": "pinned", "models": ["openai/pinned-model"]}],
        llm_models_source="llm_channels",
        llm_temperature=0.7,
        litellm_config_path=None,
    )
    analyzer = GeminiAnalyzer.__new__(GeminiAnalyzer)
    analyzer._config = cfg
    analyzer._router = None
    analyzer._legacy_router_model_list = []
    analyzer._get_runtime_config = lambda: cfg
    analyzer._has_channel_config = lambda _c: True

    tried_models: list[str] = []

    class _FakeRouter:
        def completion(self, **kwargs):
            tried_models.append(kwargs["model"])
            raise RuntimeError("pinned provider down")

    analyzer._router = _FakeRouter()

    with pytest.raises(Exception):
        analyzer._call_litellm_impl(
            "hello",
            {"model": "openai/pinned-model", "temperature": 0, "max_output_tokens": 64},
            system_prompt="sys",
            stream=False,
        )

    assert tried_models == ["openai/pinned-model"]


if __name__ == "__main__":
    unittest.main()
