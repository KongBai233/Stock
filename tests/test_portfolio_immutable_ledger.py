# -*- coding: utf-8 -*-
"""Tests for append-only portfolio corrections through logical reversals."""

from __future__ import annotations

import inspect
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path

from sqlalchemy import select

from src.config import Config
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.portfolio_service import PortfolioConflictError, PortfolioOversellError, PortfolioService
from src.storage import (
    DatabaseManager,
    PortfolioCashLedger,
    PortfolioCorporateAction,
    PortfolioDailySnapshot,
    PortfolioEventReversal,
    PortfolioOpeningCashBalance,
    PortfolioOpeningPosition,
    PortfolioPosition,
    PortfolioPositionLot,
    PortfolioTrade,
)


class PortfolioImmutableLedgerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name)
        self.env_path = self.data_dir / ".env"
        self.db_path = self.data_dir / "portfolio_immutable_ledger.db"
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
        self.service = PortfolioService()

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    def _create_account(self, name: str = "Main") -> int:
        return self.service.create_account(
            name=name,
            broker="中信证券",
            market="cn",
            base_currency="CNY",
        )["id"]

    def _upsert_instrument(self) -> None:
        self.service.upsert_instrument(
            market="cn",
            symbol="600519",
            asset_type="stock",
            currency="CNY",
            lot_size=100,
            name="贵州茅台",
            metadata={},
        )

    def test_reversing_buy_preserves_source_and_removes_projection(self) -> None:
        account_id = self._create_account()
        self.service.record_cash_ledger(
            account_id=account_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10000,
            currency="CNY",
        )
        trade = self.service.record_trade(
            account_id=account_id,
            symbol="600519",
            market="cn",
            currency="CNY",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=10,
            price=100,
        )
        before = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=date(2026, 1, 2),
            include_realtime=False,
        )["accounts"][0]
        self.assertAlmostEqual(before["positions"][0]["quantity"], 10.0)

        reversal = self.service.reverse_event(
            account_id=account_id,
            event_type="trade",
            event_id=trade["id"],
            reason="成交数量录入错误",
        )
        self.assertEqual(reversal["event_id"], trade["id"])
        self.assertFalse(reversal["physically_deleted"])

        with self.db.get_session() as session:
            source = session.get(PortfolioTrade, trade["id"])
            reversal_row = session.get(PortfolioEventReversal, reversal["id"])
            snapshots = session.execute(
                select(PortfolioDailySnapshot).where(PortfolioDailySnapshot.account_id == account_id)
            ).scalars().all()
            positions = session.execute(
                select(PortfolioPosition).where(PortfolioPosition.account_id == account_id)
            ).scalars().all()
            lots = session.execute(
                select(PortfolioPositionLot).where(PortfolioPositionLot.account_id == account_id)
            ).scalars().all()
        self.assertIsNotNone(source)
        self.assertEqual(reversal_row.reason, "成交数量录入错误")
        self.assertEqual(snapshots, [])
        self.assertEqual(positions, [])
        self.assertEqual(lots, [])

        after = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=date(2026, 1, 2),
            include_realtime=False,
        )["accounts"][0]
        self.assertEqual(after["positions"], [])
        self.assertAlmostEqual(after["total_cash"], 10000.0)

    def test_duplicate_reversal_is_a_conflict(self) -> None:
        account_id = self._create_account()
        trade = self.service.record_trade(
            account_id=account_id,
            symbol="600519",
            market="cn",
            currency="CNY",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=10,
            price=100,
        )
        self.service.reverse_event(
            account_id=account_id,
            event_type="trade",
            event_id=trade["id"],
            reason="首次冲正",
        )

        with self.assertRaises(PortfolioConflictError):
            self.service.reverse_event(
                account_id=account_id,
                event_type="trade",
                event_id=trade["id"],
                reason="重复冲正",
            )

    def test_cash_corporate_action_and_opening_state_reversals_are_filtered(self) -> None:
        self._upsert_instrument()
        account_id = self._create_account()
        opening_cash = self.service.record_opening_cash(
            account_id=account_id,
            currency="CNY",
            effective_date=date(2026, 1, 1),
            amount=5000,
        )
        opening_position = self.service.record_opening_position(
            account_id=account_id,
            market="cn",
            symbol="600519",
            effective_date=date(2026, 1, 1),
            quantity=100,
            unit_cost=10,
        )
        cash = self.service.record_cash_ledger(
            account_id=account_id,
            event_date=date(2026, 1, 2),
            direction="in",
            amount=2000,
            currency="CNY",
        )
        action = self.service.record_corporate_action(
            account_id=account_id,
            market="cn",
            symbol="600519",
            currency="CNY",
            effective_date=date(2026, 1, 3),
            action_type="cash_dividend",
            cash_dividend_per_share=1,
        )

        before = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=date(2026, 1, 3),
            include_realtime=False,
        )["accounts"][0]
        self.assertAlmostEqual(before["total_cash"], 7100.0)
        self.assertAlmostEqual(before["positions"][0]["quantity"], 100.0)

        for event_type, event_id in (
            ("cash", cash["id"]),
            ("corporate_action", action["id"]),
            ("opening_position", opening_position["id"]),
            ("opening_cash", opening_cash["id"]),
        ):
            self.service.reverse_event(
                account_id=account_id,
                event_type=event_type,
                event_id=event_id,
                reason=f"reverse {event_type}",
            )

        after = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=date(2026, 1, 3),
            include_realtime=False,
        )["accounts"][0]
        self.assertAlmostEqual(after["total_cash"], 0.0)
        self.assertEqual(after["positions"], [])

        with self.db.get_session() as session:
            self.assertIsNotNone(session.get(PortfolioCashLedger, cash["id"]))
            self.assertIsNotNone(session.get(PortfolioCorporateAction, action["id"]))
            self.assertIsNotNone(session.get(PortfolioOpeningPosition, opening_position["id"]))
            self.assertIsNotNone(session.get(PortfolioOpeningCashBalance, opening_cash["id"]))
            reversals = session.execute(
                select(PortfolioEventReversal).where(PortfolioEventReversal.account_id == account_id)
            ).scalars().all()
        self.assertEqual(len(reversals), 4)

    def test_unknown_or_foreign_account_event_cannot_be_reversed(self) -> None:
        owner_id = self._create_account("Owner")
        other_id = self._create_account("Other")
        trade = self.service.record_trade(
            account_id=owner_id,
            symbol="600519",
            market="cn",
            currency="CNY",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=10,
            price=100,
        )

        with self.assertRaisesRegex(ValueError, "not found"):
            self.service.reverse_event(
                account_id=other_id,
                event_type="trade",
                event_id=trade["id"],
                reason="不属于该账户",
            )
        with self.assertRaisesRegex(ValueError, "not found"):
            self.service.reverse_event(
                account_id=owner_id,
                event_type="trade",
                event_id=999999,
                reason="不存在",
            )
        with self.assertRaisesRegex(ValueError, "event_type"):
            self.service.reverse_event(
                account_id=owner_id,
                event_type="unknown",
                event_id=trade["id"],
                reason="类型错误",
            )

    def test_replacement_is_reversal_plus_append_and_survives_restart(self) -> None:
        account_id = self._create_account()
        original = self.service.record_trade(
            account_id=account_id,
            symbol="600519",
            market="cn",
            currency="CNY",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=10,
            price=100,
            trade_uid="wrong-trade",
        )
        self.service.reverse_event(
            account_id=account_id,
            event_type="trade",
            event_id=original["id"],
            reason="数量应为 20",
        )
        replacement = self.service.record_trade(
            account_id=account_id,
            symbol="600519",
            market="cn",
            currency="CNY",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=20,
            price=100,
            trade_uid="replacement-trade",
        )
        before = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=date(2026, 1, 2),
            include_realtime=False,
        )

        with self.db.get_session() as session:
            trade_rows = session.execute(
                select(PortfolioTrade).where(PortfolioTrade.account_id == account_id)
            ).scalars().all()
        self.assertEqual(len(trade_rows), 2)
        self.assertNotEqual(original["id"], replacement["id"])
        self.assertAlmostEqual(before["accounts"][0]["positions"][0]["quantity"], 20.0)

        DatabaseManager.reset_instance()
        Config.reset_instance()
        self.db = DatabaseManager.get_instance()
        self.service = PortfolioService()
        after = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=date(2026, 1, 2),
            include_realtime=False,
        )
        self.assertEqual(before, after)

    def test_reversed_trades_and_openings_do_not_affect_write_validation(self) -> None:
        account_id = self._create_account()
        buy = self.service.record_trade(
            account_id=account_id,
            symbol="600519",
            market="cn",
            currency="CNY",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=10,
            price=100,
        )
        self.service.reverse_event(
            account_id=account_id,
            event_type="trade",
            event_id=buy["id"],
            reason="买入不存在",
        )
        with self.assertRaises(PortfolioOversellError):
            self.service.record_trade(
                account_id=account_id,
                symbol="600519",
                market="cn",
                currency="CNY",
                trade_date=date(2026, 1, 3),
                side="sell",
                quantity=1,
                price=100,
            )

        self._upsert_instrument()
        opening = self.service.record_opening_position(
            account_id=account_id,
            market="cn",
            symbol="600519",
            effective_date=date(2026, 1, 10),
            quantity=10,
            unit_cost=100,
        )
        self.service.reverse_event(
            account_id=account_id,
            event_type="opening_position",
            event_id=opening["id"],
            reason="期初持仓不存在",
        )
        earlier_trade = self.service.record_trade(
            account_id=account_id,
            symbol="600519",
            market="cn",
            currency="CNY",
            trade_date=date(2026, 1, 9),
            side="buy",
            quantity=1,
            price=100,
        )
        self.assertGreater(earlier_trade["id"], 0)

    def test_repository_has_no_executable_source_event_delete_paths(self) -> None:
        repo_path = Path(inspect.getsourcefile(PortfolioRepository) or "")
        service_path = Path(inspect.getsourcefile(PortfolioService) or "")
        repo_source = repo_path.read_text(encoding="utf-8")
        service_source = service_path.read_text(encoding="utf-8")

        for method_name in (
            "delete_trade",
            "delete_cash_ledger",
            "delete_corporate_action",
            "delete_trade_in_session",
            "delete_cash_ledger_in_session",
            "delete_corporate_action_in_session",
        ):
            self.assertNotIn(f"def {method_name}(", repo_source)
        self.assertNotIn("session.delete(", repo_source)
        for method_name in (
            "delete_trade_in_session",
            "delete_cash_ledger_in_session",
            "delete_corporate_action_in_session",
        ):
            self.assertNotIn(method_name, service_source)


if __name__ == "__main__":
    unittest.main()
