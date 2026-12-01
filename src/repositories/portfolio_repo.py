# -*- coding: utf-8 -*-
"""Portfolio repository.

Provides DB access helpers for portfolio account/events/snapshot tables.
"""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import and_, delete, desc, func, select
from sqlalchemy.exc import IntegrityError, OperationalError

from src.storage import (
    DatabaseManager,
    PortfolioAccount,
    PortfolioCashLedger,
    PortfolioCorporateAction,
    PortfolioDailySnapshot,
    PortfolioEventReversal,
    PortfolioFxRate,
    PortfolioBrokerAccountProfile,
    PortfolioInstrument,
    PortfolioImportBatch,
    PortfolioImportStagingRow,
    PortfolioOpeningCashBalance,
    PortfolioOpeningPosition,
    PortfolioPosition,
    PortfolioPositionLot,
    PortfolioReconciliationSnapshot,
    PortfolioStrategyProfile,
    PortfolioTrade,
    StockDaily,
)

logger = logging.getLogger(__name__)


class DuplicateTradeUidError(Exception):
    """Raised when trade_uid conflicts with existing record in one account."""


class DuplicateTradeDedupHashError(Exception):
    """Raised when dedup hash conflicts with existing record in one account."""


class PortfolioBusyError(Exception):
    """Raised when SQLite write serialization cannot acquire the ledger lock."""


class DuplicateOpeningPositionError(Exception):
    """Raised when an immutable opening position identity already exists."""


class DuplicateOpeningCashError(Exception):
    """Raised when an immutable opening cash identity already exists."""


class ReversibleEventNotFoundError(Exception):
    """Raised when a reversal target does not exist in the claimed account."""


class DuplicateEventReversalError(Exception):
    """Raised when a source event already has an immutable reversal."""


class ImportBatchNotFoundError(Exception):
    """Raised when a persisted import batch does not exist."""


class ImportBatchConflictError(Exception):
    """Raised when an import batch cannot transition from its current state."""


class ImportBatchValidationError(Exception):
    """Raised when review or failed rows make a batch unsafe to commit."""


REVERSIBLE_EVENT_SPECS = {
    "trade": (PortfolioTrade, "trade_date"),
    "cash": (PortfolioCashLedger, "event_date"),
    "corporate_action": (PortfolioCorporateAction, "effective_date"),
    "opening_position": (PortfolioOpeningPosition, "effective_date"),
    "opening_cash": (PortfolioOpeningCashBalance, "effective_date"),
}


