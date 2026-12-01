# -*- coding: utf-8 -*-
"""Stock Desk monitoring health, history, and manual due-run API."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.deps import get_config_dep, get_database_manager
from api.v1.schemas.common import ErrorResponse
from api.v1.schemas.monitoring import (
    MonitoringCursorItem,
    MonitoringRunDueResponse,
    MonitoringRunItem,
    MonitoringRunListResponse,
    MonitoringStatusResponse,
)
from src.config import Config, get_config
from src.core.trading_calendar import build_market_phase_context
from src.repositories.alert_repo import AlertRepository
from src.repositories.monitoring_repo import MonitoringRepository
from src.services.monitoring_orchestrator import create_runtime_monitoring_orchestrator
from src.storage import DatabaseManager
from src.utils.sanitize import sanitize_decision_signal_payload, sanitize_diagnostic_text


logger = logging.getLogger(__name__)
router = APIRouter()


def get_monitoring_orchestrator(request: Request):
    """Reuse one runtime orchestrator while preserving database cursor idempotency."""

    orchestrator = getattr(request.app.state, "stock_desk_monitoring_orchestrator", None)
    if orchestrator is None:
        orchestrator = create_runtime_monitoring_orchestrator(get_config)
        request.app.state.stock_desk_monitoring_orchestrator = orchestrator
    return orchestrator


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _run_item(row) -> MonitoringRunItem:
    try:
        diagnostics = json.loads(row.diagnostics_json or "{}")
    except (TypeError, json.JSONDecodeError):
        diagnostics = {}
    safe_diagnostics = sanitize_decision_signal_payload(diagnostics)
    return MonitoringRunItem(
        id=row.id,
        lane=row.lane,
        market=row.market,
        target=row.target,
        scheduled_slot=_iso(row.scheduled_slot),
        status=row.status,
        started_at=_iso(row.started_at),
        finished_at=_iso(row.finished_at),
        evidence_pack_id=row.evidence_pack_id,
        consensus_run_id=row.consensus_run_id,
        diagnostics=safe_diagnostics if isinstance(safe_diagnostics, dict) else {},
    )


@router.get("/runs", response_model=MonitoringRunListResponse, summary="List recent monitor runs")
def list_runs(
    limit: int = Query(100, ge=1, le=1000),
    db: DatabaseManager = Depends(get_database_manager),
) -> MonitoringRunListResponse:
    rows = MonitoringRepository(db).list_recent_runs(limit=limit)
    return MonitoringRunListResponse(items=[_run_item(row) for row in rows], total=len(rows))


@router.get("/status", response_model=MonitoringStatusResponse, summary="Get monitor and alert delivery health")
def get_status(
    config: Config = Depends(get_config_dep),
    db: DatabaseManager = Depends(get_database_manager),
) -> MonitoringStatusResponse:
    repository = MonitoringRepository(db)
    runs = repository.list_recent_runs(limit=1000)
    cursors = repository.list_cursors(limit=1000)
    run_counts = Counter(row.status for row in runs)
    alert_repo = AlertRepository(db)
    _, state_total = alert_repo.list_states(page=1, page_size=1)
    _, active_total = alert_repo.list_states(current_state="active", page=1, page_size=1)
    outbox_counts = {}
    for status in ("pending", "processing", "retry", "sent", "dead_letter"):
        _, count = alert_repo.list_outbox(status=status, page=1, page_size=1)
        outbox_counts[status] = count
    outbox_counts["total"] = sum(outbox_counts.values())
    now = datetime.now(timezone.utc)
    market_sessions = [
        build_market_phase_context(market=market, current_time=now).to_dict()
        for market in ("cn", "hk")
    ]
    return MonitoringStatusResponse(
        market_sessions=market_sessions,
        enabled=bool(getattr(config, "stock_desk_monitor_enabled", False)),
        cursors=[MonitoringCursorItem(
            job_key=row.job_key,
            last_scheduled_slot=_iso(row.last_scheduled_slot),
            last_started_at=_iso(row.last_started_at),
            last_success_at=_iso(row.last_success_at),
            last_error=sanitize_diagnostic_text(row.last_error) or None,
            updated_at=_iso(row.updated_at),
        ) for row in cursors],
        run_counts=dict(run_counts),
        alert_states={
            "total": state_total,
            "active": active_total,
            "normal": max(0, state_total - active_total),
        },
        outbox=outbox_counts,
    )


@router.post(
    "/run-due",
    response_model=MonitoringRunDueResponse,
    responses={500: {"model": ErrorResponse}},
    summary="Run due monitoring slots without bypassing cursor guards",
)
def run_due(orchestrator=Depends(get_monitoring_orchestrator)) -> MonitoringRunDueResponse:
    try:
        payload = sanitize_decision_signal_payload(list(orchestrator.run_due()))
        return MonitoringRunDueResponse(runs=payload if isinstance(payload, list) else [])
    except Exception as exc:
        logger.error("Run due monitoring failed: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={"error": "internal_error", "message": "Run due monitoring failed"},
        )
