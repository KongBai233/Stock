# -*- coding: utf-8 -*-
"""API contract tests for persisted anonymous model consensus."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import src.auth as auth
from api.app import create_app
from api.v1.endpoints import consensus as consensus_endpoint
from src.config import Config
from src.repositories.consensus_repo import ConsensusRepository
from src.schemas.analysis_context_pack import (
    AnalysisContextBlock,
    AnalysisContextItem,
    AnalysisContextPack,
    AnalysisSubject,
    ContextFieldStatus,
    DataQuality,
)
from src.services.consensus_contracts import ConsensusRequest, ConsensusResult, ModelOpinion
from src.services.evidence_pack_service import EvidencePackService
from src.storage import DatabaseManager
from decimal import Decimal
from src.llm.generation_backend import (
    GenerationCapabilities,
    GenerationError,
    GenerationErrorCode,
    GenerationResult,
)
from src.services.analysis_budget_service import AnalysisBudgetService
from src.services.consensus_service import ConsensusService
from src.services.model_opinion_service import OpinionProviderBinding


def _reset_auth_globals() -> None:
    auth._auth_enabled = None
    auth._session_secret = None
    auth._password_hash_salt = None
    auth._password_hash_stored = None
    auth._rate_limit = {}


def _opinion(stance: str) -> ModelOpinion:
    return ModelOpinion(
        stance=stance,
        confidence=0.72,
        horizon="swing",
        thesis=(f"{stance} thesis",),
        evidence_refs=("/blocks/quote/items/price/value",),
        risks=("earnings risk",),
        invalidation_conditions=("price breaks support",),
        next_checks=("volume",),
    )


class _IncompleteConsensusService:
    def __init__(self, repository: ConsensusRepository) -> None:
        self.repository = repository

    def run(self, request: ConsensusRequest) -> ConsensusResult:
        run = self.repository.create_run(request, prompt_version="api-test-v1")
        if run.status == "created":
            self.repository.transition(run.id, "collecting")
            self.repository.transition(run.id, "incomplete", error_summary="opinion_quorum_failed")
        return ConsensusResult(
            run_id=run.id,
            status="incomplete",
            direction=None,
            confidence=None,
            agreement=(),
            dissent=(),
            strongest_dissent=None,
            invalidation_conditions=(),
            next_checks=(),
            evidence_pack_hash=request.evidence_pack_hash,
        )


class ConsensusApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        _reset_auth_globals()
        self.temp_dir = tempfile.TemporaryDirectory()
        data_dir = Path(self.temp_dir.name)
        self.db_path = data_dir / "consensus_api.db"
        env_path = data_dir / ".env"
        env_path.write_text(
            "\n".join([
                "ADMIN_AUTH_ENABLED=false",
                "STOCK_LIST=600519",
                "GEMINI_API_KEY=test",
                f"DATABASE_PATH={self.db_path}",
            ]) + "\n",
            encoding="utf-8",
        )
        os.environ["ENV_FILE"] = str(env_path)
        os.environ["DATABASE_PATH"] = str(self.db_path)
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.app = create_app(static_dir=data_dir / "empty-static")
        self.client = TestClient(self.app)
        self.db = DatabaseManager.get_instance()
        self.repo = ConsensusRepository(self.db)
        self.frozen = EvidencePackService(self.db).freeze(AnalysisContextPack(
            subject=AnalysisSubject(code="600519", stock_name="贵州茅台", market="cn"),
            blocks={
                "quote": AnalysisContextBlock(
                    status=ContextFieldStatus.FALLBACK,
                    items={
                        "price": AnalysisContextItem(
                            status=ContextFieldStatus.AVAILABLE,
                            value=1500.0,
                            source="tencent",
                            timestamp="2026-09-10T02:00:00+00:00",
                        ),
                        "turnover": AnalysisContextItem(
                            status=ContextFieldStatus.STALE,
                            value=1.5,
                            source="cache",
                            timestamp="2026-09-09T02:00:00+00:00",
                        ),
                    },
                    warnings=["quote source conflict"],
                ),
            },
            data_quality=DataQuality(
                overall_score=76,
                level="usable",
                limitations=["turnover is stale"],
                warnings=["quote source conflict"],
                metadata={"conflicts": ["quote source conflict"]},
            ),
            created_at=datetime(2026, 9, 10, 2, 0, tzinfo=timezone.utc),
        ))

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()
        _reset_auth_globals()

    def _request(self, *, event_key: str | None = None) -> ConsensusRequest:
        return ConsensusRequest(
            evidence_pack_hash=self.frozen.sha256,
            subject_market="cn",
            subject_symbol="600519",
            analysis_mode="event" if event_key else "light",
            provider_ids=("deepseek", "openai", "grok"),
            judge_provider_id="claude",
            trigger_event_key=event_key,
        )

    def _complete_run(self, *, blocked: bool = False) -> int:
        request = self._request(event_key="blocked-event" if blocked else "complete-event")
        run = self.repo.create_run(request, prompt_version="api-test-v1")
        self.repo.transition(run.id, "collecting")
        for provider, stance in zip(request.provider_ids, ("bullish", "bullish", "neutral")):
            self.repo.record_opinion(
                run.id,
                provider_id=provider,
                model_name=f"model-{provider}",
                backend_name="litellm",
                prompt_version="opinion-v1",
                status="succeeded",
                opinion=_opinion(stance),
                usage={"input_tokens": 100, "output_tokens": 20},
                estimated_cost_cny_10000=12,
                actual_cost_cny_10000=10,
                latency_ms=50,
            )
        self.repo.assign_anonymous_labels(
            run.id,
            {"deepseek": "A", "openai": "B", "grok": "C"},
        )
        self.repo.transition(run.id, "judging")
        status = "blocked" if blocked else "complete"
        result = ConsensusResult(
            run_id=run.id,
            status=status,
            direction=None if blocked else "bullish",
            confidence=None if blocked else 0.68,
            agreement=("A and B agree on trend",),
            dissent=("C questions valuation",),
            strongest_dissent="C questions valuation",
            invalidation_conditions=("price breaks support",),
            next_checks=("volume",),
            evidence_pack_hash=self.frozen.sha256,
        )
        self.repo.record_decision(
            run.id,
            result=result,
            raw_result=result,
            judge_provider_id="claude",
            judge_model="model-claude",
            judge_backend="litellm",
            prompt_version="judge-v1",
            guardrail_state="blocked" if blocked else "accepted",
            guardrail_reasons=("evidence_conflict",) if blocked else (),
            usage={"input_tokens": 80, "output_tokens": 16},
            estimated_cost_cny_10000=20,
            actual_cost_cny_10000=18,
            latency_ms=60,
        )
        return run.id

    def test_manual_run_returns_explicit_incomplete_status(self) -> None:
        with patch.object(
            consensus_endpoint,
            "get_consensus_service",
            return_value=_IncompleteConsensusService(self.repo),
        ):
            response = self.client.post(
                "/api/v1/consensus/runs",
                json=self._request().model_dump(mode="json"),
            )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["status"], "incomplete")
        self.assertEqual(payload["result"]["status"], "incomplete")
        self.assertEqual(payload["opinions"], [])

    def test_manual_run_respects_symbol_cooldown_but_replays_existing_event(self) -> None:
        self._complete_run()
        newer_evidence = EvidencePackService(self.db).freeze(self.frozen.pack.model_copy(update={
            "created_at": datetime(2026, 9, 10, 2, 5, tzinfo=timezone.utc),
        }))
        blocked = self.client.post(
            "/api/v1/consensus/runs",
            json={
                **self._request().model_dump(mode="json"),
                "evidence_pack_hash": newer_evidence.sha256,
            },
        )
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertEqual(blocked.json()["error"], "symbol_cooldown")

        event_run_id = self._complete_run(blocked=True)
        replayed = self.client.post(
            "/api/v1/consensus/runs",
            json=self._request(event_key="blocked-event").model_dump(mode="json"),
        )
        self.assertEqual(replayed.status_code, 200, replayed.text)
        self.assertEqual(replayed.json()["id"], event_run_id)
        self.assertEqual(replayed.json()["status"], "blocked")

    def test_list_and_detail_expose_safe_audits_and_evidence_quality(self) -> None:
        run_id = self._complete_run()
        self._complete_run(blocked=True)

        listed = self.client.get("/api/v1/consensus/runs?page=1&page_size=20")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()["total"], 2)
        self.assertEqual({item["status"] for item in listed.json()["items"]}, {"complete", "blocked"})

        hidden = self.client.get(f"/api/v1/consensus/runs/{run_id}")
        self.assertEqual(hidden.status_code, 200, hidden.text)
        payload = hidden.json()
        self.assertEqual(len(payload["opinions"]), 3)
        self.assertEqual({item["anonymous_label"] for item in payload["opinions"]}, {"A", "B", "C"})
        self.assertTrue(all(item["provider_id"] is None for item in payload["opinions"]))
        self.assertEqual(payload["evidence"]["quality_status"], "usable")
        self.assertEqual(payload["evidence"]["stale_fields"], ["/blocks/quote/items/turnover"])
        self.assertEqual(payload["evidence"]["fallback_fields"], ["/blocks/quote"])
        self.assertEqual(payload["evidence"]["conflicts"], ["quote source conflict"])
        self.assertEqual(payload["result"]["status"], "complete")
        self.assertEqual(payload["decision_audit"]["guardrail_state"], "accepted")

        revealed = self.client.get(
            f"/api/v1/consensus/runs/{run_id}?reveal_audit=true"
        ).json()
        self.assertEqual(revealed["opinions"][0]["provider_id"], "deepseek")
        self.assertEqual(revealed["decision_audit"]["judge_provider_id"], "claude")

        serialized = json.dumps(revealed).lower()
        for forbidden in ("raw_decision", "raw_response", "request_headers", "credentials", "prompt"):
            self.assertNotIn(forbidden, serialized)

    def test_missing_run_returns_404(self) -> None:
        response = self.client.get("/api/v1/consensus/runs/999")
        self.assertEqual(response.status_code, 404)


    def test_validation_errors_are_sanitized(self) -> None:
        bad_service = type(
            "_BadService",
            (),
            {
                "run": staticmethod(
                    lambda _req: (_ for _ in ()).throw(
                        ValueError("bad provider token=super-secret-token https://leak.example.com/path")
                    )
                )
            },
        )()
        with patch.object(consensus_endpoint, "get_consensus_service", return_value=bad_service):
            bad_resp = self.client.post(
                "/api/v1/consensus/runs",
                json={
                    "evidence_pack_hash": self.frozen.sha256,
                    "subject_market": "cn",
                    "subject_symbol": "600519",
                    "analysis_mode": "light",
                    "provider_ids": ["deepseek", "openai", "grok"],
                    "judge_provider_id": "claude",
                },
            )
        self.assertEqual(bad_resp.status_code, 400, bad_resp.text)
        self.assertNotIn("super-secret-token", bad_resp.text)
        self.assertNotIn("leak.example.com", bad_resp.text)




class _FakeOpinionBackend:
    capabilities = GenerationCapabilities(
        supports_json=True,
        supports_tools=False,
        supports_stream=False,
        supports_vision=False,
        supports_health_check=False,
        supports_smoke_test=False,
    )

    def __init__(self, provider_id: str, *, stance: str = "bullish", timeout: bool = False, horizon: str = "intraday") -> None:
        self.provider_id = provider_id
        self.backend_id = f"backend-{provider_id}"
        self.stance = stance
        self.timeout = timeout
        self.horizon = horizon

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
        del prompt, generation_config, system_prompt, stream, stream_progress_callback, response_validator, audit_context
        if self.timeout:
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
            text=json.dumps(
                {
                    "stance": self.stance,
                    "confidence": 0.78,
                    "horizon": self.horizon,
                    "thesis": [f"{self.stance} view"],
                    "evidence_refs": ["/blocks/quote/items/price/value"],
                    "risks": ["volatility"],
                    "invalidation_conditions": ["break support"],
                    "next_checks": ["volume"],
                },
                separators=(",", ":"),
            ),
            model=f"model-{self.provider_id}",
            provider=self.provider_id,
            backend=self.backend_id,
            usage={"input_tokens": 110, "output_tokens": 35, "actual_cost_cny": "0.01"},
            raw={"raw_response": "must-not-persist", "request_headers": {"Authorization": "must-not-persist"}},
        )


class _FakeJudgeBackend:
    capabilities = _FakeOpinionBackend.capabilities

    def __init__(self, repository: ConsensusRepository, evidence_hash: str, *, timeout: bool = False) -> None:
        self.provider_id = "claude"
        self.backend_id = "backend-claude"
        self.repository = repository
        self.evidence_hash = evidence_hash
        self.timeout = timeout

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
        del prompt, generation_config, system_prompt, stream, stream_progress_callback, response_validator
        if self.timeout:
            raise GenerationError(
                error_code=GenerationErrorCode.TIMEOUT,
                stage="generation",
                retryable=True,
                fallbackable=False,
                backend=self.backend_id,
                provider=self.provider_id,
                details={"external_call_started": True},
            )
        run_id = int((audit_context or {}).get("run_id") or 1)
        payload = {
            "run_id": run_id,
            "status": "complete",
            "direction": "bullish",
            "confidence": 0.81,
            "agreement": ["A and B bullish"],
            "dissent": ["C bearish on valuation"],
            "strongest_dissent": "C highlights valuation pressure",
            "invalidation_conditions": ["break support"],
            "next_checks": ["volume"],
            "evidence_pack_hash": self.evidence_hash,
        }
        return GenerationResult(
            text=json.dumps(payload, separators=(",", ":")),
            model="arbiter-model",
            provider=self.provider_id,
            backend=self.backend_id,
            usage={
                "input_tokens": 180,
                "output_tokens": 45,
                "actual_cost_cny": "0.02",
                "authorization": "must-not-persist",
            },
            raw={"raw_decision": "must-not-persist"},
        )


class ConsensusServiceApiIntegrationTestCase(unittest.TestCase):
    def setUp(self) -> None:
        _reset_auth_globals()
        self.temp_dir = tempfile.TemporaryDirectory()
        data_dir = Path(self.temp_dir.name)
        self.db_path = data_dir / "consensus_integration.db"
        self.env_path = data_dir / ".env"
        self.env_path.write_text(
            "\n".join([
                "ADMIN_AUTH_ENABLED=false",
                "STOCK_LIST=600519",
                "GEMINI_API_KEY=test",
                f"DATABASE_PATH={self.db_path}",
            ]) + "\n",
            encoding="utf-8",
        )
        os.environ["ENV_FILE"] = str(self.env_path)
        os.environ["DATABASE_PATH"] = str(self.db_path)
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.app = create_app(static_dir=data_dir / "empty-static")
        self.client = TestClient(self.app)
        self.db = DatabaseManager.get_instance()
        self.repo = ConsensusRepository(self.db)
        self.evidence_service = EvidencePackService(self.db)
        self.fresh_pack = self._freeze_pack(price_status=ContextFieldStatus.AVAILABLE)

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()
        _reset_auth_globals()

    def _freeze_pack(self, *, price_status: ContextFieldStatus):
        return self.evidence_service.freeze(AnalysisContextPack(
            subject=AnalysisSubject(code="600519", stock_name="贵州茅台", market="cn"),
            blocks={
                "quote": AnalysisContextBlock(
                    status=ContextFieldStatus.AVAILABLE if price_status == ContextFieldStatus.AVAILABLE else ContextFieldStatus.STALE,
                    items={
                        "price": AnalysisContextItem(
                            status=price_status,
                            value=1500.0,
                            source="tencent",
                            timestamp="2026-09-10T02:00:00+00:00",
                        ),
                    },
                    metadata={"market": "cn", "currency": "CNY"},
                ),
            },
            data_quality=DataQuality(
                overall_score=90 if price_status == ContextFieldStatus.AVAILABLE else 40,
                level="good" if price_status == ContextFieldStatus.AVAILABLE else "poor",
                limitations=[] if price_status == ContextFieldStatus.AVAILABLE else ["quote is stale"],
                warnings=[] if price_status == ContextFieldStatus.AVAILABLE else ["stale_quote"],
            ),
            created_at=datetime(2026, 9, 10, 2, 0, tzinfo=timezone.utc),
        ))

    def _build_service(
        self,
        *,
        evidence_hash: str,
        timeout_provider: str | None = None,
        judge_timeout: bool = False,
        daily_budget: Decimal = Decimal("1"),
        horizon: str = "intraday",
    ) -> ConsensusService:
        config = Config(
            stock_desk_llm_daily_budget_cny=daily_budget,
            stock_desk_provider_costs_cny={
                "deepseek/opinion": Decimal("0.01"),
                "openai/opinion": Decimal("0.01"),
                "grok/opinion": Decimal("0.01"),
                "claude/judge": Decimal("0.02"),
            },
        )
        budget = AnalysisBudgetService(
            self.db,
            config=config,
            clock=lambda: datetime(2026, 9, 10, 2, 0, tzinfo=timezone.utc),
        )
        stances = {"deepseek": "bullish", "openai": "bullish", "grok": "neutral"}
        bindings = {
            pid: OpinionProviderBinding(
                provider_id=pid,
                model=f"model-{pid}",
                backend=_FakeOpinionBackend(pid, stance=stances[pid], timeout=(pid == timeout_provider), horizon=horizon),
            )
            for pid in ("deepseek", "openai", "grok")
        }
        bindings["claude"] = OpinionProviderBinding(
            provider_id="claude",
            model="arbiter-model",
            backend=_FakeJudgeBackend(self.repo, evidence_hash, timeout=judge_timeout),
        )
        return ConsensusService(
            provider_bindings=bindings,
            consensus_repository=self.repo,
            evidence_service=self.evidence_service,
            budget_service=budget,
        )

    def _post_run(self, *, evidence_hash: str | None = None, mode: str = "light", providers=None, judge: str = "claude", event_key: str | None = None, symbol: str = "600519", market: str = "cn"):
        body = {
            "evidence_pack_hash": evidence_hash or self.fresh_pack.sha256,
            "subject_market": market,
            "subject_symbol": symbol,
            "analysis_mode": mode,
            "provider_ids": providers or ["deepseek", "openai", "grok"],
            "judge_provider_id": judge,
        }
        if event_key is not None:
            body["trigger_event_key"] = event_key
        return self.client.post("/api/v1/consensus/runs", json=body)

    def test_post_runs_complete_with_real_service_and_audit_reveal(self) -> None:
        service = self._build_service(evidence_hash=self.fresh_pack.sha256)
        with patch.object(consensus_endpoint, "get_consensus_service", return_value=service):
            response = self._post_run()
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["status"], "complete")
        self.assertEqual({item["anonymous_label"] for item in payload["opinions"]}, {"A", "B", "C"})
        self.assertTrue(all(item["provider_id"] is None for item in payload["opinions"]))
        self.assertIsNone(payload["decision_audit"]["judge_provider_id"])
        self.assertEqual(payload["result"]["strongest_dissent"], "C highlights valuation pressure")
        self.assertEqual(payload["decision_audit"]["guardrail_state"], "passed")

        revealed = self.client.get(f"/api/v1/consensus/runs/{payload['id']}?reveal_audit=true").json()
        self.assertEqual({item["provider_id"] for item in revealed["opinions"]}, {"deepseek", "openai", "grok"})
        self.assertEqual(revealed["decision_audit"]["judge_provider_id"], "claude")
        self.assertEqual(revealed["decision_audit"]["judge_model"], "arbiter-model")
        serialized = json.dumps(revealed).lower()
        for forbidden in ("must-not-persist", "raw_decision", "raw_response", "request_headers", "credentials", "prompt"):
            self.assertNotIn(forbidden, serialized)

    def test_post_runs_two_opinions_plus_timeout_returns_200_incomplete(self) -> None:
        service = self._build_service(evidence_hash=self.fresh_pack.sha256, timeout_provider="grok")
        with patch.object(consensus_endpoint, "get_consensus_service", return_value=service):
            response = self._post_run()
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["status"], "incomplete")
        self.assertIsNone(payload["result"]["direction"])
        self.assertIsNone(payload["result"]["confidence"])
        timed_out = [item for item in payload["opinions"] if item["status"] != "succeeded"]
        self.assertEqual(len(timed_out), 1)
        self.assertEqual(timed_out[0]["error_code"], "timeout")
        self.assertIsNone(timed_out[0]["anonymous_label"])

    def test_post_runs_stale_quote_returns_200_blocked_by_guardrail(self) -> None:
        stale_pack = self._freeze_pack(price_status=ContextFieldStatus.STALE)
        service = self._build_service(evidence_hash=stale_pack.sha256)
        with patch.object(consensus_endpoint, "get_consensus_service", return_value=service):
            response = self._post_run(evidence_hash=stale_pack.sha256)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["status"], "blocked")
        self.assertEqual(payload["decision_audit"]["guardrail_state"], "blocked")
        self.assertIn("quote_stale", payload["decision_audit"]["guardrail_reasons"])
        self.assertIsNone(payload["result"]["direction"])
        self.assertIsNone(payload["result"]["confidence"])

    def test_post_runs_judge_failed_returns_200_and_gates_audit_identity(self) -> None:
        service = self._build_service(evidence_hash=self.fresh_pack.sha256, judge_timeout=True)
        with patch.object(consensus_endpoint, "get_consensus_service", return_value=service):
            response = self._post_run()
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["status"], "judge_failed")
        self.assertEqual(payload["decision_audit"]["error_code"], "timeout")
        self.assertIsNone(payload["decision_audit"]["judge_provider_id"])
        revealed = self.client.get(f"/api/v1/consensus/runs/{payload['id']}?reveal_audit=true").json()
        self.assertEqual(revealed["decision_audit"]["judge_provider_id"], "claude")

    def test_post_runs_validation_cooldown_and_budget_exhaustion(self) -> None:
        service = self._build_service(evidence_hash=self.fresh_pack.sha256)
        with patch.object(consensus_endpoint, "get_consensus_service", return_value=service):
            dup_resp = self._post_run(providers=["deepseek", "deepseek", "grok"])
            self.assertEqual(dup_resp.status_code, 400)
            judge_overlap = self._post_run(judge="deepseek")
            self.assertEqual(judge_overlap.status_code, 400)
            mismatch = self._post_run(symbol="000001")
            self.assertEqual(mismatch.status_code, 400)
            bad_mode = self._post_run(mode="light", event_key="evt-1")
            self.assertEqual(bad_mode.status_code, 400)

            first = self._post_run(mode="light")
            self.assertEqual(first.status_code, 200)
            # Same manual request idempotently returns the completed run.
            same = self._post_run(mode="light")
            self.assertEqual(same.status_code, 200)
            self.assertEqual(same.json()["id"], first.json()["id"])
            # Different manual request for the same symbol hits 409 cooldown.
            cooldown = self._post_run(mode="close_deep")
            self.assertEqual(cooldown.status_code, 409)

        # Budget cap 0 must block LLM execution via incomplete status instead of bypassing budget.
        exhausted_service = self._build_service(evidence_hash=self.fresh_pack.sha256, daily_budget=Decimal("0"), horizon="swing")
        with patch.object(consensus_endpoint, "get_consensus_service", return_value=exhausted_service):
            budget_resp = self._post_run(mode="event", event_key="budget-exhausted-event")
        self.assertEqual(budget_resp.status_code, 200, budget_resp.text)
        self.assertEqual(budget_resp.json()["status"], "incomplete")


if __name__ == "__main__":
    unittest.main()
