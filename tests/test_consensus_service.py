# -*- coding: utf-8 -*-
"""End-to-end tests for anonymous judging and guarded persistence."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import tempfile
import unittest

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
from src.services.consensus_contracts import ConsensusRequest, ConsensusResult
from src.services.consensus_service import (
    CONSENSUS_PIPELINE_VERSION,
    ConsensusService,
    deterministic_anonymous_labels,
)
from src.services.evidence_pack_service import EvidencePackService
from src.services.model_opinion_service import OpinionProviderBinding
from src.storage import DatabaseManager


_NOW = datetime(2026, 9, 8, 4, 0, tzinfo=timezone.utc)
_PROVIDERS = ("provider-one", "provider-two", "provider-three")
_JUDGE = "arbiter"
_REF = "/blocks/quote/items/price/value"


def _opinion_json(*, stance: str = "bullish") -> str:
    return json.dumps(
        {
            "stance": stance,
            "confidence": 0.8,
            "horizon": "medium_term",
            "thesis": ["independent thesis"],
            "evidence_refs": [_REF],
            "risks": ["independent risk"],
            "invalidation_conditions": ["price-break"],
            "next_checks": ["volume"],
        },
        separators=(",", ":"),
    )


class _OpinionBackend:
    capabilities = GenerationCapabilities(
        supports_json=True,
        supports_tools=False,
        supports_stream=False,
        supports_vision=False,
        supports_health_check=False,
        supports_smoke_test=False,
    )

    def __init__(self, provider_id: str, *, behavior: str = "success") -> None:
        self.provider_id = provider_id
        self.backend_id = f"backend-{provider_id}"
        self.behavior = behavior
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
        return GenerationResult(
            text=_opinion_json(),
            model=f"model-{self.provider_id}",
            provider=self.provider_id,
            backend=self.backend_id,
            usage={"input_tokens": 100, "output_tokens": 50, "actual_cost_cny": "0.01"},
            raw={"must_not_persist": True},
        )


class _JudgeBackend:
    capabilities = _OpinionBackend.capabilities

    def __init__(self, *, behavior: str = "success") -> None:
        self.provider_id = _JUDGE
        self.backend_id = "backend-arbiter"
        self.behavior = behavior
        self.run_id = 0
        self.evidence_hash = ""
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
        payload = {
            "run_id": self.run_id,
            "status": "complete",
            "direction": "bullish",
            "confidence": 0.9,
            "agreement": ["shared thesis"],
            "dissent": [],
            "strongest_dissent": None,
            "invalidation_conditions": ["price-break"],
            "next_checks": ["volume"],
            "evidence_pack_hash": self.evidence_hash,
        }
        if self.behavior == "order_field":
            payload["OrderIntent"] = {"side": "buy", "amount": 1000}
        return GenerationResult(
            text=json.dumps(payload, separators=(",", ":")),
            model="arbiter-model",
            provider=self.provider_id,
            backend=self.backend_id,
            usage={
                "input_tokens": 200,
                "output_tokens": 60,
                "actual_cost_cny": "0.02",
                "authorization": "must-not-persist",
            },
            raw={"must_not_persist": True},
        )


class ConsensusServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "consensus_service.db"
        self.env_path.write_text(
            "\n".join(
                (
                    "STOCK_LIST=600519",
                    "GEMINI_API_KEY=test",
                    "ADMIN_AUTH_ENABLED=false",
                    f"DATABASE_PATH={self.db_path}",
                )
            )
            + "\n",
            encoding="utf-8",
        )
        os.environ["ENV_FILE"] = str(self.env_path)
        os.environ["DATABASE_PATH"] = str(self.db_path)
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        self.repo = ConsensusRepository(self.db)
        self.evidence_service = EvidencePackService(self.db)
        self.config = Config(
            stock_desk_llm_daily_budget_cny=Decimal("1"),
            stock_desk_provider_costs_cny={
                **{f"{provider}/opinion": Decimal("0.01") for provider in _PROVIDERS},
                f"{_JUDGE}/judge": Decimal("0.02"),
            },
        )
        self.budget = AnalysisBudgetService(
            self.db,
            config=self.config,
            clock=lambda: _NOW,
        )

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    def _freeze(self, *, quote_status=ContextFieldStatus.AVAILABLE):
        pack = AnalysisContextPack(
            subject=AnalysisSubject(code="600519", market="cn"),
            phase={"phase": "close", "market": "cn"},
            blocks={
                "quote": AnalysisContextBlock(
                    status=quote_status,
                    items={
                        "price": AnalysisContextItem(
                            status=quote_status,
                            value=10.5,
                            source="fixture",
                            timestamp="2026-09-08T03:59:00Z",
                        )
                    },
                    source="fixture",
                    timestamp="2026-09-08T03:59:00Z",
                    metadata={"market": "cn", "currency": "CNY"},
                )
            },
            data_quality=DataQuality(overall_score=100, level="good"),
            created_at=_NOW,
        )
        return self.evidence_service.freeze(pack)

    @staticmethod
    def _request(evidence_hash: str) -> ConsensusRequest:
        return ConsensusRequest(
            evidence_pack_hash=evidence_hash,
            subject_market="cn",
            subject_symbol="600519",
            analysis_mode="close_deep",
            provider_ids=_PROVIDERS,
            judge_provider_id=_JUDGE,
        )

    def _service(
        self,
        *,
        opinion_behaviors=("success", "success", "success"),
        judge_behavior="success",
    ):
        opinion_backends = tuple(
            _OpinionBackend(provider, behavior=behavior)
            for provider, behavior in zip(_PROVIDERS, opinion_behaviors)
        )
        judge_backend = _JudgeBackend(behavior=judge_behavior)
        bindings = {
            backend.provider_id: OpinionProviderBinding(
                provider_id=backend.provider_id,
                model=f"configured-{backend.provider_id}",
                backend=backend,
            )
            for backend in opinion_backends
        }
        bindings[_JUDGE] = OpinionProviderBinding(
            provider_id=_JUDGE,
            model="configured-arbiter",
            backend=judge_backend,
        )
        service = ConsensusService(
            provider_bindings=bindings,
            consensus_repository=self.repo,
            evidence_service=self.evidence_service,
            budget_service=self.budget,
        )
        return service, opinion_backends, judge_backend

    def _prepare_judge(self, request, judge_backend):
        run = self.repo.create_run(request, prompt_version=CONSENSUS_PIPELINE_VERSION)
        judge_backend.run_id = run.id
        judge_backend.evidence_hash = request.evidence_pack_hash
        return run

    def test_label_mapping_is_hash_derived_and_input_order_independent(self) -> None:
        first = deterministic_anonymous_labels("1" * 64, _PROVIDERS)
        reordered = deterministic_anonymous_labels("1" * 64, tuple(reversed(_PROVIDERS)))

        self.assertEqual(first, reordered)
        self.assertEqual(set(first), set(_PROVIDERS))
        self.assertEqual(set(first.values()), {"A", "B", "C"})

    def test_complete_run_judges_anonymous_payload_and_is_idempotent(self) -> None:
        frozen = self._freeze()
        request = self._request(frozen.sha256)
        service, opinion_backends, judge_backend = self._service()
        run = self._prepare_judge(request, judge_backend)

        result = service.run(request)

        self.assertEqual(result.status, "complete")
        self.assertEqual(result.confidence, 0.9)
        self.assertEqual(len(judge_backend.calls), 1)
        prompt = judge_backend.calls[0]["prompt"]
        for label in ("A", "B", "C"):
            self.assertIn(f'"label":"{label}"', prompt)
        self.assertIn("independent thesis", prompt)
        for identity in (*_PROVIDERS, _JUDGE, "configured-", "backend-"):
            self.assertNotIn(identity, prompt)

        expected_labels = deterministic_anonymous_labels(run.request_key, _PROVIDERS)
        rows = self.repo.list_opinions(run.id)
        self.assertEqual({row.provider_id: row.anonymous_label for row in rows}, expected_labels)
        decision = self.repo.get_decision(run.id)
        self.assertIsNotNone(decision)
        self.assertEqual(ConsensusResult.model_validate_json(decision.raw_decision_json), result)
        self.assertEqual(json.loads(decision.usage_json), {"input_tokens": 200, "output_tokens": 60})
        self.assertEqual(decision.actual_cost_cny_10000, 200)
        self.assertNotIn("must-not-persist", decision.usage_json)
        self.assertEqual(self.repo.get_run(run.id).status, "complete")

        repeated = service.run(request)
        self.assertEqual(repeated, result)
        self.assertEqual(len(judge_backend.calls), 1)
        self.assertTrue(all(len(backend.calls) == 1 for backend in opinion_backends))

    def test_incomplete_opinions_never_call_judge(self) -> None:
        frozen = self._freeze()
        request = self._request(frozen.sha256)
        service, _opinion_backends, judge_backend = self._service(
            opinion_behaviors=("success", "success", "timeout")
        )
        run = self._prepare_judge(request, judge_backend)

        result = service.run(request)

        self.assertEqual(result.status, "incomplete")
        self.assertEqual(len(judge_backend.calls), 0)
        self.assertIsNone(self.repo.get_decision(run.id))
        self.assertEqual(self.repo.get_run(run.id).status, "incomplete")

    def test_judge_timeout_preserves_all_anonymous_opinions(self) -> None:
        frozen = self._freeze()
        request = self._request(frozen.sha256)
        service, _opinion_backends, judge_backend = self._service(judge_behavior="timeout")
        run = self._prepare_judge(request, judge_backend)

        result = service.run(request)

        self.assertEqual(result.status, "judge_failed")
        rows = self.repo.list_opinions(run.id)
        self.assertEqual(len(rows), 3)
        self.assertEqual({row.status for row in rows}, {"succeeded"})
        self.assertEqual({row.anonymous_label for row in rows}, {"A", "B", "C"})
        decision = self.repo.get_decision(run.id)
        self.assertIsNone(decision.raw_decision_json)
        self.assertEqual(decision.judge_status, "timeout")
        self.assertEqual(decision.error_code, "timeout")

    def test_judge_budget_denial_never_invokes_backend(self) -> None:
        frozen = self._freeze()
        request = self._request(frozen.sha256)
        tight_config = Config(
            stock_desk_llm_daily_budget_cny=Decimal("0.03"),
            stock_desk_provider_costs_cny={
                **{f"{provider}/opinion": Decimal("0.01") for provider in _PROVIDERS},
                f"{_JUDGE}/judge": Decimal("0.02"),
            },
        )
        self.budget = AnalysisBudgetService(
            self.db,
            config=tight_config,
            clock=lambda: _NOW,
        )
        service, _opinion_backends, judge_backend = self._service()
        run = self._prepare_judge(request, judge_backend)

        result = service.run(request)

        self.assertEqual(result.status, "judge_failed")
        self.assertEqual(judge_backend.calls, [])
        decision = self.repo.get_decision(run.id)
        self.assertEqual(decision.judge_status, "budget_blocked")
        self.assertEqual(decision.error_code, "budget_exhausted")

    def test_guarded_result_and_raw_judge_result_are_both_persisted(self) -> None:
        frozen = self._freeze(quote_status=ContextFieldStatus.STALE)
        request = self._request(frozen.sha256)
        service, _opinion_backends, judge_backend = self._service()
        run = self._prepare_judge(request, judge_backend)

        result = service.run(request)

        self.assertEqual(result.status, "blocked")
        decision = self.repo.get_decision(run.id)
        raw = ConsensusResult.model_validate_json(decision.raw_decision_json)
        public = ConsensusResult.model_validate_json(decision.decision_json)
        self.assertEqual(raw.status, "complete")
        self.assertEqual(public, result)
        self.assertIn("quote_stale", json.loads(decision.guardrail_reasons_json))

    def test_judge_cannot_add_order_or_bypass_fields(self) -> None:
        frozen = self._freeze()
        request = self._request(frozen.sha256)
        service, _opinion_backends, judge_backend = self._service(
            judge_behavior="order_field"
        )
        run = self._prepare_judge(request, judge_backend)

        result = service.run(request)

        self.assertEqual(result.status, "judge_failed")
        decision = self.repo.get_decision(run.id)
        self.assertIsNone(decision.raw_decision_json)
        self.assertEqual(decision.judge_status, "schema_failed")
        self.assertNotIn("OrderIntent", decision.decision_json)


if __name__ == "__main__":
    unittest.main()
