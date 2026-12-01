# -*- coding: utf-8 -*-
"""Tests for typed instruments, opening balances, and strategy profiles."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date
from pathlib import Path

import pandas as pd
from sqlalchemy import func, select

from src.config import Config
from src.services.portfolio_service import PortfolioConflictError, PortfolioService
from src.storage import DatabaseManager, PortfolioInstrument


class PortfolioOpeningStateTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name)
        self.env_path = self.data_dir / ".env"
        self.db_path = self.data_dir / "portfolio_opening_state.db"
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

    def _create_account(self) -> int:
        return self.service.create_account(
            name="中信证券",
            broker="中信证券",
            market="cn",
            base_currency="CNY",
            owner_id="local-user",
        )["id"]

    def _upsert_cn_instrument(self) -> dict:
        return self.service.upsert_instrument(
            market="cn",
            symbol="600519",
            asset_type="stock",
            currency="CNY",
            lot_size=100,
            name="贵州茅台",
            metadata={"sector": "consumer"},
        )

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
        self.db.save_daily_data(frame, code=symbol, data_source="opening-state-test")

    def test_instrument_upsert_updates_one_row_and_preserves_hk_details(self) -> None:
        first = self._upsert_cn_instrument()
        second = self.service.upsert_instrument(
            market="cn",
            symbol="600519",
            asset_type="stock",
            currency="CNY",
            lot_size=100,
            name="贵州茅台股份有限公司",
            metadata={"sector": "consumer", "source": "manual"},
        )

        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["name"], "贵州茅台股份有限公司")
        self.assertEqual(second["metadata"], {"sector": "consumer", "source": "manual"})
        with self.db.get_session() as session:
            count = session.execute(select(func.count()).select_from(PortfolioInstrument)).scalar_one()
        self.assertEqual(count, 1)

        hk = self.service.upsert_instrument(
            market="hk",
            symbol="00700",
            asset_type="stock",
            currency="HKD",
            lot_size=100,
            name="腾讯控股",
            metadata={"board": "main"},
        )
        self.assertEqual(hk["symbol"], "00700")
        self.assertEqual(hk["currency"], "HKD")
        self.assertEqual(hk["lot_size"], 100.0)
        self.assertEqual(self.service.get_instrument(market="hk", symbol="00700"), hk)

    def test_opening_state_seeds_cost_and_cash_without_synthetic_events(self) -> None:
        self._upsert_cn_instrument()
        account_id = self._create_account()
        self.service.record_opening_cash(
            account_id=account_id,
            currency="CNY",
            effective_date=date(2026, 1, 1),
            amount=5000,
        )
        self.service.record_opening_position(
            account_id=account_id,
            market="cn",
            symbol="600519",
            effective_date=date(2026, 1, 1),
            quantity=200,
            unit_cost=10,
            broker_unit_cost=10.2,
        )
        self._save_close("600519", date(2026, 1, 2), 12)

        snapshot = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=date(2026, 1, 2),
            include_realtime=False,
        )
        self.assertEqual(snapshot["cost_method"], "avg")
        account = snapshot["accounts"][0]
        self.assertAlmostEqual(account["total_cash"], 5000.0)
        self.assertEqual(len(account["positions"]), 1)
        self.assertAlmostEqual(account["positions"][0]["quantity"], 200.0)
        self.assertAlmostEqual(account["positions"][0]["total_cost"], 2000.0)
        self.assertAlmostEqual(account["positions"][0]["avg_cost"], 10.0)

        fifo = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=date(2026, 1, 2),
            cost_method="fifo",
            include_realtime=False,
        )
        self.assertAlmostEqual(fifo["accounts"][0]["positions"][0]["total_cost"], 2000.0)
        self.assertEqual(self.service.repo.list_trades(account_id, as_of=date(2026, 1, 2)), [])
        self.assertEqual(self.service.repo.list_cash_ledger(account_id, as_of=date(2026, 1, 2)), [])

    def test_trade_before_opening_position_is_rejected(self) -> None:
        self._upsert_cn_instrument()
        account_id = self._create_account()
        self.service.record_opening_position(
            account_id=account_id,
            market="cn",
            symbol="600519",
            effective_date=date(2026, 1, 10),
            quantity=200,
            unit_cost=10,
        )

        with self.assertRaisesRegex(ValueError, "before opening position"):
            self.service.record_trade(
                account_id=account_id,
                symbol="600519",
                market="cn",
                currency="CNY",
                trade_date=date(2026, 1, 9),
                side="buy",
                quantity=10,
                price=11,
            )
        self.assertEqual(self.service.repo.list_trades(account_id, as_of=date(2026, 1, 9)), [])

    def test_same_day_opening_split_and_sell_use_deterministic_order(self) -> None:
        self._upsert_cn_instrument()
        account_id = self._create_account()
        event_date = date(2026, 1, 1)
        self.service.record_opening_position(
            account_id=account_id,
            market="cn",
            symbol="600519",
            effective_date=event_date,
            quantity=100,
            unit_cost=10,
        )
        self.service.record_corporate_action(
            account_id=account_id,
            market="cn",
            symbol="600519",
            currency="CNY",
            effective_date=event_date,
            action_type="split_adjustment",
            split_ratio=2,
        )
        self.service.record_trade(
            account_id=account_id,
            market="cn",
            symbol="600519",
            currency="CNY",
            trade_date=event_date,
            side="sell",
            quantity=150,
            price=6,
        )
        self._save_close("600519", event_date, 6)

        for cost_method in ("avg", "fifo"):
            with self.subTest(cost_method=cost_method):
                snapshot = self.service.get_portfolio_snapshot(
                    account_id=account_id,
                    as_of=event_date,
                    cost_method=cost_method,
                    include_realtime=False,
                )["accounts"][0]
                self.assertAlmostEqual(snapshot["total_cash"], 900.0)
                self.assertAlmostEqual(snapshot["realized_pnl"], 150.0)
                self.assertAlmostEqual(snapshot["positions"][0]["quantity"], 50.0)
                self.assertAlmostEqual(snapshot["positions"][0]["avg_cost"], 5.0)
                self.assertAlmostEqual(snapshot["positions"][0]["total_cost"], 250.0)

    def test_duplicate_opening_position_is_a_conflict(self) -> None:
        self._upsert_cn_instrument()
        account_id = self._create_account()
        values = {
            "account_id": account_id,
            "market": "cn",
            "symbol": "600519",
            "effective_date": date(2026, 1, 1),
            "quantity": 200,
            "unit_cost": 10,
        }
        self.service.record_opening_position(**values)
        with self.assertRaises(PortfolioConflictError):
            self.service.record_opening_position(**values)
        self.assertEqual(len(self.service.list_opening_positions(account_id=account_id)), 1)

    def test_strategy_profile_validates_weight_and_round_trips(self) -> None:
        account_id = self._create_account()
        for invalid_weight in (0, -0.1, 1.01):
            with self.subTest(max_position_weight=invalid_weight):
                with self.assertRaisesRegex(ValueError, "max_position_weight"):
                    self.service.upsert_strategy_profile(
                        account_id=account_id,
                        objective="长期增值",
                        horizon="5年以上",
                        risk_level="medium",
                        max_position_weight=invalid_weight,
                        notes=None,
                    )

        saved = self.service.upsert_strategy_profile(
            account_id=account_id,
            objective="长期增值",
            horizon="5年以上",
            risk_level="medium",
            max_position_weight=0.2,
            notes="单票不超过两成",
        )
        self.assertEqual(saved, self.service.get_strategy_profile(account_id=account_id))
        self.assertAlmostEqual(saved["max_position_weight"], 0.2)

    def test_replay_is_stable_after_database_reopen(self) -> None:
        self._upsert_cn_instrument()
        account_id = self._create_account()
        self.service.record_opening_cash(
            account_id=account_id,
            currency="CNY",
            effective_date=date(2026, 1, 1),
            amount=5000,
        )
        self.service.record_opening_position(
            account_id=account_id,
            market="cn",
            symbol="600519",
            effective_date=date(2026, 1, 1),
            quantity=200,
            unit_cost=10,
        )
        self._save_close("600519", date(2026, 1, 2), 12)
        before = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=date(2026, 1, 2),
            include_realtime=False,
        )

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


if __name__ == "__main__":
    unittest.main()
