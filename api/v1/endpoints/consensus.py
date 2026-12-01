# -*- coding: utf-8 -*-
"""Read and manually start persisted Stock Desk consensus runs."""

from __future__ import annotations

from decimal import Decimal
from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.deps import get_database_manager
from api.v1.schemas.common import ErrorResponse
from api.v1.schemas.consensus import (
    ConsensusDecisionAuditItem,
    ConsensusResultItem,
    ConsensusRunCreateRequest,
    ConsensusRunDetail,
    ConsensusRunListResponse,
    ConsensusRunSummary,
    EvidenceQualityItem,
    ModelOpinionItem,
)
from src.config import Config, get_config
from src.repositories.consensus_repo import ConsensusRepository
from src.services.consensus_contracts import ConsensusRequest
from src.services.evidence_pack_service import EvidencePackService
from src.services.monitoring_orchestrator import create_runtime_monitoring_orchestrator
from src.storage import DatabaseManager
from src.utils.sanitize import sanitize_diagnostic_text


logger = logging.getLogger(__name__)
router = APIRouter()


def get_consensus_service(request: Request):
    """Reuse one runtime consensus service per API process."""

    service = getattr(request.app.state, "stock_desk_consensus_service", None)
    if service is None:
        orchestrator = getattr(request.app.state, "stock_desk_monitoring_orchestrator", None)
        if orchestrator is None:
            orchestrator = create_runtime_monitoring_orchestrator(get_config)
            request.app.state.stock_desk_monitoring_orchestrator = orchestrator
        service = orchestrator.consensus_service
        request.app.state.stock_desk_consensus_service = service
    return service


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _cost(value: int | None) -> str | None:
    if value is None:
        return None
    return format(Decimal(int(value)) / Decimal(10000), "f")


