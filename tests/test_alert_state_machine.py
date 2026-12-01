# -*- coding: utf-8 -*-

import os
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime
from pathlib import Path

from src.config import Config
from src.repositories.alert_repo import AlertRepository
from src.services.alert_service import AlertService
from src.storage import DatabaseManager


class AlertStateMachineTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "state.db"
        os.environ["DATABASE_PATH"] = str(self.db_path)
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        self.repo = AlertRepository(self.db)
        self.rule = AlertService(self.db).create_rule({
            "target": "600519",
            "alert_type": "price_cross",
            "parameters": {"direction": "above", "price": 1800},
            "severity": "warning",
        })

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    def _advance(self, *, active: bool, fingerprint: str = "same", severity: str = "warning"):
        return self.repo.advance_state_and_enqueue(
            rule_id=self.rule["id"],
            target="600519",
            severity=severity,
            fingerprint=fingerprint,
            active=active,
            trigger_fields={
                "observed_value": 1810,
                "threshold": 1800,
                "reason": "threshold crossed",
                "data_source": "quote",
                "data_timestamp": datetime(2026, 9, 9, 10, 0),
                "diagnostics": None,
            },
            payload={"reason": "threshold crossed"},
            channels=["station"] if severity == "info" else ["station", "wecom"],
            recovery_observations=2,
            now=datetime(2026, 9, 9, 10, 0),
        )

    def test_transition_update_hysteresis_and_restart_are_durable(self) -> None:
        entered = self._advance(active=True)
        self.assertEqual(entered["event_status"], "triggered")
        self.assertEqual(len(entered["outbox"]), 2)

        repeated = self._advance(active=True)
        self.assertIsNone(repeated["event_status"])
        changed = self._advance(active=True, fingerprint="material-change", severity="critical")
        self.assertEqual(changed["event_status"], "updated")
        self.assertEqual(changed["state"].state_version, 2)

        first_normal = self._advance(active=False, fingerprint="material-change", severity="critical")
        self.assertIsNone(first_normal["event_status"])
        recovered = self._advance(active=False, fingerprint="material-change", severity="critical")
        self.assertEqual(recovered["event_status"], "recovered")
        self.assertEqual(recovered["state"].current_state, "normal")

        DatabaseManager.reset_instance()
        reopened = AlertRepository(DatabaseManager.get_instance())
        state = reopened.get_state(rule_id=self.rule["id"], target="600519")
        self.assertEqual(state.current_state, "normal")
        self.assertEqual(state.state_version, 3)
        triggers, total = reopened.list_triggers(rule_id=self.rule["id"], page_size=20)
        self.assertEqual(total, 3)
        self.assertEqual({row.status for row in triggers}, {"triggered", "updated", "recovered"})

    def test_info_routes_only_to_station_and_atomic_rows_share_event(self) -> None:
        result = self._advance(active=True, severity="info")
        self.assertEqual([row.channel for row in result["outbox"]], ["station"])
        trigger = result["trigger"]
        self.assertTrue(trigger.id)
        self.assertEqual(result["outbox"][0].trigger_id, trigger.id)
        self.assertEqual(result["outbox"][0].event_key, result["event_key"])

    def test_state_source_rule_types_are_supported(self) -> None:
        service = AlertService(self.db)
        signal = service.create_rule({
            "target": "600519",
            "alert_type": "signal_change",
            "parameters": {"actions": ["BUY", "sell"]},
        })
        news = service.create_rule({
            "target": "hk00700",
            "alert_type": "news_risk",
            "parameters": {"keywords": ["处罚"], "lookback_days": 3},
        })
        self.assertEqual(signal["parameters"], {"actions": ["buy", "sell"]})
        self.assertEqual(news["parameters"], {"keywords": ["处罚"], "lookback_days": 3})

        signal_runtime = service.build_runtime_payloads(service.repo.get_rule(signal["id"]))[0].rule
        with patch(
            "src.services.decision_signal_service.DecisionSignalService.get_latest_active",
            return_value={"items": [{
                "id": 9,
                "action": "buy",
                "status": "active",
                "created_at": "2026-09-09T09:31:00",
            }]},
        ):
            signal_result = service._evaluate_state_source(signal_runtime)
        self.assertTrue(signal_result["triggered"])
        self.assertEqual(signal_result["data_source"], "decision_signals")
        self.assertTrue(signal_result["material_fingerprint"])

        news_runtime = service.build_runtime_payloads(service.repo.get_rule(news["id"]))[0].rule
        with patch(
            "src.services.intelligence_service.IntelligenceService.list_items",
            return_value={"items": [{
                "id": 10,
                "title": "公司收到监管处罚",
                "summary": "",
                "url": "https://example.invalid/10",
                "published_at": "2026-09-09T09:32:00",
            }]},
        ):
            news_result = service._evaluate_state_source(news_runtime)
        self.assertTrue(news_result["triggered"])
        self.assertEqual(news_result["data_source"], "intelligence_items")
        self.assertTrue(news_result["material_fingerprint"])


if __name__ == "__main__":
    unittest.main()
