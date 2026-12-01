# -*- coding: utf-8 -*-
"""Atomic spending-budget tests for paid data and LLM calls."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
import os
from pathlib import Path
import tempfile
import threading
import unittest

from sqlalchemy import inspect, select

from src.config import Config, parse_stock_desk_provider_costs_cny_json
from src.services.analysis_budget_service import (
    AnalysisBudgetService,
    BudgetExceededError,
    UnknownProviderCostError,
)
from src.storage import (
    AnalysisBudgetReservationRecord,
    CURRENT_SCHEMA_DESCRIPTION,
    CURRENT_SCHEMA_VERSION,
    DatabaseManager,
    DatabaseSchemaMigration,
)


_NOW = datetime(2026, 8, 31, 4, 0, tzinfo=timezone.utc)


class AnalysisBudgetServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "analysis_budget.db"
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

    def _service(
        self,
        *,
        data_budget: str = "100",
        llm_budget: str = "0",
        costs: dict[str, str] | None = None,
    ) -> AnalysisBudgetService:
        config = Config(
            stock_desk_data_monthly_budget_cny=Decimal(data_budget),
            stock_desk_llm_daily_budget_cny=Decimal(llm_budget),
            stock_desk_provider_costs_cny={
                key: Decimal(value) for key, value in (costs or {}).items()
            },
        )
        return AnalysisBudgetService(self.db, config=config, clock=lambda: _NOW)

    def test_monthly_data_budget_exact_boundary_counts_news_and_market_data_together(self) -> None:
        service = self._service(
            costs={
                "fixture/history": "99",
                "fixture/news": "1",
                "fixture/quote": "0.01",
            }
        )
        used = service.reserve(
            kind="market_data",
            run_key="history-1",
            provider="fixture",
            purpose="history",
        )
        service.finalize(used.id, actual_cny="99")

        reserved = service.reserve(
            kind="news",
            run_key="news-1",
            provider="fixture",
            purpose="news",
        )

        self.assertEqual(reserved.estimated_cny, Decimal("1.0000"))
        with self.assertRaises(BudgetExceededError):
            service.reserve(
                kind="market_data",
                run_key="quote-1",
                provider="fixture",
                purpose="quote",
            )

        summary = service.summary("market_data")
        self.assertEqual(summary.period_key, "2026-08")
        self.assertEqual(summary.finalized_cny, Decimal("99.0000"))
        self.assertEqual(summary.reserved_cny, Decimal("1.0000"))
        self.assertEqual(summary.remaining_cny, Decimal("0.0000"))

    def test_concurrent_reservations_cannot_both_consume_same_remaining_budget(self) -> None:
        service = self._service(
            data_budget="1",
            costs={"fixture/quote": "1"},
        )
        barrier = threading.Barrier(2)

        def reserve(run_key: str):
            barrier.wait(timeout=5)
            try:
                return service.reserve(
                    kind="market_data",
                    run_key=run_key,
                    provider="fixture",
                    purpose="quote",
                )
            except BudgetExceededError as exc:
                return exc

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(reserve, ("run-a", "run-b")))

        self.assertEqual(sum(not isinstance(item, Exception) for item in results), 1)
        self.assertEqual(sum(isinstance(item, BudgetExceededError) for item in results), 1)
        with self.db.get_session() as session:
            rows = session.execute(select(AnalysisBudgetReservationRecord)).scalars().all()
        self.assertEqual(len(rows), 1)

    def test_unknown_positive_cost_is_rejected_before_any_reservation(self) -> None:
        service = self._service()

        with self.assertRaises(UnknownProviderCostError):
            service.reserve(
                kind="market_data",
                run_key="unknown-paid",
                provider="mystery",
                purpose="quote",
                estimated_cny="0.01",
            )

        with self.db.get_session() as session:
            count = len(session.execute(select(AnalysisBudgetReservationRecord)).scalars().all())
        self.assertEqual(count, 0)

    def test_unknown_provider_is_allowed_only_when_explicitly_declared_free(self) -> None:
        service = self._service()

        reservation = service.reserve(
            kind="news",
            run_key="free-news",
            provider="free-fixture",
            purpose="headlines",
            estimated_cny="0",
        )

        self.assertEqual(reservation.estimated_cny, Decimal("0.0000"))
        self.assertEqual(reservation.state, "reserved")

    def test_default_zero_llm_budget_blocks_scheduled_call(self) -> None:
        service = self._service(costs={"fixture/opinion": "0.01"})

        with self.assertRaises(BudgetExceededError):
            service.reserve(
                kind="llm",
                run_key="consensus-1",
                provider="fixture",
                purpose="opinion",
            )

    def test_cancelled_reservation_releases_its_estimate(self) -> None:
        service = self._service(costs={"fixture/quote": "100"})
        first = service.reserve(
            kind="market_data",
            run_key="first",
            provider="fixture",
            purpose="quote",
        )

        cancelled = service.cancel(first.id)
        second = service.reserve(
            kind="market_data",
            run_key="second",
            provider="fixture",
            purpose="quote",
        )

        self.assertEqual(cancelled.state, "cancelled")
        self.assertEqual(second.state, "reserved")
        self.assertEqual(service.summary("news").reserved_cny, Decimal("100.0000"))

    def test_finalize_preserves_actual_cost_and_audit_identity(self) -> None:
        service = self._service(llm_budget="2", costs={"openai/opinion": "1"})
        reservation = service.reserve(
            kind="llm",
            run_key="consensus-42",
            provider="openai",
            purpose="opinion",
        )

        finalized = service.finalize(reservation.id, actual_cny="0.75")

        self.assertEqual(finalized.id, reservation.id)
        self.assertEqual(finalized.kind, "llm")
        self.assertEqual(finalized.run_key, "consensus-42")
        self.assertEqual(finalized.provider, "openai")
        self.assertEqual(finalized.purpose, "opinion")
        self.assertEqual(finalized.estimated_cny, Decimal("1.0000"))
        self.assertEqual(finalized.actual_cny, Decimal("0.7500"))
        self.assertEqual(finalized.state, "finalized")
        self.assertEqual(service.finalize(reservation.id), finalized)

    def test_finalize_without_actual_cost_uses_conservative_estimate(self) -> None:
        service = self._service(llm_budget="2", costs={"claude/judge": "1.25"})
        reservation = service.reserve(
            kind="llm",
            run_key="judge-1",
            provider="claude",
            purpose="judge",
        )

        finalized = service.finalize(reservation.id)

        self.assertEqual(finalized.actual_cny, Decimal("1.2500"))
        self.assertEqual(service.summary("llm").finalized_cny, Decimal("1.2500"))

    def test_budget_configuration_rejects_over_cap_negative_and_secret_cost_keys(self) -> None:
        self.assertEqual(Config().stock_desk_llm_daily_budget_cny, Decimal("0.0000"))
        with self.assertRaisesRegex(ValueError, "0.*100"):
            Config(stock_desk_data_monthly_budget_cny=Decimal("100.0001"))
        with self.assertRaisesRegex(ValueError, "non-negative"):
            Config(stock_desk_provider_costs_cny={"fixture/quote": Decimal("-0.01")})
        with self.assertRaisesRegex(ValueError, "credentials"):
            Config(stock_desk_provider_costs_cny={"api_key/opinion": Decimal("0")})
        with self.assertRaisesRegex(ValueError, "valid JSON"):
            parse_stock_desk_provider_costs_cny_json("{")
        with self.assertRaisesRegex(ValueError, "non-negative"):
            parse_stock_desk_provider_costs_cny_json(
                '{"fixture/quote":"-0.00001"}'
            )

    def test_fresh_schema_and_reopen_preserve_reservation_and_migration(self) -> None:
        service = self._service(costs={"fixture/quote": "1"})
        original = service.reserve(
            kind="market_data",
            run_key="reopen-1",
            provider="fixture",
            purpose="quote",
        )
        inspector = inspect(self.db._engine)
        self.assertIn("analysis_budget_reservations", inspector.get_table_names())
        self.assertEqual(
            {
                "id", "kind", "period_key", "run_key", "provider", "purpose",
                "estimated_cny_10000", "actual_cny_10000", "state", "created_at",
                "updated_at", "finalized_at", "cancelled_at",
            },
            {
                column["name"]
                for column in inspector.get_columns("analysis_budget_reservations")
            },
        )

        DatabaseManager.reset_instance()
        Config.reset_instance()
        self.db = DatabaseManager.get_instance()
        reopened = AnalysisBudgetService(
            self.db,
            config=Config(
                stock_desk_data_monthly_budget_cny=Decimal("100"),
                stock_desk_provider_costs_cny={"fixture/quote": Decimal("1")},
            ),
            clock=lambda: _NOW,
        )

        self.assertEqual(reopened.get(original.id).run_key, "reopen-1")
        with self.db.get_session() as session:
            migration = session.execute(
                select(DatabaseSchemaMigration).where(
                    DatabaseSchemaMigration.version == CURRENT_SCHEMA_VERSION
                )
            ).scalar_one()
        self.assertEqual(migration.description, CURRENT_SCHEMA_DESCRIPTION)


if __name__ == "__main__":
    unittest.main()
