# -*- coding: utf-8 -*-
"""Typed contracts shared by Stock Desk portfolio ledger workflows."""

from __future__ import annotations

import json
from datetime import date, datetime
from enum import Enum
from string import hexdigits
from typing import Any, Dict, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import PydanticCustomError


class PortfolioMarket(str, Enum):
    CN = "cn"
    HK = "hk"


class PortfolioInstrumentType(str, Enum):
    STOCK = "stock"
    ETF = "etf"
    EXCHANGE_FUND = "exchange_fund"
    CONVERTIBLE_BOND = "convertible_bond"
    CASH = "cash"


class PortfolioEventType(str, Enum):
    TRADE = "trade"
    CASH = "cash"
    CORPORATE_ACTION = "corporate_action"
    OPENING_POSITION = "opening_position"
    OPENING_CASH = "opening_cash"


class PortfolioImportBatchStatus(str, Enum):
    STAGED = "staged"
    NEEDS_REVIEW = "needs_review"
    NEEDS_ADAPTER = "needs_adapter"
    COMMITTED = "committed"
    FAILED = "failed"


class PortfolioStagingRowStatus(str, Enum):
    ACCEPTED = "accepted"
    NEEDS_REVIEW = "needs_review"
    DUPLICATE = "duplicate"
    COMMITTED = "committed"
    FAILED = "failed"


class PortfolioReconciliationStatus(str, Enum):
    MATCHED = "matched"
    WARNING = "warning"
    BLOCKING = "blocking"


class PortfolioRiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class PortfolioHkChannel(str, Enum):
    UNKNOWN = "unknown"
    HK_CONNECT = "hk_connect"
    DIRECT_HK = "direct_hk"


class _PortfolioLedgerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, validate_assignment=True)