def _json_object(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    parsed = json.loads(value)
    return parsed if isinstance(parsed, dict) else {}


def _json_list(value: str | None) -> list[Any]:
    if not value:
        return []
    parsed = json.loads(value)
    return parsed if isinstance(parsed, list) else []


def _summary(repository: ConsensusRepository, row) -> ConsensusRunSummary:
    return ConsensusRunSummary(
        id=row.id,
        evidence_pack_hash=row.evidence_pack_hash,
        subject_market=row.subject_market,
        subject_symbol=row.subject_symbol,
        analysis_mode=row.analysis_mode,
        status=row.status,
        required_count=row.required_count,
        opinion_count=len(repository.list_opinions(row.id)),
        estimated_cost_cny=_cost(row.estimated_cost_cny_10000) or "0",
        actual_cost_cny=_cost(row.actual_cost_cny_10000),
        error_summary=sanitize_diagnostic_text(row.error_summary) or None,
        started_at=_iso(row.started_at),
        finished_at=_iso(row.finished_at),
    )


def _quality(evidence) -> EvidenceQualityItem:
    pack = evidence.pack
    stale_fields: list[str] = []
    fallback_fields: list[str] = []
    for block_name, block in pack.blocks.items():
        block_path = f"/blocks/{block_name}"
        if block.status.value == "stale":
            stale_fields.append(block_path)
        if block.status.value == "fallback":
            fallback_fields.append(block_path)
        for item_name, item in block.items.items():
            item_path = f"{block_path}/items/{item_name}"
            if item.status.value == "stale":
                stale_fields.append(item_path)
            if item.status.value == "fallback":
                fallback_fields.append(item_path)
    raw_conflicts = pack.data_quality.metadata.get("conflicts") or []
    conflicts = (
        [str(item) for item in raw_conflicts if str(item).strip()]
        if isinstance(raw_conflicts, (list, tuple))
        else []
    )
    return EvidenceQualityItem(
        evidence_pack_hash=evidence.sha256,
        as_of=evidence.pack.created_at.isoformat(),
        quality_status=pack.data_quality.level or "unknown",
        overall_score=pack.data_quality.overall_score,
        level=pack.data_quality.level,
        limitations=list(pack.data_quality.limitations),
        warnings=list(pack.data_quality.warnings),
        stale_fields=stale_fields,
        fallback_fields=fallback_fields,
        conflicts=conflicts,
    )


def _opinion(row, *, reveal_audit: bool) -> ModelOpinionItem:
    payload = _json_object(row.opinion_json)
    return ModelOpinionItem(
        anonymous_label=row.anonymous_label,
        status=row.status,
        stance=payload.get("stance"),
        confidence=payload.get("confidence"),
        horizon=payload.get("horizon"),
        thesis=payload.get("thesis") or [],
        evidence_refs=payload.get("evidence_refs") or [],
        risks=payload.get("risks") or [],
        invalidation_conditions=payload.get("invalidation_conditions") or [],
        next_checks=payload.get("next_checks") or [],
        provider_id=row.provider_id if reveal_audit else None,
        model_name=row.model_name if reveal_audit else None,
        backend_name=row.backend_name if reveal_audit else None,
        usage={key: int(value) for key, value in _json_object(row.usage_json).items()},
        estimated_cost_cny=_cost(row.estimated_cost_cny_10000) or "0",
        actual_cost_cny=_cost(row.actual_cost_cny_10000),
        latency_ms=row.latency_ms,
        error_code=row.error_code,
    )


def _result(row, decision) -> ConsensusResultItem | None:
    if decision is not None:
        return ConsensusResultItem(**_json_object(decision.decision_json))
    if row.status in {"incomplete", "judge_failed"}:
        return ConsensusResultItem(
            run_id=row.id,
            status=row.status,
            evidence_pack_hash=row.evidence_pack_hash,
        )
    return None


def _decision_audit(decision, *, reveal_audit: bool) -> ConsensusDecisionAuditItem | None:
    if decision is None:
        return None
    return ConsensusDecisionAuditItem(
        guardrail_state=decision.guardrail_state,
        guardrail_reasons=[str(item) for item in _json_list(decision.guardrail_reasons_json)],
        judge_status=decision.judge_status,
        judge_provider_id=decision.judge_provider_id if reveal_audit else None,
        judge_model=decision.judge_model if reveal_audit else None,
        judge_backend=decision.judge_backend if reveal_audit else None,
        usage={key: int(value) for key, value in _json_object(decision.usage_json).items()},
        estimated_cost_cny=_cost(decision.estimated_cost_cny_10000) or "0",
        actual_cost_cny=_cost(decision.actual_cost_cny_10000),
        latency_ms=decision.latency_ms,
        error_code=decision.error_code,
    )


def _same_manual_request(row, request: ConsensusRequest) -> bool:
    try:
        provider_ids = tuple(json.loads(row.provider_ids_json))
    except (TypeError, json.JSONDecodeError):
        return False
    return (
        row.evidence_pack_hash == request.evidence_pack_hash
        and row.analysis_mode == request.analysis_mode
        and provider_ids == tuple(request.provider_ids)
        and row.judge_provider_id == request.judge_provider_id
        and row.trigger_event_key == request.trigger_event_key
    )


def _detail(
    repository: ConsensusRepository,
    evidence_service: EvidencePackService,
    run_id: int,
    *,
    reveal_audit: bool,
) -> ConsensusRunDetail:
    row = repository.get_run(run_id)
    summary = _summary(repository, row)
    decision = repository.get_decision(row.id)
    return ConsensusRunDetail(
        **summary.model_dump(),
        evidence=_quality(evidence_service.get(row.evidence_pack_hash)),
        opinions=[_opinion(item, reveal_audit=reveal_audit) for item in repository.list_opinions(row.id)],
        result=_result(row, decision),
        decision_audit=_decision_audit(decision, reveal_audit=reveal_audit),
    )


@router.post(
    "/runs",
    response_model=ConsensusRunDetail,
    responses={400: {"model": ErrorResponse}, 404: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Run consensus against an existing immutable evidence pack",
)
def create_run(
    payload: ConsensusRunCreateRequest,
    http_request: Request,
    db: DatabaseManager = Depends(get_database_manager),
    config: Config = Depends(get_config),
) -> ConsensusRunDetail:
    try:
        request = ConsensusRequest(**payload.model_dump())
        repository = ConsensusRepository(db)
        evidence_service = EvidencePackService(db)
        evidence_service.get(request.evidence_pack_hash)
        if request.trigger_event_key is not None:
            if request.analysis_mode != "event":
                raise ValueError("trigger_event_key requires event analysis mode")
            existing = repository.find_trigger_event_run(
                subject_market=request.subject_market,
                subject_symbol=request.subject_symbol,
                trigger_event_key=request.trigger_event_key,
            )
            if existing is not None and (
                existing.status not in {"created", "collecting", "judging"}
                or not _same_manual_request(existing, request)
            ):
                return _detail(
                    repository,
                    evidence_service,
                    existing.id,
                    reveal_audit=False,
                )
        else:
            latest = repository.latest_guarded_run(
                subject_market=request.subject_market,
                subject_symbol=request.subject_symbol,
            )
            if latest is not None and _same_manual_request(latest, request):
                return _detail(repository, evidence_service, latest.id, reveal_audit=False)
            cooldown = timedelta(minutes=int(config.stock_desk_llm_symbol_cooldown_minutes))
            finished_at = latest.finished_at if latest is not None else None
            if finished_at is not None and datetime.now(timezone.utc) - finished_at < cooldown:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error": "symbol_cooldown",
                        "message": "A recent guarded consensus run is still inside symbol cooldown",
                    },
                )
        result = get_consensus_service(http_request).run(request)
        return _detail(
            repository,
            evidence_service,
            result.run_id,
            reveal_audit=False,
        )
    except HTTPException:
        raise
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "message": sanitize_diagnostic_text(str(exc)) or "Resource not found"},
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "validation_error", "message": sanitize_diagnostic_text(str(exc)) or "Invalid request"},
        )
    except Exception as exc:
        logger.error("Create consensus run failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail={"error": "internal_error", "message": "Create consensus run failed"})


@router.get("/runs", response_model=ConsensusRunListResponse, summary="List consensus runs")
def list_runs(
    subject_market: str | None = Query(None),
    subject_symbol: str | None = Query(None),
    status: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: DatabaseManager = Depends(get_database_manager),
) -> ConsensusRunListResponse:
    repository = ConsensusRepository(db)
    rows, total = repository.list_runs(
        subject_market=subject_market,
        subject_symbol=subject_symbol,
        status=status,
        page=page,
        page_size=page_size,
    )
    return ConsensusRunListResponse(
        items=[_summary(repository, row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/runs/{run_id}",
    response_model=ConsensusRunDetail,
    responses={404: {"model": ErrorResponse}},
    summary="Get consensus details and safe audit fields",
)
def get_run(
    run_id: int,
    reveal_audit: bool = Query(False),
    db: DatabaseManager = Depends(get_database_manager),
) -> ConsensusRunDetail:
    try:
        return _detail(
            ConsensusRepository(db),
            EvidencePackService(db),
            run_id,
            reveal_audit=reveal_audit,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "message": sanitize_diagnostic_text(str(exc)) or "Resource not found"},
        )
