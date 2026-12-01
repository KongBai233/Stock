# -*- coding: utf-8 -*-
"""Persistent cursor and run audit operations for Stock Desk monitoring."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from sqlalchemy import desc, select

from src.services.market_monitor_schedule import MONITOR_LANES, MonitorSlot
from src.storage import DatabaseManager, MonitorJobCursorRecord, MonitorRunRecord


_RUN_STATUSES = {"claimed", "succeeded", "failed", "skipped"}
_TERMINAL_STATUSES = _RUN_STATUSES - {"claimed"}
_CLAIM_LEASE = timedelta(minutes=30)


def _as_utc(value: datetime, *, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _encode_diagnostics(value: Mapping[str, Any]) -> str:
    if not isinstance(value, Mapping):
        raise ValueError("monitoring diagnostics must be an object")
    try:
        return json.dumps(
            dict(value),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("monitoring diagnostics must be finite JSON") from exc


def _decode_diagnostics(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    parsed = json.loads(value)
    return parsed if isinstance(parsed, dict) else {}


class MonitoringRepository:
    """Claim each stable slot once and retain restart-safe run history."""

    def __init__(self, db_manager: DatabaseManager | None = None) -> None:
        self.db = db_manager or DatabaseManager.get_instance()

    def claim_slot(self, slot: MonitorSlot, *, now: datetime) -> MonitorRunRecord | None:
        now_utc = _as_utc(now, field_name="now")
        scheduled_slot = _as_utc(slot.scheduled_slot, field_name="scheduled_slot")
        if slot.lane not in MONITOR_LANES:
            raise ValueError(f"unsupported monitoring lane: {slot.lane}")
        if slot.market not in {"cn", "hk"}:
            raise ValueError(f"unsupported monitoring market: {slot.market}")
        if scheduled_slot > now_utc:
            raise ValueError("cannot claim a future monitoring slot")

        def _claim(session):
            existing = session.execute(
                select(MonitorRunRecord).where(
                    MonitorRunRecord.lane == slot.lane,
                    MonitorRunRecord.market == slot.market,
                    MonitorRunRecord.target == slot.target,
                    MonitorRunRecord.scheduled_slot == scheduled_slot,
                )
            ).scalar_one_or_none()
            cursor = session.execute(
                select(MonitorJobCursorRecord).where(
                    MonitorJobCursorRecord.job_key == slot.job_key,
                )
            ).scalar_one_or_none()

            if existing is not None:
                if existing.status != "claimed":
                    return None
                if existing.started_at > now_utc - _CLAIM_LEASE:
                    return None
                diagnostics = _decode_diagnostics(existing.diagnostics_json)
                attempts = diagnostics.setdefault("reclaimed_attempts", [])
                attempts.append(
                    {
                        "started_at": existing.started_at.isoformat(),
                        "reclaimed_at": now_utc.isoformat(),
                    }
                )
                existing.started_at = now_utc
                existing.finished_at = None
                existing.diagnostics_json = _encode_diagnostics(diagnostics)
                existing.updated_at = now_utc
                if cursor is None:
                    cursor = MonitorJobCursorRecord(job_key=slot.job_key)
                    session.add(cursor)
                cursor.last_scheduled_slot = scheduled_slot
                cursor.last_started_at = now_utc
                cursor.updated_at = now_utc
                return self._detach_after_flush(session, existing)

            if (
                cursor is not None
                and cursor.last_scheduled_slot is not None
                and cursor.last_scheduled_slot >= scheduled_slot
            ):
                return None

            run = MonitorRunRecord(
                lane=slot.lane,
                market=slot.market,
                target=slot.target,
                scheduled_slot=scheduled_slot,
                status="claimed",
                started_at=now_utc,
                diagnostics_json="{}",
                created_at=now_utc,
                updated_at=now_utc,
            )
            session.add(run)
            if cursor is None:
                cursor = MonitorJobCursorRecord(job_key=slot.job_key)
                session.add(cursor)
            cursor.last_scheduled_slot = scheduled_slot
            cursor.last_started_at = now_utc
            cursor.updated_at = now_utc
            return self._detach_after_flush(session, run)

        return self.db._run_write_transaction("claim monitoring slot", _claim)

    def finish_run(
        self,
        run_id: int,
        *,
        status: str,
        diagnostics: dict[str, Any],
    ) -> None:
        if status not in _TERMINAL_STATUSES:
            raise ValueError(f"invalid terminal monitoring status: {status}")
        encoded_diagnostics = _encode_diagnostics(diagnostics)
        finished_at = datetime.now(timezone.utc)

        def _finish(session):
            run = session.get(MonitorRunRecord, run_id)
            if run is None:
                raise KeyError(f"monitoring run not found: {run_id}")
            if run.status != "claimed":
                raise ValueError(f"monitoring run is already terminal: {run.status}")

            merged_diagnostics = _decode_diagnostics(run.diagnostics_json)
            merged_diagnostics.update(json.loads(encoded_diagnostics))
            run.status = status
            run.finished_at = finished_at
            run.diagnostics_json = _encode_diagnostics(merged_diagnostics)
            run.updated_at = finished_at

            job_key = f"{run.lane}:{run.market}:{run.target}"
            cursor = session.execute(
                select(MonitorJobCursorRecord).where(
                    MonitorJobCursorRecord.job_key == job_key,
                )
            ).scalar_one_or_none()
            if cursor is None:
                raise RuntimeError(f"monitoring cursor missing for run: {run_id}")
            if status == "succeeded":
                cursor.last_success_at = finished_at
                cursor.last_error = None
            elif status == "failed":
                error_value = diagnostics.get("error_code") or diagnostics.get("error")
                cursor.last_error = str(error_value or "monitor_run_failed")[:2048]
            cursor.updated_at = finished_at
            session.flush()

        self.db._run_write_transaction("finish monitoring run", _finish)

    def list_recent_runs(self, *, limit: int = 100) -> list[MonitorRunRecord]:
        safe_limit = max(1, min(int(limit), 1000))
        with self.db.get_session() as session:
            rows = list(
                session.execute(
                    select(MonitorRunRecord)
                    .order_by(desc(MonitorRunRecord.scheduled_slot), desc(MonitorRunRecord.id))
                    .limit(safe_limit)
                ).scalars()
            )
            for row in rows:
                session.expunge(row)
            return rows

    def list_cursors(self, *, limit: int = 100) -> list[MonitorJobCursorRecord]:
        """Return cursor health without mutating scheduling state."""

        safe_limit = max(1, min(int(limit), 1000))
        with self.db.get_session() as session:
            rows = list(session.execute(
                select(MonitorJobCursorRecord)
                .order_by(desc(MonitorJobCursorRecord.updated_at), MonitorJobCursorRecord.job_key)
                .limit(safe_limit)
            ).scalars())
            for row in rows:
                session.expunge(row)
            return rows

    @staticmethod
    def _detach_after_flush(session, row: MonitorRunRecord) -> MonitorRunRecord:
        session.flush()
        session.refresh(row)
        session.expunge(row)
        return row