class PortfolioRepository:
    """DB access layer for portfolio P0 domain."""

    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()

    # ------------------------------------------------------------------
    # Account CRUD
    # ------------------------------------------------------------------
    def create_account(
        self,
        *,
        name: str,
        broker: Optional[str],
        market: str,
        base_currency: str,
        owner_id: Optional[str] = None,
    ) -> PortfolioAccount:
        with self.db.get_session() as session:
            row = PortfolioAccount(
                owner_id=owner_id,
                name=name,
                broker=broker,
                market=market,
                base_currency=base_currency,
                is_active=True,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return row

    def get_account(self, account_id: int, include_inactive: bool = False) -> Optional[PortfolioAccount]:
        with self.db.get_session() as session:
            return self.get_account_in_session(
                session=session,
                account_id=account_id,
                include_inactive=include_inactive,
            )

    def list_accounts(self, include_inactive: bool = False) -> List[PortfolioAccount]:
        with self.db.get_session() as session:
            query = select(PortfolioAccount)
            if not include_inactive:
                query = query.where(PortfolioAccount.is_active.is_(True))
            rows = session.execute(query.order_by(PortfolioAccount.id.asc())).scalars().all()
            return list(rows)

    def get_account_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        include_inactive: bool = False,
    ) -> Optional[PortfolioAccount]:
        conditions = [PortfolioAccount.id == account_id]
        if not include_inactive:
            conditions.append(PortfolioAccount.is_active.is_(True))
        return session.execute(
            select(PortfolioAccount).where(and_(*conditions)).limit(1)
        ).scalar_one_or_none()

    def update_account(self, account_id: int, fields: Dict[str, Any]) -> Optional[PortfolioAccount]:
        with self.db.get_session() as session:
            row = session.execute(
                select(PortfolioAccount).where(PortfolioAccount.id == account_id).limit(1)
            ).scalar_one_or_none()
            if row is None:
                return None
            for key, value in fields.items():
                setattr(row, key, value)
            row.updated_at = datetime.now()
            session.commit()
            session.refresh(row)
            return row

    def deactivate_account(self, account_id: int) -> bool:
        with self.db.get_session() as session:
            row = session.execute(
                select(PortfolioAccount).where(PortfolioAccount.id == account_id).limit(1)
            ).scalar_one_or_none()
            if row is None:
                return False
            row.is_active = False
            row.updated_at = datetime.now()
            session.commit()
            return True

    # ------------------------------------------------------------------
    # Instruments, opening state, and account profiles
    # ------------------------------------------------------------------
    def upsert_instrument(
        self,
        *,
        market: str,
        symbol: str,
        fields: Dict[str, Any],
    ) -> PortfolioInstrument:
        with self.portfolio_write_session() as session:
            row = session.execute(
                select(PortfolioInstrument).where(
                    and_(
                        PortfolioInstrument.market == market,
                        PortfolioInstrument.symbol == symbol,
                    )
                ).limit(1)
            ).scalar_one_or_none()
            if row is None:
                row = PortfolioInstrument(market=market, symbol=symbol, **fields)
                session.add(row)
            else:
                for key, value in fields.items():
                    setattr(row, key, value)
                row.updated_at = datetime.now()
            session.flush()
            session.refresh(row)
            session.expunge(row)
            return row

    def get_instrument(self, *, market: str, symbol: str) -> Optional[PortfolioInstrument]:
        with self.db.get_session() as session:
            return self.get_instrument_in_session(session=session, market=market, symbol=symbol)

    def get_instrument_in_session(
        self,
        *,
        session: Any,
        market: str,
        symbol: str,
    ) -> Optional[PortfolioInstrument]:
        return session.execute(
            select(PortfolioInstrument).where(
                and_(
                    PortfolioInstrument.market == market,
                    PortfolioInstrument.symbol == symbol,
                )
            ).limit(1)
        ).scalar_one_or_none()

    def add_opening_position_in_session(
        self,
        *,
        session: Any,
        values: Dict[str, Any],
    ) -> PortfolioOpeningPosition:
        existing_id = session.execute(
            select(PortfolioOpeningPosition.id).where(
                and_(
                    PortfolioOpeningPosition.account_id == values["account_id"],
                    PortfolioOpeningPosition.market == values["market"],
                    PortfolioOpeningPosition.symbol == values["symbol"],
                    PortfolioOpeningPosition.effective_date == values["effective_date"],
                )
            ).limit(1)
        ).scalar_one_or_none()
        if existing_id is not None:
            raise DuplicateOpeningPositionError(
                "Duplicate opening position for "
                f"account_id={values['account_id']}, market={values['market']}, "
                f"symbol={values['symbol']}, effective_date={values['effective_date']}"
            )
        row = PortfolioOpeningPosition(**values)
        session.add(row)
        self._invalidate_account_cache_in_session(
            session=session,
            account_id=int(values["account_id"]),
            from_date=values["effective_date"],
        )
        session.flush()
        session.refresh(row)
        return row

    def add_opening_cash_in_session(
        self,
        *,
        session: Any,
        values: Dict[str, Any],
    ) -> PortfolioOpeningCashBalance:
        existing_id = session.execute(
            select(PortfolioOpeningCashBalance.id).where(
                and_(
                    PortfolioOpeningCashBalance.account_id == values["account_id"],
                    PortfolioOpeningCashBalance.currency == values["currency"],
                    PortfolioOpeningCashBalance.effective_date == values["effective_date"],
                )
            ).limit(1)
        ).scalar_one_or_none()
        if existing_id is not None:
            raise DuplicateOpeningCashError(
                "Duplicate opening cash for "
                f"account_id={values['account_id']}, currency={values['currency']}, "
                f"effective_date={values['effective_date']}"
            )
        row = PortfolioOpeningCashBalance(**values)
        session.add(row)
        self._invalidate_account_cache_in_session(
            session=session,
            account_id=int(values["account_id"]),
            from_date=values["effective_date"],
        )
        session.flush()
        session.refresh(row)
        return row

    def list_opening_positions_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        as_of: date,
    ) -> List[PortfolioOpeningPosition]:
        rows = session.execute(
            select(PortfolioOpeningPosition)
            .where(
                and_(
                    PortfolioOpeningPosition.account_id == account_id,
                    PortfolioOpeningPosition.effective_date <= as_of,
                )
            )
            .order_by(PortfolioOpeningPosition.effective_date.asc(), PortfolioOpeningPosition.id.asc())
        ).scalars().all()
        return list(rows)

    def list_opening_positions(self, *, account_id: int, as_of: date) -> List[PortfolioOpeningPosition]:
        with self.db.get_session() as session:
            return self.list_opening_positions_in_session(
                session=session,
                account_id=account_id,
                as_of=as_of,
            )

    def list_opening_cash_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        as_of: date,
    ) -> List[PortfolioOpeningCashBalance]:
        rows = session.execute(
            select(PortfolioOpeningCashBalance)
            .where(
                and_(
                    PortfolioOpeningCashBalance.account_id == account_id,
                    PortfolioOpeningCashBalance.effective_date <= as_of,
                )
            )
            .order_by(PortfolioOpeningCashBalance.effective_date.asc(), PortfolioOpeningCashBalance.id.asc())
        ).scalars().all()
        return list(rows)

    def list_opening_cash(self, *, account_id: int, as_of: date) -> List[PortfolioOpeningCashBalance]:
        with self.db.get_session() as session:
            return self.list_opening_cash_in_session(
                session=session,
                account_id=account_id,
                as_of=as_of,
            )

    def upsert_strategy_profile(
        self,
        *,
        account_id: int,
        fields: Dict[str, Any],
    ) -> PortfolioStrategyProfile:
        with self.portfolio_write_session() as session:
            row = session.execute(
                select(PortfolioStrategyProfile).where(
                    PortfolioStrategyProfile.account_id == account_id
                ).limit(1)
            ).scalar_one_or_none()
            if row is None:
                row = PortfolioStrategyProfile(account_id=account_id, **fields)
                session.add(row)
            else:
                for key, value in fields.items():
                    setattr(row, key, value)
                row.updated_at = datetime.now()
            session.flush()
            session.refresh(row)
            session.expunge(row)
            return row

    def get_strategy_profile(self, *, account_id: int) -> Optional[PortfolioStrategyProfile]:
        with self.db.get_session() as session:
            return session.execute(
                select(PortfolioStrategyProfile).where(
                    PortfolioStrategyProfile.account_id == account_id
                ).limit(1)
            ).scalar_one_or_none()

    def upsert_broker_account_profile(
        self,
        *,
        account_id: int,
        fields: Dict[str, Any],
    ) -> PortfolioBrokerAccountProfile:
        with self.portfolio_write_session() as session:
            row = session.execute(
                select(PortfolioBrokerAccountProfile).where(
                    PortfolioBrokerAccountProfile.account_id == account_id
                ).limit(1)
            ).scalar_one_or_none()
            if row is None:
                row = PortfolioBrokerAccountProfile(account_id=account_id, **fields)
                session.add(row)
            else:
                for key, value in fields.items():
                    setattr(row, key, value)
                row.updated_at = datetime.now()
            session.flush()
            session.refresh(row)
            session.expunge(row)
            return row

    def get_broker_account_profile(self, *, account_id: int) -> Optional[PortfolioBrokerAccountProfile]:
        with self.db.get_session() as session:
            return session.execute(
                select(PortfolioBrokerAccountProfile).where(
                    PortfolioBrokerAccountProfile.account_id == account_id
                ).limit(1)
            ).scalar_one_or_none()

    # ------------------------------------------------------------------
    # Event writes
    # ------------------------------------------------------------------
    @contextmanager
    def portfolio_write_session(self):
        session = self.db.get_session()
        try:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        except OperationalError as exc:
            session.close()
            if self._is_sqlite_locked_error(exc):
                raise PortfolioBusyError("Portfolio ledger is busy; please retry shortly.") from exc
            raise

        try:
            yield session
            session.commit()
        except OperationalError as exc:
            session.rollback()
            if self._is_sqlite_locked_error(exc):
                raise PortfolioBusyError("Portfolio ledger is busy; please retry shortly.") from exc
            raise
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def add_trade(
        self,
        *,
        account_id: int,
        trade_uid: Optional[str],
        symbol: str,
        market: str,
        currency: str,
        trade_date: date,
        side: str,
        quantity: float,
        price: float,
        fee: float,
        tax: float,
        note: Optional[str] = None,
        dedup_hash: Optional[str] = None,
    ) -> PortfolioTrade:
        with self.portfolio_write_session() as session:
            row = self.add_trade_in_session(
                session=session,
                account_id=account_id,
                trade_uid=trade_uid,
                symbol=symbol,
                market=market,
                currency=currency,
                trade_date=trade_date,
                side=side,
                quantity=quantity,
                price=price,
                fee=fee,
                tax=tax,
                note=note,
                dedup_hash=dedup_hash,
            )
            session.expunge(row)
            return row

    def add_cash_ledger(
        self,
        *,
        account_id: int,
        event_date: date,
        direction: str,
        amount: float,
        currency: str,
        note: Optional[str] = None,
    ) -> PortfolioCashLedger:
        with self.portfolio_write_session() as session:
            row = self.add_cash_ledger_in_session(
                session=session,
                account_id=account_id,
                event_date=event_date,
                direction=direction,
                amount=amount,
                currency=currency,
                note=note,
            )
            session.expunge(row)
            return row

    def add_corporate_action(
        self,
        *,
        account_id: int,
        symbol: str,
        market: str,
        currency: str,
        effective_date: date,
        action_type: str,
        cash_dividend_per_share: Optional[float] = None,
        split_ratio: Optional[float] = None,
        note: Optional[str] = None,
    ) -> PortfolioCorporateAction:
        with self.portfolio_write_session() as session:
            row = self.add_corporate_action_in_session(
                session=session,
                account_id=account_id,
                symbol=symbol,
                market=market,
                currency=currency,
                effective_date=effective_date,
                action_type=action_type,
                cash_dividend_per_share=cash_dividend_per_share,
                split_ratio=split_ratio,
                note=note,
            )
            session.expunge(row)
            return row

    def has_trade_uid(self, account_id: int, trade_uid: Optional[str]) -> bool:
        """Return True when trade_uid already exists in the account."""
        uid = (trade_uid or "").strip()
        if not uid:
            return False
        with self.db.get_session() as session:
            return self.has_trade_uid_in_session(session=session, account_id=account_id, trade_uid=uid)

    def has_trade_dedup_hash(self, account_id: int, dedup_hash: Optional[str]) -> bool:
        """Return True when dedup hash already exists in the account."""
        hash_value = (dedup_hash or "").strip()
        if not hash_value:
            return False
        with self.db.get_session() as session:
            return self.has_trade_dedup_hash_in_session(
                session=session,
                account_id=account_id,
                dedup_hash=hash_value,
            )

    def has_trade_uid_in_session(self, *, session: Any, account_id: int, trade_uid: str) -> bool:
        row = session.execute(
            select(PortfolioTrade.id).where(
                and_(
                    PortfolioTrade.account_id == account_id,
                    PortfolioTrade.trade_uid == trade_uid,
                )
            ).limit(1)
        ).scalar_one_or_none()
        return row is not None

    def has_trade_dedup_hash_in_session(self, *, session: Any, account_id: int, dedup_hash: str) -> bool:
        row = session.execute(
            select(PortfolioTrade.id).where(
                and_(
                    PortfolioTrade.account_id == account_id,
                    PortfolioTrade.dedup_hash == dedup_hash,
                )
            ).limit(1)
        ).scalar_one_or_none()
        return row is not None

    def has_trade_semantic_match_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        symbol: str,
        market: str,
        currency: str,
        trade_date: date,
        side: str,
        quantity: float,
        price: float,
        fee: float,
        tax: float,
        existing_trade_uid_missing_only: bool = False,
    ) -> bool:
        conditions = [
            PortfolioTrade.account_id == account_id,
            PortfolioTrade.symbol == symbol,
            PortfolioTrade.market == market,
            PortfolioTrade.currency == currency,
            PortfolioTrade.trade_date == trade_date,
            PortfolioTrade.side == side,
            PortfolioTrade.quantity == quantity,
            PortfolioTrade.price == price,
            PortfolioTrade.fee == fee,
            PortfolioTrade.tax == tax,
        ]
        if existing_trade_uid_missing_only:
            conditions.append(PortfolioTrade.trade_uid.is_(None))
        row = session.execute(
            select(PortfolioTrade.id).where(and_(*conditions)).limit(1)
        ).scalar_one_or_none()
        return row is not None

    def add_trade_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        trade_uid: Optional[str],
        symbol: str,
        market: str,
        currency: str,
        trade_date: date,
        side: str,
        quantity: float,
        price: float,
        fee: float,
        tax: float,
        note: Optional[str] = None,
        dedup_hash: Optional[str] = None,
    ) -> PortfolioTrade:
        row = PortfolioTrade(
            account_id=account_id,
            trade_uid=trade_uid,
            symbol=symbol,
            market=market,
            currency=currency,
            trade_date=trade_date,
            side=side,
            quantity=quantity,
            price=price,
            fee=fee,
            tax=tax,
            note=note,
            dedup_hash=dedup_hash,
        )
        session.add(row)
        self._invalidate_account_cache_in_session(
            session=session,
            account_id=account_id,
            from_date=trade_date,
        )
        try:
            session.flush()
        except IntegrityError as exc:
            raise self._translate_trade_integrity_error(
                exc=exc,
                account_id=account_id,
                trade_uid=trade_uid,
                dedup_hash=dedup_hash,
            ) from exc
        session.refresh(row)
        return row

    def add_cash_ledger_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        event_date: date,
        direction: str,
        amount: float,
        currency: str,
        note: Optional[str] = None,
    ) -> PortfolioCashLedger:
        row = PortfolioCashLedger(
            account_id=account_id,
            event_date=event_date,
            direction=direction,
            amount=amount,
            currency=currency,
            note=note,
        )
        session.add(row)
        self._invalidate_account_cache_in_session(
            session=session,
            account_id=account_id,
            from_date=event_date,
        )
        session.flush()
        session.refresh(row)
        return row

    def add_corporate_action_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        symbol: str,
        market: str,
        currency: str,
        effective_date: date,
        action_type: str,
        cash_dividend_per_share: Optional[float] = None,
        split_ratio: Optional[float] = None,
        note: Optional[str] = None,
    ) -> PortfolioCorporateAction:
        row = PortfolioCorporateAction(
            account_id=account_id,
            symbol=symbol,
            market=market,
            currency=currency,
            effective_date=effective_date,
            action_type=action_type,
            cash_dividend_per_share=cash_dividend_per_share,
            split_ratio=split_ratio,
            note=note,
        )
        session.add(row)
        self._invalidate_account_cache_in_session(
            session=session,
            account_id=account_id,
            from_date=effective_date,
        )
        session.flush()
        session.refresh(row)
        return row

    def get_event_account_id_in_session(
        self,
        *,
        session: Any,
        event_type: str,
        event_id: int,
    ) -> Optional[int]:
        target = self._get_reversal_target_in_session(
            session=session,
            event_type=event_type,
            event_id=event_id,
            account_id=None,
        )
        if target is None:
            return None
        row, _ = target
        return int(row.account_id)

    def add_reversal_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        event_type: str,
        event_id: int,
        reason: str,
    ) -> PortfolioEventReversal:
        target = self._get_reversal_target_in_session(
            session=session,
            event_type=event_type,
            event_id=event_id,
            account_id=account_id,
        )
        if target is None:
            raise ReversibleEventNotFoundError(
                f"Portfolio event not found: account_id={account_id}, "
                f"event_type={event_type}, event_id={event_id}"
            )
        _, original_event_date = target

        existing_id = session.execute(
            select(PortfolioEventReversal.id).where(
                and_(
                    PortfolioEventReversal.event_type == event_type,
                    PortfolioEventReversal.event_id == event_id,
                )
            ).limit(1)
        ).scalar_one_or_none()
        if existing_id is not None:
            raise DuplicateEventReversalError(
                f"Portfolio event already reversed: event_type={event_type}, event_id={event_id}"
            )

        row = PortfolioEventReversal(
            account_id=account_id,
            event_type=event_type,
            event_id=event_id,
            reason=reason,
        )
        session.add(row)
        self._invalidate_account_cache_in_session(
            session=session,
            account_id=account_id,
            from_date=original_event_date,
        )
        try:
            session.flush()
        except IntegrityError as exc:
            err_text = str(getattr(exc, "orig", exc)).lower()
            if "unique" in err_text or "uix_portfolio_event_reversal_target" in err_text:
                raise DuplicateEventReversalError(
                    f"Portfolio event already reversed: event_type={event_type}, event_id={event_id}"
                ) from exc
            raise
        session.refresh(row)
        return row

    def list_reversed_event_ids_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        as_of: date,
    ) -> Dict[str, set[int]]:
        reversed_ids: Dict[str, set[int]] = {
            event_type: set() for event_type in REVERSIBLE_EVENT_SPECS
        }
        for event_type, (model, date_attribute) in REVERSIBLE_EVENT_SPECS.items():
            event_date_column = getattr(model, date_attribute)
            rows = session.execute(
                select(PortfolioEventReversal.event_id)
                .select_from(PortfolioEventReversal)
                .join(
                    model,
                    and_(
                        model.id == PortfolioEventReversal.event_id,
                        model.account_id == PortfolioEventReversal.account_id,
                    ),
                )
                .where(
                    and_(
                        PortfolioEventReversal.account_id == account_id,
                        PortfolioEventReversal.event_type == event_type,
                        event_date_column <= as_of,
                    )
                )
            ).scalars().all()
            reversed_ids[event_type].update(int(event_id) for event_id in rows)
        return reversed_ids

    def list_reversed_event_ids(self, *, account_id: int, as_of: date) -> Dict[str, set[int]]:
        with self.db.get_session() as session:
            return self.list_reversed_event_ids_in_session(
                session=session,
                account_id=account_id,
                as_of=as_of,
            )

    @staticmethod
    def _get_reversal_target_in_session(
        *,
        session: Any,
        event_type: str,
        event_id: int,
        account_id: Optional[int],
    ) -> Optional[Tuple[Any, date]]:
        spec = REVERSIBLE_EVENT_SPECS.get(event_type)
        if spec is None:
            raise ValueError(f"Unsupported reversal event_type: {event_type}")
        model, date_attribute = spec
        conditions = [model.id == event_id]
        if account_id is not None:
            conditions.append(model.account_id == account_id)
        row = session.execute(
            select(model).where(and_(*conditions)).limit(1)
        ).scalar_one_or_none()
        if row is None:
            return None
        return row, getattr(row, date_attribute)

    # ------------------------------------------------------------------
    # Persisted import batches
    # ------------------------------------------------------------------
    def get_import_batch_by_file_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        broker: str,
        file_sha256: str,
    ) -> Optional[PortfolioImportBatch]:
        return session.execute(
            select(PortfolioImportBatch).where(
                and_(
                    PortfolioImportBatch.account_id == account_id,
                    PortfolioImportBatch.broker == broker,
                    PortfolioImportBatch.file_sha256 == file_sha256,
                )
            ).limit(1)
        ).scalar_one_or_none()

    def get_import_batch_in_session(
        self,
        *,
        session: Any,
        batch_id: int,
    ) -> Optional[PortfolioImportBatch]:
        return session.execute(
            select(PortfolioImportBatch).where(PortfolioImportBatch.id == batch_id).limit(1)
        ).scalar_one_or_none()

    def list_import_staging_rows_in_session(
        self,
        *,
        session: Any,
        batch_id: int,
    ) -> List[PortfolioImportStagingRow]:
        rows = session.execute(
            select(PortfolioImportStagingRow)
            .where(PortfolioImportStagingRow.batch_id == batch_id)
            .order_by(PortfolioImportStagingRow.source_line_number.asc())
        ).scalars().all()
        return list(rows)

    def create_import_batch_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        broker: str,
        original_filename: str,
        file_sha256: str,
        raw_content: bytes,
        status: str,
        staging_rows: List[Dict[str, Any]],
    ) -> PortfolioImportBatch:
        row = PortfolioImportBatch(
            account_id=account_id,
            broker=broker,
            original_filename=original_filename,
            file_sha256=file_sha256,
            raw_content=raw_content,
            status=status,
        )
        session.add(row)
        session.flush()
        for item in staging_rows:
            session.add(
                PortfolioImportStagingRow(
                    batch_id=int(row.id),
                    source_line_number=int(item["source_line_number"]),
                    event_type=item.get("event_type"),
                    normalized_json=json.dumps(
                        item.get("normalized") or {},
                        ensure_ascii=False,
                        allow_nan=False,
                        sort_keys=True,
                    ),
                    dedup_key=(item.get("dedup_key") or "").strip() or None,
                    validation_status=item["validation_status"],
                    validation_error=(item.get("validation_error") or "").strip() or None,
                )
            )
        session.flush()
        self.refresh_import_batch_counts_in_session(session=session, batch=row)
        session.refresh(row)
        return row

    def refresh_import_batch_counts_in_session(
        self,
        *,
        session: Any,
        batch: PortfolioImportBatch,
    ) -> None:
        statuses = self.list_import_staging_rows_in_session(session=session, batch_id=int(batch.id))
        batch.record_count = len(statuses)
        batch.accepted_count = sum(
            item.validation_status in {"accepted", "committed"} for item in statuses
        )
        batch.duplicate_count = sum(item.validation_status == "duplicate" for item in statuses)
        batch.failed_count = sum(item.validation_status == "failed" for item in statuses)
        batch.needs_review_count = sum(item.validation_status == "needs_review" for item in statuses)
        if batch.status not in {"needs_adapter", "committed"}:
            if batch.needs_review_count:
                batch.status = "needs_review"
            elif batch.failed_count:
                batch.status = "failed"
            else:
                batch.status = "staged"
        batch.updated_at = datetime.now()
        session.flush()

    @staticmethod
    def update_import_staging_row_in_session(
        *,
        row: PortfolioImportStagingRow,
        validation_status: str,
        validation_error: Optional[str],
    ) -> None:
        row.validation_status = validation_status
        row.validation_error = validation_error
        row.updated_at = datetime.now()

    def get_import_batch(
        self,
        *,
        batch_id: int,
    ) -> Tuple[Optional[PortfolioImportBatch], List[PortfolioImportStagingRow]]:
        with self.db.get_session() as session:
            batch = self.get_import_batch_in_session(session=session, batch_id=batch_id)
            if batch is None:
                return None, []
            rows = self.list_import_staging_rows_in_session(session=session, batch_id=batch_id)
            session.expunge(batch)
            for row in rows:
                session.expunge(row)
            return batch, rows

    def list_import_batches(
        self,
        *,
        account_id: Optional[int] = None,
        status: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[PortfolioImportBatch], int]:
        conditions = []
        if account_id is not None:
            conditions.append(PortfolioImportBatch.account_id == account_id)
        if status is not None:
            conditions.append(PortfolioImportBatch.status == status)
        with self.db.get_session() as session:
            count_stmt = select(func.count()).select_from(PortfolioImportBatch)
            query = select(PortfolioImportBatch)
            if conditions:
                count_stmt = count_stmt.where(and_(*conditions))
                query = query.where(and_(*conditions))
            total = int(session.execute(count_stmt).scalar_one() or 0)
            rows = session.execute(
                query.order_by(PortfolioImportBatch.created_at.desc(), PortfolioImportBatch.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
            for row in rows:
                session.expunge(row)
            return list(rows), total

    def commit_import_batch_in_session(
        self,
        *,
        session: Any,
        batch_id: int,
        validate_event: Callable[[Any, str, Dict[str, Any]], None],
    ) -> Tuple[PortfolioImportBatch, int]:
        batch = self.get_import_batch_in_session(session=session, batch_id=batch_id)
        if batch is None:
            raise ImportBatchNotFoundError(f"Portfolio import batch not found: {batch_id}")
        if batch.status == "committed":
            raise ImportBatchConflictError(f"Portfolio import batch already committed: {batch_id}")
        rows = self.list_import_staging_rows_in_session(session=session, batch_id=batch_id)
        if batch.status == "needs_adapter" or any(
            row.validation_status in {"needs_review", "failed"} for row in rows
        ):
            raise ImportBatchValidationError(
                f"Portfolio import batch requires review before commit: {batch_id}"
            )

        prepared_rows = [
            (row, json.loads(row.normalized_json))
            for row in rows
        ]
        prepared_rows.sort(
            key=lambda item: self._import_staging_event_sort_key(
                row=item[0],
                payload=item[1],
            )
        )

        inserted_count = 0
        duplicate_count = 0
        earliest_event_date: Optional[date] = None
        for staging_row, payload in prepared_rows:
            event_type = staging_row.event_type
            if event_type not in {"trade", "cash", "corporate_action"}:
                raise ImportBatchValidationError(
                    f"Unsupported staging event type at line {staging_row.source_line_number}"
                )

            if event_type == "trade" and self._is_duplicate_import_trade_in_session(
                session=session,
                account_id=int(batch.account_id),
                payload=payload,
            ):
                self.update_import_staging_row_in_session(
                    row=staging_row,
                    validation_status="duplicate",
                    validation_error="duplicate_trade_identity",
                )
                duplicate_count += 1
                continue

            validate_event(session, event_type, payload)
            event_date = self._append_import_event_in_session(
                session=session,
                account_id=int(batch.account_id),
                event_type=event_type,
                payload=payload,
            )
            earliest_event_date = (
                event_date
                if earliest_event_date is None
                else min(earliest_event_date, event_date)
            )
            self.update_import_staging_row_in_session(
                row=staging_row,
                validation_status="committed",
                validation_error=None,
            )
            inserted_count += 1

        batch.status = "committed"
        batch.accepted_count = inserted_count
        batch.duplicate_count = duplicate_count
        batch.failed_count = 0
        batch.needs_review_count = 0
        batch.committed_at = datetime.now()
        batch.updated_at = datetime.now()
        if earliest_event_date is not None:
            self._invalidate_account_cache_in_session(
                session=session,
                account_id=int(batch.account_id),
                from_date=earliest_event_date,
            )
        session.flush()
        session.refresh(batch)
        return batch, inserted_count

    @staticmethod
    def _import_staging_event_sort_key(
        *,
        row: PortfolioImportStagingRow,
        payload: Dict[str, Any],
    ) -> Tuple[date, int, int]:
        event_type = row.event_type
        date_field = {
            "trade": "trade_date",
            "cash": "event_date",
            "corporate_action": "effective_date",
        }.get(event_type)
        if date_field is None:
            raise ImportBatchValidationError(
                f"Unsupported staging event type at line {row.source_line_number}"
            )
        priority = {"cash": 0, "corporate_action": 1, "trade": 2}[event_type]
        return date.fromisoformat(payload[date_field]), priority, int(row.source_line_number)

    def _is_duplicate_import_trade_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        payload: Dict[str, Any],
    ) -> bool:
        trade_uid = (payload.get("trade_uid") or "").strip()
        if trade_uid and self.has_trade_uid_in_session(
            session=session,
            account_id=account_id,
            trade_uid=trade_uid,
        ):
            return True
        dedup_hash = (payload.get("dedup_hash") or "").strip()
        if bool(
            dedup_hash
            and self.has_trade_dedup_hash_in_session(
                session=session,
                account_id=account_id,
                dedup_hash=dedup_hash,
            )
        ):
            return True
        return self.has_trade_semantic_match_in_session(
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

    @staticmethod
    def _append_import_event_in_session(
        *,
        session: Any,
        account_id: int,
        event_type: str,
        payload: Dict[str, Any],
    ) -> date:
        if event_type == "trade":
            event_date = date.fromisoformat(payload["trade_date"])
            row = PortfolioTrade(
                account_id=account_id,
                trade_uid=payload.get("trade_uid"),
                symbol=payload["symbol"],
                market=payload["market"],
                currency=payload["currency"],
                trade_date=event_date,
                side=payload["side"],
                quantity=float(payload["quantity"]),
                price=float(payload["price"]),
                fee=float(payload.get("fee", 0.0)),
                tax=float(payload.get("tax", 0.0)),
                note=payload.get("note"),
                dedup_hash=payload.get("dedup_hash"),
            )
        elif event_type == "cash":
            event_date = date.fromisoformat(payload["event_date"])
            row = PortfolioCashLedger(
                account_id=account_id,
                event_date=event_date,
                direction=payload["direction"],
                amount=float(payload["amount"]),
                currency=payload["currency"],
                note=payload.get("note"),
            )
        else:
            event_date = date.fromisoformat(payload["effective_date"])
            row = PortfolioCorporateAction(
                account_id=account_id,
                symbol=payload["symbol"],
                market=payload["market"],
                currency=payload["currency"],
                effective_date=event_date,
                action_type=payload["action_type"],
                cash_dividend_per_share=payload.get("cash_dividend_per_share"),
                split_ratio=payload.get("split_ratio"),
                note=payload.get("note"),
            )
        session.add(row)
        session.flush()
        return event_date

    # ------------------------------------------------------------------
    # Reconciliation snapshots
    # ------------------------------------------------------------------
    def create_reconciliation_snapshot(
        self,
        *,
        account_id: int,
        batch_id: Optional[int],
        as_of: datetime,
        broker_snapshot_json: str,
        calculated_snapshot_json: str,
        differences_json: str,
        status: str,
    ) -> PortfolioReconciliationSnapshot:
        with self.portfolio_write_session() as session:
            row = PortfolioReconciliationSnapshot(
                account_id=account_id,
                batch_id=batch_id,
                as_of=as_of,
                broker_snapshot_json=broker_snapshot_json,
                calculated_snapshot_json=calculated_snapshot_json,
                differences_json=differences_json,
                status=status,
            )
            session.add(row)
            session.flush()
            session.refresh(row)
            session.expunge(row)
            return row

    def list_reconciliation_snapshots(
        self,
        *,
        account_id: int,
        page: int,
        page_size: int,
    ) -> Tuple[List[PortfolioReconciliationSnapshot], int]:
        with self.db.get_session() as session:
            condition = PortfolioReconciliationSnapshot.account_id == account_id
            total = int(
                session.execute(
                    select(func.count())
                    .select_from(PortfolioReconciliationSnapshot)
                    .where(condition)
                ).scalar_one()
                or 0
            )
            rows = session.execute(
                select(PortfolioReconciliationSnapshot)
                .where(condition)
                .order_by(
                    PortfolioReconciliationSnapshot.as_of.desc(),
                    PortfolioReconciliationSnapshot.id.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
            for row in rows:
                session.expunge(row)
            return list(rows), total

    # ------------------------------------------------------------------
    # Event reads
    # ------------------------------------------------------------------
    def list_trades(self, account_id: int, as_of: date) -> List[PortfolioTrade]:
        with self.db.get_session() as session:
            return self.list_trades_in_session(session=session, account_id=account_id, as_of=as_of)

    def list_trades_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        as_of: date,
    ) -> List[PortfolioTrade]:
        rows = session.execute(
            select(PortfolioTrade)
            .where(
                and_(
                    PortfolioTrade.account_id == account_id,
                    PortfolioTrade.trade_date <= as_of,
                )
            )
            .order_by(PortfolioTrade.trade_date.asc(), PortfolioTrade.id.asc())
        ).scalars().all()
        return list(rows)

    def list_cash_ledger(self, account_id: int, as_of: date) -> List[PortfolioCashLedger]:
        with self.db.get_session() as session:
            return self.list_cash_ledger_in_session(session=session, account_id=account_id, as_of=as_of)

    def list_cash_ledger_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        as_of: date,
    ) -> List[PortfolioCashLedger]:
        rows = session.execute(
            select(PortfolioCashLedger)
            .where(
                and_(
                    PortfolioCashLedger.account_id == account_id,
                    PortfolioCashLedger.event_date <= as_of,
                )
            )
            .order_by(PortfolioCashLedger.event_date.asc(), PortfolioCashLedger.id.asc())
        ).scalars().all()
        return list(rows)

    def list_corporate_actions(self, account_id: int, as_of: date) -> List[PortfolioCorporateAction]:
        with self.db.get_session() as session:
            return self.list_corporate_actions_in_session(session=session, account_id=account_id, as_of=as_of)

    def list_corporate_actions_in_session(
        self,
        *,
        session: Any,
        account_id: int,
        as_of: date,
    ) -> List[PortfolioCorporateAction]:
        rows = session.execute(
            select(PortfolioCorporateAction)
            .where(
                and_(
                    PortfolioCorporateAction.account_id == account_id,
                    PortfolioCorporateAction.effective_date <= as_of,
                )
            )
            .order_by(PortfolioCorporateAction.effective_date.asc(), PortfolioCorporateAction.id.asc())
        ).scalars().all()
        return list(rows)

    def get_first_activity_date(self, *, account_id: int, as_of: date) -> Optional[date]:
        """Return earliest ledger or opening-state date for one account."""
        with self.db.get_session() as session:
            first_trade = session.execute(
                select(func.min(PortfolioTrade.trade_date)).where(
                    and_(
                        PortfolioTrade.account_id == account_id,
                        PortfolioTrade.trade_date <= as_of,
                    )
                )
            ).scalar_one()
            first_cash = session.execute(
                select(func.min(PortfolioCashLedger.event_date)).where(
                    and_(
                        PortfolioCashLedger.account_id == account_id,
                        PortfolioCashLedger.event_date <= as_of,
                    )
                )
            ).scalar_one()
            first_action = session.execute(
                select(func.min(PortfolioCorporateAction.effective_date)).where(
                    and_(
                        PortfolioCorporateAction.account_id == account_id,
                        PortfolioCorporateAction.effective_date <= as_of,
                    )
                )
            ).scalar_one()
            first_opening_position = session.execute(
                select(func.min(PortfolioOpeningPosition.effective_date)).where(
                    and_(
                        PortfolioOpeningPosition.account_id == account_id,
                        PortfolioOpeningPosition.effective_date <= as_of,
                    )
                )
            ).scalar_one()
            first_opening_cash = session.execute(
                select(func.min(PortfolioOpeningCashBalance.effective_date)).where(
                    and_(
                        PortfolioOpeningCashBalance.account_id == account_id,
                        PortfolioOpeningCashBalance.effective_date <= as_of,
                    )
                )
            ).scalar_one()

            candidates = [
                item
                for item in (
                    first_trade,
                    first_cash,
                    first_action,
                    first_opening_position,
                    first_opening_cash,
                )
                if item is not None
            ]
            if not candidates:
                return None
            return min(candidates)

    def query_trades(
        self,
        *,
        account_id: Optional[int],
        date_from: Optional[date],
        date_to: Optional[date],
        symbols: Optional[List[str]],
        side: Optional[str],
        page: int,
        page_size: int,
    ) -> Tuple[List[PortfolioTrade], int]:
        with self.db.get_session() as session:
            conditions = []
            if account_id is not None:
                conditions.append(PortfolioTrade.account_id == account_id)
            if date_from is not None:
                conditions.append(PortfolioTrade.trade_date >= date_from)
            if date_to is not None:
                conditions.append(PortfolioTrade.trade_date <= date_to)
            if symbols:
                conditions.append(PortfolioTrade.symbol.in_(symbols))
            if side:
                conditions.append(PortfolioTrade.side == side)

            data_query = select(PortfolioTrade).join(
                PortfolioAccount,
                PortfolioAccount.id == PortfolioTrade.account_id,
            )
            count_query = select(func.count()).select_from(PortfolioTrade).join(
                PortfolioAccount,
                PortfolioAccount.id == PortfolioTrade.account_id,
            )
            conditions.append(PortfolioAccount.is_active.is_(True))
            if conditions:
                where_clause = and_(*conditions)
                data_query = data_query.where(where_clause)
                count_query = count_query.where(where_clause)

            total = int(session.execute(count_query).scalar_one() or 0)
            rows = session.execute(
                data_query
                .order_by(PortfolioTrade.trade_date.desc(), PortfolioTrade.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
            return list(rows), total

    def query_cash_ledger(
        self,
        *,
        account_id: Optional[int],
        date_from: Optional[date],
        date_to: Optional[date],
        direction: Optional[str],
        page: int,
        page_size: int,
    ) -> Tuple[List[PortfolioCashLedger], int]:
        with self.db.get_session() as session:
            conditions = []
            if account_id is not None:
                conditions.append(PortfolioCashLedger.account_id == account_id)
            if date_from is not None:
                conditions.append(PortfolioCashLedger.event_date >= date_from)
            if date_to is not None:
                conditions.append(PortfolioCashLedger.event_date <= date_to)
            if direction:
                conditions.append(PortfolioCashLedger.direction == direction)

            data_query = select(PortfolioCashLedger).join(
                PortfolioAccount,
                PortfolioAccount.id == PortfolioCashLedger.account_id,
            )
            count_query = select(func.count()).select_from(PortfolioCashLedger).join(
                PortfolioAccount,
                PortfolioAccount.id == PortfolioCashLedger.account_id,
            )
            conditions.append(PortfolioAccount.is_active.is_(True))
            if conditions:
                where_clause = and_(*conditions)
                data_query = data_query.where(where_clause)
                count_query = count_query.where(where_clause)

            total = int(session.execute(count_query).scalar_one() or 0)
            rows = session.execute(
                data_query
                .order_by(PortfolioCashLedger.event_date.desc(), PortfolioCashLedger.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
            return list(rows), total

    def query_corporate_actions(
        self,
        *,
        account_id: Optional[int],
        date_from: Optional[date],
        date_to: Optional[date],
        symbols: Optional[List[str]],
        action_type: Optional[str],
        page: int,
        page_size: int,
    ) -> Tuple[List[PortfolioCorporateAction], int]:
        with self.db.get_session() as session:
            conditions = []
            if account_id is not None:
                conditions.append(PortfolioCorporateAction.account_id == account_id)
            if date_from is not None:
                conditions.append(PortfolioCorporateAction.effective_date >= date_from)
            if date_to is not None:
                conditions.append(PortfolioCorporateAction.effective_date <= date_to)
            if symbols:
                conditions.append(PortfolioCorporateAction.symbol.in_(symbols))
            if action_type:
                conditions.append(PortfolioCorporateAction.action_type == action_type)

            data_query = select(PortfolioCorporateAction).join(
                PortfolioAccount,
                PortfolioAccount.id == PortfolioCorporateAction.account_id,
            )
            count_query = select(func.count()).select_from(PortfolioCorporateAction).join(
                PortfolioAccount,
                PortfolioAccount.id == PortfolioCorporateAction.account_id,
            )
            conditions.append(PortfolioAccount.is_active.is_(True))
            if conditions:
                where_clause = and_(*conditions)
                data_query = data_query.where(where_clause)
                count_query = count_query.where(where_clause)

            total = int(session.execute(count_query).scalar_one() or 0)
            rows = session.execute(
                data_query
                .order_by(PortfolioCorporateAction.effective_date.desc(), PortfolioCorporateAction.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
            return list(rows), total

    # ------------------------------------------------------------------
    # Price / FX
    # ------------------------------------------------------------------
    def get_latest_close(self, symbol: str, as_of: date) -> Optional[float]:
        close = self.get_latest_close_with_date(symbol=symbol, as_of=as_of)
        return close[0] if close is not None else None

    def get_latest_close_with_date(self, symbol: str, as_of: date) -> Optional[Tuple[float, date]]:
        with self.db.get_session() as session:
            row = session.execute(
                select(StockDaily)
                .where(
                    and_(
                        StockDaily.code == symbol,
                        StockDaily.date <= as_of,
                    )
                )
                .order_by(desc(StockDaily.date))
                .limit(1)
            ).scalar_one_or_none()
            if row is None or row.close is None:
                return None
            return float(row.close), row.date

    def save_fx_rate(
        self,
        *,
        from_currency: str,
        to_currency: str,
        rate_date: date,
        rate: float,
        source: str = "manual",
        is_stale: bool = False,
    ) -> None:
        with self.db.get_session() as session:
            existing = session.execute(
                select(PortfolioFxRate).where(
                    and_(
                        PortfolioFxRate.from_currency == from_currency,
                        PortfolioFxRate.to_currency == to_currency,
                        PortfolioFxRate.rate_date == rate_date,
                    )
                ).limit(1)
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    PortfolioFxRate(
                        from_currency=from_currency,
                        to_currency=to_currency,
                        rate_date=rate_date,
                        rate=rate,
                        source=source,
                        is_stale=is_stale,
                    )
                )
            else:
                existing.rate = rate
                existing.source = source
                existing.is_stale = is_stale
                existing.updated_at = datetime.now()
            session.commit()

    def get_latest_fx_rate(
        self,
        *,
        from_currency: str,
        to_currency: str,
        as_of: date,
    ) -> Optional[PortfolioFxRate]:
        with self.db.get_session() as session:
            row = session.execute(
                select(PortfolioFxRate)
                .where(
                    and_(
                        PortfolioFxRate.from_currency == from_currency,
                        PortfolioFxRate.to_currency == to_currency,
                        PortfolioFxRate.rate_date <= as_of,
                    )
                )
                .order_by(desc(PortfolioFxRate.rate_date))
                .limit(1)
            ).scalar_one_or_none()
            return row

    def list_daily_snapshots_for_risk(
        self,
        *,
        as_of: date,
        cost_method: str,
        account_id: Optional[int] = None,
        lookback_days: int = 180,
    ) -> List[PortfolioDailySnapshot]:
        """Load snapshot rows in ascending date order for risk monitoring."""
        with self.db.get_session() as session:
            query = (
                select(PortfolioDailySnapshot)
                .join(
                    PortfolioAccount,
                    PortfolioAccount.id == PortfolioDailySnapshot.account_id,
                )
                .where(
                    and_(
                        PortfolioDailySnapshot.snapshot_date <= as_of,
                        PortfolioDailySnapshot.cost_method == cost_method,
                        PortfolioAccount.is_active.is_(True),
                    )
                )
            )
            if account_id is not None:
                query = query.where(PortfolioDailySnapshot.account_id == account_id)
            rows = session.execute(
                query.order_by(
                    PortfolioDailySnapshot.snapshot_date.asc(),
                    PortfolioDailySnapshot.account_id.asc(),
                )
            ).scalars().all()
            if lookback_days <= 0:
                return list(rows)
            # Keep only the latest N calendar days window for risk calculations.
            cutoff_ordinal = as_of.toordinal() - lookback_days
            return [row for row in rows if row.snapshot_date.toordinal() >= cutoff_ordinal]

    def list_cached_position_identities(
        self,
        *,
        account_id: Optional[int] = None,
    ) -> List[Tuple[str, str]]:
        """Return market/symbol identities from cached non-zero positions only."""
        with self.db.get_session() as session:
            query = (
                select(PortfolioPosition.market, PortfolioPosition.symbol)
                .join(PortfolioAccount, PortfolioPosition.account_id == PortfolioAccount.id)
                .where(
                    PortfolioPosition.quantity > 0,
                    PortfolioAccount.is_active.is_(True),
                )
            )
            if account_id is not None:
                query = query.where(PortfolioPosition.account_id == account_id)
            rows = session.execute(
                query.order_by(
                    PortfolioPosition.market.asc(),
                    PortfolioPosition.symbol.asc(),
                )
            ).all()
            seen = set()
            identities: List[Tuple[str, str]] = []
            for market, symbol in rows:
                market_text = str(market or "").strip().lower()
                symbol_text = str(symbol or "").strip()
                identity = (market_text, symbol_text)
                if market_text and symbol_text and identity not in seen:
                    seen.add(identity)
                    identities.append(identity)
            return identities

    # ------------------------------------------------------------------
    # Snapshot / position cache
    # ------------------------------------------------------------------
    def replace_positions_and_lots(
        self,
        *,
        account_id: int,
        cost_method: str,
        positions: Iterable[Dict[str, Any]],
        lots: Iterable[Dict[str, Any]],
        valuation_currency: str,
    ) -> None:
        with self.db.get_session() as session:
            session.execute(
                delete(PortfolioPosition).where(
                    and_(
                        PortfolioPosition.account_id == account_id,
                        PortfolioPosition.cost_method == cost_method,
                    )
                )
            )
            session.execute(
                delete(PortfolioPositionLot).where(
                    and_(
                        PortfolioPositionLot.account_id == account_id,
                        PortfolioPositionLot.cost_method == cost_method,
                    )
                )
            )

            for item in positions:
                session.add(
                    PortfolioPosition(
                        account_id=account_id,
                        cost_method=cost_method,
                        symbol=item["symbol"],
                        market=item["market"],
                        currency=item["currency"],
                        quantity=float(item["quantity"]),
                        avg_cost=float(item["avg_cost"]),
                        total_cost=float(item["total_cost"]),
                        last_price=float(item["last_price"]),
                        market_value_base=float(item["market_value_base"]),
                        unrealized_pnl_base=float(item["unrealized_pnl_base"]),
                        valuation_currency=valuation_currency,
                    )
                )

            for lot in lots:
                session.add(
                    PortfolioPositionLot(
                        account_id=account_id,
                        cost_method=cost_method,
                        symbol=lot["symbol"],
                        market=lot["market"],
                        currency=lot["currency"],
                        open_date=lot["open_date"],
                        remaining_quantity=float(lot["remaining_quantity"]),
                        unit_cost=float(lot["unit_cost"]),
                        source_trade_id=lot.get("source_trade_id"),
                    )
                )

            session.commit()

    def _invalidate_account_cache_in_session(self, *, session: Any, account_id: int, from_date: date) -> None:
        session.execute(
            delete(PortfolioPositionLot).where(PortfolioPositionLot.account_id == account_id)
        )
        session.execute(
            delete(PortfolioPosition).where(PortfolioPosition.account_id == account_id)
        )
        session.execute(
            delete(PortfolioDailySnapshot).where(
                and_(
                    PortfolioDailySnapshot.account_id == account_id,
                    PortfolioDailySnapshot.snapshot_date >= from_date,
                )
            )
        )

    @staticmethod
    def _is_sqlite_locked_error(exc: OperationalError) -> bool:
        err_text = str(getattr(exc, "orig", exc)).lower()
        return any(
            token in err_text
            for token in (
                "database is locked",
                "database schema is locked",
                "database table is locked",
            )
        )

    @staticmethod
    def _translate_trade_integrity_error(
        *,
        exc: IntegrityError,
        account_id: int,
        trade_uid: Optional[str],
        dedup_hash: Optional[str],
    ) -> Exception:
        err_text = str(getattr(exc, "orig", exc)).lower()
        if trade_uid and ("uix_portfolio_trade_uid" in err_text or "unique" in err_text):
            return DuplicateTradeUidError(
                f"Duplicate trade_uid for account_id={account_id}: {trade_uid}"
            )
        if dedup_hash and (
            "uix_portfolio_trade_dedup_hash" in err_text
            or "portfolio_trades.account_id, portfolio_trades.dedup_hash" in err_text
            or ("unique" in err_text and "dedup_hash" in err_text)
        ):
            return DuplicateTradeDedupHashError(
                f"Duplicate dedup_hash for account_id={account_id}: {dedup_hash}"
            )
        return exc

    def upsert_daily_snapshot(
        self,
        *,
        account_id: int,
        snapshot_date: date,
        cost_method: str,
        base_currency: str,
        total_cash: float,
        total_market_value: float,
        total_equity: float,
        unrealized_pnl: float,
        realized_pnl: float,
        fee_total: float,
        tax_total: float,
        fx_stale: bool,
        payload: str,
    ) -> None:
        with self.db.get_session() as session:
            existing = session.execute(
                select(PortfolioDailySnapshot).where(
                    and_(
                        PortfolioDailySnapshot.account_id == account_id,
                        PortfolioDailySnapshot.snapshot_date == snapshot_date,
                        PortfolioDailySnapshot.cost_method == cost_method,
                    )
                ).limit(1)
            ).scalar_one_or_none()

            if existing is None:
                session.add(
                    PortfolioDailySnapshot(
                        account_id=account_id,
                        snapshot_date=snapshot_date,
                        cost_method=cost_method,
                        base_currency=base_currency,
                        total_cash=total_cash,
                        total_market_value=total_market_value,
                        total_equity=total_equity,
                        unrealized_pnl=unrealized_pnl,
                        realized_pnl=realized_pnl,
                        fee_total=fee_total,
                        tax_total=tax_total,
                        fx_stale=fx_stale,
                        payload=payload,
                    )
                )
            else:
                existing.base_currency = base_currency
                existing.total_cash = total_cash
                existing.total_market_value = total_market_value
                existing.total_equity = total_equity
                existing.unrealized_pnl = unrealized_pnl
                existing.realized_pnl = realized_pnl
                existing.fee_total = fee_total
                existing.tax_total = tax_total
                existing.fx_stale = fx_stale
                existing.payload = payload
                existing.updated_at = datetime.now()
            session.commit()

    def replace_positions_lots_and_snapshot(
        self,
        *,
        account_id: int,
        snapshot_date: date,
        cost_method: str,
        base_currency: str,
        total_cash: float,
        total_market_value: float,
        total_equity: float,
        unrealized_pnl: float,
        realized_pnl: float,
        fee_total: float,
        tax_total: float,
        fx_stale: bool,
        payload: str,
        positions: Iterable[Dict[str, Any]],
        lots: Iterable[Dict[str, Any]],
        valuation_currency: str,
    ) -> None:
        """Atomically refresh position cache and daily snapshot in one transaction."""
        with self.db.get_session() as session:
            session.execute(
                delete(PortfolioPosition).where(
                    and_(
                        PortfolioPosition.account_id == account_id,
                        PortfolioPosition.cost_method == cost_method,
                    )
                )
            )
            session.execute(
                delete(PortfolioPositionLot).where(
                    and_(
                        PortfolioPositionLot.account_id == account_id,
                        PortfolioPositionLot.cost_method == cost_method,
                    )
                )
            )

            for item in positions:
                session.add(
                    PortfolioPosition(
                        account_id=account_id,
                        cost_method=cost_method,
                        symbol=item["symbol"],
                        market=item["market"],
                        currency=item["currency"],
                        quantity=float(item["quantity"]),
                        avg_cost=float(item["avg_cost"]),
                        total_cost=float(item["total_cost"]),
                        last_price=float(item["last_price"]),
                        market_value_base=float(item["market_value_base"]),
                        unrealized_pnl_base=float(item["unrealized_pnl_base"]),
                        valuation_currency=valuation_currency,
                    )
                )

            for lot in lots:
                session.add(
                    PortfolioPositionLot(
                        account_id=account_id,
                        cost_method=cost_method,
                        symbol=lot["symbol"],
                        market=lot["market"],
                        currency=lot["currency"],
                        open_date=lot["open_date"],
                        remaining_quantity=float(lot["remaining_quantity"]),
                        unit_cost=float(lot["unit_cost"]),
                        source_trade_id=lot.get("source_trade_id"),
                    )
                )

            existing = session.execute(
                select(PortfolioDailySnapshot).where(
                    and_(
                        PortfolioDailySnapshot.account_id == account_id,
                        PortfolioDailySnapshot.snapshot_date == snapshot_date,
                        PortfolioDailySnapshot.cost_method == cost_method,
                    )
                ).limit(1)
            ).scalar_one_or_none()

            if existing is None:
                session.add(
                    PortfolioDailySnapshot(
                        account_id=account_id,
                        snapshot_date=snapshot_date,
                        cost_method=cost_method,
                        base_currency=base_currency,
                        total_cash=total_cash,
                        total_market_value=total_market_value,
                        total_equity=total_equity,
                        unrealized_pnl=unrealized_pnl,
                        realized_pnl=realized_pnl,
                        fee_total=fee_total,
                        tax_total=tax_total,
                        fx_stale=fx_stale,
                        payload=payload,
                    )
                )
            else:
                existing.base_currency = base_currency
                existing.total_cash = total_cash
                existing.total_market_value = total_market_value
                existing.total_equity = total_equity
                existing.unrealized_pnl = unrealized_pnl
                existing.realized_pnl = realized_pnl
                existing.fee_total = fee_total
                existing.tax_total = tax_total
                existing.fx_stale = fx_stale
                existing.payload = payload
                existing.updated_at = datetime.now()

            session.commit()
