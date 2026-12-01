# -*- coding: utf-8 -*-
"""Persistence and state-machine tests for Stock Desk consensus."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import inspect, select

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
from src.storage import (
    CURRENT_SCHEMA_DESCRIPTION,
    CURRENT_SCHEMA_VERSION,
    ConsensusDecisionRecord,
    ConsensusRunRecord,
    DatabaseManager,
    DatabaseSchemaMigration,
    ModelOpinionRecord,
)


class ConsensusRepositoryTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "consensus.db"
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
        self.frozen = EvidencePackService(self.db).freeze(self._pack())
        self.repo = ConsensusRepository(self.db)

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    @staticmethod
    def _pack() -> AnalysisContextPack:
        return AnalysisContextPack(
            subject=AnalysisSubject(code="600519", stock_name="Synthetic", market="cn"),
            blocks={
                "quote": AnalysisContextBlock(
                    status=ContextFieldStatus.AVAILABLE,
                    items={
                        "price": AnalysisContextItem(
                            status=ContextFieldStatus.AVAILABLE,
                            value=10.5,
                            source="synthetic_provider",
                        )
                    },
                    source="synthetic_provider",
                    metadata={"market": "cn", "currency": "CNY", "is_stale": False},
                )
            },
            data_quality=DataQuality(overall_score=100, level="good"),
            created_at=datetime(2026, 8, 14, 2, 0, tzinfo=timezone.utc),
        )

    def _request(self) -> ConsensusRequest:
        return ConsensusRequest(
            evidence_pack_hash=self.frozen.sha256,
            subject_market="cn",
            subject_symbol="600519",
            analysis_mode="close_deep",
            provider_ids=("deepseek", "openai", "grok"),
            judge_provider_id="claude",
        )

    @staticmethod
    def _opinion(*, evidence_ref: str = "/blocks/quote/items/price/value") -> ModelOpinion:
        return ModelOpinion(
            stance="bullish",
            confidence=0.75,
            horizon="swing",
            thesis=("observed quote supports the thesis",),
            evidence_refs=(evidence_ref,),
            risks=("market reversal",),
            invalidation_conditions=("price loses support",),
            next_checks=("review next close",),
        )

    def _create_collecting_run(self):
        run = self.repo.create_run(self._request(), prompt_version="consensus-v1")
        return self.repo.transition(run.id, "collecting")

    def _record_opinion(self, run_id: int, provider_id: str, label: str):
        return self.repo.record_opinion(
            run_id,
            provider_id=provider_id,
            model_name=f"{provider_id}-model",
            backend_name="fake",
            prompt_version="opinion-v1",
            anonymous_label=label,
            opinion=self._opinion(),
            status="succeeded",
            usage={"input_tokens": 100, "output_tokens": 50},
            estimated_cost_cny_10000=10,
            actual_cost_cny_10000=8,
            latency_ms=25,
        )

    @staticmethod
    def _complete_result(run_id: int, evidence_hash: str) -> ConsensusResult:
        return ConsensusResult(
            run_id=run_id,
            status="complete",
            direction="bullish",
            confidence=0.7,
            agreement=("A and B agree",),
            dissent=("C is cautious",),
            strongest_dissent="C is cautious",
            invalidation_conditions=("price loses support",),
            next_checks=("review next close",),
            evidence_pack_hash=evidence_hash,
        )

    def test_fresh_schema_has_normalized_consensus_tables_and_constraints(self) -> None:
        inspector = inspect(self.db._engine)
        tables = set(inspector.get_table_names())
        self.assertTrue(
            {"consensus_runs", "model_opinions", "consensus_decisions"}.issubset(tables)
        )

        opinion_uniques = {
            tuple(item["column_names"])
            for item in inspector.get_unique_constraints("model_opinions")
        }
        self.assertIn(("run_id", "provider_id"), opinion_uniques)
        self.assertIn(("run_id", "anonymous_label"), opinion_uniques)
        decision_uniques = {
            tuple(item["column_names"])
            for item in inspector.get_unique_constraints("consensus_decisions")
        }
        self.assertIn(("run_id",), decision_uniques)

        with self.db.get_session() as session:
            migration = session.execute(
                select(DatabaseSchemaMigration).where(
                    DatabaseSchemaMigration.version == CURRENT_SCHEMA_VERSION
                )
            ).scalar_one()
        self.assertEqual(migration.description, CURRENT_SCHEMA_DESCRIPTION)

    def test_request_identity_treats_opinion_providers_as_a_set(self) -> None:
        first = self.repo.create_run(self._request(), prompt_version="consensus-v1")
        reordered = self._request().model_copy(
            update={"provider_ids": ("grok", "deepseek", "openai")}
        )

        second = self.repo.create_run(reordered, prompt_version="consensus-v1")

        self.assertEqual(second.id, first.id)
        self.assertEqual(second.request_key, first.request_key)

    def test_invalid_transition_and_duplicate_anonymous_label_are_rejected(self) -> None:
        run = self.repo.create_run(self._request(), prompt_version="consensus-v1")
        with self.assertRaisesRegex(ValueError, "invalid consensus transition"):
            self.repo.transition(run.id, "judging")

        self.repo.transition(run.id, "collecting")
        self._record_opinion(run.id, "deepseek", "A")
        with self.assertRaisesRegex(ValueError, "anonymous label"):
            self._record_opinion(run.id, "openai", "A")

    def test_unresolved_evidence_reference_is_rejected_before_persistence(self) -> None:
        run = self._create_collecting_run()

        with self.assertRaisesRegex(ValueError, "does not resolve"):
            self.repo.record_opinion(
                run.id,
                provider_id="deepseek",
                model_name="deepseek-model",
                backend_name="fake",
                prompt_version="opinion-v1",
                anonymous_label="A",
                opinion=self._opinion(evidence_ref="/blocks/quote/items/missing/value"),
                status="succeeded",
            )

        self.assertEqual(self.repo.list_opinions(run.id), ())

    def test_usage_audit_rejects_raw_provider_content(self) -> None:
        run = self._create_collecting_run()

        cases = (
            {"raw_provider_response": {"body": "must-not-persist"}},
            {"systemPrompt": "must-not-persist"},
            {"headers": {"authorization": "must-not-persist"}},
            {"apiKey": "must-not-persist"},
        )
        for usage in cases:
            with self.subTest(usage=usage):
                with self.assertRaisesRegex(ValueError, "usage audit"):
                    self.repo.record_opinion(
                        run.id,
                        provider_id="deepseek",
                        model_name="deepseek-model",
                        backend_name="fake",
                        prompt_version="opinion-v1",
                        anonymous_label="A",
                        opinion=self._opinion(),
                        status="succeeded",
                        usage=usage,
                    )

        self.assertEqual(self.repo.list_opinions(run.id), ())

    def test_incomplete_run_totals_include_successful_and_failed_calls(self) -> None:
        run = self._create_collecting_run()
        self._record_opinion(run.id, "deepseek", "A")
        self.repo.record_opinion(
            run.id,
            provider_id="openai",
            model_name="openai-model",
            backend_name="fake",
            prompt_version="opinion-v1",
            status="timeout",
            usage={"input_tokens": 100},
            estimated_cost_cny_10000=12,
            actual_cost_cny_10000=12,
            latency_ms=90_000,
            error_code="provider_timeout",
        )

        terminal = self.repo.transition(
            run.id,
            "incomplete",
            error_summary="opinion_count_incomplete",
        )

        self.assertEqual(terminal.estimated_cost_cny_10000, 22)
        self.assertEqual(terminal.actual_cost_cny_10000, 20)
        self.assertIsNotNone(terminal.finished_at)

    def test_failed_opinion_requires_error_code_and_no_anonymous_label(self) -> None:
        run = self._create_collecting_run()
        common = {
            "provider_id": "deepseek",
            "model_name": "deepseek-model",
            "backend_name": "fake",
            "prompt_version": "opinion-v1",
            "status": "timeout",
        }

        with self.assertRaisesRegex(ValueError, "error_code"):
            self.repo.record_opinion(run.id, **common)
        with self.assertRaisesRegex(ValueError, "anonymous label"):
            self.repo.record_opinion(
                run.id,
                **common,
                anonymous_label="A",
                error_code="provider_timeout",
            )

        failed = self.repo.record_opinion(
            run.id,
            **common,
            error_code="provider_timeout",
        )
        self.assertEqual(failed.status, "timeout")
        self.assertIsNone(failed.opinion_json)
        self.assertIsNone(failed.anonymous_label)

    def test_complete_requires_three_valid_opinions(self) -> None:
        run = self._create_collecting_run()
        self._record_opinion(run.id, "deepseek", "A")
        self._record_opinion(run.id, "openai", "B")
        self.repo.transition(run.id, "judging")

        with self.assertRaisesRegex(ValueError, "three valid opinions"):
            self.repo.record_decision(
                run.id,
                result=self._complete_result(run.id, self.frozen.sha256),
                raw_result=self._complete_result(run.id, self.frozen.sha256),
                judge_provider_id="claude",
                judge_model="claude-model",
                judge_backend="fake",
                prompt_version="judge-v1",
                guardrail_state="passed",
                guardrail_reasons=(),
            )

        self.assertEqual(self.repo.get_run(run.id).status, "judging")
        self.assertIsNone(self.repo.get_decision(run.id))

    def test_complete_decision_rejects_failed_judge_audit_status(self) -> None:
        run = self._create_collecting_run()
        for provider_id, label in zip(("deepseek", "openai", "grok"), ("A", "B", "C")):
            self._record_opinion(run.id, provider_id, label)
        self.repo.transition(run.id, "judging")
        result = self._complete_result(run.id, self.frozen.sha256)

        with self.assertRaisesRegex(ValueError, "judge status"):
            self.repo.record_decision(
                run.id,
                result=result,
                raw_result=result,
                judge_provider_id="claude",
                judge_model="claude-model",
                judge_backend="fake",
                prompt_version="judge-v1",
                guardrail_state="passed",
                guardrail_reasons=(),
                judge_status="timeout",
                error_code="provider_timeout",
            )
        with self.assertRaisesRegex(ValueError, "error_code"):
            self.repo.record_decision(
                run.id,
                result=result,
                raw_result=result,
                judge_provider_id="claude",
                judge_model="claude-model",
                judge_backend="fake",
                prompt_version="judge-v1",
                guardrail_state="passed",
                guardrail_reasons=(),
                error_code="unexpected_error",
            )

        self.assertEqual(self.repo.get_run(run.id).status, "judging")
        self.assertIsNone(self.repo.get_decision(run.id))

    def test_judge_failed_decision_requires_failed_audit_without_raw_result(self) -> None:
        run = self._create_collecting_run()
        for provider_id, label in zip(("deepseek", "openai", "grok"), ("A", "B", "C")):
            self._record_opinion(run.id, provider_id, label)
        self.repo.transition(run.id, "judging")
        failed_result = ConsensusResult(
            run_id=run.id,
            status="judge_failed",
            direction=None,
            confidence=None,
            agreement=(),
            dissent=(),
            strongest_dissent=None,
            invalidation_conditions=(),
            next_checks=("retry the judge",),
            evidence_pack_hash=self.frozen.sha256,
        )

        with self.assertRaisesRegex(ValueError, "judge status"):
            self.repo.record_decision(
                run.id,
                result=failed_result,
                raw_result=None,
                judge_provider_id="claude",
                judge_model="claude-model",
                judge_backend="fake",
                prompt_version="judge-v1",
                guardrail_state="not_applied",
                guardrail_reasons=(),
            )
        with self.assertRaisesRegex(ValueError, "raw_result"):
            self.repo.record_decision(
                run.id,
                result=failed_result,
                raw_result=self._complete_result(run.id, self.frozen.sha256),
                judge_provider_id="claude",
                judge_model="claude-model",
                judge_backend="fake",
                prompt_version="judge-v1",
                guardrail_state="not_applied",
                guardrail_reasons=(),
                judge_status="timeout",
                error_code="provider_timeout",
            )

        decision = self.repo.record_decision(
            run.id,
            result=failed_result,
            raw_result=None,
            judge_provider_id="claude",
            judge_model="claude-model",
            judge_backend="fake",
            prompt_version="judge-v1",
            guardrail_state="not_applied",
            guardrail_reasons=(),
            judge_status="timeout",
            error_code="provider_timeout",
        )
        self.assertEqual(decision.judge_status, "timeout")
        self.assertEqual(self.repo.get_run(run.id).status, "judge_failed")

    def test_complete_run_reloads_audit_identity_but_anonymous_payload_hides_it(self) -> None:
        run = self._create_collecting_run()
        for provider_id, label in zip(("deepseek", "openai", "grok"), ("A", "B", "C")):
            self._record_opinion(run.id, provider_id, label)
        self.repo.transition(run.id, "judging")

        anonymous_payload = self.repo.anonymous_judge_payload(run.id)
        serialized_payload = json.dumps(anonymous_payload, sort_keys=True)
        for identity in ("deepseek", "openai", "grok", "-model", "fake"):
            self.assertNotIn(identity, serialized_payload)
        self.assertEqual(tuple(item["label"] for item in anonymous_payload), ("A", "B", "C"))

        result = self._complete_result(run.id, self.frozen.sha256)
        self.repo.record_decision(
            run.id,
            result=result,
            raw_result=result,
            judge_provider_id="claude",
            judge_model="claude-model",
            judge_backend="fake",
            prompt_version="judge-v1",
            guardrail_state="passed",
            guardrail_reasons=(),
            usage={"input_tokens": 120, "output_tokens": 40},
            estimated_cost_cny_10000=12,
            actual_cost_cny_10000=10,
            latency_ms=30,
        )

        DatabaseManager.reset_instance()
        Config.reset_instance()
        self.db = DatabaseManager.get_instance()
        self.repo = ConsensusRepository(self.db)

        reloaded_run = self.repo.get_run(run.id)
        reloaded_opinions = self.repo.list_opinions(run.id)
        reloaded_decision = self.repo.get_decision(run.id)
        self.assertEqual(reloaded_run.status, "complete")
        self.assertEqual(
            tuple(item.provider_id for item in reloaded_opinions),
            ("deepseek", "openai", "grok"),
        )
        self.assertIsNotNone(reloaded_decision)
        self.assertEqual(
            ConsensusResult.model_validate_json(reloaded_decision.decision_json),
            result,
        )
        self.assertEqual(self.repo.anonymous_judge_payload(run.id), anonymous_payload)

        with self.assertRaisesRegex(ValueError, "terminal"):
            self.repo.transition(run.id, "blocked")
        with self.assertRaisesRegex(ValueError, "terminal"):
            self._record_opinion(run.id, "deepseek", "A")

        with self.db.get_session() as session:
            stored_run = session.get(ConsensusRunRecord, run.id)
            stored_opinions = session.execute(
                select(ModelOpinionRecord).where(ModelOpinionRecord.run_id == run.id)
            ).scalars().all()
            stored_decision = session.execute(
                select(ConsensusDecisionRecord).where(
                    ConsensusDecisionRecord.run_id == run.id
                )
            ).scalar_one()
        self.assertEqual(stored_run.evidence_pack_hash, self.frozen.sha256)
        self.assertEqual(stored_run.estimated_cost_cny_10000, 42)
        self.assertEqual(stored_run.actual_cost_cny_10000, 34)
        self.assertEqual(len(stored_opinions), 3)
        self.assertEqual(stored_decision.judge_provider_id, "claude")


if __name__ == "__main__":
    unittest.main()
