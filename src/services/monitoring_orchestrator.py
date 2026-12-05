# -*- coding: utf-8 -*-
"""Cheap, restart-safe monitoring lanes for the Stock Desk workflow."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import math
import re
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence
from urllib.parse import urlsplit

from sqlalchemy import select

from src.repositories.monitoring_repo import MonitoringRepository
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.analysis_budget_service import (
    AnalysisBudgetError,
    AnalysisBudgetService,
    BudgetExceededError,
    UnknownProviderCostError,
)
from src.services.market_monitor_schedule import MarketMonitorSchedule, MonitorSlot
from src.services.trading_context_service import TradingContextService
from src.storage import (
    MonitorRunRecord,
    OrderIntentRecord,
    PaperAccountLinkRecord,
    PaperOrderRecord,
    PaperQuoteEventRecord,
    PortfolioAccount,
    TradeProposalRecord,
    TradingAuditRecord,
)
from src.trading.contracts import PAPER_QUOTE_MAX_AGE_SECONDS
from src.trading.market_replay import MarketReplay


_SUPPORTED_MARKETS = frozenset({"cn", "hk"})
_EVENT_REASONS = frozenset({"material_news", "signal_transition", "critical_portfolio_risk"})
_SYMBOL_PATTERN = re.compile(r"^[A-Z0-9._-]{1,32}$")
_PAPER_TZ = timezone(timedelta(hours=8))


def _positive_price(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        price = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def _as_utc(value: datetime, *, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class InstrumentRef:
    """Canonical monitored A/H-share identity."""

    market: str
    symbol: str
    source: str

    def __post_init__(self) -> None:
        market = str(self.market or "").strip().lower()
        symbol = str(self.symbol or "").strip().upper()
        source = str(self.source or "").strip().lower()
        if market not in _SUPPORTED_MARKETS:
            raise ValueError(f"unsupported Stock Desk market: {market}")
        if not _SYMBOL_PATTERN.fullmatch(symbol):
            raise ValueError(f"invalid Stock Desk symbol: {symbol!r}")
        if source not in {"holding", "watchlist"}:
            raise ValueError("instrument source must be holding or watchlist")
        object.__setattr__(self, "market", market)
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "source", source)

    @property
    def identity(self) -> str:
        return f"{self.market}:{self.symbol}"


@dataclass(frozen=True)
class MonitoringFetchResult:
    """Normalized result from one budget-admitted quote or news provider call."""

    provider_id: str
    payload: Mapping[str, Any]
    fetched_at: datetime
    source_timestamp: datetime
    actual_cny: Decimal | str | int | None = None
    source_timestamp_verified: bool = True

    def __post_init__(self) -> None:
        provider_id = str(self.provider_id or "").strip().lower()
        if not provider_id:
            raise ValueError("monitoring provider_id is required")
        if not isinstance(self.payload, Mapping):
            raise ValueError("monitoring provider payload must be an object")
        object.__setattr__(self, "provider_id", provider_id)
        object.__setattr__(self, "payload", dict(self.payload))
        object.__setattr__(self, "fetched_at", _as_utc(self.fetched_at, field_name="fetched_at"))
        object.__setattr__(
            self,
            "source_timestamp",
            _as_utc(self.source_timestamp, field_name="source_timestamp"),
        )


@dataclass(frozen=True)
class AnalysisDirective:
    """Explicit deterministic request for analysis after a cheap evaluation."""

    reason: str
    event_key: str | None = None

    def __post_init__(self) -> None:
        reason = str(self.reason or "").strip().lower()
        event_key = str(self.event_key or "").strip() or None
        if not reason:
            raise ValueError("analysis directive reason is required")
        if reason in _EVENT_REASONS and event_key is None:
            raise ValueError(f"{reason} analysis requires a unique event_key")
        if len(event_key or "") > 256:
            raise ValueError("analysis event_key must be at most 256 characters")
        object.__setattr__(self, "reason", reason)
        object.__setattr__(self, "event_key", event_key)


class MonitoringProvider(Protocol):
    provider_id: str
    purpose: str

    def fetch(self, instrument: InstrumentRef, *, now: datetime) -> MonitoringFetchResult:
        ...


def resolve_monitored_instruments(
    *,
    holdings: Iterable[InstrumentRef | Sequence[str]],
    watchlist: Iterable[InstrumentRef | Sequence[str] | str],
    max_instruments: int = 20,
) -> tuple[InstrumentRef, ...]:
    """Return holdings first, then watchlist-only instruments, with stable de-duplication."""

    if int(max_instruments) != 20:
        raise ValueError("Stock Desk V1 requires STOCK_DESK_MAX_INSTRUMENTS=20")
    output: list[InstrumentRef] = []
    seen: set[tuple[str, str]] = set()
    for raw in holdings:
        item = _coerce_instrument(raw, source="holding")
        key = (item.market, item.symbol)
        if key not in seen:
            seen.add(key)
            output.append(item)
    for raw in watchlist:
        item = _coerce_instrument(raw, source="watchlist")
        key = (item.market, item.symbol)
        if key not in seen:
            seen.add(key)
            output.append(item)
    if len(output) > 20:
        raise ValueError(
            f"Stock Desk monitors at most STOCK_DESK_MAX_INSTRUMENTS=20; configured {len(output)}"
        )
    return tuple(output)


class MonitoringOrchestrator:
    """Claim due slots and execute quote, news, and close analysis boundaries."""

    def __init__(
        self,
        *,
        repository: MonitoringRepository,
        budget_service: AnalysisBudgetService,
        holdings_provider: Callable[[], Iterable[InstrumentRef | Sequence[str]]],
        watchlist_provider: Callable[[], Iterable[InstrumentRef | Sequence[str] | str]],
        context_builder: Callable[..., Any],
        evidence_service: Any,
        alert_evaluator: Callable[[InstrumentRef, MonitoringFetchResult], AnalysisDirective | Mapping[str, Any] | None],
        consensus_service: Any,
        consensus_request_factory: Callable[..., Any],
        quote_provider: MonitoringProvider | None = None,
        news_provider: MonitoringProvider | None = None,
        schedule: MarketMonitorSchedule | None = None,
        clock: Callable[[], datetime] | None = None,
        llm_symbol_cooldown_minutes: int = 120,
        max_instruments: int = 20,
        acceptance_service: Any | None = None,
    ) -> None:
        if int(llm_symbol_cooldown_minutes) != 120:
            raise ValueError("Stock Desk V1 requires STOCK_DESK_LLM_SYMBOL_COOLDOWN_MINUTES=120")
        if int(max_instruments) != 20:
            raise ValueError("Stock Desk V1 requires STOCK_DESK_MAX_INSTRUMENTS=20")
        self.repository = repository
        self.budget_service = budget_service
        self.holdings_provider = holdings_provider
        self.watchlist_provider = watchlist_provider
        self.context_builder = context_builder
        self.evidence_service = evidence_service
        self.alert_evaluator = alert_evaluator
        self.consensus_service = consensus_service
        self.consensus_request_factory = consensus_request_factory
        self.quote_provider = quote_provider
        self.news_provider = news_provider
        self.schedule = schedule or MarketMonitorSchedule()
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.cooldown = timedelta(minutes=120)
        self.max_instruments = 20
        self.acceptance_service = acceptance_service

    def instruments(self) -> tuple[InstrumentRef, ...]:
        return resolve_monitored_instruments(
            holdings=self.holdings_provider(),
            watchlist=self.watchlist_provider(),
            max_instruments=self.max_instruments,
        )

    def run_due(self, *, now: datetime | None = None) -> tuple[dict[str, Any], ...]:
        """Run only the latest catch-up slot for each lane and market."""

        run_at = _as_utc(now or self._clock(), field_name="now")
        results: list[dict[str, Any]] = []
        for market in ("cn", "hk"):
            for slot in self.schedule.due_slots(market=market, now=run_at, target="market"):
                results.append(self.run_slot(slot, now=run_at))
        return tuple(results)

    def run_slot(self, slot: MonitorSlot, *, now: datetime | None = None) -> dict[str, Any]:
        """Claim and execute one stable market lane slot."""

        run_at = _as_utc(now or self._clock(), field_name="now")
        claimed = self.repository.claim_slot(slot, now=run_at)
        if claimed is None:
            result: dict[str, Any] = {"status": "already_claimed", "lane": slot.lane, "market": slot.market}
            run = self._find_recent_run(slot)
            if run is not None and run.status == "succeeded" and slot.lane == "close_deep":
                result["run_id"] = int(run.id)
                result["acceptance_day"] = self._record_acceptance_day(
                    slot=slot,
                    run=run,
                    as_of=getattr(run, "finished_at", None) or run_at,
                )
            return result

        diagnostics: dict[str, Any] = {
            "lane": slot.lane,
            "market": slot.market,
            "scheduled_slot": slot.scheduled_slot.isoformat(),
            "instruments": [],
        }
        failed = 0
        succeeded = 0
        budget_skipped = 0
        try:
            instruments = tuple(item for item in self.instruments() if item.market == slot.market)
            for instrument in instruments:
                try:
                    item = self._run_instrument(slot, claimed.id, instrument, run_at)
                    diagnostics["instruments"].append(item)
                    if item.get("status") == "budget_exhausted":
                        budget_skipped += 1
                    else:
                        succeeded += 1
                except Exception as exc:  # noqa: BLE001 - isolate symbols within one market lane.
                    failed += 1
                    diagnostics["instruments"].append({
                        "subject": instrument.identity,
                        "status": "failed",
                        "error": _safe_error(exc),
                    })
            diagnostics["counts"] = {
                "total": len(instruments),
                "succeeded": succeeded,
                "failed": failed,
                "budget_skipped": budget_skipped,
            }
            if failed:
                status = "failed"
                diagnostics["error_code"] = "instrument_work_failed"
            elif budget_skipped and not succeeded:
                status = "skipped"
                diagnostics["error_code"] = "budget_exhausted"
            else:
                status = "succeeded"
            if slot.lane == "close_deep" and self.acceptance_service is not None:
                self._settle_paper_close(slot, run_at, diagnostics)
        except Exception as exc:  # noqa: BLE001 - preserve the claimed slot audit record.
            status = "failed"
            diagnostics.update({"error_code": "orchestration_failed", "error": _safe_error(exc)})

        self.repository.finish_run(claimed.id, status=status, diagnostics=diagnostics)
        result = {"status": status, "run_id": claimed.id, "diagnostics": diagnostics}
        if status == "succeeded" and slot.lane == "close_deep" and self.acceptance_service is not None:
            run = self._find_recent_run(slot)
            if run is not None:
                if not diagnostics["instruments"]:
                    acceptance_outcome = {
                        "status": "refused",
                        "recorded": [],
                        "refused": [{
                            "account_id": None,
                            "market": slot.market,
                            "code": "close_run_without_evidence",
                        }],
                    }
                else:
                    acceptance_outcome = self._record_acceptance_day(
                        slot=slot,
                        run=run,
                        as_of=getattr(run, "finished_at", None) or run_at,
                    )
                result["acceptance_day"] = acceptance_outcome
                diagnostics["acceptance_day"] = acceptance_outcome
        return result

    def _find_recent_run(self, slot: MonitorSlot) -> Any | None:
        scheduled_slot = _as_utc(slot.scheduled_slot, field_name="scheduled_slot")
        for row in self.repository.list_recent_runs(limit=1000):
            if (
                getattr(row, "lane", None) == slot.lane
                and getattr(row, "market", None) == slot.market
                and getattr(row, "target", None) == slot.target
                and getattr(row, "scheduled_slot", None) == scheduled_slot
            ):
                return row
        return None

    def _paper_accounts(self, market):
        with self.repository.db.get_session() as session:
            return list(session.scalars(select(PortfolioAccount.id).join(
                PaperAccountLinkRecord, PaperAccountLinkRecord.paper_account_id == PortfolioAccount.id,
            ).where(PortfolioAccount.broker == "paper", PortfolioAccount.is_active.is_(True),
                    PortfolioAccount.market == market)))

    def _settle_paper_close(self, slot, now, diagnostics):
        account_ids = self._paper_accounts(slot.market)
        if not account_ids:
            return
        official = self.schedule.calendar_adapter.session_for_date(slot.market, slot.session_date)
        if (official is None or now < official.closes_at
                or slot.scheduled_slot != official.closes_at + timedelta(minutes=20)):
            return
        replay = MarketReplay(self.repository.db, clock=lambda: max(now, self._clock()))
        context = TradingContextService(self.repository.db)
        settlement = diagnostics["paper_settlement"] = {}
        for account_id in account_ids:
            try:
                replay.run_pending(account_id, expires_by=official.closes_at)
                settlement_at = max(now, self._clock())
                if settlement_at.astimezone(_PAPER_TZ).date() != slot.session_date:
                    settlement[str(account_id)] = "late_close_run"
                    continue
                settlement[str(account_id)] = context.reconcile_paper_ledger(
                    account_id=account_id, as_of=settlement_at, closed_session=True,
                )
            except Exception as exc:
                settlement[str(account_id)] = "settlement_failed"
                diagnostics.setdefault("paper_settlement_errors", {})[str(account_id)] = _safe_error(exc)

    def _record_acceptance_day(
        self,
        *,
        slot: MonitorSlot,
        run: Any,
        as_of: datetime,
    ) -> dict[str, Any]:
        db = getattr(self.acceptance_service, "db", None)
        if db is None:
            return {"status": "failed", "recorded": [], "refused": [], "error_code": "acceptance_db_unavailable"}

        persisted_finished_at = getattr(run, "finished_at", None)
        if not isinstance(persisted_finished_at, datetime) or persisted_finished_at.tzinfo is None:
            return {
                "status": "refused",
                "recorded": [],
                "refused": [{
                    "account_id": None,
                    "market": slot.market,
                    "code": "monitor_run_timing_invalid",
                }],
            }
        persisted_finished_at = _as_utc(persisted_finished_at, field_name="monitor_run.finished_at")
        as_of = persisted_finished_at

        close_local = (
            slot.scheduled_slot.astimezone(timezone(timedelta(hours=8)))
            - timedelta(minutes=20)
        ).replace(tzinfo=None)
        finish_local = (
            persisted_finished_at.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
        )

        recorded: list[dict[str, Any]] = []
        refused: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        with db.get_session() as session:
            accounts = (
                session.execute(
                    select(PortfolioAccount).where(
                        PortfolioAccount.broker == "paper",
                        PortfolioAccount.is_active.is_(True),
                        PortfolioAccount.market == slot.market,
                    )
                )
                .scalars()
                .all()
            )
            if not accounts:
                item = {
                    "account_id": None,
                    "market": slot.market,
                    "code": "close_run_without_evidence",
                }
                session.commit()
                return {
                    "status": "refused",
                    "recorded": [],
                    "refused": [item],
                }

            for account in accounts:
                account_id = int(account.id)
                pending = self._pending_due_orders(
                    session=session,
                    account_id=account_id,
                    close_local=close_local,
                    finish_local=finish_local,
                )
                if pending:
                    item = {
                        "account_id": account_id,
                        "market": slot.market,
                        "code": "pending_order_not_settled",
                        "order_ids": pending,
                    }
                    refused.append(item)
                    self._audit_acceptance_day(
                        session=session,
                        account_id=account_id,
                        market=slot.market,
                        session_date=slot.session_date,
                        monitor_run_id=int(run.id),
                        outcome=item,
                        status="refused",
                    )
                    continue

                try:
                    result = self.acceptance_service.record_close_validation_day(
                        account_id=account_id,
                        market=slot.market,
                        session_date=slot.session_date,
                        monitor_run_id=int(run.id),
                        as_of=as_of,
                    )
                    if getattr(result, "integrity_status", "ok") != "ok":
                        item = {
                            "account_id": account_id,
                            "market": slot.market,
                            "code": "settlement_evidence_incomplete",
                            "integrity_status": getattr(result, "integrity_status", "unknown"),
                        }
                        refused.append(item)
                        self._audit_acceptance_day(
                            session=session,
                            account_id=account_id,
                            market=slot.market,
                            session_date=slot.session_date,
                            monitor_run_id=int(run.id),
                            outcome=item,
                            status="refused",
                        )
                        continue
                    recorded.append({
                        "account_id": account_id,
                        "market": slot.market,
                        "deduplicated": bool(getattr(result, "deduplicated", False)),
                        "validation_day_id": int(getattr(result, "id")),
                    })
                except Exception as exc:
                    item = {
                        "account_id": account_id,
                        "market": slot.market,
                        "code": getattr(exc, "code", "acceptance_write_failed"),
                    }
                    if hasattr(exc, "code"):
                        refused.append(item)
                    else:
                        failed.append(item)
                        self._audit_acceptance_day(
                            session=session,
                            account_id=account_id,
                            market=slot.market,
                            session_date=slot.session_date,
                            monitor_run_id=int(run.id),
                            outcome=item,
                            status="failed",
                        )
            session.commit()

        if failed:
            return {"status": "failed", "recorded": recorded, "refused": refused, "failed": failed}
        if refused and not recorded:
            return {"status": "refused", "recorded": [], "refused": refused}
        if refused:
            return {"status": "partial", "recorded": recorded, "refused": refused}
        if recorded:
            return {"status": "recorded", "recorded": recorded, "refused": []}
        return {"status": "recorded", "recorded": [], "refused": []}

    @staticmethod
    def _pending_due_orders(
        *,
        session,
        account_id: int,
        close_local: datetime,
        finish_local: datetime | None,
    ) -> list[str]:
        rows = (
            session.execute(
                select(PaperOrderRecord)
                .join(
                    OrderIntentRecord,
                    PaperOrderRecord.intent_id == OrderIntentRecord.intent_id,
                )
                .join(
                    TradeProposalRecord,
                    OrderIntentRecord.proposal_id == TradeProposalRecord.proposal_id,
                )
                .where(
                    TradeProposalRecord.account_id == account_id,
                    PaperOrderRecord.expires_at <= close_local,
                )
            )
            .scalars()
            .all()
        )
        terminal = {"filled", "expired", "cancelled", "rejected", "failed"}
        pending: list[str] = []
        for order in rows:
            status = str(order.status or "").strip().lower()
            updated_local = (
                order.updated_at.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
                if getattr(order.updated_at, "tzinfo", None) is not None
                else order.updated_at
            )
            if status not in terminal:
                pending.append(str(order.order_id))
            elif (
                finish_local is not None
                and updated_local is not None
                and updated_local > finish_local
            ):
                pending.append(str(order.order_id))
        return sorted(set(pending))

    @staticmethod
    def _audit_acceptance_day(
        *,
        session,
        account_id: int,
        market: str,
        session_date,
        monitor_run_id: int,
        outcome: Mapping[str, Any],
        status: str,
    ) -> None:
        digest = hashlib.sha256(
            json.dumps(
                outcome,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()[:24]
        attempt_stamp = datetime.now(timezone.utc).strftime("%H%M%S%f")
        code = str(outcome.get("code") or status)
        event_key = (
            f"acceptance-day:{monitor_run_id}:{account_id}:{market}:"
            f"{session_date.isoformat()}:{status}:{code}:{digest}:{attempt_stamp}"
        )
        row = TradingAuditRecord(
            event_key=event_key,
            actor="system",
            entity=f"paper-account:{account_id}",
            action="acceptance_day",
            after_json=json.dumps(
                {
                    "status": status,
                    "account_id": account_id,
                    "market": market,
                    "session_date": session_date.isoformat(),
                    "monitor_run_id": monitor_run_id,
                    **dict(outcome),
                },
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ),
            created_at=datetime.now(timezone.utc),
        )
        session.add(row)
        session.flush()

    def _run_instrument(
        self,
        slot: MonitorSlot,
        monitor_run_id: int,
        instrument: InstrumentRef,
        now: datetime,
    ) -> dict[str, Any]:
        if slot.lane == "quote_10m":
            return self._run_quote(slot, monitor_run_id, instrument, now)
        if slot.lane == "news_30m":
            return self._run_news(slot, monitor_run_id, instrument, now)
        if slot.lane == "close_deep":
            return self._run_close(slot, monitor_run_id, instrument, now)
        raise ValueError(f"unsupported monitoring lane: {slot.lane}")

    def _run_quote(self, slot, monitor_run_id, instrument, now) -> dict[str, Any]:
        if self.quote_provider is None:
            return {"subject": instrument.identity, "status": "provider_unconfigured"}
        result = self._fetch_with_budget(
            self.quote_provider,
            instrument,
            run_key=f"monitor:{monitor_run_id}:{instrument.identity}:quote",
            kind="market_data",
            now=now,
        )
        if result is None:
            return {"subject": instrument.identity, "status": "budget_exhausted"}
        available_at = self._persist_paper_quote(slot, instrument, result, now=now)
        if available_at is not None:
            context = TradingContextService(self.repository.db)
            for account_id in self._paper_accounts(instrument.market):
                context.reconcile_paper_ledger(
                    account_id=account_id, as_of=available_at, closed_session=False,
                )
            MarketReplay(self.repository.db, clock=self._clock).run_quote(
                market=instrument.market, symbol=instrument.symbol, available_at=available_at,
            )
        directive = _coerce_directive(self.alert_evaluator(instrument, result))
        item = self._evidence_item(
            slot=slot,
            monitor_run_id=monitor_run_id,
            instrument=instrument,
            now=now,
            mode="light",
            quote=result,
        )
        if directive is not None:
            item["analysis"] = self._request_analysis(
                instrument=instrument,
                frozen=item.pop("_frozen"),
                mode="event" if directive.event_key else "light",
                directive=directive,
                now=now,
            )
        else:
            item.pop("_frozen", None)
        return item

    def _persist_paper_quote(self, slot, instrument, result, *, now):
        if (not result.source_timestamp_verified or result.source_timestamp > result.fetched_at
                or result.payload.get("is_stale") is True):
            return
        bid = _positive_price(result.payload.get("bid"))
        ask = _positive_price(result.payload.get("ask"))
        if bid is None or ask is None or bid > ask:
            return
        limit_down = _positive_price(result.payload.get("limit_down"))
        limit_up = _positive_price(result.payload.get("limit_up"))
        if instrument.market == "cn" and (
            limit_down is None or limit_up is None
            or not (limit_down < limit_up and limit_down <= bid <= ask <= limit_up)
        ):
            return
        official = self.schedule.calendar_adapter.session_for_date(slot.market, slot.session_date)
        if official is None or not (official.opens_at <= result.source_timestamp < official.closes_at):
            return None
        event_at = result.source_timestamp.astimezone(_PAPER_TZ).replace(tzinfo=None)
        content = [instrument.identity, result.provider_id, event_at.isoformat(),
                   bid, ask, limit_down, limit_up]
        event_id = "monitor:" + hashlib.sha256(json.dumps(content).encode("utf-8")).hexdigest()
        with PortfolioRepository(self.repository.db).portfolio_write_session() as session:
            available_at = max(now, result.fetched_at, self._clock())
            if (available_at >= official.closes_at
                    or (available_at - result.source_timestamp).total_seconds() > PAPER_QUOTE_MAX_AGE_SECONDS):
                return None
            if (official.break_starts_at is not None and official.break_ends_at is not None
                    and result.source_timestamp < official.break_ends_at
                    and available_at >= official.break_starts_at):
                return None
            existing = session.scalar(select(PaperQuoteEventRecord.id).where(
                PaperQuoteEventRecord.event_id == event_id,
            ))
            if existing is None:
                session.add(PaperQuoteEventRecord(
                    event_id=event_id, market=instrument.market, symbol=instrument.symbol,
                    source=result.provider_id, event_at=event_at,
                    available_at=available_at.astimezone(_PAPER_TZ).replace(tzinfo=None),
                    bid=bid, ask=ask, limit_down=limit_down, limit_up=limit_up, quality="good",
                ))
        return available_at

    def _run_news(self, slot, monitor_run_id, instrument, now) -> dict[str, Any]:
        if self.news_provider is None:
            return {"subject": instrument.identity, "status": "provider_unconfigured"}
        result = self._fetch_with_budget(
            self.news_provider,
            instrument,
            run_key=f"monitor:{monitor_run_id}:{instrument.identity}:news",
            kind="news",
            now=now,
        )
        if result is None:
            return {"subject": instrument.identity, "status": "budget_exhausted"}
        event_keys = _material_news_event_keys(result.payload)
        item = self._evidence_item(
            slot=slot,
            monitor_run_id=monitor_run_id,
            instrument=instrument,
            now=now,
            mode="event",
            news=result,
        )
        analyses = []
        frozen = item.pop("_frozen")
        for event_key in event_keys:
            analyses.append(self._request_analysis(
                instrument=instrument,
                frozen=frozen,
                mode="event",
                directive=AnalysisDirective(reason="material_news", event_key=event_key),
                now=now,
            ))
        item["analyses"] = analyses
        return item

    def _run_close(self, slot, monitor_run_id, instrument, now) -> dict[str, Any]:
        item = self._evidence_item(
            slot=slot,
            monitor_run_id=monitor_run_id,
            instrument=instrument,
            now=now,
            mode="close_deep",
        )
        item["analysis"] = self._request_analysis(
            instrument=instrument,
            frozen=item.pop("_frozen"),
            mode="close_deep",
            directive=AnalysisDirective(
                reason="close_deep",
                event_key=f"close:{instrument.identity}:{slot.session_date.isoformat()}",
            ),
            now=now,
        )
        return item

    def _fetch_with_budget(self, provider, instrument, *, run_key, kind, now):
        try:
            reservation = self.budget_service.reserve(
                kind=kind,
                run_key=run_key,
                provider=str(provider.provider_id),
                purpose=str(provider.purpose),
                estimated_cny=getattr(provider, "estimated_cny", None),
            )
        except BudgetExceededError:
            return None
        except UnknownProviderCostError:
            raise RuntimeError("monitoring provider cost is not configured") from None
        except AnalysisBudgetError as exc:
            raise RuntimeError("monitoring budget reservation failed") from exc

        try:
            result = provider.fetch(instrument, now=now)
            if not isinstance(result, MonitoringFetchResult):
                raise TypeError("monitoring provider must return MonitoringFetchResult")
        except Exception:
            # The external call started, so retain the conservative reserved cost.
            self.budget_service.finalize(reservation.id)
            raise
        self.budget_service.finalize(reservation.id, actual_cny=result.actual_cny)
        return result

    def _evidence_item(
        self,
        *,
        slot,
        monitor_run_id,
        instrument,
        now,
        mode,
        quote=None,
        news=None,
    ) -> dict[str, Any]:
        fetch = quote or news
        fingerprint = _fetch_fingerprint(fetch) if fetch is not None else None
        fetch_kind = "quote" if quote is not None else "news" if news is not None else "close"
        prior = self._prior_subject_state(instrument.identity, fetch_kind=fetch_kind)
        pack = self.context_builder(
            instrument,
            mode=mode,
            now=now,
            quote=quote,
            news=news,
            slot=slot,
        )
        if fingerprint is not None and prior.get("fetch_fingerprint") == fingerprint:
            frozen = SimpleNamespace(
                record_id=prior.get("evidence_pack_id"),
                sha256=prior.get("evidence_pack_hash"),
                pack=pack,
            )
            evidence_changed = False
        else:
            frozen = self.evidence_service.freeze(pack, monitor_run_id=monitor_run_id)
            evidence_changed = True
        return {
            "subject": instrument.identity,
            "status": "succeeded",
            "provider": fetch.provider_id if fetch is not None else None,
            "fetch_kind": fetch_kind,
            "source_timestamp": fetch.source_timestamp.isoformat() if fetch is not None else None,
            "fetch_fingerprint": fingerprint,
            "evidence_changed": evidence_changed,
            "evidence_pack_id": getattr(frozen, "record_id", None),
            "evidence_pack_hash": getattr(frozen, "sha256", None),
            "_frozen": frozen,
        }

    def _request_analysis(self, *, instrument, frozen, mode, directive, now) -> dict[str, Any]:
        prior = self._prior_subject_state(instrument.identity)
        event_key = directive.event_key
        if event_key and event_key in prior["event_keys"]:
            return {"status": "suppressed", "reason": "duplicate_event", "event_key": event_key}
        last_at = prior.get("last_analysis_at")
        if event_key is None and last_at is not None and now - last_at < self.cooldown:
            return {"status": "suppressed", "reason": "symbol_cooldown"}
        if not getattr(frozen, "sha256", None):
            raise RuntimeError("analysis evidence hash is unavailable")
        request = self.consensus_request_factory(
            instrument,
            frozen,
            mode=mode,
            event_key=event_key,
            reason=directive.reason,
        )
        result = self.consensus_service.run(request)
        status = str(getattr(result, "status", "unknown"))
        completed = status in {"complete", "blocked"}
        return {
            "status": status,
            "run_id": getattr(result, "run_id", None),
            "event_key": event_key,
            "reason": directive.reason,
            "analysis_succeeded_at": now.isoformat() if completed else None,
        }

    def _prior_subject_state(
        self,
        subject: str,
        *,
        fetch_kind: str | None = None,
    ) -> dict[str, Any]:
        state: dict[str, Any] = {
            "event_keys": set(),
            "last_analysis_at": None,
            "fetch_fingerprint": None,
            "evidence_pack_id": None,
            "evidence_pack_hash": None,
        }
        for row in self.repository.list_recent_runs(limit=1000):
            try:
                diagnostics = json.loads(row.diagnostics_json or "{}")
            except (TypeError, json.JSONDecodeError):
                continue
            for item in diagnostics.get("instruments", []):
                if not isinstance(item, Mapping) or item.get("subject") != subject:
                    continue
                if (
                    state["fetch_fingerprint"] is None
                    and item.get("fetch_fingerprint")
                    and (fetch_kind is None or item.get("fetch_kind") == fetch_kind)
                ):
                    state["fetch_fingerprint"] = item["fetch_fingerprint"]
                    state["evidence_pack_id"] = item.get("evidence_pack_id")
                    state["evidence_pack_hash"] = item.get("evidence_pack_hash")
                analysis_items = [item.get("analysis")]
                analysis_items.extend(item.get("analyses") or [])
                for analysis in analysis_items:
                    if not isinstance(analysis, Mapping):
                        continue
                    event_key = analysis.get("event_key")
                    if event_key and analysis.get("status") not in {"suppressed", "unknown"}:
                        state["event_keys"].add(str(event_key))
                    timestamp = analysis.get("analysis_succeeded_at")
                    if timestamp and state["last_analysis_at"] is None:
                        try:
                            state["last_analysis_at"] = _as_utc(
                                datetime.fromisoformat(str(timestamp)),
                                field_name="analysis_succeeded_at",
                            )
                        except (TypeError, ValueError):
                            pass
        return state


def _coerce_instrument(raw: InstrumentRef | Sequence[str] | str, *, source: str) -> InstrumentRef:
    if isinstance(raw, InstrumentRef):
        return InstrumentRef(raw.market, raw.symbol, source)
    if isinstance(raw, str):
        value = raw.strip().upper()
        if value.startswith("HK"):
            return InstrumentRef("hk", value[2:], source)
        if value.endswith(".HK"):
            return InstrumentRef("hk", value[:-3], source)
        if value.startswith(("SH", "SZ", "BJ")) and len(value) == 8 and value[2:].isdigit():
            return InstrumentRef("cn", value[2:], source)
        if value.endswith((".SH", ".SZ", ".BJ")) and len(value) == 9 and value[:6].isdigit():
            return InstrumentRef("cn", value[:6], source)
        if value.isdigit() and len(value) in {5, 6}:
            return InstrumentRef("hk" if len(value) == 5 else "cn", value, source)
        raise ValueError(f"Stock Desk V1 watchlist accepts only A/H-share symbols: {raw!r}")
    values = tuple(raw)
    if len(values) < 2:
        raise ValueError("instrument tuple requires market and symbol")
    return InstrumentRef(str(values[0]), str(values[1]), source)


def _coerce_directive(value: AnalysisDirective | Mapping[str, Any] | None) -> AnalysisDirective | None:
    if value is None:
        return None
    if isinstance(value, AnalysisDirective):
        return value
    if isinstance(value, Mapping):
        return AnalysisDirective(reason=str(value.get("reason") or ""), event_key=value.get("event_key"))
    raise TypeError("alert evaluator must return AnalysisDirective, mapping, or None")


def _material_news_event_keys(payload: Mapping[str, Any]) -> tuple[str, ...]:
    values = payload.get("material_event_keys") or ()
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
        raise ValueError("material_event_keys must be an array")
    output = []
    for value in values:
        key = str(value or "").strip()
        if key and key not in output:
            output.append(key)
    return tuple(output)


def _fetch_fingerprint(result: MonitoringFetchResult) -> str:
    payload = {
        "provider_id": result.provider_id,
        "payload": result.payload,
        "source_timestamp": result.source_timestamp.isoformat(),
    }
    try:
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
            default=str,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("monitoring fetch result must contain finite JSON") from exc
    return hashlib.sha256(encoded).hexdigest()


def _safe_error(exc: Exception) -> str:
    return (str(exc) or exc.__class__.__name__)[:500]


class _RuntimeQuoteProvider:
    """Use the free Tencent quote route without entering a dynamic paid fallback."""

    provider_id = "akshare_tencent"
    purpose = "quote"
    estimated_cny = Decimal("0")

    def __init__(self) -> None:
        from data_provider.akshare_fetcher import AkshareFetcher

        self._fetcher = AkshareFetcher()
        self.latest: dict[str, MonitoringFetchResult] = {}

    def fetch(self, instrument: InstrumentRef, *, now: datetime) -> MonitoringFetchResult:
        quote = self._fetcher.get_tencent_order_book(instrument.symbol, market=instrument.market)
        if quote is None:
            raise RuntimeError(f"no realtime quote returned for {instrument.identity}")
        payload = quote.to_dict() if hasattr(quote, "to_dict") else dict(vars(quote))
        payload.setdefault("market", instrument.market)
        payload.setdefault("currency", "CNY" if instrument.market == "cn" else "HKD")
        fetched_at = _parse_provider_timestamp(payload.get("fetched_at"), fallback=now)
        source_timestamp = _parse_provider_timestamp(payload.get("provider_timestamp"), fallback=None)
        result = MonitoringFetchResult(
            provider_id=str(payload.get("source") or self.provider_id),
            payload=payload,
            fetched_at=fetched_at,
            source_timestamp=source_timestamp or fetched_at,
            actual_cny=Decimal("0"),
            source_timestamp_verified=source_timestamp is not None,
        )
        self.latest[instrument.identity] = result
        return result


class _RuntimeNewsProvider:
    """Use the existing search service behind one conservatively priced call."""

    provider_id = "search_service"
    purpose = "news"

    _MATERIAL_TERMS = (
        "业绩预告",
        "立案调查",
        "重大资产重组",
        "停牌",
        "退市",
        "破产",
        "profit warning",
        "regulatory investigation",
        "acquisition",
        "suspension",
        "delisting",
        "bankruptcy",
    )

    def __init__(self) -> None:
        from src.search_service import get_search_service

        self._service = get_search_service()
        self.latest: dict[str, MonitoringFetchResult] = {}

    def fetch(self, instrument: InstrumentRef, *, now: datetime) -> MonitoringFetchResult:
        response = self._service.search_stock_news(
            instrument.symbol,
            instrument.symbol,
            max_results=5,
        )
        if not response.success:
            raise RuntimeError(response.error_message or "news search failed")
        items = [
            {
                "title": item.title,
                "snippet": item.snippet,
                "url": item.url,
                "source": item.source,
                "published_date": item.published_date,
                "relevance_score": item.relevance_score,
            }
            for item in response.results
        ]
        event_keys = []
        for item in items:
            text = f"{item['title']} {item['snippet']}".casefold()
            if any(term.casefold() in text for term in self._MATERIAL_TERMS):
                identity = "|".join(
                    str(item.get(key) or "")
                    for key in ("title", "url", "published_date")
                )
                event_keys.append(f"news:{hashlib.sha256(identity.encode('utf-8')).hexdigest()}")
        result = MonitoringFetchResult(
            provider_id=str(response.provider or self.provider_id).strip().lower(),
            payload={
                "items": items,
                "material_event_keys": event_keys,
                "query": response.query,
            },
            fetched_at=now,
            source_timestamp=now,
            actual_cny=None,
        )
        self.latest[instrument.identity] = result
        return result


def create_runtime_monitoring_orchestrator(
    config_provider: Callable[[], Any],
) -> MonitoringOrchestrator:
    """Create the default local runtime adapters when Stock Desk is enabled."""

    from src.analyzer import GeminiAnalyzer
    from src.config import get_configured_llm_models
    from src.repositories.portfolio_repo import PortfolioRepository
    from src.services.analysis_context_builder import (
        AnalysisContextBuilder,
        PipelineAnalysisArtifacts,
    )
    from src.services.paper_acceptance_service import PaperAcceptanceService
    from src.services.consensus_contracts import ConsensusRequest
    from src.services.consensus_service import ConsensusService
    from src.services.evidence_pack_service import EvidencePackService
    from src.services.model_opinion_service import OpinionProviderBinding
    from src.storage import get_db

    config = config_provider()
    route_pairs = _configured_consensus_route_pairs(config, get_configured_llm_models)
    if len(route_pairs) < 4:
        raise ValueError(
            "Stock Desk monitoring requires four distinct configured LLM providers/channels "
            "(three opinions and one judge)"
        )
    analyzer = GeminiAnalyzer(config=config)
    backend = analyzer._get_generation_backend()  # Reuse the established runtime backend.
    if str(getattr(backend, "backend_id", "")) != "litellm":
        raise ValueError("Stock Desk multi-provider monitoring requires the LiteLLM backend")
    if len({provider_id for provider_id, _route in route_pairs}) != 4:
        raise ValueError("Stock Desk monitoring LLM route identities must be distinct")
    bindings = {
        provider_id: OpinionProviderBinding(
            provider_id=provider_id,
            model=route,
            backend=backend,
        )
        for provider_id, route in route_pairs
    }
    evidence_service = EvidencePackService()
    budget_service = AnalysisBudgetService(config=config)
    consensus_service = ConsensusService(
        provider_bindings=bindings,
        evidence_service=evidence_service,
        budget_service=budget_service,
    )
    quote_provider = _RuntimeQuoteProvider()
    news_provider = _RuntimeNewsProvider()
    portfolio_repository = PortfolioRepository()
    analysis_db = get_db()

    def context_builder(instrument: InstrumentRef, **kwargs: Any):
        quote_result = kwargs.get("quote") or quote_provider.latest.get(instrument.identity)
        quote_payload = quote_result.payload if quote_result is not None else None
        news_result = kwargs.get("news") or news_provider.latest.get(instrument.identity)
        news_payload = news_result.payload if news_result is not None else None
        metadata = {
            "monitor_lane": kwargs["slot"].lane,
            "monitor_scheduled_slot": kwargs["slot"].scheduled_slot.isoformat(),
        }
        if quote_result is not None:
            metadata.update({
                "quote_provider_timestamp": quote_result.source_timestamp.isoformat(),
                "quote_fetched_at": quote_result.fetched_at.isoformat(),
            })
        base_context = analysis_db.get_analysis_context(instrument.symbol) or {
            "data_missing": True,
            "today": {},
            "yesterday": {},
        }
        return AnalysisContextBuilder.build(PipelineAnalysisArtifacts(
            code=instrument.symbol,
            stock_name=str((quote_payload or {}).get("name") or instrument.symbol),
            market=instrument.market,
            phase=None,
            base_context=base_context,
            enhanced_context={},
            realtime_quote=quote_payload,
            trend_result=None,
            chip_data=None,
            fundamental_context=None,
            news_context=(
                json.dumps(news_payload, ensure_ascii=False, sort_keys=True)
                if news_payload is not None
                else None
            ),
            news_result_count=len((news_payload or {}).get("items") or []),
            metadata=metadata,
        ))

    opinion_ids = tuple(provider_id for provider_id, _route in route_pairs[:3])
    judge_id = route_pairs[3][0]

    def request_factory(instrument, frozen, *, mode, event_key, reason):
        del reason
        return ConsensusRequest(
            evidence_pack_hash=frozen.sha256,
            subject_market=instrument.market,
            subject_symbol=instrument.symbol,
            analysis_mode=mode,
            provider_ids=opinion_ids,
            judge_provider_id=judge_id,
            trigger_event_key=event_key,
        )

    return MonitoringOrchestrator(
        repository=MonitoringRepository(),
        budget_service=budget_service,
        holdings_provider=portfolio_repository.list_cached_position_identities,
        watchlist_provider=lambda: tuple(config_provider().stock_list),
        quote_provider=quote_provider,
        news_provider=news_provider,
        context_builder=context_builder,
        evidence_service=evidence_service,
        alert_evaluator=lambda _instrument, _quote: None,
        consensus_service=consensus_service,
        consensus_request_factory=request_factory,
        llm_symbol_cooldown_minutes=config.stock_desk_llm_symbol_cooldown_minutes,
        max_instruments=config.stock_desk_max_instruments,
        acceptance_service=PaperAcceptanceService(),
    )


def _configured_consensus_routes(config: Any, route_reader: Callable[[Any], list[str]]) -> tuple[str, ...]:
    candidates = [
        *route_reader(getattr(config, "llm_model_list", []) or []),
        getattr(config, "litellm_model", ""),
        *(getattr(config, "litellm_fallback_models", []) or []),
    ]
    output = []
    for candidate in candidates:
        route = str(candidate or "").strip()
        if route and route not in output:
            output.append(route)
    return tuple(output)


def _configured_consensus_route_pairs(
    config: Any,
    route_reader: Callable[[Any], list[str]],
) -> tuple[tuple[str, str], ...]:
    """Select up to four distinct (provider_id, route) pairs for strict 3+1 consensus.

    When ``LLM_CHANNELS`` is configured, each enabled channel is identified by its
    normalized channel name AND normalized API endpoint so multiple OpenAI-compatible
    providers (e.g., MiniMax, custom OpenAI gateways, Grok) are supported without
    allowing duplicate endpoints to masquerade as independent providers.
    """

    channels = getattr(config, "llm_channels", None) or []
    if channels:
        selected: list[tuple[str, str]] = []
        seen_providers: set[str] = set()
        seen_endpoints: set[str] = set()
        seen_routes: set[str] = set()
        for channel in channels:
            if not isinstance(channel, Mapping) or channel.get("enabled", True) is False:
                continue
            models = [str(m or "").strip() for m in (channel.get("models") or ()) if str(m or "").strip()]
            if not models:
                continue
            route = models[0]
            raw_name = str(channel.get("name") or "").strip()
            provider_id = (
                _normalize_provider_identity(raw_name)
                if raw_name
                else _provider_id_for_route(route)
            )
            endpoint_id = _normalize_endpoint_identity(
                str(channel.get("protocol") or ""),
                str(channel.get("base_url") or ""),
            )
            if (
                provider_id in seen_providers
                or endpoint_id in seen_endpoints
                or route in seen_routes
            ):
                continue
            seen_providers.add(provider_id)
            seen_endpoints.add(endpoint_id)
            seen_routes.add(route)
            selected.append((provider_id, route))
            if len(selected) == 4:
                break
        return tuple(selected)

    routes = _configured_consensus_routes(config, route_reader)
    selected_legacy: list[tuple[str, str]] = []
    seen_legacy_providers: set[str] = set()
    for route in routes:
        provider_id = _provider_id_for_route(route)
        if provider_id in seen_legacy_providers:
            continue
        seen_legacy_providers.add(provider_id)
        selected_legacy.append((provider_id, route))
        if len(selected_legacy) == 4:
            break
    return tuple(selected_legacy)


def _normalize_endpoint_identity(protocol: str, base_url: str) -> str:
    raw_url = str(base_url or "").strip()
    if raw_url:
        parsed = urlsplit(raw_url)
        scheme = (parsed.scheme or "https").lower()
        netloc = parsed.netloc.lower()
        path = parsed.path.rstrip("/")
        if netloc:
            return f"{scheme}://{netloc}{path}"
        return raw_url.rstrip("/").lower()
    return f"protocol:{str(protocol or 'unknown').strip().lower()}"


def _normalize_provider_identity(identity: str) -> str:
    normalized = re.sub(r"[^a-z0-9._~-]+", "~", str(identity or "").strip().lower()).strip("~")
    if not normalized:
        raise ValueError("Stock Desk monitoring LLM route is invalid")
    if not normalized[0].isalnum():
        normalized = f"route~{normalized.lstrip('._~-')}"
    if len(normalized) > 128:
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
        normalized = f"{normalized[:111]}~{digest}"
    return normalized


def _provider_id_for_route(route: str) -> str:
    route_text = route.strip().lower()
    legacy_match = re.fullmatch(r"__legacy_([a-z0-9._~-]+)__", route_text)
    identity = legacy_match.group(1) if legacy_match else route_text.split("/", 1)[0]
    return _normalize_provider_identity(identity)


def _parse_provider_timestamp(value: Any, *, fallback: datetime | None) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif value:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            parsed = fallback
    else:
        parsed = fallback
    if parsed is None:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
