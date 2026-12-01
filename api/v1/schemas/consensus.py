# -*- coding: utf-8 -*-
"""Public API schemas for anonymous multi-model consensus."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field


ConsensusStatus = Literal[
    "created", "collecting", "judging", "complete", "incomplete", "judge_failed", "blocked"
]


class ConsensusRunCreateRequest(BaseModel):
    evidence_pack_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    subject_market: Literal["cn", "hk"]
    subject_symbol: str = Field(min_length=1, max_length=32)
    analysis_mode: Literal["light", "close_deep", "event"]
    provider_ids: tuple[str, str, str]
    judge_provider_id: str = Field(min_length=1, max_length=128)
    trigger_event_key: Optional[str] = Field(default=None, min_length=1, max_length=256)


class ConsensusResultItem(BaseModel):
    run_id: int
    status: Literal["complete", "incomplete", "judge_failed", "blocked"]
    direction: Optional[Literal["bullish", "neutral", "bearish", "avoid"]] = None
    confidence: Optional[float] = None
    agreement: List[str] = Field(default_factory=list)
    dissent: List[str] = Field(default_factory=list)
    strongest_dissent: Optional[str] = None
    invalidation_conditions: List[str] = Field(default_factory=list)
    next_checks: List[str] = Field(default_factory=list)
    evidence_pack_hash: str


class EvidenceQualityItem(BaseModel):
    evidence_pack_hash: str
    as_of: str
    quality_status: str
    overall_score: Optional[int] = None
    level: Optional[str] = None
    limitations: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    stale_fields: List[str] = Field(default_factory=list)
    fallback_fields: List[str] = Field(default_factory=list)
    conflicts: List[str] = Field(default_factory=list)


class ModelOpinionItem(BaseModel):
    anonymous_label: Optional[Literal["A", "B", "C"]] = None
    status: str
    stance: Optional[Literal["bullish", "neutral", "bearish", "avoid"]] = None
    confidence: Optional[float] = None
    horizon: Optional[str] = None
    thesis: List[str] = Field(default_factory=list)
    evidence_refs: List[str] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)
    invalidation_conditions: List[str] = Field(default_factory=list)
    next_checks: List[str] = Field(default_factory=list)
    provider_id: Optional[str] = None
    model_name: Optional[str] = None
    backend_name: Optional[str] = None
    usage: Dict[str, int] = Field(default_factory=dict)
    estimated_cost_cny: str = "0"
    actual_cost_cny: Optional[str] = None
    latency_ms: Optional[int] = None
    error_code: Optional[str] = None


class ConsensusDecisionAuditItem(BaseModel):
    guardrail_state: str
    guardrail_reasons: List[str] = Field(default_factory=list)
    judge_status: str
    judge_provider_id: Optional[str] = None
    judge_model: Optional[str] = None
    judge_backend: Optional[str] = None
    usage: Dict[str, int] = Field(default_factory=dict)
    estimated_cost_cny: str = "0"
    actual_cost_cny: Optional[str] = None
    latency_ms: Optional[int] = None
    error_code: Optional[str] = None


class ConsensusRunSummary(BaseModel):
    id: int
    evidence_pack_hash: str
    subject_market: Literal["cn", "hk"]
    subject_symbol: str
    analysis_mode: Literal["light", "close_deep", "event"]
    status: ConsensusStatus
    required_count: int
    opinion_count: int = 0
    estimated_cost_cny: str = "0"
    actual_cost_cny: Optional[str] = None
    error_summary: Optional[str] = None
    started_at: str
    finished_at: Optional[str] = None


class ConsensusRunDetail(ConsensusRunSummary):
    evidence: EvidenceQualityItem
    opinions: List[ModelOpinionItem] = Field(default_factory=list)
    result: Optional[ConsensusResultItem] = None
    decision_audit: Optional[ConsensusDecisionAuditItem] = None


class ConsensusRunListResponse(BaseModel):
    items: List[ConsensusRunSummary] = Field(default_factory=list)
    total: int
    page: int
    page_size: int
