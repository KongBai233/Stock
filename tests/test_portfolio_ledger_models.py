# -*- coding: utf-8 -*-
"""Schema tests for additive Stock Desk portfolio ledger support tables."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError

from src.config import Config
from src.storage import (
    CURRENT_SCHEMA_VERSION,
    DatabaseManager,
    DatabaseSchemaMigration,
    PortfolioAccount,
    PortfolioBrokerAccountProfile,
    PortfolioEventReversal,
    PortfolioImportBatch,
    PortfolioImportStagingRow,
    PortfolioInstrument,
    PortfolioOpeningCashBalance,
    PortfolioOpeningPosition,
    PortfolioReconciliationSnapshot,
    PortfolioStrategyProfile,
)


class PortfolioLedgerModelTestCase(unittest.TestCase):
    """Verify fresh creation, constraints, and database reopening."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "portfolio_models.db"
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

    def _inspector(self):
        return inspect(self.db._engine)

    def _unique_columns(self, table_name: str) -> set[tuple[str, ...]]:
        return {
            tuple(item["column_names"])
            for item in self._inspector().get_unique_constraints(table_name)
        }

    def _check_names(self, table_name: str) -> set[str]:
        return {
            str(item["name"])
            for item in self._inspector().get_check_constraints(table_name)
        }

    def _foreign_keys(self, table_name: str) -> set[tuple[tuple[str, ...], str, tuple[str, ...]]]:
        return {
            (
                tuple(item["constrained_columns"]),
                str(item["referred_table"]),
                tuple(item["referred_columns"]),
            )
            for item in self._inspector().get_foreign_keys(table_name)
        }

    def test_fresh_database_has_all_ledger_support_tables_and_columns(self) -> None:
        inspector = self._inspector()
        expected_columns = {
            "portfolio_instruments": {
                "id", "market", "symbol", "asset_type", "currency", "lot_size",
                "name", "metadata_json", "created_at", "updated_at",
            },
            "portfolio_opening_positions": {
                "id", "account_id", "market", "symbol", "effective_date",
                "quantity", "unit_cost", "broker_unit_cost", "created_at",
            },
            "portfolio_opening_cash_balances": {
                "id", "account_id", "currency", "effective_date", "amount", "created_at",
            },
            "portfolio_event_reversals": {
                "id", "account_id", "event_type", "event_id", "reason", "created_at",
            },
            "portfolio_import_batches": {
                "id", "account_id", "broker", "original_filename", "file_sha256",
                "raw_content", "status", "record_count", "accepted_count",
                "duplicate_count", "failed_count", "needs_review_count", "created_at",
                "updated_at", "committed_at",
            },
            "portfolio_import_staging_rows": {
                "id", "batch_id", "source_line_number", "event_type", "normalized_json",
                "dedup_key", "validation_status", "validation_error", "created_at", "updated_at",
            },
            "portfolio_reconciliation_snapshots": {
                "id", "account_id", "batch_id", "as_of", "broker_snapshot_json",
                "calculated_snapshot_json", "differences_json", "status", "created_at",
            },
            "portfolio_strategy_profiles": {
                "id", "account_id", "objective", "horizon", "risk_level",
                "max_position_weight", "notes", "created_at", "updated_at",
            },
            "portfolio_broker_account_profiles": {
                "id", "account_id", "broker", "hk_channel", "evidence_json",
                "created_at", "updated_at",
            },
        }

        table_names = set(inspector.get_table_names())
        self.assertTrue(expected_columns.keys() <= table_names)
        for table_name, columns in expected_columns.items():
            actual = {item["name"] for item in inspector.get_columns(table_name)}
            self.assertTrue(columns <= actual, table_name)

    def test_ledger_identity_constraints_and_foreign_keys_are_explicit(self) -> None:
        self.assertIn(("market", "symbol"), self._unique_columns("portfolio_instruments"))
        self.assertIn(
            ("account_id", "market", "symbol", "effective_date"),
            self._unique_columns("portfolio_opening_positions"),
        )
        self.assertIn(
            ("account_id", "currency", "effective_date"),
            self._unique_columns("portfolio_opening_cash_balances"),
        )
        self.assertIn(("event_type", "event_id"), self._unique_columns("portfolio_event_reversals"))
        self.assertIn(
            ("account_id", "broker", "file_sha256"),
            self._unique_columns("portfolio_import_batches"),
        )
        self.assertIn(
            ("batch_id", "source_line_number"),
            self._unique_columns("portfolio_import_staging_rows"),
        )
        self.assertIn(("account_id",), self._unique_columns("portfolio_strategy_profiles"))
        self.assertIn(("account_id",), self._unique_columns("portfolio_broker_account_profiles"))

        account_fk = (("account_id",), "portfolio_accounts", ("id",))
        for table_name in (
            "portfolio_opening_positions",
            "portfolio_opening_cash_balances",
            "portfolio_event_reversals",
            "portfolio_import_batches",
            "portfolio_reconciliation_snapshots",
            "portfolio_strategy_profiles",
            "portfolio_broker_account_profiles",
        ):
            self.assertIn(account_fk, self._foreign_keys(table_name), table_name)
        self.assertIn(
            (("market", "symbol"), "portfolio_instruments", ("market", "symbol")),
            self._foreign_keys("portfolio_opening_positions"),
        )
        self.assertIn(
            (("batch_id",), "portfolio_import_batches", ("id",)),
            self._foreign_keys("portfolio_import_staging_rows"),
        )
        self.assertIn(
            (("batch_id",), "portfolio_import_batches", ("id",)),
            self._foreign_keys("portfolio_reconciliation_snapshots"),
        )

    def test_enum_and_numeric_bounds_have_named_database_checks(self) -> None:
        expected_checks = {
            "portfolio_instruments": {
                "ck_portfolio_instrument_market",
                "ck_portfolio_instrument_asset_type",
                "ck_portfolio_instrument_lot_size",
            },
            "portfolio_opening_positions": {
                "ck_portfolio_opening_position_market",
                "ck_portfolio_opening_position_quantity",
                "ck_portfolio_opening_position_unit_cost",
                "ck_portfolio_opening_position_broker_unit_cost",
            },
            "portfolio_opening_cash_balances": {"ck_portfolio_opening_cash_amount"},
            "portfolio_event_reversals": {
                "ck_portfolio_event_reversal_type",
                "ck_portfolio_event_reversal_event_id",
                "ck_portfolio_event_reversal_reason",
            },
            "portfolio_import_batches": {
                "ck_portfolio_import_batch_status",
                "ck_portfolio_import_batch_counts",
            },
            "portfolio_import_staging_rows": {
                "ck_portfolio_import_staging_event_type",
                "ck_portfolio_import_staging_source_line",
                "ck_portfolio_import_staging_status",
            },
            "portfolio_reconciliation_snapshots": {"ck_portfolio_reconciliation_status"},
            "portfolio_strategy_profiles": {
                "ck_portfolio_strategy_risk_level",
                "ck_portfolio_strategy_max_position_weight",
            },
            "portfolio_broker_account_profiles": {"ck_portfolio_broker_hk_channel"},
        }
        for table_name, check_names in expected_checks.items():
            self.assertTrue(check_names <= self._check_names(table_name), table_name)

    def test_database_rejects_invalid_instrument_market_and_lot_size(self) -> None:
        with self.assertRaises(IntegrityError):
            with self.db.get_session() as session:
                session.add(
                    PortfolioInstrument(
                        market="us",
                        symbol="TEST",
                        asset_type="stock",
                        currency="USD",
                    )
                )
                session.commit()

        with self.assertRaises(IntegrityError):
            with self.db.get_session() as session:
                session.add(
                    PortfolioInstrument(
                        market="cn",
                        symbol="600519",
                        asset_type="stock",
                        currency="CNY",
                        lot_size=0,
                    )
                )
                session.commit()

    def test_raw_import_bytes_are_not_exposed_by_model_repr(self) -> None:
        batch = PortfolioImportBatch(
            account_id=1,
            broker="citic",
            original_filename="trades.csv",
            file_sha256="0" * 64,
            raw_content=b"sensitive-broker-export",
            status="staged",
        )
        self.assertNotIn("sensitive-broker-export", repr(batch))

    def test_database_reopens_with_ledger_data_and_migration_record(self) -> None:
        with self.db.get_session() as session:
            account = PortfolioAccount(
                name="Reopen account",
                broker="CITIC",
                market="cn",
                base_currency="CNY",
                is_active=True,
            )
            session.add(account)
            session.add(
                PortfolioInstrument(
                    market="cn",
                    symbol="600519",
                    asset_type="stock",
                    currency="CNY",
                    lot_size=100,
                    name="Synthetic instrument",
                )
            )
            session.commit()

        DatabaseManager.reset_instance()
        Config.reset_instance()
        self.db = DatabaseManager.get_instance()

        self.assertIn("portfolio_import_batches", set(self._inspector().get_table_names()))
        with self.db.get_session() as session:
            instrument = session.execute(
                select(PortfolioInstrument).where(
                    PortfolioInstrument.market == "cn",
                    PortfolioInstrument.symbol == "600519",
                )
            ).scalar_one()
            migration = session.execute(
                select(DatabaseSchemaMigration).where(
                    DatabaseSchemaMigration.version == CURRENT_SCHEMA_VERSION
                )
            ).scalar_one()
        self.assertEqual(instrument.name, "Synthetic instrument")
        self.assertIn("Stock Desk", migration.description)


if __name__ == "__main__":
    unittest.main()
