# -*- coding: utf-8 -*-

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

from src.config import Config
from src.notification import ChannelAttemptResult, NotificationDispatchResult
from src.repositories.alert_repo import AlertRepository
from src.services.alert_service import AlertService
from src.services.notification_outbox_worker import NotificationOutboxWorker
from src.storage import DatabaseManager


class NotificationOutboxWorkerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "outbox.db"
        os.environ["DATABASE_PATH"] = str(self.db_path)
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        self.repo = AlertRepository(self.db)
        rule = AlertService(self.db).create_rule({
            "target": "600519",
            "alert_type": "price_cross",
            "parameters": {"direction": "above", "price": 1800},
            "severity": "warning",
        })
        self.now = datetime(2026, 9, 9, 10, 0)
        self.repo.advance_state_and_enqueue(
            rule_id=rule["id"],
            target="600519",
            severity="warning",
            fingerprint="stable",
            active=True,
            trigger_fields={"reason": "risk", "status": "triggered"},
            payload={"reason": "risk"},
            channels=["station", "wecom"],
            now=self.now,
        )

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    @staticmethod
    def _failed_notifier() -> MagicMock:
        notifier = MagicMock()
        notifier.send_with_results.return_value = NotificationDispatchResult(
            dispatched=True,
            success=False,
            status="all_failed",
            channel_results=[ChannelAttemptResult(
                channel="wechat",
                success=False,
                error_code="send_failed",
                retryable=True,
            )],
        )
        return notifier

    def test_retry_schedule_survives_restart_and_dead_letters_after_five_attempts(self) -> None:
        notifier = self._failed_notifier()
        clock = [self.now]
        worker = NotificationOutboxWorker(
            db_manager=self.db,
            repository=self.repo,
            notifier=notifier,
            now_provider=lambda: clock[0],
        )
        for attempt, wait_minutes in enumerate((1, 5, 30, 120), start=1):
            stats = worker.run_once()
            self.assertEqual(stats["retry"], 1)
            row = self.repo.list_outbox(status="retry", page_size=10)[0][0]
            self.assertEqual(row.attempt_count, attempt)
            self.assertEqual(row.next_attempt_at, clock[0] + timedelta(minutes=wait_minutes))
            clock[0] = row.next_attempt_at
            if attempt == 2:
                DatabaseManager.reset_instance()
                self.db = DatabaseManager.get_instance()
                self.repo = AlertRepository(self.db)
                worker = NotificationOutboxWorker(
                    db_manager=self.db,
                    repository=self.repo,
                    notifier=notifier,
                    now_provider=lambda: clock[0],
                )

        final = worker.run_once()
        self.assertEqual(final["dead_letter"], 1)
        dead = self.repo.list_outbox(status="dead_letter", page_size=10)[0][0]
        self.assertEqual(dead.attempt_count, 5)
        self.assertEqual(notifier.send_with_results.call_count, 5)

        reset = self.repo.retry_dead_letter(dead.id, now=clock[0] + timedelta(minutes=1))
        self.assertEqual(reset.id, dead.id)
        self.assertEqual(reset.event_key, dead.event_key)
        self.assertEqual(self.repo.list_outbox(page_size=10)[1], 2)

    def test_success_records_actual_channel_and_payload_has_stable_identity(self) -> None:
        notifier = MagicMock()
        notifier.send_with_results.return_value = NotificationDispatchResult(
            dispatched=True,
            success=True,
            status="sent",
            channel_results=[ChannelAttemptResult(channel="wechat", success=True)],
        )
        worker = NotificationOutboxWorker(
            db_manager=self.db,
            repository=self.repo,
            notifier=notifier,
            now_provider=lambda: self.now,
        )
        stats = worker.run_once()
        self.assertEqual(stats["sent"], 2)
        attempts, total = self.repo.list_notifications(page_size=10)
        self.assertEqual(total, 1)
        self.assertEqual(attempts[0].channel, "wechat")
        outbox, total = self.repo.list_outbox(status="sent", page_size=10)
        self.assertEqual(total, 2)
        payload = json.loads(outbox[0].payload_json)
        self.assertEqual(payload["event_id"], outbox[0].event_key)
        self.assertNotIn("credentials", payload)
        self.assertNotIn("raw_evidence", payload)


if __name__ == "__main__":
    unittest.main()
