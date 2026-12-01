# -*- coding: utf-8 -*-
"""Integration tests for read-only reconciliation and persisted performance inputs."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from sqlalchemy import func, select

from src.config import Config
from src.portfolio.ports import BrokerAccountSnapshot
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.portfolio_performance_service import PortfolioPerformanceService
from src.services.portfolio_reconciliation_service import PortfolioReconciliationService
from src.services.portfolio_service import PortfolioService
from src.storage import (
    DatabaseManager,
    PortfolioCashLedger,
    PortfolioDailySnapshot,
    PortfolioOpeningCashBalance,
    PortfolioOpeningPosition,
    PortfolioPosition,
    PortfolioReconciliationSnapshot,
    PortfolioTrade,
)


class PortfolioReconciliationTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "portfolio_reconciliation.db"
        self.env_path.write_text(
            "\n".join(
                [
                    "STOCK_LIST=609901",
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
        self.repo = PortfolioRepository(self.db)
        self.portfolio = PortfolioService(self.repo)
        self.reconciliation = PortfolioReconciliationService(
            repo=self.repo,
            portfolio_service=self.portfolio,
        )
        self.performance = PortfolioPerformanceService(
            repo=self.repo,
            portfolio_service=self.portfolio,
        )

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    def _save_close(self, symbol: str, on_date: date, close: float) -> None:
        frame = pd.DataFrame(
            [
                {
                    "date": on_date,
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 1.0,
                    "amount": close,
                    "pct_chg": 0.0,
                }
            ]
        )
        self.db.save_daily_data(frame, code=symbol, data_source="reconciliation-test")

    def _create_opening_account(self) -> int:
        account = self.portfolio.create_account(
            name="CITIC",
            broker="citic",
            market="cn",
            base_currency="CNY",
        )
        account_id = account["id"]
        self.portfolio.upsert_instrument(
            market="cn",
            symbol="609901",
            asset_type="stock",
            currency="CNY",
        )
        self.portfolio.record_opening_cash(
            account_id=account_id,
            currency="CNY",
            effective_date=date(2026, 1, 1),
            amount=1000.0,
        )
        self.portfolio.record_opening_position(
            account_id=account_id,
            market="cn",
            symbol="609901",
            effective_date=date(2026, 1, 1),
            quantity=10.0,
            unit_cost=100.0,
            broker_unit_cost=100.0,
        )
        self._save_close("609901", date(2026, 1, 3), 110.0)
        return account_id

    def _row_counts(self) -> dict[str, int]:
        models = (
            PortfolioTrade,
            PortfolioCashLedger,
            PortfolioOpeningPosition,
            PortfolioOpeningCashBalance,
            PortfolioPosition,
        )
        with self.db.get_session() as session:
            return {
                model.__tablename__: int(
                    session.execute(select(func.count()).select_from(model)).scalar_one()
                )
                for model in models
            }

    @staticmethod
    def _matched_observation() -> dict:
        return {
            "as_of": datetime(2026, 1, 3, 16, 0, 0),
            "cash_by_currency": {"CNY": 1000.0},
            "positions": {
                ("cn", "609901"): {
                    "quantity": 10.0,
                    "unit_cost": 100.0,
                    "market_value": 1100.0,
                    "currency": "CNY",
                }
            },
        }

    def test_matched_reconciliation_persists_only_comparison_snapshot(self) -> None:
        account_id = self._create_opening_account()
        before = self._row_counts()

        result = self.reconciliation.compare(
            account_id=account_id,
            observation=self._matched_observation(),
        )

        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["differences"], [])
        self.assertEqual(self._row_counts(), before)
        with self.db.get_session() as session:
            rows = session.execute(select(PortfolioReconciliationSnapshot)).scalars().all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].status, "matched")

        listed = self.reconciliation.list_snapshots(
            account_id=account_id,
            page=1,
            page_size=20,
        )
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["items"][0]["id"], result["id"])

    def test_reconciliation_accepts_the_existing_broker_read_snapshot_contract(self) -> None:
        account_id = self._create_opening_account()
        observation = self._matched_observation()
        broker_snapshot = BrokerAccountSnapshot(
            as_of=observation["as_of"],
            cash_by_currency=observation["cash_by_currency"],
            positions=observation["positions"],
        )

        result = self.reconciliation.compare(
            account_id=account_id,
            observation=broker_snapshot,
        )

        self.assertEqual(result["status"], "matched")

    def test_cost_or_valuation_difference_warns_but_quantity_difference_blocks(self) -> None:
        account_id = self._create_opening_account()
        warning_observation = self._matched_observation()
        warning_observation["positions"][("cn", "609901")]["unit_cost"] = 101.0
        warning_observation["positions"][("cn", "609901")]["market_value"] = 1110.0

        warning = self.reconciliation.compare(
            account_id=account_id,
            observation=warning_observation,
        )
        self.assertEqual(warning["status"], "warning")
        self.assertEqual(
            {item["kind"] for item in warning["differences"]},
            {"unit_cost", "market_value"},
        )

        blocking_observation = self._matched_observation()
        blocking_observation["positions"][("cn", "609901")]["quantity"] = 9.0
        blocking = self.reconciliation.compare(
            account_id=account_id,
            observation=blocking_observation,
        )
        self.assertEqual(blocking["status"], "blocking")
        self.assertIn("quantity", {item["kind"] for item in blocking["differences"]})

    def test_unknown_instrument_and_missing_ledger_position_are_blocking(self) -> None:
        account_id = self._create_opening_account()
        self.portfolio.upsert_instrument(
            market="cn",
            symbol="609902",
            asset_type="stock",
            currency="CNY",
        )
        observation = self._matched_observation()
        observation["positions"][("cn", "609999")] = {
            "quantity": 1.0,
            "unit_cost": 1.0,
            "market_value": 1.0,
            "currency": "CNY",
        }
        observation["positions"][("cn", "609902")] = {
            "quantity": 1.0,
            "unit_cost": 1.0,
            "market_value": 1.0,
            "currency": "CNY",
        }

        result = self.reconciliation.compare(account_id=account_id, observation=observation)

        self.assertEqual(result["status"], "blocking")
        self.assertEqual(
            {item["kind"] for item in result["differences"]},
            {"unknown_instrument", "missing_ledger_position"},
        )

    def test_missing_ledger_price_has_explicit_unavailable_reason(self) -> None:
        account = self.portfolio.create_account(
            name="Missing price",
            broker="citic",
            market="cn",
            base_currency="CNY",
        )
        account_id = account["id"]
        self.portfolio.upsert_instrument(
            market="cn",
            symbol="609901",
            asset_type="stock",
            currency="CNY",
        )
        self.portfolio.record_opening_position(
            account_id=account_id,
            market="cn",
            symbol="609901",
            effective_date=date(2026, 1, 1),
            quantity=10.0,
            unit_cost=100.0,
        )
        observation = self._matched_observation()
        observation["cash_by_currency"] = {}

        result = self.reconciliation.compare(account_id=account_id, observation=observation)

        self.assertEqual(result["status"], "warning")
        self.assertIn("ledger_price_unavailable", result["unavailable_reasons"])
        self.assertIn(
            "market_value_unavailable",
            {item["kind"] for item in result["differences"]},
        )

    def test_duplicate_normalized_cash_currency_is_rejected(self) -> None:
        account_id = self._create_opening_account()
        observation = self._matched_observation()
        observation["cash_by_currency"] = {"CNY": 1000.0, "cny": 1000.0}

        with self.assertRaisesRegex(ValueError, "duplicate normalized cash currency"):
            self.reconciliation.compare(account_id=account_id, observation=observation)

    def test_performance_uses_persisted_hkd_fx_and_records_reproducible_inputs(self) -> None:
        account = self.portfolio.create_account(
            name="HK via CITIC",
            broker="citic",
            market="hk",
            base_currency="CNY",
        )
        account_id = account["id"]
        self.portfolio.record_opening_cash(
            account_id=account_id,
            currency="HKD",
            effective_date=date(2026, 1, 1),
            amount=1000.0,
        )
        self.repo.save_fx_rate(
            from_currency="HKD",
            to_currency="CNY",
            rate_date=date(2026, 1, 1),
            rate=0.9,
            source="unit-test",
            is_stale=True,
        )

        result = self.performance.get_performance(
            account_id=account_id,
            from_date=date(2026, 1, 1),
            to_date=date(2026, 1, 2),
            cost_method="avg",
        )

        self.assertTrue(result["fx_stale"])
        self.assertAlmostEqual(result["inputs"]["valuations"][0]["total_equity"], 900.0)
        self.assertAlmostEqual(result["inputs"]["valuations"][1]["total_equity"], 900.0)
        self.assertAlmostEqual(result["twr"]["return_rate"], 0.0, places=10)
        self.assertAlmostEqual(result["xirr"]["annual_rate"], 0.0, places=8)

        with self.db.get_session() as session:
            snapshots = session.execute(
                select(PortfolioDailySnapshot).order_by(PortfolioDailySnapshot.snapshot_date)
            ).scalars().all()
        self.assertEqual([row.snapshot_date for row in snapshots], [date(2026, 1, 1), date(2026, 1, 2)])
        for row in snapshots:
            payload = json.loads(row.payload)
            self.assertIn("performance_input", payload)
            self.assertIn("external_flow", payload["performance_input"])

    def test_trades_fees_and_taxes_are_not_external_performance_flows(self) -> None:
        account = self.portfolio.create_account(
            name="Flow semantics",
            broker="citic",
            market="cn",
            base_currency="CNY",
        )
        account_id = account["id"]
        self.portfolio.record_cash_ledger(
            account_id=account_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="CNY",
        )
        self.portfolio.record_trade(
            account_id=account_id,
            symbol="609901",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=1.0,
            price=100.0,
            fee=2.0,
            tax=1.0,
            market="cn",
            currency="CNY",
        )
        self.portfolio.record_cash_ledger(
            account_id=account_id,
            event_date=date(2026, 1, 2),
            direction="out",
            amount=3.0,
            currency="CNY",
            note="import:citic; standalone_fee_cash_out; source=Sheet1:4",
        )
        self._save_close("609901", date(2026, 1, 3), 100.0)

        result = self.performance.get_performance(
            account_id=account_id,
            from_date=date(2026, 1, 1),
            to_date=date(2026, 1, 3),
            cost_method="avg",
        )

        self.assertEqual(
            {item["source"] for item in result["inputs"]["external_flows"]},
            {"cash_ledger"},
        )
        self.assertEqual(len(result["inputs"]["external_flows"]), 1)
        self.assertNotIn("trade", json.dumps(result["inputs"]["external_flows"]))

    def test_explicit_account_currency_conversion_is_internal_activity(self) -> None:
        account = self.portfolio.create_account(
            name="Internal FX",
            broker="citic",
            market="hk",
            base_currency="CNY",
        )
        account_id = account["id"]
        self.portfolio.record_cash_ledger(
            account_id=account_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="CNY",
        )
        self.repo.save_fx_rate(
            from_currency="HKD",
            to_currency="CNY",
            rate_date=date(2026, 1, 2),
            rate=0.9,
            source="unit-test",
            is_stale=False,
        )
        for direction, amount, currency in (
            ("out", 100.0, "CNY"),
            ("in", 110.0, "HKD"),
        ):
            self.portfolio.record_cash_ledger(
                account_id=account_id,
                event_date=date(2026, 1, 2),
                direction=direction,
                amount=amount,
                currency=currency,
                note="internal_currency_conversion; conversion_id=SYN-FX-1",
            )

        result = self.performance.get_performance(
            account_id=account_id,
            from_date=date(2026, 1, 1),
            to_date=date(2026, 1, 2),
        )

        self.assertEqual(len(result["inputs"]["external_flows"]), 1)
        self.assertAlmostEqual(result["twr"]["return_rate"], -0.001, places=10)


if __name__ == "__main__":
    unittest.main()
