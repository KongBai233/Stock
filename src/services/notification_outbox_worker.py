# -*- coding: utf-8 -*-
"""Persistent notification outbox delivery worker."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Any, Callable, Dict, Optional

from src.repositories.alert_repo import AlertRepository
from src.storage import DatabaseManager
from src.utils.sanitize import sanitize_diagnostic_text

logger = logging.getLogger(__name__)

OUTBOX_RETRY_DELAYS_MINUTES = (1, 5, 30, 120)
OUTBOX_MAX_ATTEMPTS = 5


class NotificationOutboxWorker:
    """Lease due alert messages and persist every delivery attempt."""

    def __init__(
        self,
        *,
        db_manager: Optional[DatabaseManager] = None,
        repository: Optional[AlertRepository] = None,
        notifier: Optional[Any] = None,
        now_provider: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.db = db_manager or DatabaseManager.get_instance()
        self.repo = repository or AlertRepository(self.db)
        self.notifier = notifier
        self.now_provider = now_provider or datetime.now

    def run_once(self, *, limit: int = 20) -> Dict[str, int]:
        stats = {
            "leased": 0,
            "sent": 0,
            "retry": 0,
            "dead_letter": 0,
            "external_attempts": 0,
            "external_sent": 0,
        }
        rows = self.repo.lease_due_outbox(now=self.now_provider(), limit=limit)
        stats["leased"] = len(rows)
        for row in rows:
            is_external = row.channel != "station"
            if is_external:
                stats["external_attempts"] += 1
            started = time.perf_counter()
            attempts = []
            try:
                payload = self._load_payload(row.payload_json)
                success, error_code, retryable, diagnostics, attempts = self._deliver(row.channel, payload)
            except Exception as exc:  # noqa: BLE001 - one row must not block the queue.
                success = False
                error_code = "exception"
                retryable = True
                diagnostics = sanitize_diagnostic_text(str(exc) or "notification outbox delivery failed")
                attempts = [{
                    "channel": "__dispatch__",
                    "success": False,
                    "error_code": error_code,
                    "retryable": True,
                    "diagnostics": diagnostics,
                }]
            latency_ms = max(0, int((time.perf_counter() - started) * 1000))
            for attempt in attempts:
                self.repo.record_notification_attempt({
                    "trigger_id": int(row.trigger_id),
                    "channel": str(attempt.get("channel") or "__dispatch__")[:32],
                    "attempt": int(row.attempt_count or 0) + 1,
                    "success": bool(attempt.get("success")),
                    "error_code": attempt.get("error_code"),
                    "retryable": bool(attempt.get("retryable")),
                    "latency_ms": attempt.get("latency_ms", latency_ms),
                    "diagnostics": sanitize_diagnostic_text(attempt.get("diagnostics") or diagnostics),
                })
            finished = self.repo.finish_outbox_attempt(
                outbox_id=int(row.id),
                success=success,
                error_code=error_code,
                retryable=retryable,
                latency_ms=latency_ms,
                diagnostics=diagnostics,
                record_attempt=False,
                now=self.now_provider(),
                retry_delays_minutes=OUTBOX_RETRY_DELAYS_MINUTES,
            )
            if finished.status == "sent":
                stats["sent"] += 1
                if is_external:
                    stats["external_sent"] += 1
            elif finished.status == "retry":
                stats["retry"] += 1
            else:
                stats["dead_letter"] += 1
                logger.error(
                    "[AlertOutboxHealth] delivery entered dead_letter: id=%s event=%s channel=%s attempts=%s",
                    finished.id,
                    finished.event_key,
                    finished.channel,
                    finished.attempt_count,
                )
        return stats

    @staticmethod
    def _load_payload(raw: str) -> Dict[str, Any]:
        payload = json.loads(raw or "{}")
        if not isinstance(payload, dict):
            raise ValueError("alert outbox payload must be an object")
        return payload

    def _deliver(
        self,
        channel: str,
        payload: Dict[str, Any],
    ) -> tuple[bool, Optional[str], bool, Optional[str], list[Dict[str, Any]]]:
        if channel == "station":
            return True, None, False, "persisted to alert station", []
        if channel != "wecom":
            return False, "unsupported_channel", False, "unsupported alert outbox channel", []

        from src.notification import NotificationBuilder, NotificationChannel, NotificationService

        notifier = self.notifier or NotificationService()
        title = f"Event Alert | {payload.get('target') or '?'}"
        prebuilt_content = payload.get("content")
        content = str(prebuilt_content or payload.get("reason") or "Alert state changed")
        event_id = str(payload.get("event_id") or "")
        if event_id and "Event ID:" not in content:
            content = f"{content}\n\nEvent ID: `{event_id}`"
        alert_text = (
            content
            if prebuilt_content
            else NotificationBuilder.build_simple_alert(
                title=title,
                content=content,
                alert_type="warning",
            )
        )
        if isinstance(notifier, NotificationService):
            if NotificationChannel.WECHAT not in notifier.get_available_channels():
                attempt = {
                    "channel": "__no_channel__",
                    "success": False,
                    "error_code": "no_channel",
                    "retryable": False,
                    "diagnostics": "enterprise wechat is not configured",
                }
                return False, "no_channel", False, attempt["diagnostics"], [attempt]
            success = bool(notifier.send_to_wechat(alert_text))
            attempt = {
                "channel": "wechat",
                "success": success,
                "error_code": None if success else "send_failed",
                "retryable": not success,
                "diagnostics": None if success else "enterprise wechat delivery failed",
            }
            return (
                success,
                None if success else "send_failed",
                not success,
                attempt["diagnostics"],
                [attempt],
            )
        dispatch = notifier.send_with_results(
            alert_text,
            route_type="alert",
            severity=str(payload.get("severity") or "warning"),
            dedup_key=event_id or None,
        )
        channel_results = list(dispatch.channel_results or [])
        if not channel_results:
            status = str(dispatch.status or "unknown")
            synthetic_channel = {
                "noise_suppressed": "__noise_suppressed__",
                "no_channel": "__no_channel__",
            }.get(status, "__dispatch__")
            channel_results = [type("Attempt", (), {
                "channel": synthetic_channel,
                "success": bool(dispatch.success),
                "error_code": None if dispatch.success else status,
                "retryable": status not in {"noise_suppressed", "no_channel"},
                "latency_ms": None,
                "diagnostics": dispatch.message,
            })()]
        attempts = [{
            "channel": item.channel,
            "success": bool(item.success),
            "error_code": item.error_code,
            "retryable": bool(item.retryable),
            "latency_ms": item.latency_ms,
            "diagnostics": item.diagnostics,
        } for item in channel_results]
        if bool(dispatch.success):
            return True, None, False, sanitize_diagnostic_text(dispatch.message), attempts
        error_code = str(dispatch.status or "send_failed")
        retryable = error_code not in {"no_channel", "noise_suppressed"}
        diagnostics = sanitize_diagnostic_text(dispatch.message or error_code)
        return False, error_code, retryable, diagnostics, attempts
