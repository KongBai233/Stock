# -*- coding: utf-8 -*-
"""Persistence and idempotency tests for Stock Desk monitor cursors."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import inspect, select

from src.config import Config
from src.repositories.monitoring_repo import MonitoringRepository
from src.services.market_monitor_schedule import MonitorSlot
from src.storage import (
    CURRENT_SCHEMA_VERSION,
    DatabaseManager,
    DatabaseSchemaMigration,
    MonitorJobCursorRecord,
    MonitorRunRecord,
)


class MonitoringCursorTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "monitoring_cursor.db"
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

        self.repo = MonitoringRepository(self.db)

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    def _slot(self, hour: int = 2, minute: int = 0):
        return MonitorSlot(
            lane="quote_10m",
            market="cn",
            target="market",
            session_date=date(2026, 1, 5),
            scheduled_slot=datetime(2026, 1, 5, hour, minute, tzinfo=timezone.utc),
        )

    def test_fresh_database_has_monitor_cursor_tables_and_constraints(self) -> None:
        inspector = inspect(self.db._engine)
        self.assertTrue({"monitor_job_cursors", "monitor_runs"} <= set(inspector.get_table_names()))
        self.assertEqual(
            {
                "id", "job_key", "last_scheduled_slot", "last_started_at",
                "last_success_at", "last_error", "updated_at",
            },
            {column["name"] for column in inspector.get_columns("monitor_job_cursors")},
        )
        self.assertEqual(
            {
                "id", "lane", "market", "target", "scheduled_slot", "status",
                "started_at", "finished_at", "evidence_pack_id", "consensus_run_id",
                "diagnostics_json", "created_at", "updated_at",
            },
            {column["name"] for column in inspector.get_columns("monitor_runs")},
        )
        run_uniques = {
            tuple(item["column_names"])
            for item in inspector.get_unique_constraints("monitor_runs")
        }
        self.assertIn(("lane", "market", "target", "scheduled_slot"), run_uniques)
        self.assertEqual(
            {
                "ck_monitor_run_lane",
                "ck_monitor_run_market",
                "ck_monitor_run_status",
            },
            {str(item["name"]) for item in inspector.get_check_constraints("monitor_runs")},
        )

    def test_claim_advances_cursor_atomically_and_duplicate_returns_none(self) -> None:
        now = datetime(2026, 1, 5, 2, 1, tzinfo=timezone.utc)
        slot = self._slot()

        claimed = self.repo.claim_slot(slot, now=now)
        duplicate = self.repo.claim_slot(slot, now=now + timedelta(minutes=1))

        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.status, "claimed")
        self.assertEqual(claimed.scheduled_slot, slot.scheduled_slot)
        self.assertIsNotNone(claimed.scheduled_slot.tzinfo)
        self.assertIsNone(duplicate)

        with self.db.get_session() as session:
            cursor = session.execute(
                select(MonitorJobCursorRecord)
            ).scalar_one()
            run_count = len(session.execute(select(MonitorRunRecord)).scalars().all())
        self.assertEqual(cursor.job_key, slot.job_key)
        self.assertEqual(cursor.last_scheduled_slot, slot.scheduled_slot)
        self.assertEqual(cursor.last_started_at, now)
        self.assertEqual(run_count, 1)

    def test_finish_success_updates_run_and_cursor(self) -> None:
        slot = self._slot()
        claimed = self.repo.claim_slot(
            slot,
            now=datetime(2026, 1, 5, 2, 1, tzinfo=timezone.utc),
        )
        self.assertIsNotNone(claimed)

        self.repo.finish_run(
            claimed.id,
            status="succeeded",
            diagnostics={"quote_count": 2},
        )

        with self.db.get_session() as session:
            run = session.get(MonitorRunRecord, claimed.id)
            cursor = session.execute(select(MonitorJobCursorRecord)).scalar_one()
        self.assertEqual(run.status, "succeeded")
        self.assertEqual(json.loads(run.diagnostics_json), {"quote_count": 2})
        self.assertIsNotNone(run.finished_at)
        self.assertIsNotNone(cursor.last_success_at)
        self.assertIsNone(cursor.last_error)

    def test_clock_before_cursor_never_creates_an_earlier_run(self) -> None:
        later_slot = self._slot(hour=2, minute=20)
        earlier_slot = self._slot(hour=2, minute=10)
        claimed = self.repo.claim_slot(
            later_slot,
            now=datetime(2026, 1, 5, 2, 21, tzinfo=timezone.utc),
        )
        self.assertIsNotNone(claimed)

        earlier = self.repo.claim_slot(
            earlier_slot,
            now=datetime(2026, 1, 5, 2, 22, tzinfo=timezone.utc),
        )

        self.assertIsNone(earlier)
        self.assertEqual(len(self.repo.list_recent_runs()), 1)

    def test_stale_claim_is_reclaimed_and_previous_attempt_is_recorded(self) -> None:
        started = datetime(2026, 1, 5, 2, 1, tzinfo=timezone.utc)
        slot = self._slot()
        first = self.repo.claim_slot(slot, now=started)
        self.assertIsNotNone(first)

        too_early = self.repo.claim_slot(slot, now=started + timedelta(minutes=29))
        reclaimed = self.repo.claim_slot(slot, now=started + timedelta(minutes=31))

        self.assertIsNone(too_early)
        self.assertIsNotNone(reclaimed)
        self.assertEqual(reclaimed.id, first.id)
        diagnostics = json.loads(reclaimed.diagnostics_json)
        self.assertEqual(len(diagnostics["reclaimed_attempts"]), 1)
        self.assertEqual(diagnostics["reclaimed_attempts"][0]["started_at"], started.isoformat())

    def test_terminal_run_is_not_reclaimed(self) -> None:
        slot = self._slot()
        started = datetime(2026, 1, 5, 2, 1, tzinfo=timezone.utc)
        claimed = self.repo.claim_slot(slot, now=started)
        self.assertIsNotNone(claimed)
        self.repo.finish_run(claimed.id, status="failed", diagnostics={"error": "provider_down"})

        result = self.repo.claim_slot(slot, now=started + timedelta(hours=2))

        self.assertIsNone(result)

    def test_database_reopen_preserves_cursor_run_and_schema_version(self) -> None:
        slot = self._slot()
        claimed = self.repo.claim_slot(
            slot,
            now=datetime(2026, 1, 5, 2, 1, tzinfo=timezone.utc),
        )
        self.assertIsNotNone(claimed)
        self.repo.finish_run(claimed.id, status="succeeded", diagnostics={"reopened": True})

        DatabaseManager.reset_instance()
        Config.reset_instance()
        self.db = DatabaseManager.get_instance()
        self.repo = MonitoringRepository(self.db)

        rows = self.repo.list_recent_runs()
        with self.db.get_session() as session:
            migration = session.execute(
                select(DatabaseSchemaMigration).where(
                    DatabaseSchemaMigration.version == CURRENT_SCHEMA_VERSION
                )
            ).scalar_one()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].status, "succeeded")
        self.assertEqual(migration.version, CURRENT_SCHEMA_VERSION)
        self.assertIn("Stock Desk", migration.description)

    def test_naive_repository_clock_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            self.repo.claim_slot(self._slot(), now=datetime(2026, 1, 5, 2, 1))


if __name__ == "__main__":
    unittest.main()
