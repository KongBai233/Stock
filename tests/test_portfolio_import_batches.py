# -*- coding: utf-8 -*-
"""Persistent, reviewable, and atomic portfolio import batches."""

from __future__ import annotations

import csv
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from sqlalchemy import func, select

from src.config import Config
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.portfolio_import_service import CsvParserSpec, PortfolioImportService
from src.services.portfolio_service import PortfolioOversellError, PortfolioService
from src.storage import (
    DatabaseManager,
    PortfolioCashLedger,
    PortfolioCorporateAction,
    PortfolioImportBatch,
    PortfolioImportStagingRow,
    PortfolioTrade,
)


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "portfolio" / "citic_trade_sample.csv"
HEADERS = [
    "事件类型",
    "发生日期",
    "证券代码",
    "市场",
    "业务名称",
    "成交数量",
    "成交价格",
    "手续费",
    "印花税",
    "合同编号",
    "币种",
    "资金方向",
    "发生金额",
    "公司行动类型",
    "每股分红",
    "拆分比例",
    "港股通道",
    "费用语义",
    "来源证据",
]


class PortfolioImportBatchTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "portfolio_import_batches.db"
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
        self.portfolio = PortfolioService(repo=self.repo)
        self.importer = PortfolioImportService(portfolio_service=self.portfolio, repo=self.repo)
        self.account_id = int(
            self.portfolio.create_account(
                name="Synthetic CITIC account",
                broker="citic",
                market="cn",
                base_currency="CNY",
            )["id"]
        )

    def tearDown(self) -> None:
        PortfolioImportService._shared_parser_registry.pop("synthetic_custom", None)
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    @staticmethod
    def _trade_row(**overrides: str) -> dict[str, str]:
        row = {
            "事件类型": "trade",
            "发生日期": "2099-01-02",
            "证券代码": "609901",
            "市场": "cn",
            "业务名称": "证券买入",
            "成交数量": "100",
            "成交价格": "10.50",
            "手续费": "1.20",
            "印花税": "0",
            "合同编号": "SYN-CITIC-001",
            "币种": "CNY",
            "资金方向": "",
            "发生金额": "",
            "公司行动类型": "",
            "每股分红": "",
            "拆分比例": "",
            "港股通道": "",
            "费用语义": "",
            "来源证据": "",
        }
        row.update(overrides)
        return row

    @staticmethod
    def _csv_bytes(
        rows: list[dict[str, str]],
        *,
        encoding: str = "utf-8",
        bom: bool = False,
        headers: list[str] | None = None,
    ) -> bytes:
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=headers or HEADERS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        content = stream.getvalue().encode(encoding)
        if bom:
            content = b"\xef\xbb\xbf" + content
        return content

    def _count(self, model: object) -> int:
        with self.db.get_session() as session:
            return int(session.execute(select(func.count()).select_from(model)).scalar_one())

    def test_create_batch_decodes_bom_gb18030_and_xlsx_by_signature(self) -> None:
        fixture_text = FIXTURE_PATH.read_text(encoding="utf-8")
        utf8_batch = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="statement.bin",
            content=b"\xef\xbb\xbf" + fixture_text.encode("utf-8"),
        )
        self.assertEqual(utf8_batch["status"], "staged")
        self.assertEqual([row["normalized"]["side"] for row in utf8_batch["rows"]], ["buy", "sell"])

        gb_batch = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="not-really-xlsx.xlsx",
            content=fixture_text.encode("gb18030"),
        )
        self.assertEqual(gb_batch["status"], "staged")
        self.assertEqual(gb_batch["record_count"], 2)

        frame = pd.read_csv(io.StringIO(fixture_text), dtype=str, keep_default_na=False)
        workbook = io.BytesIO()
        with pd.ExcelWriter(workbook, engine="openpyxl") as writer:
            frame.to_excel(writer, index=False, sheet_name="synthetic")
        xlsx_batch = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="misleading.csv",
            content=workbook.getvalue(),
        )
        self.assertEqual(xlsx_batch["status"], "staged")
        self.assertEqual(xlsx_batch["record_count"], 2)

    def test_registered_parser_columns_remain_supported_by_persisted_batches(self) -> None:
        self.importer.register_parser(
            CsvParserSpec(
                broker="synthetic_custom",
                aliases=(),
                display_name="Synthetic custom",
                column_hints={
                    "trade_date": ("custom_date",),
                    "symbol": ("custom_symbol",),
                    "side": ("custom_side",),
                    "quantity": ("custom_quantity",),
                    "price": ("custom_price",),
                    "trade_uid": ("custom_id",),
                },
            )
        )
        content = (
            "custom_date,custom_symbol,custom_side,custom_quantity,custom_price,custom_id\n"
            "2099-01-02,609904,buy,10,12.5,SYN-CUSTOM-001\n"
        ).encode("utf-8")

        batch = self.importer.create_batch(
            account_id=self.account_id,
            broker="synthetic_custom",
            filename="custom.csv",
            content=content,
        )

        self.assertEqual(batch["status"], "staged")
        self.assertEqual(batch["rows"][0]["normalized"]["symbol"], "609904")

    def test_original_file_hash_is_idempotent_per_account_and_broker(self) -> None:
        content = FIXTURE_PATH.read_bytes()
        first = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="first.csv",
            content=content,
        )
        second = self.importer.create_batch(
            account_id=self.account_id,
            broker="zhongxin",
            filename="renamed.csv",
            content=content,
        )

        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["file_sha256"], second["file_sha256"])
        self.assertEqual(self._count(PortfolioImportBatch), 1)
        self.assertNotIn("raw_content", second)

    def test_semantic_trade_identity_keeps_distinct_fills_and_dedups_across_files(self) -> None:
        rows = [
            self._trade_row(**{"合同编号": "SYN-FILL-001"}),
            self._trade_row(**{"合同编号": "SYN-FILL-002"}),
        ]
        first = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="fills-a.csv",
            content=self._csv_bytes(rows),
        )
        committed = self.importer.commit_batch(batch_id=first["id"])
        self.assertEqual(committed["inserted_count"], 2)
        self.assertEqual(committed["duplicate_count"], 0)

        duplicate_content = self._csv_bytes(
            [self._trade_row(**{"合同编号": "SYN-FILL-001", "来源证据": "second-file"})]
        )
        second = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="fills-b.csv",
            content=duplicate_content,
        )
        self.assertEqual(second["rows"][0]["validation_status"], "duplicate")
        duplicate_commit = self.importer.commit_batch(batch_id=second["id"])
        self.assertEqual(duplicate_commit["inserted_count"], 0)
        self.assertEqual(duplicate_commit["duplicate_count"], 1)
        self.assertEqual(self._count(PortfolioTrade), 2)

        normalized_identity = {
            "broker": "citic",
            "trade_uid": "SYN-FILL-001",
            "trade_date": "2099-01-02",
            "symbol": "609901",
            "market": "cn",
            "side": "buy",
            "quantity": 100,
            "price": 10.5,
            "fee": 1.2,
            "tax": 0,
            "currency": "CNY",
        }
        first_hash = self.importer._build_dedup_hash(
            {**normalized_identity, "_source_line_number": 2}
        )
        moved_line_hash = self.importer._build_dedup_hash(
            {**normalized_identity, "_source_line_number": 99}
        )
        self.assertEqual(first_hash, moved_line_hash)
        self.assertNotEqual(
            first_hash,
            self.importer._build_dedup_hash(
                {**normalized_identity, "trade_uid": "SYN-FILL-002"}
            ),
        )

        unidentified = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="unidentified.csv",
            content=self._csv_bytes(
                [self._trade_row(**{"证券代码": "609903", "合同编号": ""})]
            ),
        )
        self.importer.commit_batch(batch_id=unidentified["id"])
        later_identified = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="later-identified.csv",
            content=self._csv_bytes(
                [
                    self._trade_row(
                        **{
                            "证券代码": "609903",
                            "合同编号": "SYN-LATER-ID",
                            "来源证据": "new file bytes",
                        }
                    )
                ]
            ),
        )
        self.assertEqual(later_identified["rows"][0]["validation_status"], "duplicate")

    def test_unknown_input_is_persisted_for_review_and_never_guessed(self) -> None:
        cases = [
            (
                "columns",
                self._csv_bytes([{"神秘字段": "value"}], headers=["神秘字段"]),
                "unsupported_columns",
            ),
            (
                "event-type",
                self._csv_bytes([self._trade_row(**{"事件类型": "mystery"})]),
                "unsupported_event_type",
            ),
            (
                "hk-channel",
                self._csv_bytes(
                    [
                        self._trade_row(
                            **{
                                "证券代码": "09991",
                                "市场": "hk",
                                "币种": "HKD",
                                "港股通道": "mystery_channel",
                            }
                        )
                    ]
                ),
                "unsupported_hk_channel",
            ),
            (
                "currency",
                self._csv_bytes([self._trade_row(**{"币种": "USD"})]),
                "unsupported_currency",
            ),
            (
                "fee-semantics",
                self._csv_bytes(
                    [
                        self._trade_row(
                            **{
                                "事件类型": "fee",
                                "业务名称": "费用",
                                "成交数量": "",
                                "成交价格": "",
                                "发生金额": "3.20",
                                "费用语义": "ambiguous",
                                "来源证据": "synthetic fee line",
                            }
                        )
                    ]
                ),
                "unsupported_fee_semantics",
            ),
            (
                "negative-trade-fee",
                self._csv_bytes([self._trade_row(**{"手续费": "-1.20"})]),
                "unsupported_fee_semantics",
            ),
        ]

        for name, content, expected_error in cases:
            with self.subTest(name=name):
                batch = self.importer.create_batch(
                    account_id=self.account_id,
                    broker="citic",
                    filename=f"{name}.csv",
                    content=content,
                )
                self.assertEqual(batch["status"], "needs_review")
                self.assertEqual(batch["rows"][0]["validation_status"], "needs_review")
                self.assertIn(expected_error, batch["rows"][0]["validation_error"])
                with self.assertRaises(ValueError):
                    self.importer.commit_batch(batch_id=batch["id"])

        unknown = b"\x00\x01\x02\x03not-a-statement"
        adapter_batch = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="pretend.csv",
            content=unknown,
        )
        self.assertEqual(adapter_batch["status"], "needs_adapter")
        self.assertEqual(adapter_batch["rows"], [])
        self.assertNotIn("raw_content", adapter_batch)
        with self.db.get_session() as session:
            stored = session.get(PortfolioImportBatch, adapter_batch["id"])
            self.assertEqual(stored.raw_content, unknown)

    def test_any_review_row_blocks_the_whole_batch(self) -> None:
        content = self._csv_bytes(
            [
                self._trade_row(**{"合同编号": "SYN-VALID-001"}),
                self._trade_row(**{"合同编号": "SYN-INVALID-001", "币种": "USD"}),
            ]
        )
        batch = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="mixed-validity.csv",
            content=content,
        )
        self.assertEqual(batch["accepted_count"], 1)
        self.assertEqual(batch["needs_review_count"], 1)

        with self.assertRaises(ValueError):
            self.importer.commit_batch(batch_id=batch["id"])

        self.assertEqual(self._count(PortfolioTrade), 0)
        preview = self.importer.preview_batch(batch_id=batch["id"])
        self.assertEqual(preview["status"], "needs_review")

        empty_batch = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="empty.csv",
            content=(",".join(HEADERS) + "\n").encode("utf-8"),
        )
        self.assertEqual(empty_batch["status"], "needs_review")
        self.assertEqual(empty_batch["rows"][0]["validation_error"], "empty_statement")
        with self.assertRaises(ValueError):
            self.importer.commit_batch(batch_id=empty_batch["id"])

    def test_trade_cash_corporate_action_and_explicit_fee_commit_together(self) -> None:
        rows = [
            self._trade_row(**{"合同编号": "SYN-TYPED-TRADE"}),
            self._trade_row(
                **{
                    "事件类型": "cash",
                    "业务名称": "银证转入",
                    "成交数量": "",
                    "成交价格": "",
                    "合同编号": "",
                    "资金方向": "in",
                    "发生金额": "5000",
                    "来源证据": "synthetic cash line",
                }
            ),
            self._trade_row(
                **{
                    "事件类型": "corporate_action",
                    "业务名称": "现金分红",
                    "成交数量": "",
                    "成交价格": "",
                    "合同编号": "",
                    "公司行动类型": "cash_dividend",
                    "每股分红": "0.50",
                    "来源证据": "synthetic dividend line",
                }
            ),
            self._trade_row(
                **{
                    "事件类型": "fee",
                    "业务名称": "独立费用",
                    "成交数量": "",
                    "成交价格": "",
                    "合同编号": "",
                    "发生金额": "3.20",
                    "费用语义": "cash_out",
                    "来源证据": "synthetic standalone fee line",
                }
            ),
        ]
        batch = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="typed-events.csv",
            content=self._csv_bytes(rows),
        )
        self.assertEqual(batch["status"], "staged")
        self.assertEqual([row["event_type"] for row in batch["rows"]], ["trade", "cash", "corporate_action", "cash"])

        with patch.object(
            self.repo,
            "_invalidate_account_cache_in_session",
            wraps=self.repo._invalidate_account_cache_in_session,
        ) as invalidate:
            result = self.importer.commit_batch(batch_id=batch["id"])

        self.assertEqual(result["status"], "committed")
        self.assertEqual(result["inserted_count"], 4)
        invalidate.assert_called_once()
        self.assertEqual(invalidate.call_args.kwargs["from_date"].isoformat(), "2099-01-02")
        self.assertEqual(self._count(PortfolioTrade), 1)
        self.assertEqual(self._count(PortfolioCashLedger), 2)
        self.assertEqual(self._count(PortfolioCorporateAction), 1)
        with self.db.get_session() as session:
            staging_statuses = session.execute(
                select(PortfolioImportStagingRow.validation_status).order_by(
                    PortfolioImportStagingRow.source_line_number
                )
            ).scalars().all()
            fee_cash = session.execute(
                select(PortfolioCashLedger).where(PortfolioCashLedger.direction == "out")
            ).scalar_one()
        self.assertEqual(staging_statuses, ["committed"] * 4)
        self.assertIn("synthetic standalone fee line", fee_cash.note)

    def test_final_oversell_rolls_back_every_earlier_event(self) -> None:
        rows = [
            self._trade_row(**{"合同编号": "SYN-ROLLBACK-BUY", "成交数量": "100"}),
            self._trade_row(
                **{
                    "事件类型": "cash",
                    "业务名称": "银证转入",
                    "成交数量": "",
                    "成交价格": "",
                    "合同编号": "",
                    "资金方向": "in",
                    "发生金额": "5000",
                    "来源证据": "synthetic cash line",
                }
            ),
            self._trade_row(
                **{
                    "发生日期": "2099-01-03",
                    "业务名称": "证券卖出",
                    "成交数量": "101",
                    "合同编号": "SYN-ROLLBACK-SELL",
                }
            ),
        ]
        batch = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="rollback.csv",
            content=self._csv_bytes(rows),
        )

        with self.assertRaises(PortfolioOversellError):
            self.importer.commit_batch(batch_id=batch["id"])

        self.assertEqual(self._count(PortfolioTrade), 0)
        self.assertEqual(self._count(PortfolioCashLedger), 0)
        preview = self.importer.preview_batch(batch_id=batch["id"])
        self.assertEqual(preview["status"], "staged")
        self.assertTrue(all(row["validation_status"] == "accepted" for row in preview["rows"]))

    def test_descending_statement_rows_commit_in_ledger_date_order(self) -> None:
        rows = [
            self._trade_row(
                **{
                    "发生日期": "2099-01-03",
                    "业务名称": "证券卖出",
                    "成交数量": "40",
                    "合同编号": "SYN-DESC-SELL",
                }
            ),
            self._trade_row(
                **{
                    "发生日期": "2099-01-02",
                    "成交数量": "100",
                    "合同编号": "SYN-DESC-BUY",
                }
            ),
        ]
        batch = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="descending.csv",
            content=self._csv_bytes(rows),
        )

        result = self.importer.commit_batch(batch_id=batch["id"])

        self.assertEqual(result["inserted_count"], 2)
        self.assertEqual(self._count(PortfolioTrade), 2)

    def test_restart_can_preview_and_commit_existing_batch(self) -> None:
        batch = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="restart.csv",
            content=self._csv_bytes([self._trade_row(**{"合同编号": "SYN-RESTART-001"})]),
        )
        batch_id = batch["id"]

        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        self.repo = PortfolioRepository(self.db)
        restarted_portfolio = PortfolioService(repo=self.repo)
        restarted = PortfolioImportService(portfolio_service=restarted_portfolio, repo=self.repo)

        preview = restarted.preview_batch(batch_id=batch_id)
        self.assertEqual(preview["status"], "staged")
        committed = restarted.commit_batch(batch_id=batch_id)
        self.assertEqual(committed["status"], "committed")
        self.assertEqual(committed["inserted_count"], 1)

    def test_committed_batch_cannot_be_committed_twice(self) -> None:
        batch = self.importer.create_batch(
            account_id=self.account_id,
            broker="citic",
            filename="one-shot.csv",
            content=self._csv_bytes([self._trade_row(**{"合同编号": "SYN-ONCE-001"})]),
        )
        self.importer.commit_batch(batch_id=batch["id"])

        with self.assertRaises(ValueError):
            self.importer.commit_batch(batch_id=batch["id"])


if __name__ == "__main__":
    unittest.main()
