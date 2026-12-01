# -*- coding: utf-8 -*-
"""Atomic, auditable CNY budgets for paid analysis dependencies."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import re
from typing import Callable
from zoneinfo import ZoneInfo

from sqlalchemy import select

from src.config import Config, parse_cny_decimal
from src.storage import AnalysisBudgetReservationRecord, DatabaseManager


_CNY_QUANTUM = Decimal("0.0001")
_CNY_SCALE = Decimal("10000")
_BUDGET_TIMEZONE = ZoneInfo("Asia/Shanghai")
_KINDS = frozenset({"market_data", "news", "llm"})
_DATA_KINDS = ("market_data", "news")
_IDENTITY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._~-]{0,127}$")


class AnalysisBudgetError(RuntimeError):
    """Base class for fail-closed analysis budget errors."""


class BudgetExceededError(AnalysisBudgetError):
    """Raised before invocation when a reservation would exceed its cap."""


class UnknownProviderCostError(AnalysisBudgetError):
    """Raised when a non-free call has no configured conservative estimate."""


class BudgetReservationStateError(AnalysisBudgetError):
    """Raised when a terminal reservation is transitioned inconsistently."""


@dataclass(frozen=True)
class AnalysisBudgetReservation:
    id: int
    kind: str
    period_key: str
    run_key: str
    provider: str
    purpose: str
    estimated_cny: Decimal
    actual_cny: Decimal | None
    state: str
    created_at: datetime
    updated_at: datetime
    finalized_at: datetime | None
    cancelled_at: datetime | None


@dataclass(frozen=True)
class AnalysisBudgetSummary:
    budget_pool: str
    period_key: str
    cap_cny: Decimal
    reserved_cny: Decimal
    finalized_cny: Decimal
    consumed_cny: Decimal
    remaining_cny: Decimal
    over_budget_cny: Decimal


class AnalysisBudgetService:
    """Reserve cost before external calls and preserve final audit state."""

    def __init__(
        self,
        db_manager: DatabaseManager | None = None,
        *,
        config: Config | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.db = db_manager or DatabaseManager.get_instance()
        self.config = config or Config.get_instance()
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def reserve(
        self,
        *,
        kind: str,
        run_key: str,
        provider: str,
        purpose: str,
        estimated_cny: Decimal | str | int | None = None,
    ) -> AnalysisBudgetReservation:
        normalized_kind = _normalize_kind(kind)
        normalized_run_key = _normalize_run_key(run_key)
        normalized_provider = _normalize_identity(provider, field_name="provider")
        normalized_purpose = _normalize_identity(purpose, field_name="purpose")
        estimate = self._resolve_estimate(
            normalized_provider,
            normalized_purpose,
            declared=estimated_cny,
        )
        estimate_units = _to_units(estimate, field_name="estimated_cny")
        now = self._now()
        period_key = _period_key(normalized_kind, now)
        cap_units = self._cap_units(normalized_kind)
        pool_kinds = _pool_kinds(normalized_kind)

        def _reserve(session):
            existing = session.execute(
                select(AnalysisBudgetReservationRecord).where(
                    AnalysisBudgetReservationRecord.kind == normalized_kind,
                    AnalysisBudgetReservationRecord.run_key == normalized_run_key,
                    AnalysisBudgetReservationRecord.provider == normalized_provider,
                    AnalysisBudgetReservationRecord.purpose == normalized_purpose,
                )
            ).scalar_one_or_none()
            if existing is not None:
                if (
                    existing.period_key != period_key
                    or existing.estimated_cny_10000 != estimate_units
                ):
                    raise BudgetReservationStateError(
                        "budget reservation identity was reused with different admission data"
                    )
                if existing.state != "reserved":
                    raise BudgetReservationStateError(
                        "terminal budget reservation identity cannot admit another call"
                    )
                return _snapshot(existing)

            rows = session.execute(
                select(
                    AnalysisBudgetReservationRecord.state,
                    AnalysisBudgetReservationRecord.estimated_cny_10000,
                    AnalysisBudgetReservationRecord.actual_cny_10000,
                ).where(
                    AnalysisBudgetReservationRecord.period_key == period_key,
                    AnalysisBudgetReservationRecord.kind.in_(pool_kinds),
                    AnalysisBudgetReservationRecord.state.in_(("reserved", "finalized")),
                )
            ).all()
            consumed_units = sum(
                int(actual if state == "finalized" else estimated)
                for state, estimated, actual in rows
            )
            if consumed_units + estimate_units > cap_units:
                pool = _budget_pool(normalized_kind)
                raise BudgetExceededError(
                    f"{pool} budget exhausted for {period_key}; external call not admitted"
                )

            row = AnalysisBudgetReservationRecord(
                kind=normalized_kind,
                period_key=period_key,
                run_key=normalized_run_key,
                provider=normalized_provider,
                purpose=normalized_purpose,
                estimated_cny_10000=estimate_units,
                actual_cny_10000=None,
                state="reserved",
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            return _snapshot(row)

        return self.db._run_write_transaction("reserve analysis budget", _reserve)

    def finalize(
        self,
        reservation_id: int,
        *,
        actual_cny: Decimal | str | int | None = None,
    ) -> AnalysisBudgetReservation:
        normalized_id = _normalize_reservation_id(reservation_id)
        now = self._now()

        def _finalize(session):
            row = session.get(AnalysisBudgetReservationRecord, normalized_id)
            if row is None:
                raise KeyError(f"analysis budget reservation not found: {normalized_id}")
            if row.state == "finalized":
                if (
                    actual_cny is not None
                    and row.actual_cny_10000
                    != _to_units(actual_cny, field_name="actual_cny")
                ):
                    raise BudgetReservationStateError(
                        "finalized budget reservation cost is immutable"
                    )
                return _snapshot(row)
            if row.state != "reserved":
                raise BudgetReservationStateError(
                    "cancelled budget reservation cannot be finalized"
                )
            actual_units = (
                row.estimated_cny_10000
                if actual_cny is None
                else _to_units(actual_cny, field_name="actual_cny")
            )
            row.state = "finalized"
            row.actual_cny_10000 = actual_units
            row.finalized_at = now
            row.cancelled_at = None
            row.updated_at = now
            session.flush()
            return _snapshot(row)

        return self.db._run_write_transaction("finalize analysis budget", _finalize)

    def cancel(self, reservation_id: int) -> AnalysisBudgetReservation:
        normalized_id = _normalize_reservation_id(reservation_id)
        now = self._now()

        def _cancel(session):
            row = session.get(AnalysisBudgetReservationRecord, normalized_id)
            if row is None:
                raise KeyError(f"analysis budget reservation not found: {normalized_id}")
            if row.state == "cancelled":
                return _snapshot(row)
            if row.state != "reserved":
                raise BudgetReservationStateError(
                    "finalized budget reservation cannot be cancelled"
                )
            row.state = "cancelled"
            row.actual_cny_10000 = None
            row.finalized_at = None
            row.cancelled_at = now
            row.updated_at = now
            session.flush()
            return _snapshot(row)

        return self.db._run_write_transaction("cancel analysis budget", _cancel)

    def get(self, reservation_id: int) -> AnalysisBudgetReservation:
        normalized_id = _normalize_reservation_id(reservation_id)
        with self.db.get_session() as session:
            row = session.get(AnalysisBudgetReservationRecord, normalized_id)
            if row is None:
                raise KeyError(f"analysis budget reservation not found: {normalized_id}")
            return _snapshot(row)

    def summary(self, kind: str) -> AnalysisBudgetSummary:
        normalized_kind = _normalize_kind(kind)
        now = self._now()
        period_key = _period_key(normalized_kind, now)
        cap_units = self._cap_units(normalized_kind)
        with self.db.get_session() as session:
            rows = session.execute(
                select(
                    AnalysisBudgetReservationRecord.state,
                    AnalysisBudgetReservationRecord.estimated_cny_10000,
                    AnalysisBudgetReservationRecord.actual_cny_10000,
                ).where(
                    AnalysisBudgetReservationRecord.period_key == period_key,
                    AnalysisBudgetReservationRecord.kind.in_(_pool_kinds(normalized_kind)),
                    AnalysisBudgetReservationRecord.state.in_(("reserved", "finalized")),
                )
            ).all()
        reserved_units = sum(
            int(estimated) for state, estimated, _actual in rows if state == "reserved"
        )
        finalized_units = sum(
            int(actual) for state, _estimated, actual in rows if state == "finalized"
        )
        consumed_units = reserved_units + finalized_units
        return AnalysisBudgetSummary(
            budget_pool=_budget_pool(normalized_kind),
            period_key=period_key,
            cap_cny=_from_units(cap_units),
            reserved_cny=_from_units(reserved_units),
            finalized_cny=_from_units(finalized_units),
            consumed_cny=_from_units(consumed_units),
            remaining_cny=_from_units(max(cap_units - consumed_units, 0)),
            over_budget_cny=_from_units(max(consumed_units - cap_units, 0)),
        )

    def _resolve_estimate(
        self,
        provider: str,
        purpose: str,
        *,
        declared: Decimal | str | int | None,
    ) -> Decimal:
        key = f"{provider}/{purpose}"
        configured = self.config.stock_desk_provider_costs_cny.get(key)
        if configured is None:
            if declared is None:
                raise UnknownProviderCostError(
                    f"provider cost is not declared for {key}; external call not admitted"
                )
            explicit = _to_decimal(declared, field_name="estimated_cny")
            if explicit != Decimal("0.0000"):
                raise UnknownProviderCostError(
                    f"positive provider cost is not configured for {key}; external call not admitted"
                )
            return explicit

        configured_decimal = _to_decimal(configured, field_name=f"provider cost {key}")
        if declared is None:
            return configured_decimal
        explicit = _to_decimal(declared, field_name="estimated_cny")
        if explicit < configured_decimal:
            raise ValueError("estimated_cny cannot be lower than the configured conservative cost")
        return explicit

    def _cap_units(self, kind: str) -> int:
        cap = (
            self.config.stock_desk_llm_daily_budget_cny
            if kind == "llm"
            else self.config.stock_desk_data_monthly_budget_cny
        )
        return _to_units(cap, field_name=f"{_budget_pool(kind)} budget cap")

    def _now(self) -> datetime:
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("analysis budget clock must return a timezone-aware datetime")
        return value.astimezone(timezone.utc)


def _snapshot(row: AnalysisBudgetReservationRecord) -> AnalysisBudgetReservation:
    return AnalysisBudgetReservation(
        id=int(row.id),
        kind=str(row.kind),
        period_key=str(row.period_key),
        run_key=str(row.run_key),
        provider=str(row.provider),
        purpose=str(row.purpose),
        estimated_cny=_from_units(row.estimated_cny_10000),
        actual_cny=(
            None if row.actual_cny_10000 is None else _from_units(row.actual_cny_10000)
        ),
        state=str(row.state),
        created_at=row.created_at,
        updated_at=row.updated_at,
        finalized_at=row.finalized_at,
        cancelled_at=row.cancelled_at,
    )


def _to_decimal(value: Decimal | str | int, *, field_name: str) -> Decimal:
    return parse_cny_decimal(value, "0", field_name=field_name)


def _to_units(value: Decimal | str | int, *, field_name: str) -> int:
    amount = _to_decimal(value, field_name=field_name)
    return int(amount * _CNY_SCALE)


def _from_units(value: int) -> Decimal:
    return (Decimal(int(value)) / _CNY_SCALE).quantize(_CNY_QUANTUM)


def _normalize_kind(value: str) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in _KINDS:
        raise ValueError("budget kind must be market_data, news, or llm")
    return normalized


def _normalize_run_key(value: str) -> str:
    normalized = str(value or "").strip()
    if not normalized or len(normalized) > 255 or any(ord(char) < 32 for char in normalized):
        raise ValueError("run_key must be a non-empty printable value up to 255 characters")
    return normalized


def _normalize_identity(value: str, *, field_name: str) -> str:
    normalized = str(value or "").strip().lower()
    if not _IDENTITY_PATTERN.fullmatch(normalized):
        raise ValueError(f"{field_name} has an invalid identifier")
    return normalized


def _normalize_reservation_id(value: int) -> int:
    if isinstance(value, bool):
        raise ValueError("reservation_id must be a positive integer")
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("reservation_id must be a positive integer") from exc
    if normalized <= 0:
        raise ValueError("reservation_id must be a positive integer")
    return normalized


def _period_key(kind: str, now_utc: datetime) -> str:
    local = now_utc.astimezone(_BUDGET_TIMEZONE)
    return local.strftime("%Y-%m-%d" if kind == "llm" else "%Y-%m")


def _pool_kinds(kind: str) -> tuple[str, ...]:
    return ("llm",) if kind == "llm" else _DATA_KINDS


def _budget_pool(kind: str) -> str:
    return "llm_daily" if kind == "llm" else "data_monthly"
