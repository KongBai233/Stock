# -*- coding: utf-8 -*-
"""Alert repository.

Provides DB access helpers for alert-center P1 API tables.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, delete, desc, func, or_, select

from src.storage import (
    AlertCooldownRecord,
    AlertNotificationRecord,
    AlertOutboxRecord,
    AlertRuleRecord,
    AlertStateRecord,
    AlertTriggerRecord,
    DatabaseManager,
)


class AlertRepository:
    """DB access layer for alert rules and read-only alert history."""

    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()

    def create_rule(self, fields: Dict[str, Any]) -> AlertRuleRecord:
        with self.db.get_session() as session:
            row = AlertRuleRecord(**fields)
            session.add(row)
            session.commit()
            session.refresh(row)
            return row

    def get_rule(self, rule_id: int) -> Optional[AlertRuleRecord]:
        with self.db.get_session() as session:
            return session.execute(
                select(AlertRuleRecord).where(AlertRuleRecord.id == rule_id).limit(1)
            ).scalar_one_or_none()

    def update_rule(self, rule_id: int, fields: Dict[str, Any]) -> Optional[AlertRuleRecord]:
        with self.db.get_session() as session:
            row = session.execute(
                select(AlertRuleRecord).where(AlertRuleRecord.id == rule_id).limit(1)
            ).scalar_one_or_none()
            if row is None:
                return None
            for key, value in fields.items():
                setattr(row, key, value)
            row.updated_at = datetime.now()
            session.commit()
            session.refresh(row)
            return row

    def delete_rule(self, rule_id: int) -> bool:
        with self.db.get_session() as session:
            result = session.execute(delete(AlertRuleRecord).where(AlertRuleRecord.id == rule_id))
            session.commit()
            return bool(result.rowcount)

    def list_rules(
        self,
        *,
        enabled: Optional[bool] = None,
        alert_type: Optional[str] = None,
        target_scope: Optional[str] = None,
        target: Optional[str] = None,
        source: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[AlertRuleRecord], int]:
        conditions = []
        if enabled is not None:
            conditions.append(AlertRuleRecord.enabled.is_(enabled))
        if alert_type:
            conditions.append(AlertRuleRecord.alert_type == alert_type)
        if target_scope:
            conditions.append(AlertRuleRecord.target_scope == target_scope)
        if target:
            conditions.append(AlertRuleRecord.target == target)
        if source:
            conditions.append(AlertRuleRecord.source == source)

        where_clause = and_(*conditions) if conditions else True
        offset = (page - 1) * page_size
        with self.db.get_session() as session:
            total = session.execute(
                select(func.count(AlertRuleRecord.id)).select_from(AlertRuleRecord).where(where_clause)
            ).scalar() or 0
            rows = session.execute(
                select(AlertRuleRecord)
                .where(where_clause)
                .order_by(desc(AlertRuleRecord.updated_at), desc(AlertRuleRecord.id))
                .offset(offset)
                .limit(page_size)
            ).scalars().all()
            return list(rows), int(total)

    def list_enabled_rules(self, *, limit: int = 1000) -> List[AlertRuleRecord]:
        safe_limit = max(1, min(int(limit), 1000))
        with self.db.get_session() as session:
            rows = session.execute(
                select(AlertRuleRecord)
                .where(AlertRuleRecord.enabled.is_(True))
                .order_by(desc(AlertRuleRecord.updated_at), desc(AlertRuleRecord.id))
                .limit(safe_limit)
            ).scalars().all()
            return list(rows)

    def create_trigger(self, fields: Dict[str, Any]) -> AlertTriggerRecord:
        self._validate_trigger_fields(fields)

        with self.db.get_session() as session:
            row = AlertTriggerRecord(**fields)
            session.add(row)
            session.commit()
            session.refresh(row)
            return row

    def create_trigger_if_absent(self, fields: Dict[str, Any]) -> Tuple[AlertTriggerRecord, bool]:
        """Create a triggered history row unless the same DB signal already exists.

        Callers must use this only after they have decided the trigger is safe to
        deduplicate. Non-triggered or timestamp-less history should use
        ``create_trigger`` so audit rows are not silently reclassified as deduped.
        """
        self._validate_trigger_fields(fields)

        rule_id = fields.get("rule_id")
        data_timestamp = fields.get("data_timestamp")
        if fields.get("status") != "triggered" or rule_id is None or data_timestamp is None:
            raise ValueError(
                "create_trigger_if_absent requires triggered status, rule_id, and data_timestamp"
            )

        with self.db.get_session() as session:
            query = select(AlertTriggerRecord).where(
                AlertTriggerRecord.rule_id == rule_id,
                AlertTriggerRecord.target == fields.get("target"),
                AlertTriggerRecord.status == "triggered",
                AlertTriggerRecord.data_timestamp == data_timestamp,
            )
            data_source = fields.get("data_source")
            if data_source is None:
                query = query.where(AlertTriggerRecord.data_source.is_(None))
            else:
                query = query.where(AlertTriggerRecord.data_source == data_source)

            existing = session.execute(
                query.order_by(AlertTriggerRecord.id.asc()).limit(1)
            ).scalar_one_or_none()
            if existing is not None:
                return existing, False

            row = AlertTriggerRecord(**fields)
            session.add(row)
            session.commit()
            session.refresh(row)
            return row, True

    @staticmethod
    def _validate_trigger_fields(fields: Dict[str, Any]) -> None:
        if not fields.get("target"):
            raise ValueError("alert trigger target is required")
        if not fields.get("status"):
            raise ValueError("alert trigger status is required")

    def record_notification_attempt(self, fields: Dict[str, Any]) -> AlertNotificationRecord:
        if not fields.get("channel"):
            raise ValueError("alert notification channel is required")

        with self.db.get_session() as session:
            row = AlertNotificationRecord(**fields)
            session.add(row)
            session.commit()
            session.refresh(row)
            return row

    def advance_state_and_enqueue(
        self,
        *,
        rule_id: int,
        target: str,
        severity: str,
        fingerprint: str,
        active: bool,
        trigger_fields: Dict[str, Any],
        payload: Dict[str, Any],
        channels: List[str],
        recovery_observations: int = 2,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Advance one alert state and atomically append its event/outbox rows."""

        if int(rule_id) <= 0:
            raise ValueError("stateful alert rule_id must be positive")
        if not target:
            raise ValueError("stateful alert target is required")
        now_value = now or datetime.now()
        recovery_required = max(1, int(recovery_observations))

        with self.db.get_session() as session:
            state = session.execute(
                select(AlertStateRecord)
                .where(AlertStateRecord.rule_id == rule_id, AlertStateRecord.target == target)
                .limit(1)
            ).scalar_one_or_none()
            if state is None:
                state = AlertStateRecord(
                    rule_id=rule_id,
                    target=target,
                    current_state="normal",
                    severity=severity,
                    state_version=0,
                    enter_count=0,
                    last_seen_count=0,
                    recovery_count=0,
                    last_seen_at=now_value,
                    created_at=now_value,
                    updated_at=now_value,
                )
                session.add(state)
                session.flush()

            state.last_seen_at = now_value
            state.last_seen_count = int(state.last_seen_count or 0) + 1
            state.updated_at = now_value
            event_status: Optional[str] = None

            if active:
                changed = (
                    state.current_state != "active"
                    or state.severity != severity
                    or state.fingerprint != fingerprint
                )
                if changed:
                    event_status = "triggered" if state.current_state != "active" else "updated"
                    state.current_state = "active"
                    state.severity = severity
                    state.fingerprint = fingerprint
                    state.state_version = int(state.state_version or 0) + 1
                    state.enter_count = int(state.enter_count or 0) + (1 if event_status == "triggered" else 0)
                    state.entered_at = now_value if event_status == "triggered" else state.entered_at
                state.recovery_count = 0
            elif state.current_state == "active":
                state.recovery_count = int(state.recovery_count or 0) + 1
                if state.recovery_count >= recovery_required:
                    event_status = "recovered"
                    state.current_state = "normal"
                    state.state_version = int(state.state_version or 0) + 1
                    state.recovery_count = 0
                    state.fingerprint = None
                    state.entered_at = None
            else:
                state.recovery_count = 0

            trigger = None
            outbox_rows: List[AlertOutboxRecord] = []
            event_key = None
            if event_status is not None:
                event_key = f"alert:{rule_id}:{target}:v{state.state_version}:{event_status}"
                fields = dict(trigger_fields)
                fields.update({"rule_id": rule_id, "target": target, "status": event_status})
                self._validate_trigger_fields(fields)
                trigger = AlertTriggerRecord(**fields)
                session.add(trigger)
                session.flush()

                event_payload = dict(payload)
                event_payload.update({
                    "event_id": event_key,
                    "trigger_id": int(trigger.id),
                    "rule_id": rule_id,
                    "target": target,
                    "state": state.current_state,
                    "event_type": event_status,
                    "severity": severity,
                    "state_version": int(state.state_version),
                })
                payload_json = json.dumps(event_payload, ensure_ascii=False, sort_keys=True, default=str)
                for channel in dict.fromkeys(str(item).strip().lower() for item in channels if str(item).strip()):
                    row = AlertOutboxRecord(
                        event_key=event_key,
                        trigger_id=int(trigger.id),
                        channel=channel[:32],
                        payload_json=payload_json,
                        status="pending",
                        attempt_count=0,
                        next_attempt_at=now_value,
                        created_at=now_value,
                        updated_at=now_value,
                    )
                    session.add(row)
                    outbox_rows.append(row)

            session.commit()
            session.refresh(state)
            if trigger is not None:
                session.refresh(trigger)
            for row in outbox_rows:
                session.refresh(row)
            return {
                "state": state,
                "trigger": trigger,
                "outbox": outbox_rows,
                "event_status": event_status,
                "event_key": event_key,
            }

    def get_state(self, *, rule_id: int, target: str) -> Optional[AlertStateRecord]:
        with self.db.get_session() as session:
            return session.execute(
                select(AlertStateRecord)
                .where(AlertStateRecord.rule_id == rule_id, AlertStateRecord.target == target)
                .limit(1)
            ).scalar_one_or_none()

    def enqueue_trigger_outbox(
        self,
        *,
        trigger_id: int,
        event_key: str,
        payload: Dict[str, Any],
        channels: List[str],
        now: Optional[datetime] = None,
    ) -> List[AlertOutboxRecord]:
        """Enqueue delivery for an existing legacy trigger without cloning rows."""
        now_value = now or datetime.now()
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        created: List[AlertOutboxRecord] = []
        with self.db.get_session() as session:
            for channel in dict.fromkeys(str(item).strip().lower() for item in channels if str(item).strip()):
                existing = session.execute(
                    select(AlertOutboxRecord)
                    .where(AlertOutboxRecord.event_key == event_key, AlertOutboxRecord.channel == channel)
                    .limit(1)
                ).scalar_one_or_none()
                if existing is not None:
                    continue
                row = AlertOutboxRecord(
                    event_key=event_key,
                    trigger_id=trigger_id,
                    channel=channel[:32],
                    payload_json=payload_json,
                    status="pending",
                    attempt_count=0,
                    next_attempt_at=now_value,
                    created_at=now_value,
                    updated_at=now_value,
                )
                session.add(row)
                created.append(row)
            session.commit()
            for row in created:
                session.refresh(row)
            return created

    def list_states(
        self,
        *,
        current_state: Optional[str] = None,
        rule_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[AlertStateRecord], int]:
        conditions = []
        if current_state:
            conditions.append(AlertStateRecord.current_state == current_state)
        if rule_id is not None:
            conditions.append(AlertStateRecord.rule_id == rule_id)
        where_clause = and_(*conditions) if conditions else True
        offset = (page - 1) * page_size
        with self.db.get_session() as session:
            total = session.execute(
                select(func.count(AlertStateRecord.id)).select_from(AlertStateRecord).where(where_clause)
            ).scalar() or 0
            rows = session.execute(
                select(AlertStateRecord)
                .where(where_clause)
                .order_by(desc(AlertStateRecord.updated_at), desc(AlertStateRecord.id))
                .offset(offset)
                .limit(page_size)
            ).scalars().all()
            return list(rows), int(total)

    def list_outbox(
        self,
        *,
        status: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[AlertOutboxRecord], int]:
        conditions = [AlertOutboxRecord.status == status] if status else []
        where_clause = and_(*conditions) if conditions else True
        offset = (page - 1) * page_size
        with self.db.get_session() as session:
            total = session.execute(
                select(func.count(AlertOutboxRecord.id)).select_from(AlertOutboxRecord).where(where_clause)
            ).scalar() or 0
            rows = session.execute(
                select(AlertOutboxRecord)
                .where(where_clause)
                .order_by(desc(AlertOutboxRecord.updated_at), desc(AlertOutboxRecord.id))
                .offset(offset)
                .limit(page_size)
            ).scalars().all()
            return list(rows), int(total)

    def get_outbox(self, outbox_id: int) -> Optional[AlertOutboxRecord]:
        with self.db.get_session() as session:
            return session.get(AlertOutboxRecord, outbox_id)

    def lease_due_outbox(
        self,
        *,
        now: Optional[datetime] = None,
        limit: int = 20,
        lease_seconds: int = 60,
    ) -> List[AlertOutboxRecord]:
        now_value = now or datetime.now()
        lease_until = now_value + timedelta(seconds=max(1, int(lease_seconds)))
        safe_limit = max(1, min(int(limit), 100))
        with self.db.get_session() as session:
            rows = session.execute(
                select(AlertOutboxRecord)
                .where(
                    AlertOutboxRecord.status.in_(("pending", "retry", "processing")),
                    AlertOutboxRecord.next_attempt_at <= now_value,
                    or_(AlertOutboxRecord.lease_until.is_(None), AlertOutboxRecord.lease_until <= now_value),
                )
                .order_by(AlertOutboxRecord.next_attempt_at.asc(), AlertOutboxRecord.id.asc())
                .limit(safe_limit)
            ).scalars().all()
            for row in rows:
                row.status = "processing"
                row.lease_until = lease_until
                row.updated_at = now_value
            session.commit()
            for row in rows:
                session.refresh(row)
            return list(rows)

    def finish_outbox_attempt(
        self,
        *,
        outbox_id: int,
        success: bool,
        error_code: Optional[str],
        retryable: bool,
        latency_ms: Optional[int],
        diagnostics: Optional[str],
        record_attempt: bool = True,
        now: Optional[datetime] = None,
        retry_delays_minutes: Tuple[int, ...] = (1, 5, 30, 120),
    ) -> AlertOutboxRecord:
        now_value = now or datetime.now()
        with self.db.get_session() as session:
            row = session.get(AlertOutboxRecord, outbox_id)
            if row is None:
                raise ValueError(f"alert outbox row not found: {outbox_id}")
            row.attempt_count = int(row.attempt_count or 0) + 1
            if record_attempt:
                session.add(AlertNotificationRecord(
                    trigger_id=row.trigger_id,
                    channel=row.channel,
                    attempt=row.attempt_count,
                    success=bool(success),
                    error_code=error_code,
                    retryable=bool(retryable),
                    latency_ms=latency_ms,
                    diagnostics=diagnostics,
                    created_at=now_value,
                ))
            if success:
                row.status = "sent"
                row.delivered_at = now_value
                row.next_attempt_at = now_value
                row.last_error = None
            elif retryable and row.attempt_count <= len(retry_delays_minutes):
                row.status = "retry"
                row.next_attempt_at = now_value + timedelta(
                    minutes=retry_delays_minutes[row.attempt_count - 1]
                )
                row.last_error = diagnostics or error_code
            else:
                row.status = "dead_letter"
                row.next_attempt_at = now_value
                row.last_error = diagnostics or error_code
            row.lease_until = None
            row.updated_at = now_value
            session.commit()
            session.refresh(row)
            return row

    def retry_dead_letter(self, outbox_id: int, *, now: Optional[datetime] = None) -> AlertOutboxRecord:
        now_value = now or datetime.now()
        with self.db.get_session() as session:
            row = session.get(AlertOutboxRecord, outbox_id)
            if row is None:
                raise ValueError(f"alert outbox row not found: {outbox_id}")
            if row.status != "dead_letter":
                raise ValueError("only dead_letter outbox rows can be retried")
            row.status = "pending"
            row.attempt_count = 0
            row.next_attempt_at = now_value
            row.lease_until = None
            row.last_error = None
            row.updated_at = now_value
            session.commit()
            session.refresh(row)
            return row

    def get_active_cooldown(
        self,
        *,
        rule_id: int,
        target: str,
        severity: Optional[str],
        now: Optional[datetime] = None,
    ) -> Optional[AlertCooldownRecord]:
        now_value = now or datetime.now()
        with self.db.get_session() as session:
            return session.execute(
                select(AlertCooldownRecord)
                .where(
                    AlertCooldownRecord.rule_id == rule_id,
                    AlertCooldownRecord.target == target,
                    AlertCooldownRecord.severity == severity,
                    AlertCooldownRecord.state == "active",
                    AlertCooldownRecord.cooldown_until > now_value,
                )
                .order_by(desc(AlertCooldownRecord.cooldown_until), desc(AlertCooldownRecord.id))
                .limit(1)
            ).scalar_one_or_none()

    def upsert_cooldown(
        self,
        *,
        rule_id: int,
        rule_key: Optional[str],
        target: str,
        severity: Optional[str],
        last_triggered_at: datetime,
        cooldown_until: datetime,
        reason: Optional[str] = None,
        state: str = "active",
    ) -> AlertCooldownRecord:
        with self.db.get_session() as session:
            row = session.execute(
                select(AlertCooldownRecord)
                .where(
                    AlertCooldownRecord.rule_id == rule_id,
                    AlertCooldownRecord.target == target,
                    AlertCooldownRecord.severity == severity,
                )
                .limit(1)
            ).scalar_one_or_none()
            if row is None:
                row = AlertCooldownRecord(
                    rule_id=rule_id,
                    rule_key=rule_key,
                    target=target,
                    severity=severity,
                )
                session.add(row)
            row.rule_key = rule_key
            row.last_triggered_at = last_triggered_at
            row.cooldown_until = cooldown_until
            row.reason = reason
            row.state = state
            row.updated_at = datetime.now()
            session.commit()
            session.refresh(row)
            return row

    def get_rule_cooldown_summary(
        self,
        *,
        rule_id: int,
        target: str,
        severity: Optional[str],
    ) -> Optional[AlertCooldownRecord]:
        with self.db.get_session() as session:
            return session.execute(
                select(AlertCooldownRecord)
                .where(
                    AlertCooldownRecord.rule_id == rule_id,
                    AlertCooldownRecord.target == target,
                    AlertCooldownRecord.severity == severity,
                )
                .order_by(desc(AlertCooldownRecord.updated_at), desc(AlertCooldownRecord.id))
                .limit(1)
            ).scalar_one_or_none()

    def list_triggers(
        self,
        *,
        rule_id: Optional[int] = None,
        target: Optional[str] = None,
        status: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[AlertTriggerRecord], int]:
        conditions = []
        if rule_id is not None:
            conditions.append(AlertTriggerRecord.rule_id == rule_id)
        if target:
            conditions.append(AlertTriggerRecord.target == target)
        if status:
            conditions.append(AlertTriggerRecord.status == status)

        where_clause = and_(*conditions) if conditions else True
        offset = (page - 1) * page_size
        with self.db.get_session() as session:
            total = session.execute(
                select(func.count(AlertTriggerRecord.id)).select_from(AlertTriggerRecord).where(where_clause)
            ).scalar() or 0
            rows = session.execute(
                select(AlertTriggerRecord)
                .where(where_clause)
                .order_by(desc(AlertTriggerRecord.triggered_at), desc(AlertTriggerRecord.id))
                .offset(offset)
                .limit(page_size)
            ).scalars().all()
            return list(rows), int(total)

    def list_notifications(
        self,
        *,
        trigger_id: Optional[int] = None,
        channel: Optional[str] = None,
        success: Optional[bool] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[AlertNotificationRecord], int]:
        conditions = []
        if trigger_id is not None:
            conditions.append(AlertNotificationRecord.trigger_id == trigger_id)
        if channel:
            conditions.append(AlertNotificationRecord.channel == channel)
        if success is not None:
            conditions.append(AlertNotificationRecord.success.is_(success))

        where_clause = and_(*conditions) if conditions else True
        offset = (page - 1) * page_size
        with self.db.get_session() as session:
            total = session.execute(
                select(func.count(AlertNotificationRecord.id))
                .select_from(AlertNotificationRecord)
                .where(where_clause)
            ).scalar() or 0
            rows = session.execute(
                select(AlertNotificationRecord)
                .where(where_clause)
                .order_by(desc(AlertNotificationRecord.created_at), desc(AlertNotificationRecord.id))
                .offset(offset)
                .limit(page_size)
            ).scalars().all()
            return list(rows), int(total)
