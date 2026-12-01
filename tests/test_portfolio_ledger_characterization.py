# -*- coding: utf-8 -*-
"""Characterization tests for the existing portfolio ledger and CITIC import."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date
from pathlib import Path

import pandas as pd
from sqlalchemy import select

from src.config import Config
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.portfolio_import_service import PortfolioImportService
from src.services.portfolio_service import PortfolioService
from src.storage import DatabaseManager, PortfolioDailySnapshot


class PortfolioLedgerCharacterizationTestCase(unittest.TestCase):
    """Lock replay and import behavior before the ledger refactor."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "portfolio_characterization.db"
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
        self.repo = PortfolioRepository(self.db)
        self.service = PortfolioService(repo=self.repo)
        self.importer = PortfolioImportService(
            portfolio_service=self.service,
            repo=self.repo,
        )

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    def _create_account(self) -> int:
        account = self.service.create_account(
            name="CITIC characterization",
            broker="CITIC",
            market="cn",
            base_currency="CNY",
        )
        return int(account["id"])

    def _save_close(self, *, symbol: str, on_date: date, close: float) -> None:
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
        self.db.save_daily_data(frame, code=symbol, data_source="characterization-test")

    @staticmethod
    def _projection(snapshot: dict) -> dict:
        account = snapshot["accounts"][0]
        return {
            "total_cash": account["total_cash"],
            "total_market_value": account["total_market_value"],
            "total_equity": account["total_equity"],
            "realized_pnl": account["realized_pnl"],
            "unrealized_pnl": account["unrealized_pnl"],
            "fee_total": account["fee_total"],
            "tax_total": account["tax_total"],
            "positions": [
                {
                    "symbol": item["symbol"],
                    "quantity": item["quantity"],
                    "avg_cost": item["avg_cost"],
                    "total_cost": item["total_cost"],
                }
                for item in account["positions"]
            ],
        }

    def test_avg_and_fifo_snapshots_coexist_for_same_account_and_date(self) -> None:
        account_id = self._create_account()
        as_of = date(2026, 1, 3)
        self.service.record_cash_ledger(
            account_id=account_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10_000,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=account_id,
            symbol="600519",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=100,
            price=10,
            fee=5,
            market="cn",
            currency="CNY",
        )

        avg_snapshot = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=as_of,
            cost_method="avg",
            include_realtime=False,
        )
        fifo_snapshot = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=as_of,
            cost_method="fifo",
            include_realtime=False,
        )

        self.assertEqual(avg_snapshot["cost_method"], "avg")
        self.assertEqual(fifo_snapshot["cost_method"], "fifo")
        with self.db.get_session() as session:
            rows = session.execute(
                select(PortfolioDailySnapshot).where(
                    PortfolioDailySnapshot.account_id == account_id,
                    PortfolioDailySnapshot.snapshot_date == as_of,
                )
            ).scalars().all()
            self.assertEqual({row.cost_method for row in rows}, {"avg", "fifo"})
            self.assertEqual(len(rows), 2)

    def test_replaying_same_accepted_events_twice_is_identical(self) -> None:
        account_id = self._create_account()
        as_of = date(2026, 1, 5)
        self.service.record_cash_ledger(
            account_id=account_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10_000,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=account_id,
            symbol="600519",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=100,
            price=10,
            fee=10,
            market="cn",
            currency="CNY",
        )
        self.service.record_trade(
            account_id=account_id,
            symbol="600519",
            trade_date=date(2026, 1, 3),
            side="buy",
            quantity=100,
            price=12,
            fee=10,
            market="cn",
            currency="CNY",
        )
        self.service.record_trade(
            account_id=account_id,
            symbol="600519",
            trade_date=date(2026, 1, 4),
            side="sell",
            quantity=50,
            price=15,
            fee=5,
            tax=1,
            market="cn",
            currency="CNY",
        )
        self._save_close(symbol="600519", on_date=as_of, close=14)

        first = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=as_of,
            cost_method="avg",
            include_realtime=False,
        )
        second = self.service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=as_of,
            cost_method="avg",
            include_realtime=False,
        )

        first_projection = self._projection(first)
        self.assertEqual(first_projection, self._projection(second))
        self.assertEqual(first_projection["positions"][0]["quantity"], 150.0)
        self.assertAlmostEqual(first_projection["positions"][0]["total_cost"], 1665.0)
        self.assertAlmostEqual(first_projection["total_cash"], 8524.0)
        self.assertAlmostEqual(first_projection["realized_pnl"], 189.0)
        self.assertAlmostEqual(first_projection["unrealized_pnl"], 435.0)

    def test_citic_parser_normalizes_anonymized_buy_and_sell_without_network(self) -> None:
        content = (
            "发生日期,证券代码,业务名称,成交数量,成交价格,手续费,印花税,合同编号,币种\n"
            "2026-01-02,600519,证券买入,100,10.50,1.20,0,BUY-001,CNY\n"
            "2026-01-03,00700,证券卖出,200,350.00,2.50,1.00,SELL-001,HKD\n"
        ).encode("utf-8-sig")

        result = self.importer.parse_trade_csv(broker="citic", content=content)

        self.assertEqual(result["broker"], "citic")
        self.assertEqual(result["record_count"], 2)
        self.assertEqual(result["skipped_count"], 0)
        self.assertEqual(result["error_count"], 0)
        buy, sell = result["records"]
        self.assertEqual(
            {
                "trade_date": buy["trade_date"],
                "symbol": buy["symbol"],
                "side": buy["side"],
                "quantity": buy["quantity"],
                "price": buy["price"],
                "fee": buy["fee"],
                "tax": buy["tax"],
                "trade_uid": buy["trade_uid"],
                "currency": buy["currency"],
            },
            {
                "trade_date": date(2026, 1, 2),
                "symbol": "600519",
                "side": "buy",
                "quantity": 100.0,
                "price": 10.5,
                "fee": 1.2,
                "tax": 0.0,
                "trade_uid": "BUY-001",
                "currency": "CNY",
            },
        )
        self.assertEqual(sell["trade_date"], date(2026, 1, 3))
        self.assertEqual(sell["symbol"], "00700")
        self.assertEqual(sell["side"], "sell")
        self.assertEqual(sell["quantity"], 200.0)
        self.assertEqual(sell["price"], 350.0)
        self.assertEqual(sell["fee"], 2.5)
        self.assertEqual(sell["tax"], 1.0)
        self.assertEqual(sell["trade_uid"], "SELL-001")
        self.assertEqual(sell["currency"], "HKD")
        self.assertEqual(len(buy["dedup_hash"]), 64)
        self.assertNotEqual(buy["dedup_hash"], sell["dedup_hash"])

    def test_import_commit_rolls_back_every_row_after_later_oversell(self) -> None:
        account_id = self._create_account()
        valid_buy = {
            "trade_date": date(2026, 1, 2),
            "symbol": "600519",
            "side": "buy",
            "quantity": 100,
            "price": 10,
            "fee": 0,
            "tax": 0,
            "market": "cn",
            "currency": "CNY",
            "trade_uid": "PARTIAL-BUY-001",
        }
        invalid_oversell = {
            "trade_date": date(2026, 1, 3),
            "symbol": "600519",
            "side": "sell",
            "quantity": 101,
            "price": 11,
            "fee": 0,
            "tax": 0,
            "market": "cn",
            "currency": "CNY",
            "trade_uid": "PARTIAL-SELL-001",
        }

        result = self.importer.commit_trade_records(
            account_id=account_id,
            broker="citic",
            records=[valid_buy, invalid_oversell],
        )

        self.assertEqual(result["inserted_count"], 0)
        self.assertEqual(result["failed_count"], 1)
        _, total = self.repo.query_trades(
            account_id=account_id,
            date_from=None,
            date_to=None,
            symbols=None,
            side=None,
            page=1,
            page_size=20,
        )
        self.assertEqual(total, 0)


if __name__ == "__main__":
    unittest.main()
