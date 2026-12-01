# -*- coding: utf-8 -*-
"""Isolation, concurrency, and audit tests for independent model opinions."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from sqlalchemy import select

from src.config import Config
from src.llm.generation_backend import (
    GenerationCapabilities,
    GenerationError,
    GenerationErrorCode,
    GenerationResult,
)
from src.repositories.consensus_repo import ConsensusRepository
from src.schemas.analysis_context_pack import (
    AnalysisContextBlock,
    AnalysisContextItem,
    AnalysisContextPack,
    AnalysisSubject,
    ContextFieldStatus,
    DataQuality,
)
from src.services.analysis_budget_service import AnalysisBudgetService
from src.services.consensus_contracts import ConsensusRequest
from src.services.consensus_prompt_builder import (
    HARD_MAX_OUTPUT_TOKENS,
    OPINION_PROMPT_VERSION,
    OpinionCallLimits,
    OpinionPromptLimitError,
    build_model_opinion_prompt,
)
from src.services.evidence_pack_service import EvidencePackService
from src.services.model_opinion_service import (
    ModelOpinionService,
    OpinionProviderBinding,
)
from src.storage import AnalysisBudgetReservationRecord, DatabaseManager, ModelOpinionRecord


_NOW = datetime(2026, 8, 31, 4, 0, tzinfo=timezone.utc)
_EVIDENCE_REF = "/blocks/quote/items/price/value"


def _opinion_json(marker: str) -> str:
    return json.dumps(
        {
            "stance": "bullish",
            "confidence": 0.75,
            "horizon": "medium_term",
            "thesis": [f"thesis-{marker}"],
            "evidence_refs": [_EVIDENCE_REF],
            "risks": ["risk"],
            "invalidation_conditions": ["invalidated"],
            "next_checks": ["next"],
        },
        separators=(",", ":"),
    )


class _ConcurrencyProbe:
    def __init__(self, parties: int) -> None:
        self.barrier = threading.Barrier(parties)
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0

    def overlap(self) -> None:
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            self.barrier.wait(timeout=3)
            time.sleep(0.03)
        finally:
            with self.lock:
                self.active -= 1


class _RecordingBackend:
    capabilities = GenerationCapabilities(
        supports_json=True,
        supports_tools=False,
        supports_stream=False,
        supports_vision=False,
        supports_health_check=False,
        supports_smoke_test=False,
    )

    def __init__(
        self,
        provider_id: str,
        *,
        behavior: str = "success",
        probe: _ConcurrencyProbe | None = None,
    ) -> None:
        self.provider_id = provider_id
        self.backend_id = f"fake-{provider_id}"
        self.behavior = behavior
        self.probe = probe
        self.calls: list[dict] = []

    def generate(
        self,
        prompt,
        generation_config,
        *,
        system_prompt=None,
        stream=False,
        stream_progress_callback=None,
        response_validator=None,
        audit_context=None,
    ) -> GenerationResult:
        del stream_progress_callback, response_validator
        self.calls.append(
            {
                "prompt": prompt,
                "generation_config": dict(generation_config),
                "system_prompt": system_prompt,
                "stream": stream,
                "audit_context": dict(audit_context or {}),
            }
        )
        if self.probe is not None:
            self.probe.overlap()
        if self.behavior == "timeout":
            raise GenerationError(
                error_code=GenerationErrorCode.TIMEOUT,
                stage="generation",
                retryable=True,
                fallbackable=False,
                backend=self.backend_id,
                provider=self.provider_id,
                details={"external_call_started": True},
            )
        if self.behavior == "invalid_json":
            text = "not-json"
        elif self.behavior == "schema_failed":
            text = '{"stance":"bullish"}'
        else:
            text = _opinion_json(self.provider_id)
        return GenerationResult(
            text=text,
            model=f"model-{self.provider_id}",
            provider=self.provider_id,
            backend=self.backend_id,
            usage={
                "input_tokens": 100,
                "output_tokens": 50,
                "total_tokens": 150,
                "actual_cost_cny": "0.0100",
                "authorization": "must-not-persist",
                "raw_provider_response": "must-not-persist",
            },
            raw={"secret": "must-not-persist"},
        )


class ModelOpinionServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "model_opinions.db"
        self.env_path.write_text(
            "\n".join(
                [
                    "STOCK_LIST=600519",
                    "GEMINI_API_KEY=test",
                    "ADMIN_AUTH_ENABLED=false",
                    f"DATABASE_PATH={self.db_path}",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        os.environ["ENV_FILE"] = str(self.env_path)
        os.environ["DATABASE_PATH"] = str(self.db_path)
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        self.evidence_service = EvidencePackService(self.db)
        self.frozen = self.evidence_service.freeze(self._pack())
        self.repo = ConsensusRepository(self.db)
        self.config = Config(
            stock_desk_llm_daily_budget_cny=Decimal("1"),
            stock_desk_provider_costs_cny={
                f"{provider}/opinion": Decimal("0.01")
                for provider in ("alpha", "beta", "gamma")
            },
        )
        self.budget = AnalysisBudgetService(
            self.db,
            config=self.config,
            clock=lambda: _NOW,
        )
        self.service = ModelOpinionService(
            consensus_repository=self.repo,
            evidence_service=self.evidence_service,
            budget_service=self.budget,
        )

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    def _pack(self, *, note: str = "safe") -> AnalysisContextPack:
        return AnalysisContextPack(
            subject=AnalysisSubject(code="600519", stock_name="Fixture", market="cn"),
            phase={"phase": "close", "market": "cn"},
            blocks={
                "quote": AnalysisContextBlock(
                    status=ContextFieldStatus.AVAILABLE,
                    items={
                        "price": AnalysisContextItem(
                            status=ContextFieldStatus.AVAILABLE,
                            value=10.5,
                            source="fixture",
                            timestamp="2026-08-31T03:59:00Z",
                        )
                    },
                    source="fixture",
                    timestamp="2026-08-31T03:59:00Z",
                    metadata={
                        "market": "cn",
                        "currency": "CNY",
                        "provider_timestamp": "2026-08-31T03:59:00Z",
                        "fetched_at": "2026-08-31T04:00:00Z",
                        "is_stale": False,
                        "missing_fields": [],
                    },
                )
            },
            data_quality=DataQuality(
                overall_score=100,
                level="good",
                block_scores={"quote": 100},
            ),
            metadata={"safe_note": note},
            created_at=_NOW,
        )

    def _run(self, *, frozen=None):
        selected = frozen or self.frozen
        request = ConsensusRequest(
            evidence_pack_hash=selected.sha256,
            subject_market="cn",
            subject_symbol="600519",
            analysis_mode="close_deep",
            provider_ids=("alpha", "beta", "gamma"),
            judge_provider_id="judge",
        )
        return self.repo.create_run(request, prompt_version=OPINION_PROMPT_VERSION)

    @staticmethod
    def _bindings(
        *,
        behaviors: tuple[str, str, str] = ("success", "success", "success"),
        probe: _ConcurrencyProbe | None = None,
    ) -> tuple[tuple[OpinionProviderBinding, ...], tuple[_RecordingBackend, ...]]:
        backends = tuple(
            _RecordingBackend(provider, behavior=behavior, probe=probe)
            for provider, behavior in zip(("alpha", "beta", "gamma"), behaviors)
        )
        bindings = tuple(
            OpinionProviderBinding(
                provider_id=backend.provider_id,
                model=f"configured-{backend.provider_id}",
                backend=backend,
            )
            for backend in backends
        )
        return bindings, backends

    def test_three_calls_share_identical_evidence_prompt_and_overlap(self) -> None:
        run = self._run()
        probe = _ConcurrencyProbe(3)
        bindings, backends = self._bindings(probe=probe)

        result = self.service.collect(run.id, bindings=bindings)

        self.assertTrue(result.ready_for_judge)
        self.assertEqual(result.successful_count, 3)
        self.assertEqual(probe.max_active, 3)
        prompts = {backend.calls[0]["prompt"] for backend in backends}
        self.assertEqual(len(prompts), 1)
        prompt = prompts.pop()
        self.assertIn(self.frozen.canonical_json, prompt)
        self.assertIn("JSON Pointer", prompt)
        for forbidden in ("alpha", "beta", "gamma", "thesis-alpha", "label A"):
            self.assertNotIn(forbidden, prompt)
        for backend in backends:
            call = backend.calls[0]
            self.assertEqual(call["generation_config"]["max_output_tokens"], 1600)
            self.assertEqual(call["generation_config"]["timeout"], 90)
            self.assertFalse(call["stream"])
        rows = self.repo.list_opinions(run.id)
        self.assertEqual({row.status for row in rows}, {"succeeded"})
        self.assertEqual({row.actual_cost_cny_10000 for row in rows}, {100})
        self.assertTrue(all("must-not-persist" not in row.usage_json for row in rows))
        self.assertEqual(self.repo.get_run(run.id).status, "collecting")

    def test_duplicate_binding_ids_are_rejected_before_budget_or_backend_calls(self) -> None:
        run = self._run()
        bindings, backends = self._bindings()
        duplicate = (
            bindings[0],
            OpinionProviderBinding(
                provider_id="alpha",
                model="another-alpha",
                backend=backends[1],
            ),
            bindings[2],
        )

        with self.assertRaisesRegex(ValueError, "distinct"):
            self.service.collect(run.id, bindings=duplicate)

        self.assertEqual(sum(len(backend.calls) for backend in backends), 0)
        self.assertEqual(self.repo.get_run(run.id).status, "created")
        with self.db.get_session() as session:
            reservations = session.execute(
                select(AnalysisBudgetReservationRecord)
            ).scalars().all()
        self.assertEqual(reservations, [])

    def test_timeout_invalid_json_and_schema_failure_are_persisted_independently(self) -> None:
        run = self._run()
        bindings, _backends = self._bindings(
            behaviors=("timeout", "invalid_json", "schema_failed")
        )

        result = self.service.collect(run.id, bindings=bindings)

        self.assertFalse(result.ready_for_judge)
        self.assertEqual(result.successful_count, 0)
        rows = {row.provider_id: row for row in self.repo.list_opinions(run.id)}
        self.assertEqual(rows["alpha"].status, "timeout")
        self.assertEqual(rows["beta"].status, "invalid_json")
        self.assertEqual(rows["gamma"].status, "schema_failed")
        self.assertEqual(rows["alpha"].error_code, "timeout")
        self.assertEqual(rows["beta"].error_code, "invalid_json")
        self.assertEqual(rows["gamma"].error_code, "schema_validation_failed")
        self.assertTrue(all(row.opinion_json is None for row in rows.values()))
        self.assertEqual(self.repo.get_run(run.id).status, "incomplete")

    def test_two_successes_and_one_failure_becomes_incomplete_without_decision(self) -> None:
        run = self._run()
        bindings, _backends = self._bindings(
            behaviors=("success", "success", "timeout")
        )

        result = self.service.collect(run.id, bindings=bindings)

        self.assertEqual(result.successful_count, 2)
        self.assertFalse(result.ready_for_judge)
        self.assertEqual(self.repo.get_run(run.id).status, "incomplete")
        self.assertIsNone(self.repo.get_decision(run.id))

    def test_budget_denial_is_persisted_and_backend_is_not_invoked(self) -> None:
        run = self._run()
        tight_config = Config(
            stock_desk_llm_daily_budget_cny=Decimal("0.02"),
            stock_desk_provider_costs_cny={
                f"{provider}/opinion": Decimal("0.01")
                for provider in ("alpha", "beta", "gamma")
            },
        )
        service = ModelOpinionService(
            consensus_repository=self.repo,
            evidence_service=self.evidence_service,
            budget_service=AnalysisBudgetService(
                self.db,
                config=tight_config,
                clock=lambda: _NOW,
            ),
        )
        bindings, backends = self._bindings()

        result = service.collect(run.id, bindings=bindings)

        self.assertEqual(result.successful_count, 2)
        rows = {row.provider_id: row for row in self.repo.list_opinions(run.id)}
        self.assertEqual(rows["gamma"].status, "budget_blocked")
        self.assertEqual(len(backends[2].calls), 0)
        self.assertEqual(self.repo.get_run(run.id).status, "incomplete")

    def test_prompt_limits_are_fail_closed_and_never_silently_raised(self) -> None:
        with self.assertRaisesRegex(ValueError, "hard maximum"):
            OpinionCallLimits(max_output_tokens=HARD_MAX_OUTPUT_TOKENS + 1)
        oversized = self.evidence_service.freeze(self._pack(note="x" * 61000))
        run = self._run(frozen=oversized)
        bindings, backends = self._bindings()

        with self.assertRaises(OpinionPromptLimitError):
            self.service.collect(run.id, bindings=bindings)

        self.assertEqual(sum(len(backend.calls) for backend in backends), 0)
        self.assertEqual(self.repo.get_run(run.id).status, "created")
        direct = build_model_opinion_prompt(
            self.frozen.canonical_json,
            analysis_mode="close_deep",
        )
        self.assertEqual(direct.horizon, "medium_term")
        with self.assertRaisesRegex(
            OpinionPromptLimitError,
            "max_estimated_input_tokens",
        ):
            build_model_opinion_prompt(
                self.frozen.canonical_json,
                analysis_mode="close_deep",
                limits=OpinionCallLimits(max_estimated_input_tokens=100),
            )

    def test_audit_persists_typed_usage_without_raw_provider_payload(self) -> None:
        run = self._run()
        bindings, _backends = self._bindings()

        self.service.collect(run.id, bindings=bindings)

        with self.db.get_session() as session:
            rows = session.execute(select(ModelOpinionRecord)).scalars().all()
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertTrue(row.model_name.startswith("model-"))
            self.assertTrue(row.backend_name.startswith("fake-"))
            self.assertGreaterEqual(row.latency_ms, 0)
            self.assertEqual(
                json.loads(row.usage_json),
                {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
            )
            self.assertNotIn("must-not-persist", row.opinion_json or "")


if __name__ == "__main__":
    unittest.main()