class PortfolioInstrumentUpsertRequest(_PortfolioLedgerRequest):
    asset_type: PortfolioInstrumentType
    currency: str = Field(min_length=1, max_length=8)
    lot_size: Optional[float] = Field(default=None, gt=0)
    name: Optional[str] = Field(default=None, max_length=128)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("currency")
    @classmethod
    def _normalize_currency(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not normalized:
            raise PydanticCustomError("blank_currency", "currency must not be blank")
        return normalized

    @field_validator("metadata")
    @classmethod
    def _metadata_must_be_json_serializable(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        try:
            json.dumps(value, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise PydanticCustomError(
                "invalid_instrument_metadata",
                "metadata must contain JSON-compatible values",
            ) from exc
        return value


class PortfolioOpeningPositionCreateRequest(_PortfolioLedgerRequest):
    market: PortfolioMarket
    symbol: str = Field(min_length=1, max_length=16)
    effective_date: date
    quantity: float = Field(gt=0)
    unit_cost: float = Field(ge=0)
    broker_unit_cost: Optional[float] = Field(default=None, ge=0)


class PortfolioOpeningCashCreateRequest(_PortfolioLedgerRequest):
    currency: str = Field(min_length=1, max_length=8)
    effective_date: date
    amount: float = Field(ge=0)

    @field_validator("currency")
    @classmethod
    def _normalize_currency(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not normalized:
            raise PydanticCustomError("blank_currency", "currency must not be blank")
        return normalized


class PortfolioStrategyProfileUpsertRequest(_PortfolioLedgerRequest):
    objective: str = Field(min_length=1)
    horizon: str = Field(min_length=1, max_length=64)
    risk_level: PortfolioRiskLevel
    max_position_weight: float = Field(gt=0, le=1)
    notes: Optional[str] = None


class PortfolioBrokerProfileUpsertRequest(_PortfolioLedgerRequest):
    broker: str = Field(min_length=1, max_length=64)
    hk_channel: PortfolioHkChannel = PortfolioHkChannel.UNKNOWN
    evidence: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("evidence")
    @classmethod
    def _evidence_must_be_safe_json(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        forbidden_keys = {
            "account_no",
            "account_number",
            "brokerage_account",
            "fund_account",
            "securities_account",
            "shareholder_account",
        }

        def _check(item: Any) -> None:
            if isinstance(item, dict):
                for key, nested in item.items():
                    normalized_key = str(key).strip().lower().replace("-", "_").replace(" ", "_")
                    if normalized_key in forbidden_keys:
                        raise PydanticCustomError(
                            "sensitive_broker_evidence",
                            "evidence must not contain brokerage account identifiers",
                        )
                    _check(nested)
            elif isinstance(item, list):
                for nested in item:
                    _check(nested)

        _check(value)
        try:
            json.dumps(value, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise PydanticCustomError(
                "invalid_broker_evidence",
                "evidence must contain JSON-compatible values",
            ) from exc
        return value


class _PortfolioLedgerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", validate_assignment=True)


class PortfolioInstrumentResponse(_PortfolioLedgerResponse):
    id: int = Field(gt=0)
    market: PortfolioMarket
    symbol: str = Field(min_length=1, max_length=16)
    asset_type: PortfolioInstrumentType
    currency: str = Field(min_length=1, max_length=8)
    lot_size: Optional[float] = Field(default=None, gt=0)
    name: Optional[str] = Field(default=None, max_length=128)
    metadata_json: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    @field_validator("symbol", "currency")
    @classmethod
    def _required_text_must_not_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("value must not be blank")
        return normalized


class PortfolioOpeningPositionResponse(_PortfolioLedgerResponse):
    id: int = Field(gt=0)
    account_id: int = Field(gt=0)
    market: PortfolioMarket
    symbol: str = Field(min_length=1, max_length=16)
    effective_date: date
    quantity: float = Field(gt=0)
    unit_cost: float = Field(ge=0)
    broker_unit_cost: Optional[float] = Field(default=None, ge=0)
    created_at: datetime


class PortfolioOpeningCashBalanceResponse(_PortfolioLedgerResponse):
    id: int = Field(gt=0)
    account_id: int = Field(gt=0)
    currency: str = Field(min_length=1, max_length=8)
    effective_date: date
    amount: float = Field(ge=0)
    created_at: datetime


class PortfolioEventReversalResponse(_PortfolioLedgerResponse):
    id: int = Field(gt=0)
    account_id: int = Field(gt=0)
    event_type: PortfolioEventType
    event_id: int = Field(gt=0)
    reason: str = Field(min_length=1)
    created_at: datetime

    @field_validator("reason")
    @classmethod
    def _reason_must_not_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("reason must not be blank")
        return normalized


class PortfolioImportBatchResponse(_PortfolioLedgerResponse):
    """Safe batch metadata. Raw broker bytes are deliberately absent."""

    id: int = Field(gt=0)
    account_id: int = Field(gt=0)
    broker: str = Field(min_length=1, max_length=64)
    original_filename: str = Field(min_length=1, max_length=255)
    file_sha256: str
    status: PortfolioImportBatchStatus
    record_count: int = Field(ge=0)
    accepted_count: int = Field(ge=0)
    duplicate_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    needs_review_count: int = Field(ge=0)
    created_at: datetime
    updated_at: datetime
    committed_at: Optional[datetime] = None

    @field_validator("file_sha256")
    @classmethod
    def _sha256_must_be_hex(cls, value: str) -> str:
        normalized = value.strip().lower()
        if len(normalized) != 64 or any(char not in hexdigits for char in normalized):
            raise ValueError("file_sha256 must be a 64-character hexadecimal SHA-256")
        return normalized


class PortfolioImportStagingRowResponse(_PortfolioLedgerResponse):
    id: int = Field(gt=0)
    batch_id: int = Field(gt=0)
    source_line_number: int = Field(gt=0)
    event_type: Optional[PortfolioEventType] = None
    normalized_json: str
    dedup_key: Optional[str] = None
    validation_status: PortfolioStagingRowStatus
    validation_error: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class PortfolioReconciliationSnapshotResponse(_PortfolioLedgerResponse):
    id: int = Field(gt=0)
    account_id: int = Field(gt=0)
    batch_id: Optional[int] = Field(default=None, gt=0)
    as_of: datetime
    broker_snapshot_json: str
    calculated_snapshot_json: str
    differences_json: str
    status: PortfolioReconciliationStatus
    created_at: datetime


class PortfolioStrategyProfileResponse(_PortfolioLedgerResponse):
    id: int = Field(gt=0)
    account_id: int = Field(gt=0)
    objective: str = Field(min_length=1)
    horizon: str = Field(min_length=1, max_length=64)
    risk_level: PortfolioRiskLevel
    max_position_weight: float = Field(gt=0, le=1)
    notes: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class PortfolioBrokerAccountProfileResponse(_PortfolioLedgerResponse):
    id: int = Field(gt=0)
    account_id: int = Field(gt=0)
    broker: str = Field(min_length=1, max_length=64)
    hk_channel: PortfolioHkChannel
    evidence_json: Optional[str] = None
    created_at: datetime
    updated_at: datetime
