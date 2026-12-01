# -*- coding: utf-8 -*-
"""Read-only broker boundary for file imports and future adapters."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from datetime import datetime
from string import hexdigits
from typing import Any, Mapping, Optional, Protocol, runtime_checkable

from src.schemas.portfolio_ledger import PortfolioEventType


@dataclass(frozen=True, slots=True)
class BrokerSourceDocument:
    """In-memory broker source document without a filesystem path."""

    filename: str
    content_type: str
    file_sha256: str
    content: bytes = field(repr=False)

    def __post_init__(self) -> None:
        filename = self.filename.strip()
        content_type = self.content_type.strip().lower()
        digest = self.file_sha256.strip().lower()
        content = bytes(self.content)
        if not filename:
            raise ValueError("filename is required")
        if not content_type:
            raise ValueError("content_type is required")
        if len(digest) != 64 or any(char not in hexdigits for char in digest):
            raise ValueError("file_sha256 must be a 64-character hexadecimal SHA-256")
        calculated = hashlib.sha256(content).hexdigest()
        if not hmac.compare_digest(digest, calculated):
            raise ValueError("file_sha256 does not match content")
        object.__setattr__(self, "filename", filename)
        object.__setattr__(self, "content_type", content_type)
        object.__setattr__(self, "file_sha256", digest)
        object.__setattr__(self, "content", content)


@dataclass(frozen=True, slots=True)
class BrokerStagedEvent:
    """One normalized broker event plus non-destructive validation issues."""

    event_type: Optional[PortfolioEventType]
    source_line_number: int
    normalized_payload: Mapping[str, Any]
    validation_issues: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.source_line_number <= 0:
            raise ValueError("source_line_number must be > 0")


@dataclass(frozen=True, slots=True)
class BrokerAccountSnapshot:
    """Read-only broker observation retained for later reconciliation."""

    as_of: datetime
    cash_by_currency: Mapping[str, float]
    positions: Mapping[tuple[str, str], Mapping[str, Any]]


@runtime_checkable
class BrokerReadAdapter(Protocol):
    """Future-safe broker read contract; it cannot place or modify orders."""

    adapter_id: str

    def stage_document(self, document: BrokerSourceDocument) -> tuple[BrokerStagedEvent, ...]: ...

    def read_account_snapshot(self, document: BrokerSourceDocument) -> BrokerAccountSnapshot | None: ...
