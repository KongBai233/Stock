"""Paper trading 30-session acceptance window persistence and canonical reporting.

Precondition layer for Task 7:
- Persists per-(account, market, official session) validation day records bound
  exclusively to official exchange sessions (XSHG/XHKG) that have ended and to
  succeeded ``close_deep`` monitoring runs.
- Evaluates DB-backed operational integrity checks without accepting caller
  boolean overrides for risk gates, reconciliations, or drills.
- Persists immutable, canonically hashed acceptance reports that default to
  fail-closed whenever any operational rule or drill evidence is missing.
- The SHA-256 ``report_hash`` is a deterministic canonical integrity checksum,
  NOT a cryptographic signature.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.repositories.portfolio_repo import PortfolioRepository
from src.services.market_monitor_schedule import (
    CalendarAdapter,
    ExchangeCalendarAdapter,
    MarketSession,
    _CLOSE_DELAY,
)
from src.storage import (
    DatabaseManager,
    MonitorRunRecord,
    OrderIntentRecord,
    PaperAcceptanceReportRecord,
    PaperFillRecord,
    PaperOrderRecord,
    PaperValidationDayRecord,
    PortfolioAccount,
    PortfolioReconciliationSnapshot,
    PortfolioTrade,
    TradeProposalRecord,
    TradingAuditRecord,
)

REQUIRED_QUALIFYING_SESSIONS = 30
SUPPORTED_ACCEPTANCE_MARKETS = ("cn", "hk")
_MARKET_EXCHANGE = {"cn": "XSHG", "hk": "XHKG"}
_MARKET_CURRENCY = {"cn": "CNY", "hk": "HKD"}
CLOSE_LANE = "close_deep"
CLOSE_SLOT_DELAY = _CLOSE_DELAY
REPORT_SCHEMA_VERSION = "paper_acceptance_report.v1"
REPORT_INTEGRITY_KIND = "deterministic_canonical_checksum_not_signature"
_TZ_ASIA_UTC8 = timezone(timedelta(hours=8))
_KILL_SWITCH_REASON_TO_SCOPE = {
    "GLOBAL_KILL_SWITCH_ACTIVE": "global",
    "ACCOUNT_KILL_SWITCH_ACTIVE": "account",
}


class PaperAcceptanceError(Exception):
    """Base error for paper acceptance persistence and verification."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class InvalidAcceptanceSessionError(PaperAcceptanceError):
    """Raised when a daily validation record cannot be bound to a closed official session."""


@dataclass(frozen=True)
class ValidationDayResult:
    """Persisted result of recording or deduplicating one official validation day."""

    id: int
    account_id: int
    market: str
    exchange: str
    session_date: date
    session_closes_at: datetime
    monitor_run_id: int
    reconciliation_snapshot_id: int | None
    ledger_reconciliation_status: str
    integrity_status: str
    metrics: dict[str, Any]
    deduplicated: bool


@dataclass(frozen=True)
class _ValidationDayAttempt:
    result: ValidationDayResult | None
    refusal_code: str | None = None
    refusal_message: str | None = None


@dataclass(frozen=True)
class AcceptanceReportResult:
    """Canonical immutable acceptance report returned by PaperAcceptanceService."""

    id: int | None
    account_id: int
    as_of: datetime
    window_start: date | None
    window_end: date | None
    represented_markets: tuple[str, ...]
    qualifying_counts: dict[str, int]
    rule_results: dict[str, dict[str, Any]]
    metrics: dict[str, Any]
    passed: bool
    report_hash: str
    integrity_kind: str
    canonical_payload_json: str
    created_at: datetime | None
    reused_existing: bool


