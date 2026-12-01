# -*- coding: utf-8 -*-
"""Portfolio CSV import service with extensible parser registry."""

from __future__ import annotations

import hashlib
import io
import json
import logging
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from src.repositories.portfolio_repo import (
    DuplicateTradeDedupHashError,
    DuplicateTradeUidError,
    ImportBatchConflictError as RepoImportBatchConflictError,
    ImportBatchNotFoundError as RepoImportBatchNotFoundError,
    ImportBatchValidationError as RepoImportBatchValidationError,
    PortfolioRepository,
)
from src.services.portfolio_import_normalizer import (
    DEFAULT_PARSER_SPECS,
    CsvParserSpec,
    build_dedup_hash,
    normalize_staging_row,
    normalize_trade_row,
    read_statement_frames,
    review_staging_row,
)
from src.services.portfolio_service import (
    PortfolioBusyError,
    PortfolioConflictError,
    PortfolioOversellError,
    PortfolioService,
)

logger = logging.getLogger(__name__)


class PortfolioImportBatchNotFoundError(ValueError):
    """Raised when a persisted import batch does not exist."""


class PortfolioImportConflictError(ValueError):
    """Raised when an import batch has already reached a terminal state."""


class PortfolioImportValidationError(ValueError):
    """Raised when an import batch contains rows that still need review."""


VALID_IMPORT_BATCH_STATUSES = {
    "staged",
    "needs_review",
    "needs_adapter",
    "committed",
    "failed",
}


