# -*- coding: utf-8 -*-
"""Deterministic fail-closed rules for public consensus results."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from src.schemas.analysis_context_pack import (
    AnalysisContextPack,
    ContextFieldStatus,
)
from src.services.consensus_contracts import ConsensusResult, ModelOpinion


_EXPECTED_CURRENCY = {"cn": "CNY", "hk": "HKD"}
_OPPOSITE_STANCES = {
    "bullish": {"bearish", "avoid"},
    "bearish": {"bullish"},
    "neutral": set(),
    "avoid": {"bullish"},
}


@dataclass(frozen=True)
class ConsensusGuardrailOutcome:
    raw_result: ConsensusResult
    result: ConsensusResult
    state: str
    reasons: tuple[str, ...]


def apply_consensus_guardrail(
    raw_result: ConsensusResult,
    *,
    evidence: AnalysisContextPack,
    opinions: Sequence[ModelOpinion],
) -> ConsensusGuardrailOutcome:
    """Apply evidence and dissent rules without inventing a new conclusion."""

    if not isinstance(raw_result, ConsensusResult) or raw_result.status != "complete":
        raise ValueError("guardrail requires a complete ConsensusResult")
    if not isinstance(evidence, AnalysisContextPack):
        raise TypeError("evidence must be an AnalysisContextPack")
    typed_opinions = tuple(opinions)
    if any(not isinstance(item, ModelOpinion) for item in typed_opinions):
        raise TypeError("opinions must contain only ModelOpinion values")

    blocking_reasons: list[str] = []
    adjustment_reasons: list[str] = []
    if len(typed_opinions) != 3:
        blocking_reasons.append("fewer_than_three_valid_opinions")

    quote = evidence.blocks.get("quote")
    quote_status = _status_value(quote.status) if quote is not None else ""
    item_statuses = (
        {_status_value(item.status) for item in quote.items.values()}
        if quote is not None
        else set()
    )
    if quote_status == ContextFieldStatus.STALE.value or ContextFieldStatus.STALE.value in item_statuses:
        blocking_reasons.append("quote_stale")

    quote_metadata = quote.metadata if quote is not None else {}
    market = str(quote_metadata.get("market") or evidence.subject.market or "").strip().lower()
    if market not in _EXPECTED_CURRENCY:
        blocking_reasons.append("market_unresolved")
    currency = str(quote_metadata.get("currency") or "").strip().upper()
    if not currency or _EXPECTED_CURRENCY.get(market) != currency:
        blocking_reasons.append("currency_unresolved")

    portfolio = evidence.blocks.get("portfolio")
    reconciliation_status = (
        str(portfolio.metadata.get("reconciliation_status") or "").strip().lower()
        if portfolio is not None
        else ""
    )
    if reconciliation_status == "blocking":
        blocking_reasons.append("portfolio_reconciliation_blocking")

    if any(not _references_resolve(item, evidence) for item in typed_opinions):
        blocking_reasons.append("unresolved_evidence_reference")

    if (
        quote_status == ContextFieldStatus.FALLBACK.value
        or ContextFieldStatus.FALLBACK.value in item_statuses
        or (
            quote is not None
            and any(item.fallback_from for item in quote.items.values())
        )
    ):
        adjustment_reasons.append("quote_fallback")
    quality_warnings = {
        str(item).strip().lower() for item in evidence.data_quality.warnings
    }
    if "material_evidence_conflict" in quality_warnings:
        adjustment_reasons.append("material_evidence_conflict")
    if _has_strong_dissent(raw_result.direction, typed_opinions):
        adjustment_reasons.append("strong_dissent")

    invalidation_conditions = _ordered_union(
        raw_result.invalidation_conditions,
        *(item.invalidation_conditions for item in typed_opinions),
    )
    next_checks = _ordered_union(
        raw_result.next_checks,
        *(item.next_checks for item in typed_opinions),
    )
    reasons = tuple(blocking_reasons + adjustment_reasons)
    if blocking_reasons:
        guarded = raw_result.model_copy(
            update={
                "status": "blocked",
                "direction": None,
                "confidence": None,
                "invalidation_conditions": invalidation_conditions,
                "next_checks": next_checks,
            }
        )
        return ConsensusGuardrailOutcome(
            raw_result=raw_result,
            result=guarded,
            state="blocked",
            reasons=reasons,
        )

    confidence_cap = 1.0
    if "quote_fallback" in adjustment_reasons or "material_evidence_conflict" in adjustment_reasons:
        confidence_cap = 0.5
    if "strong_dissent" in adjustment_reasons:
        confidence_cap = min(confidence_cap, 0.6)
    guarded = raw_result.model_copy(
        update={
            "confidence": min(float(raw_result.confidence), confidence_cap),
            "invalidation_conditions": invalidation_conditions,
            "next_checks": next_checks,
        }
    )
    return ConsensusGuardrailOutcome(
        raw_result=raw_result,
        result=guarded,
        state="adjusted" if adjustment_reasons else "passed",
        reasons=reasons,
    )


def _references_resolve(opinion: ModelOpinion, evidence: AnalysisContextPack) -> bool:
    try:
        opinion.validate_evidence_refs(evidence)
    except (TypeError, ValueError):
        return False
    return True


def _has_strong_dissent(
    direction: str | None,
    opinions: Sequence[ModelOpinion],
) -> bool:
    if direction is None:
        return False
    opposites = _OPPOSITE_STANCES.get(direction, set())
    return any(
        opinion.stance in opposites and opinion.confidence >= 0.70
        for opinion in opinions
    )


def _ordered_union(*groups: Sequence[str]) -> tuple[str, ...]:
    values: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for value in group:
            if value in seen:
                continue
            seen.add(value)
            values.append(value)
    return tuple(values)


def _status_value(value: ContextFieldStatus | str) -> str:
    return value.value if isinstance(value, ContextFieldStatus) else str(value)
