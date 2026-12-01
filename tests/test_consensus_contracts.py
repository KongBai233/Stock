# -*- coding: utf-8 -*-
"""Strict contracts for three-provider Stock Desk consensus."""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from src.services.consensus_contracts import (
    ConsensusRequest,
    ConsensusResult,
    ModelOpinion,
)


_HASH = "a" * 64


def _request(**updates) -> ConsensusRequest:
    values = {
        "evidence_pack_hash": _HASH,
        "subject_market": "cn",
        "subject_symbol": "600519",
        "analysis_mode": "close_deep",
        "provider_ids": ("deepseek", "openai", "grok"),
        "judge_provider_id": "claude",
    }
    values.update(updates)
    return ConsensusRequest(**values)


def _opinion(**updates) -> ModelOpinion:
    values = {
        "stance": "bullish",
        "confidence": 0.75,
        "horizon": "swing",
        "thesis": ("price remains above the observed level",),
        "evidence_refs": ("/blocks/quote/items/price/value",),
        "risks": ("market reversal",),
        "invalidation_conditions": ("price falls below support",),
        "next_checks": ("review the next close",),
    }
    values.update(updates)
    return ModelOpinion(**values)


def test_request_requires_three_distinct_opinion_providers_and_distinct_judge() -> None:
    assert _request().provider_ids == ("deepseek", "openai", "grok")

    with pytest.raises(ValidationError, match="distinct"):
        _request(provider_ids=("deepseek", "DeepSeek", "grok"))

    with pytest.raises(ValidationError, match="distinct"):
        _request(judge_provider_id="OPENAI")


@pytest.mark.parametrize("confidence", [-0.01, 1.01, math.nan, math.inf, -math.inf])
def test_opinion_rejects_out_of_range_or_non_finite_confidence(confidence: float) -> None:
    with pytest.raises(ValidationError):
        _opinion(confidence=confidence)


def test_opinion_requires_supported_horizon_and_evidence_references() -> None:
    with pytest.raises(ValidationError):
        _opinion(horizon="long_term")

    with pytest.raises(ValidationError, match="evidence_refs"):
        _opinion(evidence_refs=())

    with pytest.raises(ValidationError, match="JSON Pointer"):
        _opinion(evidence_refs=("blocks/quote",))


def test_evidence_references_must_resolve_inside_the_frozen_pack() -> None:
    payload = {
        "blocks": {
            "quote": {
                "items": {
                    "price": {"value": 10.5},
                    "odd/name": {"value": "escaped"},
                }
            }
        }
    }

    opinion = _opinion(
        evidence_refs=(
            "/blocks/quote/items/price/value",
            "/blocks/quote/items/odd~1name/value",
        )
    )
    assert opinion.validate_evidence_refs(payload) is opinion

    with pytest.raises(ValueError, match="does not resolve"):
        _opinion(
            evidence_refs=("/blocks/quote/items/missing/value",)
        ).validate_evidence_refs(payload)


def test_contracts_forbid_unknown_fields_and_invalid_hashes() -> None:
    with pytest.raises(ValidationError):
        _request(evidence_pack_hash="not-a-sha256")

    with pytest.raises(ValidationError, match="extra"):
        _opinion(raw_provider_response={"secret": "must not enter the contract"})

    with pytest.raises(ValidationError):
        _opinion(confidence="0.75")


def test_consensus_result_requires_terminal_fields_to_match_status() -> None:
    complete = ConsensusResult(
        run_id=1,
        status="complete",
        direction="bullish",
        confidence=0.7,
        agreement=("A and B cite the same quote",),
        dissent=("C is neutral",),
        strongest_dissent="C is neutral",
        invalidation_conditions=("quote becomes stale",),
        next_checks=("refresh the quote",),
        evidence_pack_hash=_HASH,
    )
    assert complete.confidence == 0.7

    with pytest.raises(ValidationError, match="direction and confidence"):
        complete.model_copy(update={"direction": None})

    with pytest.raises(ValidationError, match="must not expose"):
        ConsensusResult(
            run_id=1,
            status="blocked",
            direction="bullish",
            confidence=0.7,
            agreement=(),
            dissent=(),
            strongest_dissent=None,
            invalidation_conditions=("stale quote",),
            next_checks=("refresh quote",),
            evidence_pack_hash=_HASH,
        )