class PortfolioImportService:
    """Parse broker CSV and commit normalized trade records with dedup."""
    _shared_parser_registry: Dict[str, CsvParserSpec] = {}
    _shared_broker_alias_map: Dict[str, str] = {}
    _shared_registry_initialized: bool = False

    def __init__(
        self,
        *,
        portfolio_service: Optional[PortfolioService] = None,
        repo: Optional[PortfolioRepository] = None,
    ):
        self.portfolio_service = portfolio_service or PortfolioService()
        self.repo = repo or PortfolioRepository()
        self._parser_registry = self.__class__._shared_parser_registry
        self._broker_alias_map = self.__class__._shared_broker_alias_map
        if not self.__class__._shared_registry_initialized:
            self._init_default_parsers()
            self.__class__._shared_registry_initialized = True

    def _init_default_parsers(self) -> None:
        for spec in DEFAULT_PARSER_SPECS:
            self.register_parser(spec)

    def register_parser(self, spec: CsvParserSpec) -> None:
        """Register or replace one broker parser spec."""
        broker = (spec.broker or "").strip().lower()
        if not broker:
            raise ValueError("broker is required")
        new_aliases = tuple(sorted({alias.strip().lower() for alias in spec.aliases if alias}))
        for alias in new_aliases:
            if alias == broker:
                raise ValueError(f"alias '{alias}' cannot be the same as broker id")
            existing_target = self._broker_alias_map.get(alias)
            if existing_target and existing_target != broker:
                raise ValueError(
                    f"alias '{alias}' already registered by broker '{existing_target}'"
                )
        for alias, target in list(self._broker_alias_map.items()):
            if target == broker and alias not in new_aliases:
                self._broker_alias_map.pop(alias, None)
        self._parser_registry[broker] = CsvParserSpec(
            broker=broker,
            aliases=new_aliases,
            display_name=spec.display_name or broker,
            column_hints=dict(spec.column_hints or {}),
        )
        for alias in self._parser_registry[broker].aliases:
            self._broker_alias_map[alias] = broker

    def list_supported_brokers(self) -> List[Dict[str, Any]]:
        """List canonical broker ids and aliases for frontend selector."""
        items: List[Dict[str, Any]] = []
        for broker in sorted(self._parser_registry.keys()):
            aliases = sorted(alias for alias, target in self._broker_alias_map.items() if target == broker)
            items.append(
                {
                    "broker": broker,
                    "aliases": aliases,
                    "display_name": self._parser_registry[broker].display_name,
                }
            )
        return items

    def create_batch(
        self,
        *,
        account_id: int,
        broker: str,
        filename: str,
        content: bytes,
    ) -> Dict[str, Any]:
        broker_norm = self._normalize_broker(broker)
        if account_id <= 0:
            raise ValueError("account_id must be > 0")
        if not isinstance(content, bytes) or not content:
            raise ValueError("content is required")
        original_filename = Path(filename or "statement").name or "statement"
        file_sha256 = hashlib.sha256(content).hexdigest()

        with self.repo.portfolio_write_session() as session:
            account = self.portfolio_service._require_active_account_in_session(
                session=session,
                account_id=account_id,
            )
            existing = self.repo.get_import_batch_by_file_in_session(
                session=session,
                account_id=account_id,
                broker=broker_norm,
                file_sha256=file_sha256,
            )
            if existing is not None:
                existing_rows = self.repo.list_import_staging_rows_in_session(
                    session=session,
                    batch_id=int(existing.id),
                )
                return self._batch_to_dict(existing, rows=existing_rows)

            frames = read_statement_frames(content)
            if frames is None:
                batch = self.repo.create_import_batch_in_session(
                    session=session,
                    account_id=account_id,
                    broker=broker_norm,
                    original_filename=original_filename,
                    file_sha256=file_sha256,
                    raw_content=content,
                    status="needs_adapter",
                    staging_rows=[],
                )
                return self._batch_to_dict(batch, rows=[])

            staging_rows: List[Dict[str, Any]] = []
            source_line_number = 2
            seen_trade_uids: set[str] = set()
            seen_dedup_hashes: set[str] = set()
            parser_spec = self._parser_registry[broker_norm]
            for sheet_name, frame in frames:
                for _, source_row in frame.iterrows():
                    staged = normalize_staging_row(
                        row=source_row,
                        parser_spec=parser_spec,
                        broker=broker_norm,
                        account_market=account.market,
                        account_currency=account.base_currency,
                        source_line_number=source_line_number,
                        source_sheet=sheet_name,
                    )
                    if staged["validation_status"] == "accepted" and staged["event_type"] == "trade":
                        normalized = staged["normalized"]
                        trade_uid = (normalized.get("trade_uid") or "").strip()
                        dedup_hash = (normalized.get("dedup_hash") or "").strip()
                        is_duplicate = bool(
                            (trade_uid and trade_uid in seen_trade_uids)
                            or (dedup_hash and dedup_hash in seen_dedup_hashes)
                            or self._has_persisted_trade_identity_in_session(
                                session=session,
                                account_id=account_id,
                                payload=normalized,
                            )
                        )
                        if is_duplicate:
                            staged["validation_status"] = "duplicate"
                            staged["validation_error"] = "duplicate_trade_identity"
                        else:
                            if trade_uid:
                                seen_trade_uids.add(trade_uid)
                            if dedup_hash:
                                seen_dedup_hashes.add(dedup_hash)
                    staging_rows.append(staged)
                    source_line_number += 1

            if not staging_rows:
                staging_rows.append(
                    review_staging_row(
                        source_line_number=1,
                        source_sheet=frames[0][0] if frames else "statement",
                        source_columns=(
                            [str(column) for column in frames[0][1].columns]
                            if frames
                            else []
                        ),
                        error="empty_statement",
                    )
                )

            status = (
                "needs_review"
                if any(row["validation_status"] == "needs_review" for row in staging_rows)
                else "staged"
            )
            batch = self.repo.create_import_batch_in_session(
                session=session,
                account_id=account_id,
                broker=broker_norm,
                original_filename=original_filename,
                file_sha256=file_sha256,
                raw_content=content,
                status=status,
                staging_rows=staging_rows,
            )
            rows = self.repo.list_import_staging_rows_in_session(
                session=session,
                batch_id=int(batch.id),
            )
            return self._batch_to_dict(batch, rows=rows)

    def preview_batch(self, *, batch_id: int) -> Dict[str, Any]:
        if batch_id <= 0:
            raise ValueError("batch_id must be > 0")
        with self.repo.portfolio_write_session() as session:
            batch = self.repo.get_import_batch_in_session(session=session, batch_id=batch_id)
            if batch is None:
                raise PortfolioImportBatchNotFoundError(
                    f"Portfolio import batch not found: {batch_id}"
                )
            rows = self.repo.list_import_staging_rows_in_session(
                session=session,
                batch_id=batch_id,
            )
            if batch.status != "committed":
                seen_trade_uids: set[str] = set()
                seen_dedup_hashes: set[str] = set()
                for row in rows:
                    if row.event_type != "trade" or row.validation_status in {
                        "needs_review",
                        "failed",
                    }:
                        continue
                    payload = json.loads(row.normalized_json)
                    trade_uid = (payload.get("trade_uid") or "").strip()
                    dedup_hash = (payload.get("dedup_hash") or "").strip()
                    is_duplicate = bool(
                        (trade_uid and trade_uid in seen_trade_uids)
                        or (dedup_hash and dedup_hash in seen_dedup_hashes)
                        or self._has_persisted_trade_identity_in_session(
                            session=session,
                            account_id=int(batch.account_id),
                            payload=payload,
                        )
                    )
                    self.repo.update_import_staging_row_in_session(
                        row=row,
                        validation_status="duplicate" if is_duplicate else "accepted",
                        validation_error="duplicate_trade_identity" if is_duplicate else None,
                    )
                    if not is_duplicate:
                        if trade_uid:
                            seen_trade_uids.add(trade_uid)
                        if dedup_hash:
                            seen_dedup_hashes.add(dedup_hash)
                self.repo.refresh_import_batch_counts_in_session(session=session, batch=batch)
            return self._batch_to_dict(batch, rows=rows)

    def commit_batch(self, *, batch_id: int) -> Dict[str, Any]:
        if batch_id <= 0:
            raise ValueError("batch_id must be > 0")
        try:
            with self.repo.portfolio_write_session() as session:
                batch = self.repo.get_import_batch_in_session(session=session, batch_id=batch_id)
                if batch is None:
                    raise RepoImportBatchNotFoundError(
                        f"Portfolio import batch not found: {batch_id}"
                    )
                self.portfolio_service._require_active_account_in_session(
                    session=session,
                    account_id=int(batch.account_id),
                )

                def validate_event(
                    current_session: Any,
                    event_type: str,
                    payload: Dict[str, Any],
                ) -> None:
                    self._validate_staged_event_in_session(
                        session=current_session,
                        account_id=int(batch.account_id),
                        event_type=event_type,
                        payload=payload,
                    )

                committed, inserted_count = self.repo.commit_import_batch_in_session(
                    session=session,
                    batch_id=batch_id,
                    validate_event=validate_event,
                )
                rows = self.repo.list_import_staging_rows_in_session(
                    session=session,
                    batch_id=batch_id,
                )
                return self._batch_to_dict(
                    committed,
                    rows=rows,
                    inserted_count=inserted_count,
                )
        except RepoImportBatchNotFoundError as exc:
            raise PortfolioImportBatchNotFoundError(str(exc)) from exc
        except RepoImportBatchConflictError as exc:
            raise PortfolioImportConflictError(str(exc)) from exc
        except RepoImportBatchValidationError as exc:
            raise PortfolioImportValidationError(str(exc)) from exc

    def get_batch(self, *, batch_id: int) -> Dict[str, Any]:
        batch, rows = self.repo.get_import_batch(batch_id=batch_id)
        if batch is None:
            raise PortfolioImportBatchNotFoundError(
                f"Portfolio import batch not found: {batch_id}"
            )
        return self._batch_to_dict(batch, rows=rows)

    def list_batches(
        self,
        *,
        account_id: Optional[int] = None,
        status: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        if account_id is not None and account_id <= 0:
            raise ValueError("account_id must be > 0")
        status_norm = (status or "").strip().lower() or None
        if status_norm is not None and status_norm not in VALID_IMPORT_BATCH_STATUSES:
            raise ValueError("unsupported import batch status")
        if page <= 0 or page_size <= 0 or page_size > 100:
            raise ValueError("page must be > 0 and page_size must be between 1 and 100")
        rows, total = self.repo.list_import_batches(
            account_id=account_id,
            status=status_norm,
            page=page,
            page_size=page_size,
        )
        return {
            "items": [self._batch_to_dict(row) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def parse_trade_csv(
        self,
        *,
        broker: str,
        content: bytes,
    ) -> Dict[str, Any]:
        broker_norm = self._normalize_broker(broker)
        parser_spec = self._parser_registry[broker_norm]
        df = self._read_csv(content)

        records: List[Dict[str, Any]] = []
        skipped = 0
        errors: List[str] = []

        for idx, row in df.iterrows():
            normalized = normalize_trade_row(row=row, parser_spec=parser_spec)
            if normalized is None:
                skipped += 1
                continue
            try:
                normalized["_source_line_number"] = int(idx) + 2
                normalized["dedup_hash"] = self._build_dedup_hash(
                    {**normalized, "broker": broker_norm}
                )
                records.append(normalized)
            except Exception as exc:  # pragma: no cover - defensive path
                skipped += 1
                errors.append(f"row={idx + 1}: {exc}")

        return {
            "broker": broker_norm,
            "record_count": len(records),
            "skipped_count": skipped,
            "error_count": len(errors),
            "records": records,
            "errors": errors[:20],
        }

    def commit_trade_records(
        self,
        *,
        account_id: int,
        broker: str,
        records: List[Dict[str, Any]],
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        broker_norm = self._normalize_broker(broker)
        duplicate_count = 0
        errors: List[str] = []
        seen_trade_uids: set[str] = set()
        seen_dedup_hashes: set[str] = set()
        inserted_count = 0
        failed_count = 0

        try:
            with self.repo.portfolio_write_session() as session:
                account = self.portfolio_service._require_active_account_in_session(
                    session=session,
                    account_id=account_id,
                )
                for i, record in enumerate(records):
                    payload = self._normalize_legacy_trade_record(
                        record=record,
                        broker=broker_norm,
                        account_market=account.market,
                    )
                    trade_uid = (payload.get("trade_uid") or "").strip()
                    dedup_hash = (payload.get("dedup_hash") or "").strip()
                    is_duplicate = bool(
                        (trade_uid and trade_uid in seen_trade_uids)
                        or (dedup_hash and dedup_hash in seen_dedup_hashes)
                        or self._has_persisted_trade_identity_in_session(
                            session=session,
                            account_id=account_id,
                            payload=payload,
                        )
                    )
                    if is_duplicate:
                        duplicate_count += 1
                        continue
                    if trade_uid:
                        seen_trade_uids.add(trade_uid)
                    if dedup_hash:
                        seen_dedup_hashes.add(dedup_hash)

                    self._validate_staged_event_in_session(
                        session=session,
                        account_id=account_id,
                        event_type="trade",
                        payload=payload,
                    )
                    if not dry_run:
                        self.repo.add_trade_in_session(
                            session=session,
                            account_id=account_id,
                            trade_uid=trade_uid or None,
                            symbol=payload["symbol"],
                            market=payload["market"],
                            currency=payload["currency"],
                            trade_date=date.fromisoformat(payload["trade_date"]),
                            side=payload["side"],
                            quantity=float(payload["quantity"]),
                            price=float(payload["price"]),
                            fee=float(payload["fee"]),
                            tax=float(payload["tax"]),
                            note=payload.get("note"),
                            dedup_hash=dedup_hash or None,
                        )
                    inserted_count += 1
        except (PortfolioConflictError, DuplicateTradeUidError, DuplicateTradeDedupHashError):
            duplicate_count += 1
            inserted_count = 0
        except PortfolioOversellError as exc:
            inserted_count = 0
            failed_count = 1
            errors.append(str(exc))
        except PortfolioBusyError as exc:
            inserted_count = 0
            failed_count = 1
            errors.append(f"portfolio_busy: {exc}")
        except Exception as exc:
            inserted_count = 0
            failed_count = 1
            errors.append(str(exc))

        return {
            "account_id": account_id,
            "record_count": len(records),
            "inserted_count": inserted_count,
            "duplicate_count": duplicate_count,
            "failed_count": failed_count,
            "dry_run": bool(dry_run),
            "errors": errors[:20],
        }

    def _normalize_legacy_trade_record(
        self,
        *,
        record: Dict[str, Any],
        broker: str,
        account_market: str,
    ) -> Dict[str, Any]:
        trade_date_value = record.get("trade_date")
        trade_date_obj = (
            trade_date_value
            if isinstance(trade_date_value, date)
            else date.fromisoformat(str(trade_date_value))
        )
        market = str(record.get("market") or account_market).strip().lower()
        currency = str(
            record.get("currency") or ("HKD" if market == "hk" else "CNY")
        ).strip().upper()
        payload = {
            "broker": broker,
            "trade_date": trade_date_obj.isoformat(),
            "trade_timestamp": record.get("trade_timestamp"),
            "symbol": self.portfolio_service._normalize_symbol_for_storage(str(record["symbol"])),
            "market": market,
            "side": str(record["side"]).strip().lower(),
            "quantity": float(record["quantity"]),
            "price": float(record["price"]),
            "fee": float(record.get("fee", 0.0) or 0.0),
            "tax": float(record.get("tax", 0.0) or 0.0),
            "trade_uid": (record.get("trade_uid") or "").strip() or None,
            "currency": currency,
            "note": (record.get("note") or "").strip() or f"csv_import:{broker}",
        }
        payload["dedup_hash"] = self._build_dedup_hash(payload)
        return payload

    def _has_persisted_trade_identity_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        payload: Dict[str, Any],
    ) -> bool:
        trade_uid = (payload.get("trade_uid") or "").strip()
        if trade_uid and self.repo.has_trade_uid_in_session(
            session=session,
            account_id=account_id,
            trade_uid=trade_uid,
        ):
            return True
        dedup_hash = (payload.get("dedup_hash") or "").strip()
        if dedup_hash and self.repo.has_trade_dedup_hash_in_session(
            session=session,
            account_id=account_id,
            dedup_hash=dedup_hash,
        ):
            return True
        return self.repo.has_trade_semantic_match_in_session(
            session=session,
            account_id=account_id,
            symbol=payload["symbol"],
            market=payload["market"],
            currency=payload["currency"],
            trade_date=date.fromisoformat(payload["trade_date"]),
            side=payload["side"],
            quantity=float(payload["quantity"]),
            price=float(payload["price"]),
            fee=float(payload.get("fee", 0.0)),
            tax=float(payload.get("tax", 0.0)),
            existing_trade_uid_missing_only=bool(trade_uid),
        )

    def _validate_staged_event_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        event_type: str,
        payload: Dict[str, Any],
    ) -> None:
        account = self.portfolio_service._require_active_account_in_session(
            session=session,
            account_id=account_id,
        )
        if event_type == "trade":
            side = str(payload.get("side") or "").strip().lower()
            quantity = float(payload.get("quantity", 0.0))
            price = float(payload.get("price", 0.0))
            fee = float(payload.get("fee", 0.0))
            tax = float(payload.get("tax", 0.0))
            if side not in {"buy", "sell"}:
                raise ValueError("side must be buy or sell")
            if quantity <= 0 or price <= 0 or fee < 0 or tax < 0:
                raise ValueError("invalid trade amount")
            market = self.portfolio_service._normalize_market(payload.get("market") or account.market)
            currency = self.portfolio_service._normalize_currency(
                payload.get("currency")
                or self.portfolio_service._default_currency_for_market(market)
            )
            trade_date = date.fromisoformat(payload["trade_date"])
            self.portfolio_service._validate_trade_not_before_opening_position(
                account_id=account_id,
                symbol=payload["symbol"],
                market=market,
                trade_date=trade_date,
                session=session,
            )
            if side == "sell":
                self.portfolio_service._validate_sell_quantity(
                    account_id=account_id,
                    symbol=payload["symbol"],
                    market=market,
                    currency=currency,
                    trade_date=trade_date,
                    quantity=quantity,
                    session=session,
                )
            return
        if event_type == "cash":
            if payload.get("direction") not in {"in", "out"}:
                raise ValueError("direction must be in or out")
            if float(payload.get("amount", 0.0)) <= 0:
                raise ValueError("amount must be > 0")
            self.portfolio_service._normalize_currency(payload.get("currency") or account.base_currency)
            date.fromisoformat(payload["event_date"])
            return
        if event_type == "corporate_action":
            action_type = payload.get("action_type")
            if action_type == "cash_dividend":
                value = payload.get("cash_dividend_per_share")
                if value is None or float(value) < 0:
                    raise ValueError("cash_dividend_per_share must be >= 0")
            elif action_type == "split_adjustment":
                value = payload.get("split_ratio")
                if value is None or float(value) <= 0:
                    raise ValueError("split_ratio must be > 0")
            else:
                raise ValueError("unsupported corporate action")
            self.portfolio_service._normalize_market(payload.get("market") or account.market)
            self.portfolio_service._normalize_currency(payload["currency"])
            date.fromisoformat(payload["effective_date"])
            return
        raise ValueError(f"unsupported staging event type: {event_type}")

    @staticmethod
    def _batch_to_dict(
        batch: Any,
        *,
        rows: Optional[List[Any]] = None,
        inserted_count: Optional[int] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "id": int(batch.id),
            "account_id": int(batch.account_id),
            "broker": batch.broker,
            "original_filename": batch.original_filename,
            "file_sha256": batch.file_sha256,
            "status": batch.status,
            "record_count": int(batch.record_count),
            "accepted_count": int(batch.accepted_count),
            "duplicate_count": int(batch.duplicate_count),
            "failed_count": int(batch.failed_count),
            "needs_review_count": int(batch.needs_review_count),
            "created_at": batch.created_at.isoformat() if batch.created_at else None,
            "updated_at": batch.updated_at.isoformat() if batch.updated_at else None,
            "committed_at": batch.committed_at.isoformat() if batch.committed_at else None,
        }
        if rows is not None:
            payload["rows"] = [
                {
                    "id": int(row.id),
                    "source_line_number": int(row.source_line_number),
                    "event_type": row.event_type,
                    "normalized": json.loads(row.normalized_json),
                    "dedup_key": row.dedup_key,
                    "validation_status": row.validation_status,
                    "validation_error": row.validation_error,
                }
                for row in rows
            ]
        if inserted_count is not None:
            payload["inserted_count"] = int(inserted_count)
        return payload

    def _normalize_broker(self, value: str) -> str:
        broker = (value or "").strip().lower()
        broker = self._broker_alias_map.get(broker, broker)
        if broker not in self._parser_registry:
            supported = ", ".join(sorted(self._parser_registry.keys()))
            raise ValueError(f"broker must be one of: {supported}")
        return broker

    @staticmethod
    def _read_csv(content: bytes) -> pd.DataFrame:
        for encoding in ("utf-8-sig", "gbk", "gb18030"):
            try:
                return pd.read_csv(
                    io.BytesIO(content),
                    encoding=encoding,
                    dtype=str,
                    keep_default_na=False,
                )
            except UnicodeDecodeError:
                continue
        return pd.read_csv(io.BytesIO(content), dtype=str, keep_default_na=False)

    @staticmethod
    def _build_dedup_hash(record: Dict[str, Any]) -> str:
        return build_dedup_hash(record)
