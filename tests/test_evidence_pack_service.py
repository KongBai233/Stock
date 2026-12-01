# -*- coding: utf-8 -*-
"""Tests for immutable, canonical AnalysisContextPack persistence."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import inspect, select

from src.config import Config
from src.schemas.analysis_context_pack import (
    PACK_VERSION,
    AnalysisContextBlock,
    AnalysisContextItem,
    AnalysisContextPack,
    AnalysisSubject,
    ContextFieldStatus,
    DataQuality,
)
from src.storage import DatabaseManager, DatabaseSchemaMigration


_CREATED_AT = datetime(2026, 8, 14, 1, 30, tzinfo=timezone.utc)


class EvidencePackServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "evidence_packs.db"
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

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    def _service_api(self):
        spec = importlib.util.find_spec("src.services.evidence_pack_service")
        self.assertIsNotNone(spec, "evidence pack service must be implemented")
        module = importlib.import_module("src.services.evidence_pack_service")
        return module.EvidencePackService, module.FrozenEvidencePack

    def _service(self):
        service_class, _frozen_class = self._service_api()
        return service_class(self.db)

    def _pack(
        self,
        *,
        price: float = 10.5,
        created_at: datetime = _CREATED_AT,
        metadata: dict | None = None,
        reverse_order: bool = False,
    ) -> AnalysisContextPack:
        price_item = AnalysisContextItem(
            status=ContextFieldStatus.AVAILABLE,
            value=price,
            source="synthetic_provider",
            timestamp="2026-08-14T01:29:00Z",
        )
        quote_items = {
            "price": price_item,
            "currency": AnalysisContextItem(
                status=ContextFieldStatus.AVAILABLE,
                value="CNY",
            ),
        }
        if reverse_order:
            quote_items = dict(reversed(tuple(quote_items.items())))
        quote = AnalysisContextBlock(
            status=ContextFieldStatus.AVAILABLE,
            items=quote_items,
            source="synthetic_provider",
            timestamp="2026-08-14T01:29:00Z",
            metadata={
                "provider_timestamp": "2026-08-14T01:29:00Z",
                "fetched_at": "2026-08-14T01:29:02Z",
                "is_stale": False,
                "missing_fields": [],
                "market": "cn",
                "currency": "CNY",
            },
        )
        news = AnalysisContextBlock(
            status=ContextFieldStatus.AVAILABLE,
            items={
                "content": AnalysisContextItem(
                    status=ContextFieldStatus.AVAILABLE,
                    value="invented news evidence",
                )
            },
        )
        blocks = {"quote": quote, "news": news}
        block_scores = {"quote": 100, "news": 100}
        default_metadata = {"trace_id": "trace-1", "trigger_source": "monitor"}
        if reverse_order:
            blocks = dict(reversed(tuple(blocks.items())))
            block_scores = dict(reversed(tuple(block_scores.items())))
            default_metadata = dict(reversed(tuple(default_metadata.items())))
        if metadata is not None:
            default_metadata = metadata
        return AnalysisContextPack(
            subject=AnalysisSubject(code="600519", stock_name="Synthetic", market="cn"),
            phase={"phase": "intraday", "market": "cn"},
            blocks=blocks,
            data_quality=DataQuality(
                overall_score=100,
                level="good",
                block_scores=block_scores,
            ),
            metadata=default_metadata,
            created_at=created_at,
        )

    def test_semantic_dict_order_produces_identical_utf8_and_sha256(self) -> None:
        service = self._service()

        first = service.freeze(self._pack())
        second = service.freeze(self._pack(reverse_order=True))

        self.assertEqual(first.record_id, second.record_id)
        self.assertEqual(first.sha256, second.sha256)
        self.assertEqual(first.canonical_json.encode("utf-8"), second.canonical_json.encode("utf-8"))
        self.assertEqual(
            first.sha256,
            hashlib.sha256(first.canonical_json.encode("utf-8")).hexdigest(),
        )
        storage = importlib.import_module("src.storage")
        with self.db.get_session() as session:
            rows = session.execute(select(storage.AnalysisEvidencePackRecord)).scalars().all()
        self.assertEqual(len(rows), 1)

    def test_evidence_value_or_timestamp_change_changes_hash(self) -> None:
        service = self._service()

        baseline = service.freeze(self._pack())
        changed_value = service.freeze(self._pack(price=10.6))
        changed_time = service.freeze(
            self._pack(created_at=_CREATED_AT + timedelta(seconds=1))
        )

        self.assertEqual(len({baseline.sha256, changed_value.sha256, changed_time.sha256}), 3)

    def test_stored_payload_round_trips_and_three_consumers_get_identical_bytes(self) -> None:
        service = self._service()
        frozen = service.freeze(self._pack())

        loaded = [service.get(frozen.sha256) for _ in range(3)]
        round_tripped = AnalysisContextPack.model_validate_json(frozen.canonical_json)

        self.assertEqual(round_tripped, frozen.pack)
        self.assertEqual({item.sha256 for item in loaded}, {frozen.sha256})
        self.assertEqual(
            {item.canonical_json.encode("utf-8") for item in loaded},
            {frozen.canonical_json.encode("utf-8")},
        )

    def test_sensitive_keys_headers_prompts_and_raw_responses_are_rejected(self) -> None:
        service = self._service()
        cases = (
            ("api key", {"OPENAI_API_KEY": "must-never-persist"}),
            ("provider headers", {"provider_headers": {"x-request-id": "trace"}}),
            ("prompt", {"system_prompt": "hidden instructions"}),
            ("named prompt", {"analysis_prompt": "hidden instructions"}),
            ("raw response", {"raw_provider_response": {"body": "opaque"}}),
        )

        for label, metadata in cases:
            with self.subTest(label=label):
                with self.assertRaisesRegex(ValueError, "forbidden evidence key") as raised:
                    service.freeze(self._pack(metadata=metadata))
                self.assertNotIn("must-never-persist", str(raised.exception))

    def test_non_finite_evidence_is_rejected(self) -> None:
        service = self._service()

        with self.assertRaisesRegex(ValueError, "finite JSON"):
            service.freeze(self._pack(price=float("nan")))

    def test_fresh_schema_and_reopen_preserve_evidence_record(self) -> None:
        service = self._service()
        frozen = service.freeze(self._pack())
        storage = importlib.import_module("src.storage")
        inspector = inspect(self.db._engine)

        self.assertIn("analysis_evidence_packs", inspector.get_table_names())
        self.assertEqual(
            {
                "id", "sha256", "schema_version", "subject_market", "subject_symbol",
                "as_of", "canonical_payload", "quality_status", "source_monitor_run_id",
                "created_at",
            },
            {column["name"] for column in inspector.get_columns("analysis_evidence_packs")},
        )
        uniques = {
            tuple(item["column_names"])
            for item in inspector.get_unique_constraints("analysis_evidence_packs")
        }
        self.assertIn(("sha256",), uniques)
        foreign_keys = {
            (
                tuple(item["constrained_columns"]),
                item["referred_table"],
                tuple(item["referred_columns"]),
            )
            for item in inspector.get_foreign_keys("analysis_evidence_packs")
        }
        self.assertIn((("source_monitor_run_id",), "monitor_runs", ("id",)), foreign_keys)

        with self.db.get_session() as session:
            row = session.get(storage.AnalysisEvidencePackRecord, frozen.record_id)
        self.assertEqual(row.schema_version, PACK_VERSION)
        self.assertEqual(row.subject_market, "cn")
        self.assertEqual(row.subject_symbol, "600519")
        self.assertEqual(row.as_of, _CREATED_AT)
        self.assertEqual(row.quality_status, "good")

        DatabaseManager.reset_instance()
        Config.reset_instance()
        self.db = DatabaseManager.get_instance()
        service_class, _frozen_class = self._service_api()
        service = service_class(self.db)
        reopened = service.get(frozen.sha256)
        with self.db.get_session() as session:
            migration = session.execute(
                select(DatabaseSchemaMigration).where(
                    DatabaseSchemaMigration.version == storage.CURRENT_SCHEMA_VERSION
                )
            ).scalar_one()

        self.assertEqual(reopened.canonical_json, frozen.canonical_json)
        self.assertEqual(migration.version, storage.CURRENT_SCHEMA_VERSION)
        self.assertEqual(migration.description, storage.CURRENT_SCHEMA_DESCRIPTION)

    def test_unknown_hash_is_not_found(self) -> None:
        service = self._service()

        with self.assertRaisesRegex(KeyError, "evidence pack not found"):
            service.get("0" * 64)


if __name__ == "__main__":
    unittest.main()
