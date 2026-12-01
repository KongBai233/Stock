# -*- coding: utf-8 -*-
"""Deterministic safety rules for public consensus results."""

from __future__ import annotations

from datetime import datetime, timezone
import unittest

from pydantic import ValidationError

from src.schemas.analysis_context_pack import (
    AnalysisContextBlock,
    AnalysisContextItem,
    AnalysisContextPack,
    AnalysisSubject,
    ContextFieldStatus,
    DataQuality,
)
from src.services.consensus_contracts import ConsensusResult, ModelOpinion
from src.services.consensus_guardrail import apply_consensus_guardrail


_HASH = "a" * 64
_REF = "/blocks/quote/items/price/value"


def _evidence(
    *,
    quote_status: ContextFieldStatus = ContextFieldStatus.AVAILABLE,
    market: str | None = "cn",
    currency: str | None = "CNY",
    material_conflicts: tuple[str, ...] = (),
    reconciliation_status: str | None = None,
) -> AnalysisContextPack:
    blocks = {
        "quote": AnalysisContextBlock(
            status=quote_status,
            items={
                "price": AnalysisContextItem(
                    status=quote_status,
                    value=10.5,
                    source="fixture",
                    timestamp="2026-09-08T04:00:00Z",
                    fallback_from=(
                        "primary" if quote_status == ContextFieldStatus.FALLBACK else None
                    ),
                )
            },
            source="fixture",
            timestamp="2026-09-08T04:00:00Z",
            metadata={
                key: value
                for key, value in {"market": market, "currency": currency}.items()
                if value is not None
            },
        )
    }
    if reconciliation_status is not None:
        blocks["portfolio"] = AnalysisContextBlock(
            status=ContextFieldStatus.AVAILABLE,
            metadata={"reconciliation_status": reconciliation_status},
        )
    return AnalysisContextPack(
        subject=AnalysisSubject(code="600519", market=market),
        phase={"phase": "close", "market": market},
        blocks=blocks,
        data_quality=DataQuality(
            overall_score=90,
            level="good",
            warnings=(
                ["material_evidence_conflict"] if material_conflicts else []
            ),
            metadata={"material_conflicts": list(material_conflicts)},
        ),
        created_at=datetime(2026, 9, 8, 4, 0, tzinfo=timezone.utc),
    )


def _opinion(
    marker: str,
    *,
    stance: str = "bullish",
    confidence: float = 0.75,
    evidence_ref: str = _REF,
) -> ModelOpinion:
    return ModelOpinion(
        stance=stance,
        confidence=confidence,
        horizon="medium_term",
        thesis=(f"thesis-{marker}",),
        evidence_refs=(evidence_ref,),
        risks=(f"risk-{marker}",),
        invalidation_conditions=("price-break", f"invalid-{marker}"),
        next_checks=("volume", f"next-{marker}"),
    )


def _raw_result(*, confidence: float = 0.9) -> ConsensusResult:
    return ConsensusResult(
        run_id=1,
        status="complete",
        direction="bullish",
        confidence=confidence,
        agreement=("shared thesis",),
        dissent=(),
        strongest_dissent=None,
        invalidation_conditions=("price-break",),
        next_checks=("volume",),
        evidence_pack_hash=_HASH,
    )


class ConsensusGuardrailTestCase(unittest.TestCase):
    def test_blocking_evidence_and_invalid_opinion_sets_fail_closed(self) -> None:
        valid = (_opinion("a"), _opinion("b"), _opinion("c"))
        cases = (
            (
                "stale quote",
                _evidence(quote_status=ContextFieldStatus.STALE),
                valid,
                "quote_stale",
            ),
            ("missing market", _evidence(market=None), valid, "market_unresolved"),
            (
                "missing currency",
                _evidence(currency=None),
                valid,
                "currency_unresolved",
            ),
            (
                "blocking reconciliation",
                _evidence(reconciliation_status="blocking"),
                valid,
                "portfolio_reconciliation_blocking",
            ),
            (
                "unresolved evidence reference",
                _evidence(),
                (_opinion("a"), _opinion("b"), _opinion("c", evidence_ref="/missing")),
                "unresolved_evidence_reference",
            ),
            (
                "fewer opinions",
                _evidence(),
                valid[:2],
                "fewer_than_three_valid_opinions",
            ),
        )

        for name, evidence, opinions, expected_reason in cases:
            with self.subTest(name=name):
                outcome = apply_consensus_guardrail(
                    _raw_result(),
                    evidence=evidence,
                    opinions=opinions,
                )
                self.assertEqual(outcome.result.status, "blocked")
                self.assertIsNone(outcome.result.direction)
                self.assertIsNone(outcome.result.confidence)
                self.assertEqual(outcome.state, "blocked")
                self.assertIn(expected_reason, outcome.reasons)

    def test_all_caps_and_merges_are_deterministic_and_never_raise_confidence(self) -> None:
        opinions = (
            _opinion("a"),
            _opinion("b", stance="bearish", confidence=0.8),
            _opinion("c"),
        )
        outcome = apply_consensus_guardrail(
            _raw_result(confidence=0.9),
            evidence=_evidence(
                quote_status=ContextFieldStatus.FALLBACK,
                material_conflicts=("quote_vs_daily_close",),
            ),
            opinions=opinions,
        )

        self.assertEqual(outcome.result.status, "complete")
        self.assertEqual(outcome.result.confidence, 0.5)
        self.assertEqual(outcome.state, "adjusted")
        self.assertEqual(
            outcome.reasons,
            ("quote_fallback", "material_evidence_conflict", "strong_dissent"),
        )
        self.assertEqual(
            outcome.result.invalidation_conditions,
            ("price-break", "invalid-a", "invalid-b", "invalid-c"),
        )
        self.assertEqual(
            outcome.result.next_checks,
            ("volume", "next-a", "next-b", "next-c"),
        )

        already_lower = apply_consensus_guardrail(
            _raw_result(confidence=0.4),
            evidence=_evidence(quote_status=ContextFieldStatus.FALLBACK),
            opinions=opinions,
        )
        self.assertEqual(already_lower.result.confidence, 0.4)

    def test_consensus_contract_has_no_order_or_bypass_surface(self) -> None:
        fields = set(ConsensusResult.model_fields)
        self.assertNotIn("order_intent", fields)
        self.assertNotIn("OrderIntent", fields)
        self.assertFalse(any("bypass" in field.casefold() for field in fields))

        payload = _raw_result().model_dump(mode="json")
        payload["bypass_guardrail"] = True
        with self.assertRaises(ValidationError):
            ConsensusResult.model_validate(payload)


if __name__ == "__main__":
    unittest.main()