def _as_utc(value: Any, *, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise InvalidAcceptanceSessionError(
            "invalid_timestamp", f"{field_name} must be a timezone-aware datetime"
        )
    return value.astimezone(timezone.utc)


def _to_local_naive(value_utc: datetime) -> datetime:
    return value_utc.astimezone(_TZ_ASIA_UTC8).replace(tzinfo=None)


def _canonical_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _sha256_text(text_value: str) -> str:
    return hashlib.sha256(text_value.encode("utf-8")).hexdigest()


def _is_hex_sha256(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(ch in "0123456789abcdef" for ch in value.lower())


def _safe_json_loads(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _round6(value: float) -> float:
    return round(float(value), 6)


class PaperAcceptanceService:
    """Measure a 30-session paper acceptance window from persisted evidence only."""

    def __init__(
        self,
        db_manager: DatabaseManager | None = None,
        *,
        calendar_adapter: CalendarAdapter | None = None,
    ) -> None:
        self.db = db_manager or DatabaseManager.get_instance()
        self.repo = PortfolioRepository(self.db)
        self._calendar_adapter = calendar_adapter
        self._calendar_init_error: str | None = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def record_validation_day(
        self,
        *,
        account_id: int,
        market: str,
        session_date: date,
        monitor_run_id: int,
        as_of: datetime,
    ) -> ValidationDayResult:
        attempt = self._record_validation_day(
            account_id=account_id,
            market=market,
            session_date=session_date,
            monitor_run_id=monitor_run_id,
            as_of=as_of,
            require_settlement=False,
        )
        if attempt.result is None:
            raise InvalidAcceptanceSessionError(
                attempt.refusal_code or "acceptance_day_refused",
                attempt.refusal_message or "validation day was refused",
            )
        return attempt.result

    def record_close_validation_day(
        self,
        *,
        account_id: int,
        market: str,
        session_date: date,
        monitor_run_id: int,
        as_of: datetime,
    ) -> ValidationDayResult:
        attempt = self._record_validation_day(
            account_id=account_id,
            market=market,
            session_date=session_date,
            monitor_run_id=monitor_run_id,
            as_of=as_of,
            require_settlement=True,
        )
        if attempt.result is None:
            raise InvalidAcceptanceSessionError(
                attempt.refusal_code or "acceptance_day_refused",
                attempt.refusal_message or "validation day was refused",
            )
        return attempt.result

    def record_market_validation_days(
        self,
        *,
        market: str,
        session_date: date,
        monitor_run_id: int,
        as_of: datetime,
    ) -> dict[str, Any]:
        normalized_market = self._normalize_supported_market(market)
        with self.db.get_session() as session:
            account_ids = [
                int(account.id)
                for account in session.execute(
                    select(PortfolioAccount).where(
                        PortfolioAccount.broker == "paper",
                        PortfolioAccount.is_active.is_(True),
                    )
                ).scalars()
                if str(account.market or "").strip().lower() == normalized_market
            ]

        outcome: dict[str, Any] = {
            "status": "no_eligible_accounts",
            "recorded": [],
            "refused": [],
            "failed": [],
        }
        for account_id in account_ids:
            try:
                row = self.record_close_validation_day(
                    account_id=account_id,
                    market=normalized_market,
                    session_date=session_date,
                    monitor_run_id=monitor_run_id,
                    as_of=as_of,
                )
            except InvalidAcceptanceSessionError as exc:
                diagnostic = {
                    "status": "refused",
                    "code": exc.code,
                    "monitor_run_id": monitor_run_id,
                    "account_id": account_id,
                    "market": normalized_market,
                    "session_date": session_date.isoformat(),
                }
                persisted = self._persist_acceptance_day_diagnostic(
                    diagnostic, as_of=as_of
                )
                diagnostic["diagnostic_persisted"] = persisted
                outcome["refused"].append(diagnostic)
            except Exception as exc:  # noqa: BLE001 - report the write failure and allow safe retry.
                diagnostic = {
                    "status": "failed",
                    "code": "acceptance_write_failed",
                    "error_type": type(exc).__name__,
                    "monitor_run_id": monitor_run_id,
                    "account_id": account_id,
                    "market": normalized_market,
                    "session_date": session_date.isoformat(),
                }
                persisted = self._persist_acceptance_day_diagnostic(
                    diagnostic, as_of=as_of
                )
                diagnostic["diagnostic_persisted"] = persisted
                outcome["failed"].append(diagnostic)
            else:
                outcome["recorded"].append(
                    {
                        "id": row.id,
                        "account_id": row.account_id,
                        "market": row.market,
                        "session_date": row.session_date.isoformat(),
                        "deduplicated": row.deduplicated,
                    }
                )

        if outcome["failed"]:
            outcome["status"] = "failed"
        elif outcome["refused"]:
            outcome["status"] = "refused"
        elif outcome["recorded"]:
            outcome["status"] = "recorded"
        return outcome

    def _record_validation_day(
        self,
        *,
        account_id: int,
        market: str,
        session_date: date,
        monitor_run_id: int,
        as_of: datetime,
        require_settlement: bool,
    ) -> _ValidationDayAttempt:
        """Persist or idempotently refresh one official closed validation day.

        Only sessions confirmed by the official exchange calendar (XSHG/XHKG)
        that have already closed by ``as_of`` and are bound to a persisted,
        succeeded ``close_deep`` monitor run for the exact session slot are
        accepted. No caller boolean overrides are accepted.
        """
        as_of_utc = _as_utc(as_of, field_name="as_of")
        normalized_market = self._normalize_supported_market(market)
        official_session, exchange = self._resolve_official_session(normalized_market, session_date)
        if as_of_utc < official_session.closes_at:
            raise InvalidAcceptanceSessionError(
                "session_not_closed",
                f"{normalized_market} session {session_date.isoformat()} closes at "
                f"{official_session.closes_at.isoformat()} UTC; cannot record before close",
            )

        as_of_local = _to_local_naive(as_of_utc)
        now_utc = datetime.now(timezone.utc)

        with self.repo.portfolio_write_session() as session:
            account = self._require_active_paper_account(session, account_id)
            if str(account.market or "").strip().lower() != normalized_market:
                raise InvalidAcceptanceSessionError(
                    "paper_account_market_mismatch",
                    f"account {account_id} market does not match {normalized_market!r}",
                )
            run = self._validate_close_monitor_run(
                session,
                monitor_run_id=monitor_run_id,
                market=normalized_market,
                official_session=official_session,
                as_of_utc=as_of_utc,
            )
            if require_settlement:
                # Callers may retry later, but the original run defines what was visible.
                as_of_local = _to_local_naive(run.finished_at)

            recon_snapshot, recon_status = self._latest_reconciliation_for_day(
                session,
                account_id=account_id,
                as_of_local=as_of_local,
            )
            if require_settlement:
                refusal = self._close_settlement_refusal(
                    session,
                    account_id=account_id,
                    market=normalized_market,
                    official_session=official_session,
                    run=run,
                    reconciliation_snapshot=recon_snapshot,
                    reconciliation_status=recon_status,
                    as_of_local=as_of_local,
                )
                if refusal is not None:
                    code, message = refusal
                    self._write_acceptance_day_audit(
                        session,
                        account_id=account_id,
                        market=normalized_market,
                        session_date=session_date,
                        monitor_run_id=monitor_run_id,
                        status="refused",
                        code=code,
                        as_of_local=as_of_local,
                    )
                    return _ValidationDayAttempt(
                        result=None,
                        refusal_code=code,
                        refusal_message=message,
                    )
            day_integrity, day_metrics = self._compute_day_integrity_and_metrics(
                session,
                account_id=account_id,
                market=normalized_market,
                session_date=session_date,
                as_of_local=as_of_local,
                recon_status=recon_status,
            )
            if recon_status != "matched" or day_integrity != "ok":
                raise InvalidAcceptanceSessionError(
                    "settlement_evidence_incomplete",
                    f"{normalized_market} session {session_date.isoformat()} is not fully settled "
                    f"(reconciliation={recon_status}, integrity={day_integrity})",
                )
            if require_settlement and day_integrity != "ok":
                code = "settlement_evidence_not_verified"
                message = f"close settlement integrity is {day_integrity!r}"
                self._write_acceptance_day_audit(
                    session,
                    account_id=account_id,
                    market=normalized_market,
                    session_date=session_date,
                    monitor_run_id=monitor_run_id,
                    status="refused",
                    code=code,
                    as_of_local=as_of_local,
                )
                return _ValidationDayAttempt(
                    result=None,
                    refusal_code=code,
                    refusal_message=message,
                )
            metrics_json = _canonical_json(day_metrics)

            existing = session.execute(
                select(PaperValidationDayRecord).where(
                    PaperValidationDayRecord.account_id == account_id,
                    PaperValidationDayRecord.market == normalized_market,
                    PaperValidationDayRecord.session_date == session_date,
                )
            ).scalar_one_or_none()

            if existing is not None:
                existing.exchange = exchange
                existing.session_closes_at = official_session.closes_at
                existing.monitor_run_id = run.id
                existing.reconciliation_snapshot_id = recon_snapshot.id if recon_snapshot else None
                existing.ledger_reconciliation_status = recon_status
                existing.integrity_status = day_integrity
                existing.metrics_json = metrics_json
                existing.updated_at = now_utc
                session.flush()
                row = existing
                deduplicated = True
            else:
                row = PaperValidationDayRecord(
                    account_id=account_id,
                    market=normalized_market,
                    session_date=session_date,
                    exchange=exchange,
                    session_closes_at=official_session.closes_at,
                    monitor_run_id=run.id,
                    reconciliation_snapshot_id=recon_snapshot.id if recon_snapshot else None,
                    ledger_reconciliation_status=recon_status,
                    integrity_status=day_integrity,
                    metrics_json=metrics_json,
                    created_at=now_utc,
                    updated_at=now_utc,
                )
                session.add(row)
                session.flush()
                deduplicated = False

            if require_settlement:
                self._write_acceptance_day_audit(
                    session,
                    account_id=account_id,
                    market=normalized_market,
                    session_date=session_date,
                    monitor_run_id=monitor_run_id,
                    status="recorded",
                    code="recorded",
                    as_of_local=as_of_local,
                    details={"deduplicated": deduplicated},
                )
            return _ValidationDayAttempt(
                result=ValidationDayResult(
                    id=int(row.id),
                    account_id=int(row.account_id),
                    market=row.market,
                    exchange=row.exchange,
                    session_date=row.session_date,
                    session_closes_at=row.session_closes_at,
                    monitor_run_id=int(row.monitor_run_id),
                    reconciliation_snapshot_id=(
                        int(row.reconciliation_snapshot_id)
                        if row.reconciliation_snapshot_id is not None
                        else None
                    ),
                    ledger_reconciliation_status=row.ledger_reconciliation_status,
                    integrity_status=row.integrity_status,
                    metrics=day_metrics,
                    deduplicated=deduplicated,
                )
            )

    def build_report(
        self,
        account_id: int,
        as_of: datetime,
        *,
        window_start: date | None = None,
        persist: bool = True,
    ) -> AcceptanceReportResult:
        """Build (and optionally persist) an immutable canonical acceptance report.

        All rules are evaluated strictly from persisted database records and the
        official exchange calendar. Reports default to fail-closed whenever any
        evidence is missing or unverified.
        """
        as_of_utc = _as_utc(as_of, field_name="as_of")
        if window_start is not None and (
            not isinstance(window_start, date) or isinstance(window_start, datetime)
        ):
            raise InvalidAcceptanceSessionError(
                "invalid_session_date", "window_start must be a date"
            )
        as_of_local = _to_local_naive(as_of_utc)
        window_start_local = (
            datetime(window_start.year, window_start.month, window_start.day, 0, 0, 0)
            if window_start is not None
            else None
        )

        with self.db.get_session() as session:
            account = self._require_active_paper_account(session, account_id)
            snapshot = self._load_account_evidence(
                session,
                account=account,
                as_of_utc=as_of_utc,
                as_of_local=as_of_local,
                window_start=window_start,
                window_start_local=window_start_local,
            )

            sessions_rule, qualifying_counts, represented_markets, effective_window_start, effective_window_end = (
                self._evaluate_qualifying_sessions(
                    session,
                    account=account,
                    snapshot=snapshot,
                    as_of_utc=as_of_utc,
                )
            )
            risk_hash_rule = self._evaluate_risk_decision_hashes(snapshot)
            identity_rule = self._evaluate_unique_identities(snapshot)
            ledger_rule = self._evaluate_order_fill_ledger_reconciliation(account_id, snapshot)
            recon_rule = self._evaluate_zero_blocking_reconciliations(snapshot)
            drill_window_start_local = window_start_local
            if drill_window_start_local is None and effective_window_start is not None:
                drill_window_start_local = datetime(
                    effective_window_start.year,
                    effective_window_start.month,
                    effective_window_start.day,
                    0,
                    0,
                    0,
                )
            kill_switch_rule = self._evaluate_kill_switch_drill(
                account_id, snapshot, window_start_local=drill_window_start_local
            )
            rejection_expiry_rule = self._evaluate_paper_rejection_or_expiry_drill(
                snapshot, as_of_local=as_of_local, window_start_local=drill_window_start_local
            )
            # Persisted evidence contracts for these three gates are wired in the next stage;
            # they MUST remain fail-closed here and never accept caller booleans.
            restart_rule = {
                "passed": False,
                "status": "missing_evidence",
                "reason": "persisted restart/idempotency drill evidence contract is not wired yet",
                "details": {"missing_contract": "restart_idempotency_drill"},
            }
            disconnect_rule = {
                "passed": False,
                "status": "missing_evidence",
                "reason": "persisted data-disconnect fail-closed drill evidence contract is not wired yet",
                "details": {"missing_contract": "data_disconnect_fail_closed_drill"},
            }
            regression_rule = {
                "passed": False,
                "status": "missing_evidence",
                "reason": "persisted risk-gate regression evidence contract is not wired yet",
                "details": {"missing_contract": "risk_gate_regression_passing"},
            }

            rule_results: dict[str, dict[str, Any]] = {
                "qualifying_sessions_per_market": sessions_rule,
                "valid_risk_decision_hashes": risk_hash_rule,
                "unique_identities": identity_rule,
                "order_fill_ledger_reconciliation": ledger_rule,
                "zero_blocking_reconciliations": recon_rule,
                "kill_switch_rejection_drill": kill_switch_rule,
                "paper_rejection_or_expiry_drill": rejection_expiry_rule,
                "restart_idempotency_drill": restart_rule,
                "data_disconnect_fail_closed_drill": disconnect_rule,
                "risk_gate_regression_passing": regression_rule,
            }
            passed = all(bool(item["passed"]) for item in rule_results.values())
            metrics = self._compute_informational_metrics(snapshot)

        canonical_payload = {
            "schema_version": REPORT_SCHEMA_VERSION,
            "integrity_kind": REPORT_INTEGRITY_KIND,
            "account_id": int(account_id),
            "as_of": as_of_utc.isoformat(),
            "window_start": effective_window_start.isoformat() if effective_window_start else None,
            "window_end": effective_window_end.isoformat() if effective_window_end else None,
            "represented_markets": list(represented_markets),
            "required_sessions_per_market": REQUIRED_QUALIFYING_SESSIONS,
            "qualifying_counts": qualifying_counts,
            "rule_results": rule_results,
            "metrics": metrics,
            "passed": passed,
        }
        canonical_payload_json = _canonical_json(canonical_payload)
        report_hash = _sha256_text(canonical_payload_json)

        if not persist:
            return AcceptanceReportResult(
                id=None,
                account_id=int(account_id),
                as_of=as_of_utc,
                window_start=effective_window_start,
                window_end=effective_window_end,
                represented_markets=represented_markets,
                qualifying_counts=qualifying_counts,
                rule_results=rule_results,
                metrics=metrics,
                passed=passed,
                report_hash=report_hash,
                integrity_kind=REPORT_INTEGRITY_KIND,
                canonical_payload_json=canonical_payload_json,
                created_at=None,
                reused_existing=False,
            )

        now_utc = datetime.now(timezone.utc)
        with self.repo.portfolio_write_session() as session:
            existing = session.execute(
                select(PaperAcceptanceReportRecord).where(
                    PaperAcceptanceReportRecord.report_hash == report_hash
                )
            ).scalar_one_or_none()
            if existing is not None:
                if (
                    int(existing.account_id) != int(account_id)
                    or existing.canonical_payload_json != canonical_payload_json
                    or bool(existing.passed) != passed
                    or existing.window_start != effective_window_start
                    or existing.window_end != effective_window_end
                ):
                    raise PaperAcceptanceError(
                        "report_integrity_conflict",
                        "persisted acceptance report conflicts with recomputed canonical payload",
                    )
                return AcceptanceReportResult(
                    id=int(existing.id),
                    account_id=int(existing.account_id),
                    as_of=existing.as_of,
                    window_start=existing.window_start,
                    window_end=existing.window_end,
                    represented_markets=represented_markets,
                    qualifying_counts=qualifying_counts,
                    rule_results=rule_results,
                    metrics=metrics,
                    passed=bool(existing.passed),
                    report_hash=existing.report_hash,
                    integrity_kind=REPORT_INTEGRITY_KIND,
                    canonical_payload_json=existing.canonical_payload_json,
                    created_at=existing.created_at,
                    reused_existing=True,
                )

            row = PaperAcceptanceReportRecord(
                account_id=int(account_id),
                as_of=as_of_utc,
                window_start=effective_window_start,
                window_end=effective_window_end,
                qualifying_counts_json=_canonical_json(qualifying_counts),
                rule_results_json=_canonical_json(rule_results),
                metrics_json=_canonical_json(metrics),
                passed=passed,
                report_hash=report_hash,
                canonical_payload_json=canonical_payload_json,
                created_at=now_utc,
            )
            session.add(row)
            try:
                session.flush()
            except IntegrityError as exc:
                raise PaperAcceptanceError(
                    "report_persistence_failed",
                    "failed to persist immutable acceptance report",
                ) from exc

            return AcceptanceReportResult(
                id=int(row.id),
                account_id=int(row.account_id),
                as_of=row.as_of,
                window_start=row.window_start,
                window_end=row.window_end,
                represented_markets=represented_markets,
                qualifying_counts=qualifying_counts,
                rule_results=rule_results,
                metrics=metrics,
                passed=bool(row.passed),
                report_hash=row.report_hash,
                integrity_kind=REPORT_INTEGRITY_KIND,
                canonical_payload_json=row.canonical_payload_json,
                created_at=row.created_at,
                reused_existing=False,
            )

    def verify_report(
        self,
        *,
        report_id: int | None = None,
        report_hash: str | None = None,
    ) -> dict[str, Any]:
        """Verify stored report integrity against its canonical SHA-256 checksum.

        This verifies tamper-evidence of the persisted canonical payload against
        ``report_hash`` and mirrored columns; it is a deterministic checksum
        verification, not a cryptographic signature check.
        """
        if (report_id is None) == (report_hash is None):
            raise ValueError("pass exactly one of report_id or report_hash")

        with self.db.get_session() as session:
            if report_id is not None:
                row = session.get(PaperAcceptanceReportRecord, report_id)
            else:
                row = session.execute(
                    select(PaperAcceptanceReportRecord).where(
                        PaperAcceptanceReportRecord.report_hash == report_hash
                    )
                ).scalar_one_or_none()

            if row is None:
                return {
                    "valid": False,
                    "reason": "report_not_found",
                    "integrity_kind": REPORT_INTEGRITY_KIND,
                    "report_id": report_id,
                    "report_hash": report_hash,
                    "account_id": None,
                    "passed": False,
                }

            payload, reason = self._verify_report_payload(row)
            return {
                "valid": payload is not None,
                "reason": reason,
                "integrity_kind": REPORT_INTEGRITY_KIND,
                "report_id": int(row.id),
                "report_hash": row.report_hash,
                "account_id": int(row.account_id),
                "passed": payload is not None and bool(row.passed),
            }

    def get_report(self, account_id: int, *, report_id: int | None = None) -> dict[str, Any]:
        """Return a verified report for one account, defaulting to its latest report."""
        query = select(PaperAcceptanceReportRecord).where(
            PaperAcceptanceReportRecord.account_id == account_id
        )
        if report_id is not None:
            query = query.where(PaperAcceptanceReportRecord.id == report_id)
        query = query.order_by(
            PaperAcceptanceReportRecord.created_at.desc(), PaperAcceptanceReportRecord.id.desc()
        ).limit(1)
        with self.db.get_session() as session:
            row = session.execute(query).scalar_one_or_none()
            if row is None:
                raise PaperAcceptanceError("report_not_found", "No acceptance report for this paper account")
            payload, reason = self._verify_report_payload(row)
            if payload is None:
                raise PaperAcceptanceError("report_integrity_conflict", reason)
            return {**payload, "id": row.id, "report_hash": row.report_hash, "created_at": row.created_at}

    @staticmethod
    def _verify_report_payload(row: PaperAcceptanceReportRecord) -> tuple[dict[str, Any] | None, str]:
        parsed = _safe_json_loads(row.canonical_payload_json)
        if not isinstance(parsed, dict):
            return None, "canonical_payload_malformed"
        if _sha256_text(row.canonical_payload_json or "") != row.report_hash:
            return None, "report_hash_mismatch"

        window_start = row.window_start.isoformat() if row.window_start is not None else None
        window_end = row.window_end.isoformat() if row.window_end is not None else None
        columns_consistent = (
            parsed.get("account_id") == int(row.account_id)
            and parsed.get("passed") is bool(row.passed)
            and parsed.get("as_of") == row.as_of.isoformat()
            and parsed.get("window_start") == window_start
            and parsed.get("window_end") == window_end
            and _canonical_json(parsed.get("qualifying_counts", {})) == row.qualifying_counts_json
            and _canonical_json(parsed.get("rule_results", {})) == row.rule_results_json
            and _canonical_json(parsed.get("metrics", {})) == row.metrics_json
        )
        if not columns_consistent:
            return None, "mirrored_column_mismatch"
        return parsed, "canonical_checksum_verified"

    # ------------------------------------------------------------------
    # Calendar & Monitor Binding Internals
    # ------------------------------------------------------------------
    def _get_calendar_adapter(self) -> CalendarAdapter:
        if self._calendar_adapter is not None:
            return self._calendar_adapter
        if self._calendar_init_error is not None:
            raise InvalidAcceptanceSessionError("calendar_unavailable", self._calendar_init_error)
        try:
            self._calendar_adapter = ExchangeCalendarAdapter()
        except Exception as exc:
            self._calendar_init_error = f"official exchange calendar unavailable: {exc}"
            raise InvalidAcceptanceSessionError("calendar_unavailable", self._calendar_init_error) from exc
        return self._calendar_adapter

    @staticmethod
    def _normalize_supported_market(market: Any) -> str:
        normalized = str(market or "").strip().lower()
        if normalized not in SUPPORTED_ACCEPTANCE_MARKETS:
            raise InvalidAcceptanceSessionError(
                "unsupported_market",
                f"market {market!r} is not supported by official paper acceptance calendars "
                f"{SUPPORTED_ACCEPTANCE_MARKETS}",
            )
        return normalized

    def _resolve_official_session(self, market: str, session_date: Any) -> tuple[MarketSession, str]:
        if not isinstance(session_date, date) or isinstance(session_date, datetime):
            raise InvalidAcceptanceSessionError(
                "invalid_session_date", "session_date must be a calendar date"
            )
        adapter = self._get_calendar_adapter()
        try:
            session = adapter.session_for_date(market, session_date)
        except Exception as exc:
            name = type(exc).__name__
            msg = str(exc).lower()
            if name == "DateOutOfBounds" or "cannot be later than" in msg or "cannot be earlier than" in msg:
                raise InvalidAcceptanceSessionError(
                    "calendar_out_of_bounds",
                    f"session_date {session_date.isoformat()} is outside official {market} calendar range",
                ) from exc
            raise InvalidAcceptanceSessionError(
                "calendar_unavailable",
                f"official {market} calendar lookup failed: {exc}",
            ) from exc

        if session is None:
            raise InvalidAcceptanceSessionError(
                "non_trading_day",
                f"{session_date.isoformat()} is not an official {market} exchange trading session",
            )
        if session.market != market or session.session_date != session_date:
            raise InvalidAcceptanceSessionError(
                "calendar_unavailable",
                "official exchange calendar returned inconsistent session metadata",
            )
        return session, _MARKET_EXCHANGE[market]

    @staticmethod
    def _require_active_paper_account(session, account_id: Any) -> PortfolioAccount:
        if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
            raise InvalidAcceptanceSessionError(
                "paper_account_invalid", "account_id must be a positive integer"
            )
        account = session.get(PortfolioAccount, account_id)
        if account is None or account.broker != "paper" or not bool(account.is_active):
            raise InvalidAcceptanceSessionError(
                "paper_account_invalid",
                f"account {account_id} is not an active paper account",
            )
        return account

    @staticmethod
    def _validate_close_monitor_run(
        session,
        *,
        monitor_run_id: Any,
        market: str,
        official_session: MarketSession,
        as_of_utc: datetime,
    ) -> MonitorRunRecord:
        if isinstance(monitor_run_id, bool) or not isinstance(monitor_run_id, int) or monitor_run_id <= 0:
            raise InvalidAcceptanceSessionError(
                "monitor_run_not_found", "monitor_run_id must be a positive integer"
            )
        run = session.get(MonitorRunRecord, monitor_run_id)
        if run is None:
            raise InvalidAcceptanceSessionError(
                "monitor_run_not_found", f"monitor run {monitor_run_id} does not exist"
            )
        if run.lane != CLOSE_LANE:
            raise InvalidAcceptanceSessionError(
                "monitor_run_not_close_lane",
                f"monitor run {monitor_run_id} has lane {run.lane!r}, expected {CLOSE_LANE!r}",
            )
        if run.market != market:
            raise InvalidAcceptanceSessionError(
                "monitor_run_market_mismatch",
                f"monitor run {monitor_run_id} market {run.market!r} does not match {market!r}",
            )
        if run.status != "succeeded":
            raise InvalidAcceptanceSessionError(
                "monitor_run_not_succeeded",
                f"monitor run {monitor_run_id} status is {run.status!r}, expected 'succeeded'",
            )
        expected_slot = official_session.closes_at + CLOSE_SLOT_DELAY
        actual_slot = _as_utc(run.scheduled_slot, field_name="monitor_run.scheduled_slot")
        if actual_slot != expected_slot:
            raise InvalidAcceptanceSessionError(
                "monitor_run_slot_mismatch",
                f"monitor run {monitor_run_id} scheduled_slot {actual_slot.isoformat()} "
                f"does not match official close slot {expected_slot.isoformat()}",
            )
        if run.started_at is None or run.finished_at is None:
            raise InvalidAcceptanceSessionError(
                "monitor_run_timing_invalid",
                f"monitor run {monitor_run_id} is missing start or finish timestamps",
            )
        started_utc = _as_utc(run.started_at, field_name="monitor_run.started_at")
        finished_utc = _as_utc(run.finished_at, field_name="monitor_run.finished_at")
        if (
            started_utc < expected_slot
            or finished_utc < started_utc
            or finished_utc < official_session.closes_at
            or finished_utc > as_of_utc
        ):
            raise InvalidAcceptanceSessionError(
                "monitor_run_timing_invalid",
                f"monitor run {monitor_run_id} timestamps are outside valid closed-session bounds",
            )
        return run

    def _close_settlement_refusal(
        self,
        session,
        *,
        account_id: int,
        market: str,
        official_session: MarketSession,
        run: MonitorRunRecord,
        reconciliation_snapshot: PortfolioReconciliationSnapshot | None,
        reconciliation_status: str,
        as_of_local: datetime,
    ) -> tuple[str, str] | None:
        try:
            diagnostics = json.loads(run.diagnostics_json or "{}")
        except (TypeError, json.JSONDecodeError):
            diagnostics = {}
        instruments = diagnostics.get("instruments") if isinstance(diagnostics, dict) else None
        if not isinstance(instruments, list) or not instruments or any(
            not isinstance(item, dict)
            or item.get("status") != "succeeded"
            or not isinstance(item.get("analysis"), dict)
            or item["analysis"].get("status") not in {"complete", "blocked"}
            for item in instruments
        ):
            return "close_run_without_evidence", "close run has no complete persisted instrument evidence"

        outcomes = diagnostics.get("paper_settlement", {})
        if isinstance(outcomes, dict) and str(account_id) in outcomes:
            outcome = outcomes[str(account_id)]
            if outcome == "validation_not_enabled":
                return "validation_not_enabled", "paper validation was not enabled at close"
            if outcome != "matched":
                return "reconciliation_not_settled", f"paper close settlement was refused: {outcome}"

        close_local = _to_local_naive(official_session.closes_at)
        if (
            reconciliation_snapshot is None
            or reconciliation_status not in ("matched", "warning")
            or reconciliation_snapshot.as_of < close_local
            or reconciliation_snapshot.as_of.date() != official_session.session_date
        ):
            return "reconciliation_not_settled", "no trusted post-close reconciliation is visible at run finish"

        order_id = self._unsettled_due_order_id(
            session,
            account_id=account_id,
            market=market,
            as_of_local=as_of_local,
        )
        if order_id is not None:
            return "pending_order_not_settled", f"paper order {order_id} was not settled at run finish"
        return None

    def _unsettled_due_order_id(
        self,
        session,
        *,
        account_id: int,
        market: str,
        as_of_local: datetime,
    ) -> str | None:
        proposals = session.execute(
            select(TradeProposalRecord).where(
                TradeProposalRecord.account_id == account_id,
                TradeProposalRecord.created_at <= as_of_local,
            )
        ).scalars().all()
        proposals_by_id = {
            row.proposal_id: row
            for row in proposals
            if self._proposal_market(row) == market
        }
        if not proposals_by_id:
            return None
        intents = session.execute(
            select(OrderIntentRecord).where(
                OrderIntentRecord.proposal_id.in_(list(proposals_by_id)),
                OrderIntentRecord.created_at <= as_of_local,
            )
        ).scalars().all()
        intents_by_id = {row.intent_id: row for row in intents}
        if not intents_by_id:
            return None
        orders = session.execute(
            select(PaperOrderRecord).where(
                PaperOrderRecord.intent_id.in_(list(intents_by_id)),
                PaperOrderRecord.created_at <= as_of_local,
            )
        ).scalars().all()
        terminal_statuses = {"filled", "expired", "cancelled", "canceled", "rejected"}
        for order in orders:
            is_due = order.expires_at is None or order.expires_at <= as_of_local
            status = str(order.status or "").strip().lower()
            updated_at = order.updated_at
            state_is_visible = updated_at is not None and updated_at <= as_of_local
            if status not in terminal_statuses or not state_is_visible:
                if is_due:
                    return str(order.order_id)
                continue
            if status != "filled":
                continue
            fills = session.execute(
                select(PaperFillRecord).where(
                    PaperFillRecord.order_id == order.order_id,
                    PaperFillRecord.created_at <= as_of_local,
                    PaperFillRecord.effective_at <= as_of_local,
                )
            ).scalars().all()
            intent = intents_by_id.get(order.intent_id)
            proposal = proposals_by_id.get(intent.proposal_id) if intent else None
            if not any(
                (trade := session.get(PortfolioTrade, fill.ledger_trade_id)) is not None
                and trade.created_at is not None
                and trade.created_at <= as_of_local
                and self._fill_matches_ledger(account_id, fill, order, proposal, trade)
                for fill in fills
            ):
                if is_due:
                    return str(order.order_id)
        return None

    def _persist_acceptance_day_diagnostic(
        self,
        diagnostic: dict[str, Any],
        *,
        as_of: datetime,
    ) -> bool:
        try:
            with self.repo.portfolio_write_session() as session:
                self._write_acceptance_day_audit(
                    session,
                    account_id=int(diagnostic["account_id"]),
                    market=str(diagnostic["market"]),
                    session_date=date.fromisoformat(str(diagnostic["session_date"])),
                    monitor_run_id=int(diagnostic["monitor_run_id"]),
                    status=str(diagnostic["status"]),
                    code=str(diagnostic["code"]),
                    as_of_local=_to_local_naive(_as_utc(as_of, field_name="as_of")),
                    details={
                        key: diagnostic[key]
                        for key in ("error_type",)
                        if key in diagnostic
                    },
                )
            return True
        except Exception:  # noqa: BLE001 - expose diagnostic persistence failure to the caller.
            return False

    @staticmethod
    def _write_acceptance_day_audit(
        session,
        *,
        account_id: int,
        market: str,
        session_date: date,
        monitor_run_id: int,
        status: str,
        code: str,
        as_of_local: datetime,
        details: dict[str, Any] | None = None,
    ) -> None:
        safe_code = "".join(
            character
            for character in code.lower()
            if character.isalnum() or character in "_-"
        )[:24] or "unknown"
        event_key = (
            f"acceptance-day:{monitor_run_id}:{account_id}:{market}:"
            f"{session_date.isoformat()}:{status}:{safe_code}"
        )
        existing = session.execute(
            select(TradingAuditRecord.id).where(
                TradingAuditRecord.event_key == event_key
            )
        ).scalar_one_or_none()
        if existing is not None:
            return
        payload = {
            "status": status,
            "code": safe_code,
            "monitor_run_id": monitor_run_id,
            "account_id": account_id,
            "market": market,
            "session_date": session_date.isoformat(),
        }
        if details:
            payload.update(details)
        session.add(
            TradingAuditRecord(
                event_key=event_key,
                actor="system",
                entity=f"paper:{account_id}:{market}:{session_date.isoformat()}",
                action="acceptance_day",
                after_json=_canonical_json(payload),
                created_at=as_of_local,
            )
        )

    # ------------------------------------------------------------------
    # Daily Integrity & Evidence Loaders
    # ------------------------------------------------------------------
    @staticmethod
    def _latest_reconciliation_for_day(
        session,
        *,
        account_id: int,
        as_of_local: datetime,
    ) -> tuple[PortfolioReconciliationSnapshot | None, str]:
        row = session.execute(
            select(PortfolioReconciliationSnapshot)
            .where(
                PortfolioReconciliationSnapshot.account_id == account_id,
                PortfolioReconciliationSnapshot.as_of <= as_of_local,
                PortfolioReconciliationSnapshot.created_at <= as_of_local,
            )
            .order_by(
                PortfolioReconciliationSnapshot.as_of.desc(),
                PortfolioReconciliationSnapshot.id.desc(),
            )
            .limit(1)
        ).scalar_one_or_none()
        if row is None:
            return None, "missing"
        status = str(row.status or "").strip().lower()
        if status not in ("matched", "warning", "blocking"):
            return row, "blocking"
        return row, status

    def _compute_day_integrity_and_metrics(
        self,
        session,
        *,
        account_id: int,
        market: str,
        session_date: date,
        as_of_local: datetime,
        recon_status: str,
    ) -> tuple[str, dict[str, Any]]:
        day_start = datetime(session_date.year, session_date.month, session_date.day, 0, 0, 0)
        day_end = min(
            as_of_local,
            datetime(session_date.year, session_date.month, session_date.day, 23, 59, 59, 999999),
        )
        proposals = session.execute(
            select(TradeProposalRecord).where(
                TradeProposalRecord.account_id == account_id,
                TradeProposalRecord.created_at >= day_start,
                TradeProposalRecord.created_at <= day_end,
            )
        ).scalars().all()
        market_proposals = [
            p for p in proposals if self._proposal_market(p) == market
        ]
        proposal_ids = [p.proposal_id for p in market_proposals]
        intents = (
            session.execute(
                select(OrderIntentRecord).where(
                    OrderIntentRecord.proposal_id.in_(proposal_ids),
                    OrderIntentRecord.created_at <= as_of_local,
                )
            ).scalars().all()
            if proposal_ids
            else []
        )
        intent_ids = [i.intent_id for i in intents]
        orders = (
            session.execute(
                select(PaperOrderRecord).where(
                    PaperOrderRecord.intent_id.in_(intent_ids),
                    PaperOrderRecord.created_at <= as_of_local,
                )
            ).scalars().all()
            if intent_ids
            else []
        )
        order_ids = [o.order_id for o in orders]
        fills = (
            session.execute(
                select(PaperFillRecord).where(
                    PaperFillRecord.order_id.in_(order_ids),
                    PaperFillRecord.created_at <= as_of_local,
                    PaperFillRecord.effective_at <= as_of_local,
                )
            ).scalars().all()
            if order_ids
            else []
        )

        audits = (
            session.execute(
                select(TradingAuditRecord).where(
                    TradingAuditRecord.event_key.in_(
                        [f"proposal-decision:{pid}" for pid in proposal_ids]
                    ),
                    TradingAuditRecord.created_at <= as_of_local,
                )
            ).scalars().all()
            if proposal_ids
            else []
        )
        audits_by_key = {a.event_key: a for a in audits}

        bad_hashes = sum(
            1 for intent in intents if not self._verify_intent_hash(intent, audits_by_key)
        )
        ledger_mismatches = 0
        proposals_by_id = {p.proposal_id: p for p in market_proposals}
        intents_by_id = {i.intent_id: i for i in intents}
        orders_by_id = {o.order_id: o for o in orders}
        for fill in fills:
            trade = session.get(PortfolioTrade, fill.ledger_trade_id)
            order = orders_by_id.get(fill.order_id)
            intent = intents_by_id.get(order.intent_id) if order else None
            proposal = proposals_by_id.get(intent.proposal_id) if intent else None
            if not self._fill_matches_ledger(account_id, fill, order, proposal, trade):
                ledger_mismatches += 1

        if recon_status == "blocking" or bad_hashes > 0 or ledger_mismatches > 0:
            integrity_status = "failed"
        elif recon_status == "missing":
            integrity_status = "incomplete"
        else:
            integrity_status = "ok"

        metrics = {
            "proposals": len(market_proposals),
            "intents": len(intents),
            "orders": len(orders),
            "fills": len(fills),
            "bad_risk_hashes": bad_hashes,
            "ledger_mismatches": ledger_mismatches,
        }
        return integrity_status, metrics

    def _load_account_evidence(
        self,
        session,
        *,
        account: PortfolioAccount,
        as_of_utc: datetime,
        as_of_local: datetime,
        window_start: date | None,
        window_start_local: datetime | None,
    ) -> dict[str, Any]:
        account_id = int(account.id)
        proposals = session.execute(
            select(TradeProposalRecord)
            .where(
                TradeProposalRecord.account_id == account_id,
                TradeProposalRecord.created_at <= as_of_local,
            )
            .order_by(TradeProposalRecord.created_at, TradeProposalRecord.id)
        ).scalars().all()
        proposals_by_id = {p.proposal_id: p for p in proposals}
        proposal_ids = list(proposals_by_id.keys())

        intents = (
            session.execute(
                select(OrderIntentRecord)
                .where(
                    OrderIntentRecord.proposal_id.in_(proposal_ids),
                    OrderIntentRecord.created_at <= as_of_local,
                )
                .order_by(OrderIntentRecord.created_at, OrderIntentRecord.id)
            ).scalars().all()
            if proposal_ids
            else []
        )
        intents_by_id = {i.intent_id: i for i in intents}
        intent_ids = list(intents_by_id.keys())

        orders = (
            session.execute(
                select(PaperOrderRecord)
                .where(
                    PaperOrderRecord.intent_id.in_(intent_ids),
                    PaperOrderRecord.created_at <= as_of_local,
                )
                .order_by(PaperOrderRecord.created_at, PaperOrderRecord.id)
            ).scalars().all()
            if intent_ids
            else []
        )
        orders_by_id = {o.order_id: o for o in orders}
        order_ids = list(orders_by_id.keys())

        fills = (
            session.execute(
                select(PaperFillRecord)
                .where(
                    PaperFillRecord.order_id.in_(order_ids),
                    PaperFillRecord.created_at <= as_of_local,
                )
                .order_by(PaperFillRecord.created_at, PaperFillRecord.id)
            ).scalars().all()
            if order_ids
            else []
        )

        account_trade_ids = set(
            session.execute(
                select(PortfolioTrade.id).where(PortfolioTrade.account_id == account_id)
            ).scalars().all()
        )
        if account_trade_ids:
            extra_fills = session.execute(
                select(PaperFillRecord).where(
                    PaperFillRecord.ledger_trade_id.in_(account_trade_ids),
                    PaperFillRecord.created_at <= as_of_local,
                )
            ).scalars().all()
            seen_fill_ids = {f.fill_id for f in fills}
            for ef in extra_fills:
                if ef.fill_id not in seen_fill_ids:
                    fills.append(ef)
                    seen_fill_ids.add(ef.fill_id)
            fills.sort(key=lambda row: (row.created_at, row.id))

        trade_ids = {int(f.ledger_trade_id) for f in fills}
        paper_trades_query = session.execute(
            select(PortfolioTrade).where(
                PortfolioTrade.account_id == account_id,
                PortfolioTrade.trade_uid.like("paper:%"),
            )
        ).scalars().all()
        paper_trades_for_account = [
            t for t in paper_trades_query if t.created_at is None or t.created_at <= as_of_local
        ]
        trades_by_id: dict[int, PortfolioTrade] = {int(t.id): t for t in paper_trades_for_account}
        missing_trade_ids = trade_ids - set(trades_by_id.keys())
        if missing_trade_ids:
            extra_trades = session.execute(
                select(PortfolioTrade).where(PortfolioTrade.id.in_(missing_trade_ids))
            ).scalars().all()
            for t in extra_trades:
                trades_by_id[int(t.id)] = t

        reconciliations = session.execute(
            select(PortfolioReconciliationSnapshot)
            .where(
                PortfolioReconciliationSnapshot.account_id == account_id,
                PortfolioReconciliationSnapshot.as_of <= as_of_local,
                PortfolioReconciliationSnapshot.created_at <= as_of_local,
            )
            .order_by(
                PortfolioReconciliationSnapshot.as_of,
                PortfolioReconciliationSnapshot.id,
            )
        ).scalars().all()

        day_stmt = select(PaperValidationDayRecord).where(
            PaperValidationDayRecord.account_id == account_id,
        )
        if window_start is not None:
            day_stmt = day_stmt.where(PaperValidationDayRecord.session_date >= window_start)
        validation_days = session.execute(
            day_stmt.order_by(
                PaperValidationDayRecord.session_date,
                PaperValidationDayRecord.market,
                PaperValidationDayRecord.id,
            )
        ).scalars().all()

        audits = session.execute(
            select(TradingAuditRecord)
            .where(TradingAuditRecord.created_at <= as_of_local)
            .order_by(TradingAuditRecord.created_at, TradingAuditRecord.id)
        ).scalars().all()
        audits_by_event_key = {a.event_key: a for a in audits}

        return {
            "account": account,
            "proposals": proposals,
            "proposals_by_id": proposals_by_id,
            "intents": intents,
            "intents_by_id": intents_by_id,
            "orders": orders,
            "orders_by_id": orders_by_id,
            "fills": fills,
            "paper_trades_for_account": paper_trades_for_account,
            "trades_by_id": trades_by_id,
            "reconciliations": reconciliations,
            "validation_days": validation_days,
            "audits": audits,
            "audits_by_event_key": audits_by_event_key,
            "as_of_utc": as_of_utc,
            "as_of_local": as_of_local,
            "window_start": window_start,
            "window_start_local": window_start_local,
        }

    # ------------------------------------------------------------------
    # Rule Evaluators
    # ------------------------------------------------------------------
    def _evaluate_qualifying_sessions(
        self,
        session,
        *,
        account: PortfolioAccount,
        snapshot: dict[str, Any],
        as_of_utc: datetime,
    ) -> tuple[dict[str, Any], dict[str, int], tuple[str, ...], date | None, date | None]:
        represented: set[str] = set()
        for proposal in snapshot["proposals"]:
            mkt = self._proposal_market(proposal)
            represented.add(mkt if mkt else "unknown")
        for day in snapshot["validation_days"]:
            mkt = str(day.market or "").strip().lower()
            if mkt:
                represented.add(mkt)
        if not represented:
            acct_mkt = str(account.market or "").strip().lower()
            if acct_mkt:
                represented.add(acct_mkt)

        represented_markets = tuple(sorted(represented))
        unsupported_markets = [
            m for m in represented_markets if m not in SUPPORTED_ACCEPTANCE_MARKETS
        ]

        qualifying_dates_by_market: dict[str, set[date]] = {m: set() for m in represented_markets}
        excluded_days: list[dict[str, Any]] = []

        for day in snapshot["validation_days"]:
            mkt = str(day.market or "").strip().lower()
            if mkt not in SUPPORTED_ACCEPTANCE_MARKETS:
                excluded_days.append(
                    {
                        "day_id": int(day.id),
                        "market": mkt,
                        "session_date": day.session_date.isoformat(),
                        "reason": "unsupported_market",
                    }
                )
                continue
            try:
                official_session, expected_exchange = self._resolve_official_session(
                    mkt, day.session_date
                )
            except InvalidAcceptanceSessionError as exc:
                excluded_days.append(
                    {
                        "day_id": int(day.id),
                        "market": mkt,
                        "session_date": day.session_date.isoformat(),
                        "reason": exc.code,
                    }
                )
                continue
            if as_of_utc < official_session.closes_at:
                excluded_days.append(
                    {
                        "day_id": int(day.id),
                        "market": mkt,
                        "session_date": day.session_date.isoformat(),
                        "reason": "session_not_closed",
                    }
                )
                continue
            if day.exchange != expected_exchange or day.session_closes_at != official_session.closes_at:
                excluded_days.append(
                    {
                        "day_id": int(day.id),
                        "market": mkt,
                        "session_date": day.session_date.isoformat(),
                        "reason": "session_metadata_mismatch",
                    }
                )
                continue
            try:
                self._validate_close_monitor_run(
                    session,
                    monitor_run_id=day.monitor_run_id,
                    market=mkt,
                    official_session=official_session,
                    as_of_utc=as_of_utc,
                )
            except InvalidAcceptanceSessionError as exc:
                excluded_days.append(
                    {
                        "day_id": int(day.id),
                        "market": mkt,
                        "session_date": day.session_date.isoformat(),
                        "reason": exc.code,
                    }
                )
                continue
            if (
                day.integrity_status != "ok"
                or day.ledger_reconciliation_status not in ("matched", "warning")
            ):
                excluded_days.append(
                    {
                        "day_id": int(day.id),
                        "market": mkt,
                        "session_date": day.session_date.isoformat(),
                        "reason": f"day_not_clean:{day.integrity_status}:{day.ledger_reconciliation_status}",
                    }
                )
                continue
            qualifying_dates_by_market.setdefault(mkt, set()).add(day.session_date)

        qualifying_counts = {
            m: len(qualifying_dates_by_market.get(m, set())) for m in represented_markets
        }
        all_qualifying_dates = [
            d for dates in qualifying_dates_by_market.values() for d in dates
        ]
        effective_start = snapshot["window_start"] or (
            min(all_qualifying_dates) if all_qualifying_dates else None
        )
        effective_end = max(all_qualifying_dates) if all_qualifying_dates else None

        shortfall = {
            m: REQUIRED_QUALIFYING_SESSIONS - qualifying_counts[m]
            for m in represented_markets
            if qualifying_counts[m] < REQUIRED_QUALIFYING_SESSIONS
        }
        passed = (
            len(represented_markets) > 0
            and not unsupported_markets
            and not shortfall
        )
        if unsupported_markets:
            status = "failed"
            reason = f"unsupported market calendar(s): {unsupported_markets}"
        elif not represented_markets:
            status = "failed"
            reason = "no represented markets found"
        elif shortfall:
            status = "failed"
            reason = f"per-market qualifying sessions below {REQUIRED_QUALIFYING_SESSIONS}: {qualifying_counts}"
        else:
            status = "passed"
            reason = f"every represented market reached >= {REQUIRED_QUALIFYING_SESSIONS} official closed sessions"

        rule = {
            "passed": passed,
            "status": status,
            "reason": reason,
            "details": {
                "required_per_market": REQUIRED_QUALIFYING_SESSIONS,
                "represented_markets": list(represented_markets),
                "unsupported_markets": unsupported_markets,
                "qualifying_counts": qualifying_counts,
                "shortfall": shortfall,
                "excluded_validation_days": excluded_days,
            },
        }
        return rule, qualifying_counts, represented_markets, effective_start, effective_end

    def _evaluate_risk_decision_hashes(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        audits_by_key = snapshot["audits_by_event_key"]
        invalid_intents: list[str] = []
        for intent in snapshot["intents"]:
            if not self._verify_intent_hash(intent, audits_by_key):
                invalid_intents.append(intent.intent_id)
        passed = len(invalid_intents) == 0
        return {
            "passed": passed,
            "status": "passed" if passed else "failed",
            "reason": (
                "all accepted intents carry a verified canonical risk-decision hash"
                if passed
                else f"{len(invalid_intents)} intent(s) lack a verified risk-decision hash"
            ),
            "details": {
                "checked_intents": len(snapshot["intents"]),
                "invalid_intent_ids": invalid_intents,
            },
        }

    def _evaluate_unique_identities(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        violations: list[str] = []
        proposals_by_id = snapshot["proposals_by_id"]
        intents_by_id = snapshot["intents_by_id"]
        orders_by_id = snapshot["orders_by_id"]

        seen_intent_proposals: set[str] = set()
        seen_intent_client_ids: set[str] = set()
        for intent in snapshot["intents"]:
            if intent.proposal_id not in proposals_by_id:
                violations.append(f"orphan_intent:{intent.intent_id}")
            if intent.proposal_id in seen_intent_proposals:
                violations.append(f"duplicate_intent_proposal:{intent.proposal_id}")
            seen_intent_proposals.add(intent.proposal_id)
            if intent.client_order_id in seen_intent_client_ids:
                violations.append(f"duplicate_intent_client_order_id:{intent.client_order_id}")
            seen_intent_client_ids.add(intent.client_order_id)

        seen_order_intents: set[str] = set()
        seen_order_client_ids: set[str] = set()
        for order in snapshot["orders"]:
            intent = intents_by_id.get(order.intent_id)
            if intent is None:
                violations.append(f"orphan_order:{order.order_id}")
            elif order.client_order_id != intent.client_order_id:
                violations.append(f"client_order_id_mismatch:{order.order_id}")
            if order.intent_id in seen_order_intents:
                violations.append(f"duplicate_order_intent:{order.intent_id}")
            seen_order_intents.add(order.intent_id)
            if order.client_order_id in seen_order_client_ids:
                violations.append(f"duplicate_order_client_order_id:{order.client_order_id}")
            seen_order_client_ids.add(order.client_order_id)

        seen_fill_orders: set[str] = set()
        seen_fill_trades: set[int] = set()
        for fill in snapshot["fills"]:
            if fill.order_id not in orders_by_id:
                violations.append(f"orphan_fill:{fill.fill_id}")
            if fill.order_id in seen_fill_orders:
                violations.append(f"duplicate_fill_order:{fill.order_id}")
            seen_fill_orders.add(fill.order_id)
            if int(fill.ledger_trade_id) in seen_fill_trades:
                violations.append(f"duplicate_fill_ledger_trade:{fill.ledger_trade_id}")
            seen_fill_trades.add(int(fill.ledger_trade_id))

        passed = len(violations) == 0
        return {
            "passed": passed,
            "status": "passed" if passed else "failed",
            "reason": (
                "zero duplicate or broken proposal/intent/order/fill identities"
                if passed
                else f"{len(violations)} identity violation(s) detected"
            ),
            "details": {"violations": violations},
        }

    def _evaluate_order_fill_ledger_reconciliation(
        self, account_id: int, snapshot: dict[str, Any]
    ) -> dict[str, Any]:
        differences: list[str] = []
        proposals_by_id = snapshot["proposals_by_id"]
        intents_by_id = snapshot["intents_by_id"]
        orders_by_id = snapshot["orders_by_id"]
        trades_by_id = snapshot["trades_by_id"]

        fills_by_order_id = {f.order_id: f for f in snapshot["fills"]}
        fills_by_id = {f.fill_id: f for f in snapshot["fills"]}

        for fill in snapshot["fills"]:
            order = orders_by_id.get(fill.order_id)
            intent = intents_by_id.get(order.intent_id) if order else None
            proposal = proposals_by_id.get(intent.proposal_id) if intent else None
            trade = trades_by_id.get(int(fill.ledger_trade_id))
            if not self._fill_matches_ledger(account_id, fill, order, proposal, trade):
                differences.append(f"fill_ledger_mismatch:{fill.fill_id}")

        for order in snapshot["orders"]:
            if str(order.status or "").strip().lower() == "filled" and order.order_id not in fills_by_order_id:
                differences.append(f"filled_order_missing_fill:{order.order_id}")

        for trade in snapshot["paper_trades_for_account"]:
            uid = str(trade.trade_uid or "")
            if not uid.startswith("paper:"):
                continue
            expected_fill_id = uid[len("paper:") :]
            matched_fill = fills_by_id.get(expected_fill_id)
            if matched_fill is None or int(matched_fill.ledger_trade_id) != int(trade.id):
                differences.append(f"orphan_paper_ledger_trade:{trade.id}")

        passed = len(differences) == 0
        return {
            "passed": passed,
            "status": "passed" if passed else "failed",
            "reason": (
                "zero order/fill-to-ledger reconciliation differences"
                if passed
                else f"{len(differences)} order/fill-to-ledger difference(s) detected"
            ),
            "details": {
                "checked_fills": len(snapshot["fills"]),
                "differences": differences,
            },
        }

    @staticmethod
    def _evaluate_zero_blocking_reconciliations(snapshot: dict[str, Any]) -> dict[str, Any]:
        recons = snapshot["reconciliations"]
        blocking_snapshot_ids = [
            int(r.id) for r in recons if str(r.status or "").strip().lower() == "blocking"
        ]
        blocking_day_ids = [
            int(d.id)
            for d in snapshot["validation_days"]
            if str(d.ledger_reconciliation_status or "").strip().lower() == "blocking"
        ]
        if not recons:
            return {
                "passed": False,
                "status": "missing_evidence",
                "reason": "no baseline portfolio reconciliation snapshot exists for this account",
                "details": {
                    "reconciliation_count": 0,
                    "blocking_snapshot_ids": [],
                    "blocking_validation_day_ids": blocking_day_ids,
                },
            }
        passed = not blocking_snapshot_ids and not blocking_day_ids
        return {
            "passed": passed,
            "status": "passed" if passed else "failed",
            "reason": (
                "zero blocking portfolio reconciliations"
                if passed
                else "blocking portfolio reconciliation detected"
            ),
            "details": {
                "reconciliation_count": len(recons),
                "blocking_snapshot_ids": blocking_snapshot_ids,
                "blocking_validation_day_ids": blocking_day_ids,
            },
        }

    def _evaluate_kill_switch_drill(
        self,
        account_id: int,
        snapshot: dict[str, Any],
        *,
        window_start_local: datetime | None,
    ) -> dict[str, Any]:
        account_scope = f"account:{account_id}"
        intervals: dict[str, list[tuple[datetime, datetime | None]]] = {
            "global": [],
            account_scope: [],
        }
        open_since: dict[str, datetime | None] = {"global": None, account_scope: None}

        for audit in snapshot["audits"]:
            if audit.action != "kill_switch" or audit.entity not in intervals:
                continue
            after = _safe_json_loads(audit.after_json)
            if not isinstance(after, dict) or after.get("result") != "accepted":
                continue
            code = after.get("code")
            if code == "kill_switch_engaged":
                if open_since[audit.entity] is None:
                    open_since[audit.entity] = audit.created_at
            elif code == "kill_switch_released":
                if open_since[audit.entity] is not None:
                    intervals[audit.entity].append((open_since[audit.entity], audit.created_at))
                    open_since[audit.entity] = None

        for scope, started in open_since.items():
            if started is not None:
                intervals[scope].append((started, None))

        verified_event_keys: list[str] = []
        proposals_by_id = snapshot["proposals_by_id"]
        for audit in snapshot["audits"]:
            if audit.action != "reject" or not str(audit.event_key or "").startswith("proposal-decision:"):
                continue
            if window_start_local is not None and audit.created_at < window_start_local:
                continue
            pid = audit.event_key[len("proposal-decision:") :]
            if pid not in proposals_by_id:
                continue
            verified, reason_codes = self._verify_rejection_audit(audit)
            if not verified:
                continue
            for code_name, scope_kind in _KILL_SWITCH_REASON_TO_SCOPE.items():
                if code_name not in reason_codes:
                    continue
                target_scope = "global" if scope_kind == "global" else account_scope
                for start_ts, end_ts in intervals[target_scope]:
                    if start_ts <= audit.created_at and (end_ts is None or audit.created_at < end_ts):
                        verified_event_keys.append(audit.event_key)
                        break

        passed = len(verified_event_keys) > 0
        return {
            "passed": passed,
            "status": "passed" if passed else "missing_evidence",
            "reason": (
                "verified persisted kill-switch engagement followed by active rejection drill"
                if passed
                else "no verified kill-switch rejection drill while kill switch was engaged"
            ),
            "details": {"evidence_event_keys": sorted(set(verified_event_keys))},
        }

    def _evaluate_paper_rejection_or_expiry_drill(
        self,
        snapshot: dict[str, Any],
        *,
        as_of_local: datetime,
        window_start_local: datetime | None,
    ) -> dict[str, Any]:
        audits_by_key = snapshot["audits_by_event_key"]
        rejected_ids: list[str] = []
        for proposal in snapshot["proposals"]:
            if str(proposal.status or "").strip().lower() != "rejected":
                continue
            audit = audits_by_key.get(f"proposal-decision:{proposal.proposal_id}")
            if audit is None or audit.action != "reject":
                continue
            if window_start_local is not None and audit.created_at < window_start_local:
                continue
            verified, _codes = self._verify_rejection_audit(audit)
            if verified:
                rejected_ids.append(proposal.proposal_id)

        expired_order_ids: list[str] = []
        for order in snapshot["orders"]:
            if str(order.status or "").strip().lower() != "expired":
                continue
            if order.expires_at is None or order.expires_at > as_of_local:
                continue
            if order.updated_at is not None and order.updated_at < order.expires_at:
                continue
            if window_start_local is not None and order.expires_at < window_start_local:
                continue
            expired_order_ids.append(order.order_id)

        passed = bool(rejected_ids or expired_order_ids)
        return {
            "passed": passed,
            "status": "passed" if passed else "missing_evidence",
            "reason": (
                "verified persisted paper rejection or expiry evidence in window"
                if passed
                else "no verified paper rejection or order expiry drill in window"
            ),
            "details": {
                "rejected_proposal_ids": rejected_ids,
                "expired_order_ids": expired_order_ids,
            },
        }

    # ------------------------------------------------------------------
    # Low-Level Verification & Informational Metrics
    # ------------------------------------------------------------------
    @staticmethod
    def _proposal_market(proposal: TradeProposalRecord) -> str | None:
        parsed = _safe_json_loads(proposal.payload_json)
        if not isinstance(parsed, dict):
            return None
        mkt = str(parsed.get("market") or "").strip().lower()
        return mkt or None

    @staticmethod
    def _verify_intent_hash(
        intent: OrderIntentRecord,
        audits_by_key: Mapping[str, TradingAuditRecord],
    ) -> bool:
        if not _is_hex_sha256(intent.risk_decision_hash):
            return False
        audit = audits_by_key.get(f"proposal-decision:{intent.proposal_id}")
        if audit is None or audit.action != "submit":
            return False
        saved = _safe_json_loads(audit.after_json)
        if not isinstance(saved, dict):
            return False
        if saved.get("decision_hash") != intent.risk_decision_hash:
            return False
        payload = saved.get("decision_payload")
        if not isinstance(payload, dict):
            return False
        try:
            canonical = _canonical_json(payload)
        except (TypeError, ValueError):
            return False
        if _sha256_text(canonical) != intent.risk_decision_hash:
            return False
        decision = payload.get("decision")
        return isinstance(decision, dict) and decision.get("allowed") is True

    @staticmethod
    def _verify_rejection_audit(audit: TradingAuditRecord) -> tuple[bool, set[str]]:
        saved = _safe_json_loads(audit.after_json)
        if not isinstance(saved, dict):
            return False, set()
        decision_hash = saved.get("decision_hash")
        payload = saved.get("decision_payload")
        if not _is_hex_sha256(decision_hash) or not isinstance(payload, dict):
            return False, set()
        try:
            canonical = _canonical_json(payload)
        except (TypeError, ValueError):
            return False, set()
        if _sha256_text(canonical) != decision_hash:
            return False, set()
        decision = payload.get("decision")
        if not isinstance(decision, dict) or decision.get("allowed") is not False:
            return False, set()
        codes: set[str] = set()
        raw_reasons = decision.get("reasons")
        if isinstance(raw_reasons, list):
            for item in raw_reasons:
                if isinstance(item, dict) and item.get("code"):
                    codes.add(str(item["code"]))
                elif isinstance(item, str) and item:
                    codes.add(item)
        result = saved.get("result")
        if isinstance(result, dict) and isinstance(result.get("reason_codes"), list):
            for code in result["reason_codes"]:
                if code:
                    codes.add(str(code))
        return True, codes

    @staticmethod
    def _fill_matches_ledger(
        account_id: int,
        fill: PaperFillRecord,
        order: PaperOrderRecord | None,
        proposal: TradeProposalRecord | None,
        trade: PortfolioTrade | None,
    ) -> bool:
        if order is None or str(order.status or "").strip().lower() != "filled":
            return False
        if proposal is None or int(proposal.account_id) != int(account_id):
            return False
        if trade is None or int(trade.account_id) != int(account_id):
            return False
        if trade.trade_uid != f"paper:{fill.fill_id}":
            return False
        parsed_proposal = _safe_json_loads(proposal.payload_json)
        if not isinstance(parsed_proposal, dict):
            return False
        expected_market = str(parsed_proposal.get("market") or "").strip().lower()
        expected_symbol = str(parsed_proposal.get("symbol") or "").strip()
        expected_side = str(parsed_proposal.get("side") or "").strip().lower()
        expected_currency = _MARKET_CURRENCY.get(expected_market)
        if not expected_currency:
            return False
        if (
            str(trade.market or "").strip().lower() != expected_market
            or str(trade.symbol or "").strip() != expected_symbol
            or str(trade.side or "").strip().lower() != expected_side
            or str(trade.currency or "").strip().upper() != expected_currency
        ):
            return False
        pairs = (
            (fill.quantity, trade.quantity),
            (fill.price, trade.price),
            (fill.fees, trade.fee if trade.fee is not None else 0.0),
            (fill.taxes, trade.tax if trade.tax is not None else 0.0),
        )
        for left, right in pairs:
            lv = _finite_float(left)
            rv = _finite_float(right)
            if lv is None or rv is None or abs(lv - rv) > 1e-9:
                return False
        return True

    @staticmethod
    def _compute_informational_metrics(snapshot: dict[str, Any]) -> dict[str, Any]:
        """Compute profit, win rate, and drawdown strictly for reporting (never pass/fail)."""
        trades_by_id = snapshot["trades_by_id"]
        positions: dict[tuple[str, str, str], list[float]] = {}  # [qty, cost_basis]
        realized_pnl: dict[str, float] = {}
        peak_pnl: dict[str, float] = {}
        max_drawdown: dict[str, float] = {}
        total_fees: dict[str, float] = {}
        total_taxes: dict[str, float] = {}
        closed_trades = 0
        winning_trades = 0

        for fill in snapshot["fills"]:
            trade = trades_by_id.get(int(fill.ledger_trade_id))
            if trade is None:
                continue
            ccy = str(trade.currency or "").strip().upper() or "UNKNOWN"
            qty = _finite_float(fill.quantity) or 0.0
            price = _finite_float(fill.price) or 0.0
            fee = _finite_float(fill.fees) or 0.0
            tax = _finite_float(fill.taxes) or 0.0
            side = str(trade.side or "").strip().lower()
            total_fees[ccy] = _round6(total_fees.get(ccy, 0.0) + fee)
            total_taxes[ccy] = _round6(total_taxes.get(ccy, 0.0) + tax)

            key = (str(trade.market or "").lower(), str(trade.symbol or ""), ccy)
            held_qty, held_cost = positions.get(key, [0.0, 0.0])
            if side == "buy":
                positions[key] = [held_qty + qty, held_cost + (qty * price + fee + tax)]
            elif side == "sell" and qty > 0:
                matched_qty = min(qty, held_qty) if held_qty > 0 else 0.0
                if matched_qty > 0:
                    avg_cost = held_cost / held_qty
                    proceeds = matched_qty * price - fee - tax
                    pnl = proceeds - avg_cost * matched_qty
                    remaining_qty = held_qty - matched_qty
                    positions[key] = [
                        remaining_qty,
                        max(0.0, held_cost - avg_cost * matched_qty),
                    ]
                    cum = realized_pnl.get(ccy, 0.0) + pnl
                    realized_pnl[ccy] = _round6(cum)
                    peak = max(peak_pnl.get(ccy, 0.0), cum)
                    peak_pnl[ccy] = _round6(peak)
                    dd = peak - cum
                    max_drawdown[ccy] = _round6(max(max_drawdown.get(ccy, 0.0), dd))
                    closed_trades += 1
                    if pnl > 0:
                        winning_trades += 1

        win_rate = _round6(winning_trades / closed_trades) if closed_trades > 0 else None
        rejected_proposals = sum(
            1 for p in snapshot["proposals"] if str(p.status or "").strip().lower() == "rejected"
        )
        expired_orders = sum(
            1 for o in snapshot["orders"] if str(o.status or "").strip().lower() == "expired"
        )
        filled_orders = sum(
            1 for o in snapshot["orders"] if str(o.status or "").strip().lower() == "filled"
        )
        return {
            "determines_pass_fail": False,
            "realized_pnl_by_currency": dict(sorted(realized_pnl.items())),
            "max_drawdown_by_currency": dict(sorted(max_drawdown.items())),
            "total_fees_by_currency": dict(sorted(total_fees.items())),
            "total_taxes_by_currency": dict(sorted(total_taxes.items())),
            "closed_trades": closed_trades,
            "winning_trades": winning_trades,
            "win_rate": win_rate,
            "proposal_count": len(snapshot["proposals"]),
            "intent_count": len(snapshot["intents"]),
            "order_count": len(snapshot["orders"]),
            "filled_order_count": filled_orders,
            "rejected_proposal_count": rejected_proposals,
            "expired_order_count": expired_orders,
        }
