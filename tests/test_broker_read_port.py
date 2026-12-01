# -*- coding: utf-8 -*-
"""Contract tests for shared ledger schemas and the read-only broker port."""

from __future__ import annotations

import hashlib
import unittest
from dataclasses import fields
from datetime import date, datetime, timezone

from pydantic import ValidationError

from src.portfolio.ports import (
    BrokerAccountSnapshot,
    BrokerReadAdapter,
    BrokerSourceDocument,
    BrokerStagedEvent,
)
from src.schemas.portfolio_ledger import (
    PortfolioEventReversalResponse,
    PortfolioEventType,
    PortfolioImportBatchResponse,
    PortfolioImportBatchStatus,
    PortfolioInstrumentResponse,
    PortfolioInstrumentType,
    PortfolioOpeningCashBalanceResponse,
    PortfolioOpeningPositionResponse,
    PortfolioReconciliationStatus,
    PortfolioStagingRowStatus,
)


class _SyntheticBrokerAdapter:
    adapter_id = "synthetic-read-only"

    def stage_document(self, document: BrokerSourceDocument) -> tuple[BrokerStagedEvent, ...]:
        return (
            BrokerStagedEvent(
                event_type=PortfolioEventType.TRADE,
                source_line_number=2,
                normalized_payload={"symbol": "600519"},
                validation_issues=(),
            ),
        )

    def read_account_snapshot(self, document: BrokerSourceDocument) -> BrokerAccountSnapshot | None:
        return None


class BrokerReadPortTestCase(unittest.TestCase):
    def test_enum_contracts_are_finite_and_include_later_workflow_states(self) -> None:
        self.assertEqual(
            {item.value for item in PortfolioInstrumentType},
            {"stock", "etf", "exchange_fund", "convertible_bond", "cash"},
        )
        self.assertEqual(
            {item.value for item in PortfolioEventType},
            {"trade", "cash", "corporate_action", "opening_position", "opening_cash"},
        )
        self.assertEqual(
            {item.value for item in PortfolioImportBatchStatus},
            {"staged", "needs_review", "needs_adapter", "committed", "failed"},
        )
        self.assertEqual(
            {item.value for item in PortfolioStagingRowStatus},
            {"accepted", "needs_review", "duplicate", "committed", "failed"},
        )
        self.assertEqual(
            {item.value for item in PortfolioReconciliationStatus},
            {"matched", "warning", "blocking"},
        )

    def test_instrument_schema_rejects_unsupported_market_type_and_lot_size(self) -> None:
        valid = {
            "id": 1,
            "market": "cn",
            "symbol": "600519",
            "asset_type": "stock",
            "currency": "CNY",
            "lot_size": 100,
            "name": "Synthetic instrument",
            "metadata_json": "{}",
            "created_at": datetime(2026, 1, 1),
            "updated_at": datetime(2026, 1, 1),
        }
        self.assertEqual(PortfolioInstrumentResponse(**valid).market, "cn")
        for field_name, bad_value in (
            ("market", "us"),
            ("asset_type", "option"),
            ("lot_size", 0),
        ):
            with self.subTest(field=field_name):
                with self.assertRaises(ValidationError):
                    PortfolioInstrumentResponse(**{**valid, field_name: bad_value})

    def test_opening_and_reversal_schemas_reject_invalid_values(self) -> None:
        opening_position = {
            "id": 1,
            "account_id": 1,
            "market": "hk",
            "symbol": "00700",
            "effective_date": date(2026, 1, 1),
            "quantity": 200,
            "unit_cost": 350,
            "broker_unit_cost": 351,
            "created_at": datetime(2026, 1, 1),
        }
        with self.assertRaises(ValidationError):
            PortfolioOpeningPositionResponse(**{**opening_position, "quantity": -1})
        with self.assertRaises(ValidationError):
            PortfolioOpeningPositionResponse(**{**opening_position, "unit_cost": -0.01})
        with self.assertRaises(ValidationError):
            PortfolioOpeningCashBalanceResponse(
                id=1,
                account_id=1,
                currency="CNY",
                effective_date=date(2026, 1, 1),
                amount=-1,
                created_at=datetime(2026, 1, 1),
            )
        with self.assertRaises(ValidationError):
            PortfolioEventReversalResponse(
                id=1,
                account_id=1,
                event_type="trade",
                event_id=1,
                reason="   ",
                created_at=datetime(2026, 1, 1),
            )

    def test_safe_batch_response_has_no_raw_content_field(self) -> None:
        self.assertNotIn("raw_content", PortfolioImportBatchResponse.model_fields)
        with self.assertRaises(ValidationError):
            PortfolioImportBatchResponse(
                id=1,
                account_id=1,
                broker="citic",
                original_filename="trades.csv",
                file_sha256="0" * 64,
                status="staged",
                record_count=0,
                accepted_count=0,
                duplicate_count=0,
                failed_count=0,
                needs_review_count=0,
                created_at=datetime(2026, 1, 1),
                updated_at=datetime(2026, 1, 1),
                committed_at=None,
                raw_content=b"must-not-leak",
            )

    def test_source_document_has_bytes_and_hash_but_no_filesystem_path(self) -> None:
        content = b"synthetic broker bytes"
        document = BrokerSourceDocument(
            filename="trades.csv",
            content_type="text/csv",
            file_sha256=hashlib.sha256(content).hexdigest(),
            content=content,
        )
        self.assertEqual(
            {item.name for item in fields(BrokerSourceDocument)},
            {"filename", "content_type", "file_sha256", "content"},
        )
        self.assertNotIn("synthetic broker bytes", repr(document))
        with self.assertRaises(ValueError):
            BrokerSourceDocument(
                filename="trades.csv",
                content_type="text/csv",
                file_sha256="0" * 64,
                content=content,
            )

    def test_adapter_protocol_stages_typed_events_without_a_qmt_implementation(self) -> None:
        content = b"synthetic broker bytes"
        document = BrokerSourceDocument(
            filename="trades.csv",
            content_type="text/csv",
            file_sha256=hashlib.sha256(content).hexdigest(),
            content=content,
        )
        adapter = _SyntheticBrokerAdapter()

        self.assertIsInstance(adapter, BrokerReadAdapter)
        staged = adapter.stage_document(document)
        self.assertEqual(staged[0].event_type, PortfolioEventType.TRADE)
        self.assertEqual(staged[0].source_line_number, 2)
        self.assertEqual(staged[0].normalized_payload, {"symbol": "600519"})
        self.assertIsNone(adapter.read_account_snapshot(document))

        snapshot = BrokerAccountSnapshot(
            as_of=datetime(2026, 1, 2, tzinfo=timezone.utc),
            cash_by_currency={"CNY": 1000.0},
            positions={("cn", "600519"): {"quantity": 100.0}},
        )
        self.assertEqual(snapshot.cash_by_currency["CNY"], 1000.0)


if __name__ == "__main__":
    unittest.main()
