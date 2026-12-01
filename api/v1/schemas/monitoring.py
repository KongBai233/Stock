# -*- coding: utf-8 -*-
"""Public API schemas for monitoring execution and health."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from api.v1.schemas.market_phase import MarketPhaseSummary


class MonitoringRunItem(BaseModel):
    id: int
    lane: str
    market: str
    target: str
    scheduled_slot: str
    status: str
    started_at: str
    finished_at: Optional[str] = None
    evidence_pack_id: Optional[int] = None
    consensus_run_id: Optional[int] = None
    diagnostics: Dict[str, Any] = Field(default_factory=dict)


class MonitoringRunListResponse(BaseModel):
    items: List[MonitoringRunItem] = Field(default_factory=list)
    total: int


class MonitoringCursorItem(BaseModel):
    job_key: str
    last_scheduled_slot: Optional[str] = None
    last_started_at: Optional[str] = None
    last_success_at: Optional[str] = None
    last_error: Optional[str] = None
    updated_at: str


class MonitoringStatusResponse(BaseModel):
    market_sessions: List[MarketPhaseSummary] = Field(default_factory=list)
    enabled: bool
    cursors: List[MonitoringCursorItem] = Field(default_factory=list)
    run_counts: Dict[str, int] = Field(default_factory=dict)
    alert_states: Dict[str, int] = Field(default_factory=dict)
    outbox: Dict[str, int] = Field(default_factory=dict)


class MonitoringRunDueResponse(BaseModel):
    runs: List[Dict[str, Any]] = Field(default_factory=list)
