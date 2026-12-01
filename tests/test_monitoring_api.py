# -*- coding: utf-8 -*-
"""API contract tests for Stock Desk monitoring status and manual runs."""

from __future__ import annotations

from datetime import date, datetime, timezone
import os
from pathlib import Path
from unittest.mock import patch
import tempfile
import unittest

from fastapi.testclient import TestClient

import src.auth as auth
from api.app import create_app
from api.v1.endpoints import monitoring as monitoring_endpoint
from src.config import Config
from src.repositories.monitoring_repo import MonitoringRepository
from src.services.market_monitor_schedule import MonitorSlot
from src.storage import AlertOutboxRecord, AlertStateRecord, DatabaseManager, MonitorJobCursorRecord


NOW = datetime(2026, 9, 10, 2, 0, tzinfo=timezone.utc)


def _reset_auth_globals() -> None:
    auth._auth_enabled = None
    auth._session_secret = None
    auth._password_hash_salt = None
    auth._password_hash_stored = None
    auth._rate_limit = {}


class _IdempotentOrchestrator:
    def __init__(self, repository: MonitoringRepository) -> None:
        self.repository = repository
        self.slot = MonitorSlot(
            lane="quote_10m",
            market="cn",
            target="market",
            session_date=date(2026, 9, 10),
            scheduled_slot=NOW,
        )

    def run_due(self):
        claimed = self.repository.claim_slot(self.slot, now=NOW)
        if claimed is None:
            return ({"status": "already_claimed", "lane": "quote_10m", "market": "cn"},)
        self.repository.finish_run(
            claimed.id,
            status="succeeded",
            diagnostics={
                "lane": "quote_10m",
                "market": "cn",
                "counts": {"total": 1, "succeeded": 1, "failed": 0},
                "api_key": "must-not-leak",
            },
        )
        return ({"status": "succeeded", "run_id": claimed.id},)


class MonitoringApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        _reset_auth_globals()
        self.temp_dir = tempfile.TemporaryDirectory()
        data_dir = Path(self.temp_dir.name)
        db_path = data_dir / "monitoring_api.db"
        env_path = data_dir / ".env"
        env_path.write_text(
            "\n".join([
                "ADMIN_AUTH_ENABLED=false",
                "STOCK_LIST=600519",
                "GEMINI_API_KEY=test",
                "STOCK_DESK_MONITOR_ENABLED=true",
                f"DATABASE_PATH={db_path}",
            ]) + "\n",
            encoding="utf-8",
        )
        os.environ["ENV_FILE"] = str(env_path)
        os.environ["DATABASE_PATH"] = str(db_path)
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.app = create_app(static_dir=data_dir / "empty-static")
        self.client = TestClient(self.app)
        self.db = DatabaseManager.get_instance()
        self.repo = MonitoringRepository(self.db)
        orchestrator = _IdempotentOrchestrator(self.repo)
        self.app.dependency_overrides[monitoring_endpoint.get_monitoring_orchestrator] = (
            lambda: orchestrator
        )

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()
        _reset_auth_globals()

    def _seed_alert_health(self) -> None:
        with self.db.get_session() as session:
            session.add(AlertStateRecord(
                rule_id=7,
                target="600519",
                current_state="active",
                severity="critical",
                state_version=2,
                enter_count=1,
                last_seen_count=1,
                recovery_count=0,
            ))
            session.add(AlertOutboxRecord(
                event_key="event-1",
                trigger_id=3,
                channel="wecom",
                payload_json="{}",
                status="dead_letter",
                attempt_count=5,
            ))
            session.commit()

    def test_manual_run_due_is_cursor_idempotent(self) -> None:
        first = self.client.post("/api/v1/monitoring/run-due")
        second = self.client.post("/api/v1/monitoring/run-due")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(first.json()["runs"][0]["status"], "succeeded")
        self.assertEqual(second.json()["runs"][0]["status"], "already_claimed")

        runs = self.client.get("/api/v1/monitoring/runs?limit=20")
        self.assertEqual(runs.status_code, 200, runs.text)
        self.assertEqual(runs.json()["total"], 1)
        self.assertNotIn("must-not-leak", runs.text)

    def test_status_exposes_both_market_sessions(self) -> None:
        with patch.object(monitoring_endpoint, "datetime", wraps=datetime, create=True) as clock:
            clock.now.return_value = NOW
            response = self.client.get("/api/v1/monitoring/status")
        self.assertEqual(response.status_code, 200, response.text)
        sessions = response.json()["market_sessions"]
        self.assertEqual([(row["market"], row["phase"]) for row in sessions], [("cn", "intraday"), ("hk", "intraday")])
        self.assertEqual({row["session_date"] for row in sessions}, {"2026-09-10"})

    def test_status_serializes_cursors_and_alert_outbox_health(self) -> None:
        self._seed_alert_health()
        self.client.post("/api/v1/monitoring/run-due")

        response = self.client.get("/api/v1/monitoring/status")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertTrue(payload["enabled"])
        self.assertEqual(len(payload["cursors"]), 1)
        self.assertEqual(payload["run_counts"]["succeeded"], 1)
        self.assertEqual(payload["alert_states"], {"total": 1, "active": 1, "normal": 0})
        self.assertEqual(payload["outbox"]["dead_letter"], 1)



    def test_status_counts_all_outbox_states_and_redacts_cursor_error(self) -> None:
        with self.db.get_session() as session:
            session.add(MonitorJobCursorRecord(
                job_key="quote_10m:cn:market",
                last_error="request failed Bearer secret-token-999 https://hook.example.com/secret",
            ))
            for idx, state in enumerate(("pending", "processing", "retry", "sent", "dead_letter"), start=1):
                session.add(AlertOutboxRecord(
                    event_key=f"event-{state}-{idx}",
                    trigger_id=idx,
                    channel="wecom",
                    payload_json="{}",
                    status=state,
                    attempt_count=1 if state != "dead_letter" else 5,
                ))
            session.commit()

        response = self.client.get("/api/v1/monitoring/status")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(
            payload["outbox"],
            {"pending": 1, "processing": 1, "retry": 1, "sent": 1, "dead_letter": 1, "total": 5},
        )
        self.assertEqual(len(payload["cursors"]), 1)
        self.assertNotIn("secret-token-999", payload["cursors"][0]["last_error"])
        self.assertNotIn("hook.example.com", payload["cursors"][0]["last_error"])

    def test_run_due_internal_error_returns_500_without_leaking_secret(self) -> None:
        failing_orchestrator = type(
            "_FailingOrchestrator",
            (),
            {"run_due": staticmethod(lambda: (_ for _ in ()).throw(RuntimeError("token=secret-err https://leak.local")))},
        )()
        self.app.dependency_overrides[monitoring_endpoint.get_monitoring_orchestrator] = (
            lambda: failing_orchestrator
        )
        response = self.client.post("/api/v1/monitoring/run-due")
        self.assertEqual(response.status_code, 500, response.text)
        self.assertNotIn("secret-err", response.text)
        self.assertNotIn("leak.local", response.text)
        self.assertEqual(response.json()["error"], "internal_error")


if __name__ == "__main__":
    unittest.main()
