# -*- coding: utf-8 -*-
"""Portfolio endpoints (P0 core account + snapshot workflow)."""

from __future__ import annotations

import logging
from datetime import date
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, Path, Query, UploadFile
from fastapi.responses import JSONResponse

from api.v1.errors import api_error
from api.v1.schemas.analysis import DuplicateTaskErrorResponse, TaskAccepted
from api.v1.schemas.common import ErrorResponse
from api.v1.schemas.portfolio import (
    PortfolioAccountCreateRequest,
    PortfolioAccountItem,
    PortfolioAccountListResponse,
    PortfolioAccountUpdateRequest,
    PortfolioBrokerProfileItem,
    PortfolioBrokerProfileUpsertRequest,
    PortfolioCashLedgerListResponse,
    PortfolioCashLedgerCreateRequest,
    PortfolioCorporateActionListResponse,
    PortfolioCorporateActionCreateRequest,
    PortfolioEventCreatedResponse,
    PortfolioFxRefreshResponse,
    PortfolioInstrumentItem,
    PortfolioInstrumentUpsertRequest,
    PortfolioImportBrokerListResponse,
    PortfolioImportBatchCommitResponse,
    PortfolioImportBatchDetail,
    PortfolioImportBatchListResponse,
    PortfolioImportCommitResponse,
    PortfolioImportParseResponse,
    PortfolioImportTradeItem,
    PortfolioLegacyDeleteResponse,
    PortfolioPositionAnalysisRequest,
    PortfolioPerformanceResponse,
    PortfolioOpeningCashCreateRequest,
    PortfolioOpeningCashItem,
    PortfolioOpeningCashListResponse,
    PortfolioOpeningPositionCreateRequest,
    PortfolioOpeningPositionItem,
    PortfolioOpeningPositionListResponse,
    PortfolioRiskResponse,
    PortfolioReconciliationCreateRequest,
    PortfolioReconciliationItem,
    PortfolioReconciliationListResponse,
    PortfolioReversalRequest,
    PortfolioReversalResponse,
    PortfolioSnapshotResponse,
    PortfolioTradeListResponse,
    PortfolioTradeCreateRequest,
    PortfolioStrategyProfileItem,
    PortfolioStrategyProfileUpsertRequest,
)
from src.schemas.portfolio_ledger import (
    PortfolioEventType,
    PortfolioImportBatchStatus,
    PortfolioMarket,
)
from src.services.task_queue import get_task_queue
from src.services.portfolio_import_service import (
    PortfolioImportBatchNotFoundError,
    PortfolioImportConflictError,
    PortfolioImportService,
    PortfolioImportValidationError,
)
from src.services.portfolio_risk_service import PortfolioRiskService
from src.services.portfolio_performance_service import PortfolioPerformanceService
from src.services.portfolio_reconciliation_service import PortfolioReconciliationService
from src.services.portfolio_service import (
    PortfolioBusyError,
    PortfolioConflictError,
    PortfolioEventNotFoundError,
    PortfolioOversellError,
    PortfolioService,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _bad_request(exc: Exception) -> HTTPException:
    return api_error(400, "validation_error", str(exc))


def _internal_error(message: str, exc: Exception) -> HTTPException:
    logger.error(f"{message}: {exc}", exc_info=True)
    return api_error(500, "internal_error", f"{message}: {str(exc)}")


def _conflict_error(*, error: str, message: str) -> HTTPException:
    return api_error(409, error, message)


def _serialize_import_record(item: dict) -> PortfolioImportTradeItem:
    payload = dict(item)
    trade_date = payload.get("trade_date")
    if isinstance(trade_date, date):
        payload["trade_date"] = trade_date.isoformat()
    else:
        payload["trade_date"] = str(trade_date)
    return PortfolioImportTradeItem(**payload)


@router.post(
    "/accounts/{account_id}/reconciliations",
    response_model=PortfolioReconciliationItem,
    responses={400: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Compare a broker observation with the immutable portfolio ledger",
)
def create_reconciliation(
    account_id: int,
    request: PortfolioReconciliationCreateRequest,
) -> PortfolioReconciliationItem:
    service = PortfolioReconciliationService()
    try:
        positions = {
            (item.market, item.symbol): {
                "quantity": item.quantity,
                "unit_cost": item.unit_cost,
                "market_value": item.market_value,
                "currency": item.currency,
            }
            for item in request.positions
        }
        result = service.compare(
            account_id=account_id,
            observation={
                "as_of": request.as_of,
                "batch_id": request.batch_id,
                "cash_by_currency": request.cash_by_currency,
                "positions": positions,
            },
        )
        return PortfolioReconciliationItem(**result)
    except PortfolioBusyError as exc:
        raise _conflict_error(error="portfolio_busy", message=str(exc))
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Create portfolio reconciliation failed", exc)


@router.get(
    "/accounts/{account_id}/reconciliations",
    response_model=PortfolioReconciliationListResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="List persisted portfolio reconciliation snapshots",
)
def list_reconciliations(
    account_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> PortfolioReconciliationListResponse:
    service = PortfolioReconciliationService()
    try:
        return PortfolioReconciliationListResponse(
            **service.list_snapshots(
                account_id=account_id,
                page=page,
                page_size=page_size,
            )
        )
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("List portfolio reconciliations failed", exc)


@router.get(
    "/accounts/{account_id}/performance",
    response_model=PortfolioPerformanceResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Calculate reproducible TWR and XIRR portfolio performance",
)
def get_portfolio_performance(
    account_id: int,
    from_date: date = Query(...),
    to_date: date = Query(...),
    cost_method: str = Query("avg"),
) -> PortfolioPerformanceResponse:
    service = PortfolioPerformanceService()
    try:
        return PortfolioPerformanceResponse(
            **service.get_performance(
                account_id=account_id,
                from_date=from_date,
                to_date=to_date,
                cost_method=cost_method,
            )
        )
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Calculate portfolio performance failed", exc)


@router.post(
    "/accounts",
    response_model=PortfolioAccountItem,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Create portfolio account",
)
def create_account(request: PortfolioAccountCreateRequest) -> PortfolioAccountItem:
    service = PortfolioService()
    try:
        row = service.create_account(
            name=request.name,
            broker=request.broker,
            market=request.market,
            base_currency=request.base_currency,
            owner_id=request.owner_id,
        )
        return PortfolioAccountItem(**row)
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Create account failed", exc)


@router.get(
    "/accounts",
    response_model=PortfolioAccountListResponse,
    responses={500: {"model": ErrorResponse}},
    summary="List portfolio accounts",
)
def list_accounts(
    include_inactive: bool = Query(False, description="Whether to include inactive accounts"),
) -> PortfolioAccountListResponse:
    service = PortfolioService()
    try:
        rows = service.list_accounts(include_inactive=include_inactive)
        return PortfolioAccountListResponse(accounts=[PortfolioAccountItem(**item) for item in rows])
    except Exception as exc:
        raise _internal_error("List accounts failed", exc)


@router.put(
    "/accounts/{account_id}",
    response_model=PortfolioAccountItem,
    responses={400: {"model": ErrorResponse}, 404: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Update portfolio account",
)
def update_account(account_id: int, request: PortfolioAccountUpdateRequest) -> PortfolioAccountItem:
    service = PortfolioService()
    try:
        updated = service.update_account(
            account_id,
            name=request.name,
            broker=request.broker,
            market=request.market,
            base_currency=request.base_currency,
            owner_id=request.owner_id,
            is_active=request.is_active,
        )
        if updated is None:
            raise api_error(404, "not_found", f"Account not found: {account_id}")
        return PortfolioAccountItem(**updated)
    except HTTPException:
        raise
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Update account failed", exc)


@router.delete(
    "/accounts/{account_id}",
    responses={404: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Deactivate portfolio account",
)
def delete_account(account_id: int):
    service = PortfolioService()
    try:
        ok = service.deactivate_account(account_id)
        if not ok:
            raise api_error(404, "not_found", f"Account not found: {account_id}")
        return {"deleted": 1}
    except HTTPException:
        raise
    except Exception as exc:
        raise _internal_error("Deactivate account failed", exc)


@router.post(
    "/accounts/{account_id}/events/{event_type}/{event_id}/reversals",
    response_model=PortfolioReversalResponse,
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    summary="Logically reverse an immutable portfolio event",
)
def reverse_event(
    account_id: int,
    event_type: PortfolioEventType,
    event_id: int,
    request: PortfolioReversalRequest,
) -> PortfolioReversalResponse:
    service = PortfolioService()
    try:
        row = service.reverse_event(
            account_id=account_id,
            event_type=event_type.value,
            event_id=event_id,
            reason=request.reason,
        )
        return PortfolioReversalResponse(**row)
    except PortfolioEventNotFoundError as exc:
        raise api_error(404, "not_found", str(exc))
    except PortfolioConflictError as exc:
        raise _conflict_error(error="conflict", message=str(exc))
    except PortfolioBusyError as exc:
        raise _conflict_error(error="portfolio_busy", message=str(exc))
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Reverse portfolio event failed", exc)


@router.put(
    "/instruments/{market}/{symbol}",
    response_model=PortfolioInstrumentItem,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Create or update Stock Desk instrument metadata",
)
def upsert_instrument(
    request: PortfolioInstrumentUpsertRequest,
    market: PortfolioMarket,
    symbol: str = Path(..., min_length=1, max_length=16),
) -> PortfolioInstrumentItem:
    service = PortfolioService()
    try:
        row = service.upsert_instrument(
            market=market.value,
            symbol=symbol,
            asset_type=request.asset_type.value,
            currency=request.currency,
            lot_size=request.lot_size,
            name=request.name,
            metadata=request.metadata,
        )
        return PortfolioInstrumentItem(**row)
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Upsert instrument failed", exc)


@router.get(
    "/instruments/{market}/{symbol}",
    response_model=PortfolioInstrumentItem,
    responses={400: {"model": ErrorResponse}, 404: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Get Stock Desk instrument metadata",
)
def get_instrument(
    market: PortfolioMarket,
    symbol: str = Path(..., min_length=1, max_length=16),
) -> PortfolioInstrumentItem:
    service = PortfolioService()
    try:
        row = service.get_instrument(market=market.value, symbol=symbol)
        if row is None:
            raise api_error(404, "not_found", f"Instrument not found: {market.value}/{symbol}")
        return PortfolioInstrumentItem(**row)
    except HTTPException:
        raise
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Get instrument failed", exc)


@router.post(
    "/accounts/{account_id}/opening-positions",
    response_model=PortfolioOpeningPositionItem,
    responses={400: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Record immutable opening position",
)
def create_opening_position(
    account_id: int,
    request: PortfolioOpeningPositionCreateRequest,
) -> PortfolioOpeningPositionItem:
    service = PortfolioService()
    try:
        row = service.record_opening_position(
            account_id=account_id,
            market=request.market.value,
            symbol=request.symbol,
            effective_date=request.effective_date,
            quantity=request.quantity,
            unit_cost=request.unit_cost,
            broker_unit_cost=request.broker_unit_cost,
        )
        return PortfolioOpeningPositionItem(**row)
    except PortfolioConflictError as exc:
        raise _conflict_error(error="conflict", message=str(exc))
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Create opening position failed", exc)


@router.get(
    "/accounts/{account_id}/opening-positions",
    response_model=PortfolioOpeningPositionListResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="List immutable opening positions",
)
def list_opening_positions(account_id: int) -> PortfolioOpeningPositionListResponse:
    service = PortfolioService()
    try:
        rows = service.list_opening_positions(account_id=account_id)
        return PortfolioOpeningPositionListResponse(
            items=[PortfolioOpeningPositionItem(**row) for row in rows]
        )
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("List opening positions failed", exc)


@router.post(
    "/accounts/{account_id}/opening-cash",
    response_model=PortfolioOpeningCashItem,
    responses={400: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Record immutable opening cash",
)
def create_opening_cash(
    account_id: int,
    request: PortfolioOpeningCashCreateRequest,
) -> PortfolioOpeningCashItem:
    service = PortfolioService()
    try:
        row = service.record_opening_cash(
            account_id=account_id,
            currency=request.currency,
            effective_date=request.effective_date,
            amount=request.amount,
        )
        return PortfolioOpeningCashItem(**row)
    except PortfolioConflictError as exc:
        raise _conflict_error(error="conflict", message=str(exc))
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Create opening cash failed", exc)


@router.get(
    "/accounts/{account_id}/opening-cash",
    response_model=PortfolioOpeningCashListResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="List immutable opening cash",
)
def list_opening_cash(account_id: int) -> PortfolioOpeningCashListResponse:
    service = PortfolioService()
    try:
        rows = service.list_opening_cash(account_id=account_id)
        return PortfolioOpeningCashListResponse(
            items=[PortfolioOpeningCashItem(**row) for row in rows]
        )
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("List opening cash failed", exc)


@router.put(
    "/accounts/{account_id}/strategy-profile",
    response_model=PortfolioStrategyProfileItem,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Create or update account strategy profile",
)
def upsert_strategy_profile(
    account_id: int,
    request: PortfolioStrategyProfileUpsertRequest,
) -> PortfolioStrategyProfileItem:
    service = PortfolioService()
    try:
        row = service.upsert_strategy_profile(
            account_id=account_id,
            objective=request.objective,
            horizon=request.horizon,
            risk_level=request.risk_level.value,
            max_position_weight=request.max_position_weight,
            notes=request.notes,
        )
        return PortfolioStrategyProfileItem(**row)
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Upsert strategy profile failed", exc)


@router.get(
    "/accounts/{account_id}/strategy-profile",
    response_model=PortfolioStrategyProfileItem,
    responses={400: {"model": ErrorResponse}, 404: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Get account strategy profile",
)
def get_strategy_profile(account_id: int) -> PortfolioStrategyProfileItem:
    service = PortfolioService()
    try:
        row = service.get_strategy_profile(account_id=account_id)
        if row is None:
            raise api_error(404, "not_found", f"Strategy profile not found: {account_id}")
        return PortfolioStrategyProfileItem(**row)
    except HTTPException:
        raise
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Get strategy profile failed", exc)


@router.put(
    "/accounts/{account_id}/broker-profile",
    response_model=PortfolioBrokerProfileItem,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Create or update non-sensitive broker profile",
)
def upsert_broker_profile(
    account_id: int,
    request: PortfolioBrokerProfileUpsertRequest,
) -> PortfolioBrokerProfileItem:
    service = PortfolioService()
    try:
        row = service.upsert_broker_account_profile(
            account_id=account_id,
            broker=request.broker,
            hk_channel=request.hk_channel.value,
            evidence=request.evidence,
        )
        return PortfolioBrokerProfileItem(**row)
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Upsert broker profile failed", exc)


@router.get(
    "/accounts/{account_id}/broker-profile",
    response_model=PortfolioBrokerProfileItem,
    responses={400: {"model": ErrorResponse}, 404: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Get non-sensitive broker profile",
)
def get_broker_profile(account_id: int) -> PortfolioBrokerProfileItem:
    service = PortfolioService()
    try:
        row = service.get_broker_account_profile(account_id=account_id)
        if row is None:
            raise api_error(404, "not_found", f"Broker profile not found: {account_id}")
        return PortfolioBrokerProfileItem(**row)
    except HTTPException:
        raise
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Get broker profile failed", exc)


@router.post(
    "/trades",
    response_model=PortfolioEventCreatedResponse,
    responses={400: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Record trade event",
)
def create_trade(request: PortfolioTradeCreateRequest) -> PortfolioEventCreatedResponse:
    service = PortfolioService()
    try:
        data = service.record_trade(
            account_id=request.account_id,
            symbol=request.symbol,
            trade_date=request.trade_date,
            side=request.side,
            quantity=request.quantity,
            price=request.price,
            fee=request.fee,
            tax=request.tax,
            market=request.market,
            currency=request.currency,
            trade_uid=request.trade_uid,
            note=request.note,
        )
        return PortfolioEventCreatedResponse(**data)
    except PortfolioBusyError as exc:
        raise _conflict_error(error="portfolio_busy", message=str(exc))
    except PortfolioOversellError as exc:
        raise _conflict_error(error="portfolio_oversell", message=str(exc))
    except PortfolioConflictError as exc:
        raise _conflict_error(error="conflict", message=str(exc))
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Create trade failed", exc)


@router.get(
    "/trades",
    response_model=PortfolioTradeListResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="List trade events",
)
def list_trades(
    account_id: Optional[int] = Query(None, description="Optional account id"),
    date_from: Optional[date] = Query(None, description="Trade date from"),
    date_to: Optional[date] = Query(None, description="Trade date to"),
    symbol: Optional[str] = Query(None, description="Optional stock symbol filter"),
    side: Optional[str] = Query(None, description="Optional side filter: buy/sell"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> PortfolioTradeListResponse:
    service = PortfolioService()
    try:
        data = service.list_trade_events(
            account_id=account_id,
            date_from=date_from,
            date_to=date_to,
            symbol=symbol,
            side=side,
            page=page,
            page_size=page_size,
        )
        return PortfolioTradeListResponse(**data)
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("List trade events failed", exc)


@router.delete(
    "/trades/{trade_id}",
    response_model=PortfolioLegacyDeleteResponse,
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Logically reverse trade event (deprecated compatibility route)",
    deprecated=True,
)
def delete_trade(trade_id: int) -> PortfolioLegacyDeleteResponse:
    service = PortfolioService()
    try:
        row = service.delete_trade_event(trade_id)
        return PortfolioLegacyDeleteResponse(**row)
    except PortfolioEventNotFoundError as exc:
        raise api_error(404, "not_found", str(exc))
    except PortfolioConflictError as exc:
        raise _conflict_error(error="conflict", message=str(exc))
    except PortfolioBusyError as exc:
        raise _conflict_error(error="portfolio_busy", message=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise _internal_error("Delete trade event failed", exc)


@router.post(
    "/cash-ledger",
    response_model=PortfolioEventCreatedResponse,
    responses={400: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Record cash event",
)
def create_cash_ledger(request: PortfolioCashLedgerCreateRequest) -> PortfolioEventCreatedResponse:
    service = PortfolioService()
    try:
        data = service.record_cash_ledger(
            account_id=request.account_id,
            event_date=request.event_date,
            direction=request.direction,
            amount=request.amount,
            currency=request.currency,
            note=request.note,
        )
        return PortfolioEventCreatedResponse(**data)
    except PortfolioBusyError as exc:
        raise _conflict_error(error="portfolio_busy", message=str(exc))
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Create cash ledger event failed", exc)


@router.get(
    "/cash-ledger",
    response_model=PortfolioCashLedgerListResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="List cash ledger events",
)
def list_cash_ledger(
    account_id: Optional[int] = Query(None, description="Optional account id"),
    date_from: Optional[date] = Query(None, description="Cash event date from"),
    date_to: Optional[date] = Query(None, description="Cash event date to"),
    direction: Optional[str] = Query(None, description="Optional direction filter: in/out"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> PortfolioCashLedgerListResponse:
    service = PortfolioService()
    try:
        data = service.list_cash_ledger_events(
            account_id=account_id,
            date_from=date_from,
            date_to=date_to,
            direction=direction,
            page=page,
            page_size=page_size,
        )
        return PortfolioCashLedgerListResponse(**data)
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("List cash ledger events failed", exc)


@router.delete(
    "/cash-ledger/{entry_id}",
    response_model=PortfolioLegacyDeleteResponse,
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Logically reverse cash event (deprecated compatibility route)",
    deprecated=True,
)
def delete_cash_ledger(entry_id: int) -> PortfolioLegacyDeleteResponse:
    service = PortfolioService()
    try:
        row = service.delete_cash_ledger_event(entry_id)
        return PortfolioLegacyDeleteResponse(**row)
    except PortfolioEventNotFoundError as exc:
        raise api_error(404, "not_found", str(exc))
    except PortfolioConflictError as exc:
        raise _conflict_error(error="conflict", message=str(exc))
    except PortfolioBusyError as exc:
        raise _conflict_error(error="portfolio_busy", message=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise _internal_error("Delete cash ledger event failed", exc)


@router.post(
    "/corporate-actions",
    response_model=PortfolioEventCreatedResponse,
    responses={400: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Record corporate action event",
)
def create_corporate_action(request: PortfolioCorporateActionCreateRequest) -> PortfolioEventCreatedResponse:
    service = PortfolioService()
    try:
        data = service.record_corporate_action(
            account_id=request.account_id,
            symbol=request.symbol,
            effective_date=request.effective_date,
            action_type=request.action_type,
            market=request.market,
            currency=request.currency,
            cash_dividend_per_share=request.cash_dividend_per_share,
            split_ratio=request.split_ratio,
            note=request.note,
        )
        return PortfolioEventCreatedResponse(**data)
    except PortfolioBusyError as exc:
        raise _conflict_error(error="portfolio_busy", message=str(exc))
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Create corporate action event failed", exc)


@router.get(
    "/corporate-actions",
    response_model=PortfolioCorporateActionListResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="List corporate action events",
)
def list_corporate_actions(
    account_id: Optional[int] = Query(None, description="Optional account id"),
    date_from: Optional[date] = Query(None, description="Corporate action effective date from"),
    date_to: Optional[date] = Query(None, description="Corporate action effective date to"),
    symbol: Optional[str] = Query(None, description="Optional stock symbol filter"),
    action_type: Optional[str] = Query(None, description="Optional action type filter"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> PortfolioCorporateActionListResponse:
    service = PortfolioService()
    try:
        data = service.list_corporate_action_events(
            account_id=account_id,
            date_from=date_from,
            date_to=date_to,
            symbol=symbol,
            action_type=action_type,
            page=page,
            page_size=page_size,
        )
        return PortfolioCorporateActionListResponse(**data)
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("List corporate action events failed", exc)


@router.delete(
    "/corporate-actions/{action_id}",
    response_model=PortfolioLegacyDeleteResponse,
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Logically reverse corporate action (deprecated compatibility route)",
    deprecated=True,
)
def delete_corporate_action(action_id: int) -> PortfolioLegacyDeleteResponse:
    service = PortfolioService()
    try:
        row = service.delete_corporate_action_event(action_id)
        return PortfolioLegacyDeleteResponse(**row)
    except PortfolioEventNotFoundError as exc:
        raise api_error(404, "not_found", str(exc))
    except PortfolioConflictError as exc:
        raise _conflict_error(error="conflict", message=str(exc))
    except PortfolioBusyError as exc:
        raise _conflict_error(error="portfolio_busy", message=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise _internal_error("Delete corporate action event failed", exc)


@router.get(
    "/snapshot",
    response_model=PortfolioSnapshotResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Get portfolio snapshot",
)
def get_snapshot(
    account_id: Optional[int] = Query(None, description="Optional account id, default returns all accounts"),
    as_of: Optional[date] = Query(None, description="Snapshot date, default today"),
    cost_method: str = Query("avg", description="Cost method: fifo or avg"),
    include_realtime: bool = Query(
        True,
        description="Whether today's snapshot should try realtime quotes before historical close fallback",
    ),
    include_paper: bool = Query(True, description="Include paper accounts in the snapshot"),
) -> PortfolioSnapshotResponse:
    service = PortfolioService()
    try:
        data = service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=as_of,
            cost_method=cost_method,
            include_realtime=include_realtime,
            include_paper=include_paper,
        )
        return PortfolioSnapshotResponse(**data)
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Get snapshot failed", exc)


@router.post(
    "/positions/{symbol}/analysis",
    status_code=202,
    response_model=TaskAccepted,
    responses={400: {"model": ErrorResponse}, 404: {"model": ErrorResponse}, 409: {"model": DuplicateTaskErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Submit manual analysis for a held portfolio position",
)
def analyze_position(symbol: str, request: PortfolioPositionAnalysisRequest) -> TaskAccepted | JSONResponse:
    service = PortfolioService()
    try:
        context = _resolve_position_analysis_context(service, symbol=symbol, account_id=request.account_id)
    except HTTPException:
        raise
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Resolve portfolio position failed", exc)

    queue = get_task_queue()
    accepted, duplicates = queue.submit_tasks_batch(
        [context["symbol"]],
        stock_name=None,
        original_query=context["symbol"],
        selection_source="manual",
        query_source="portfolio",
        portfolio_context=context,
        report_type="detailed",
        analysis_phase=request.analysis_phase,
        force_refresh=bool(request.force),
        notify=True,
    )
    if duplicates:
        dup = duplicates[0]
        error_response = DuplicateTaskErrorResponse(
            error="duplicate_task",
            message=str(dup),
            stock_code=dup.stock_code,
            existing_task_id=dup.existing_task_id,
        )
        return JSONResponse(status_code=409, content=error_response.model_dump())
    task = accepted[0]
    response = TaskAccepted(
        task_id=task.task_id,
        trace_id=task.trace_id or task.task_id,
        status="pending",
        message=f"分析任务已加入队列: {task.stock_code}",
        analysis_phase=task.analysis_phase,
    )
    return response


def _resolve_position_analysis_context(
    service: PortfolioService,
    *,
    symbol: str,
    account_id: Optional[int],
) -> dict:
    target = service._normalize_symbol_for_position(symbol)
    if not target:
        raise ValueError("symbol must not be empty")

    snapshot = service.get_portfolio_snapshot(account_id=account_id, cost_method="fifo")
    matches = []
    for account in snapshot.get("accounts") or []:
        for position in account.get("positions") or []:
            position_symbol = service._normalize_symbol_for_position(
                str(position.get("symbol") or "")
            )
            if position_symbol != target:
                continue
            try:
                quantity = float(position.get("quantity") or 0)
            except (TypeError, ValueError):
                quantity = 0.0
            if quantity <= 0:
                continue
            matches.append((account, position, position_symbol))

    if not matches:
        raise api_error(404, "not_found", f"No non-zero portfolio position for {target}")
    if account_id is None:
        account_ids = {
            int(account.get("account_id"))
            for account, _, _ in matches
            if account.get("account_id") is not None
        }
        if len(account_ids) > 1:
            raise api_error(
                400,
                "ambiguous_position_account",
                f"{target} is held in multiple accounts; pass account_id",
            )

    account, position, position_symbol = matches[0]
    return {
        "account_id": account.get("account_id"),
        "account_name": account.get("account_name"),
        "symbol": position_symbol or target,
        "market": position.get("market"),
        "currency": position.get("currency"),
        "quantity": position.get("quantity"),
        "avg_cost": position.get("avg_cost"),
        "total_cost": position.get("total_cost"),
        "unrealized_pnl_base": position.get("unrealized_pnl_base"),
        "unrealized_pnl_pct": position.get("unrealized_pnl_pct"),
        "price_source": position.get("price_source"),
        "price_provider": position.get("price_provider"),
        "price_date": position.get("price_date"),
        "price_stale": bool(position.get("price_stale")),
        "price_available": bool(position.get("price_available", True)),
        "cost_method": snapshot.get("cost_method") or "fifo",
    }


@router.post(
    "/import-batches",
    response_model=PortfolioImportBatchDetail,
    responses={400: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Create or return an idempotent persisted broker import batch",
)
def create_import_batch(
    account_id: int = Form(...),
    broker: str = Form(..., description="Broker id: huatai/citic/cmb"),
    file: UploadFile = File(...),
) -> PortfolioImportBatchDetail:
    importer = PortfolioImportService()
    try:
        result = importer.create_batch(
            account_id=account_id,
            broker=broker,
            filename=file.filename or "statement",
            content=file.file.read(),
        )
        return PortfolioImportBatchDetail(**result)
    except PortfolioBusyError as exc:
        raise _conflict_error(error="portfolio_busy", message=str(exc))
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Create import batch failed", exc)


@router.get(
    "/import-batches",
    response_model=PortfolioImportBatchListResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="List persisted portfolio import batches",
)
def list_import_batches(
    account_id: Optional[int] = Query(None),
    status: Optional[PortfolioImportBatchStatus] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> PortfolioImportBatchListResponse:
    importer = PortfolioImportService()
    try:
        return PortfolioImportBatchListResponse(
            **importer.list_batches(
                account_id=account_id,
                status=status.value if status is not None else None,
                page=page,
                page_size=page_size,
            )
        )
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("List import batches failed", exc)


@router.get(
    "/import-batches/{batch_id}",
    response_model=PortfolioImportBatchDetail,
    responses={404: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Get safe import batch metadata and validation rows",
)
def get_import_batch(batch_id: int) -> PortfolioImportBatchDetail:
    importer = PortfolioImportService()
    try:
        return PortfolioImportBatchDetail(**importer.get_batch(batch_id=batch_id))
    except PortfolioImportBatchNotFoundError as exc:
        raise api_error(404, "not_found", str(exc))
    except Exception as exc:
        raise _internal_error("Get import batch failed", exc)


@router.post(
    "/import-batches/{batch_id}/commit",
    response_model=PortfolioImportBatchCommitResponse,
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    summary="Atomically commit every accepted row in a persisted import batch",
)
def commit_import_batch(batch_id: int) -> PortfolioImportBatchCommitResponse:
    importer = PortfolioImportService()
    try:
        return PortfolioImportBatchCommitResponse(**importer.commit_batch(batch_id=batch_id))
    except PortfolioImportBatchNotFoundError as exc:
        raise api_error(404, "not_found", str(exc))
    except PortfolioImportConflictError as exc:
        raise _conflict_error(error="conflict", message=str(exc))
    except PortfolioImportValidationError as exc:
        raise _conflict_error(error="import_needs_review", message=str(exc))
    except PortfolioOversellError as exc:
        raise _conflict_error(error="portfolio_oversell", message=str(exc))
    except PortfolioBusyError as exc:
        raise _conflict_error(error="portfolio_busy", message=str(exc))
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Commit import batch failed", exc)


@router.post(
    "/imports/csv/parse",
    response_model=PortfolioImportParseResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Parse broker CSV (deprecated compatibility route)",
    deprecated=True,
)
def parse_csv_import(
    account_id: Optional[int] = Form(None),
    broker: str = Form(..., description="Broker id: huatai/citic/cmb"),
    file: UploadFile = File(...),
) -> PortfolioImportParseResponse:
    importer = PortfolioImportService()
    try:
        content = file.file.read()
        if account_id is None:
            parsed = importer.parse_trade_csv(broker=broker, content=content)
            batch_id = None
            status = None
        else:
            batch = importer.create_batch(
                account_id=account_id,
                broker=broker,
                filename=file.filename or "statement",
                content=content,
            )
            parsed_rows = [
                row["normalized"]
                for row in batch.get("rows", [])
                if row.get("event_type") == "trade"
            ]
            parsed = {
                "broker": batch["broker"],
                "record_count": len(parsed_rows),
                "skipped_count": batch["record_count"] - len(parsed_rows),
                "error_count": batch["needs_review_count"] + batch["failed_count"],
                "records": parsed_rows,
                "errors": [
                    row["validation_error"]
                    for row in batch.get("rows", [])
                    if row.get("validation_error")
                ],
            }
            batch_id = batch["id"]
            status = batch["status"]
        return PortfolioImportParseResponse(
            batch_id=batch_id,
            status=status,
            broker=parsed["broker"],
            record_count=parsed["record_count"],
            skipped_count=parsed["skipped_count"],
            error_count=parsed["error_count"],
            records=[_serialize_import_record(item) for item in parsed.get("records", [])],
            errors=list(parsed.get("errors", [])),
        )
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Parse CSV import failed", exc)


@router.get(
    "/imports/csv/brokers",
    response_model=PortfolioImportBrokerListResponse,
    responses={500: {"model": ErrorResponse}},
    summary="List supported broker CSV parsers",
)
def list_csv_brokers() -> PortfolioImportBrokerListResponse:
    importer = PortfolioImportService()
    try:
        return PortfolioImportBrokerListResponse(brokers=importer.list_supported_brokers())
    except Exception as exc:
        raise _internal_error("List CSV brokers failed", exc)


@router.post(
    "/imports/csv/commit",
    response_model=PortfolioImportCommitResponse,
    responses={
        400: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    summary="Commit broker CSV (deprecated persisted-batch adapter)",
    deprecated=True,
)
def commit_csv_import(
    account_id: int = Form(...),
    broker: str = Form(..., description="Broker id: huatai/citic/cmb"),
    dry_run: bool = Form(False),
    file: UploadFile = File(...),
) -> PortfolioImportCommitResponse:
    importer = PortfolioImportService()
    try:
        content = file.file.read()
        batch = importer.create_batch(
            account_id=account_id,
            broker=broker,
            filename=file.filename or "statement",
            content=content,
        )
        if dry_run:
            return PortfolioImportCommitResponse(
                batch_id=batch["id"],
                status=batch["status"],
                account_id=account_id,
                record_count=batch["record_count"],
                inserted_count=batch["accepted_count"],
                duplicate_count=batch["duplicate_count"],
                failed_count=batch["failed_count"] + batch["needs_review_count"],
                dry_run=True,
                errors=[
                    row["validation_error"]
                    for row in batch.get("rows", [])
                    if row.get("validation_error")
                ],
            )
        result = importer.commit_batch(batch_id=batch["id"])
        return PortfolioImportCommitResponse(
            batch_id=result["id"],
            status=result["status"],
            account_id=result["account_id"],
            record_count=result["record_count"],
            inserted_count=result["inserted_count"],
            duplicate_count=result["duplicate_count"],
            failed_count=result["failed_count"],
            dry_run=False,
            errors=[],
        )
    except PortfolioImportBatchNotFoundError as exc:
        raise api_error(404, "not_found", str(exc))
    except PortfolioImportConflictError as exc:
        raise _conflict_error(error="conflict", message=str(exc))
    except PortfolioImportValidationError as exc:
        raise _conflict_error(error="import_needs_review", message=str(exc))
    except PortfolioOversellError as exc:
        raise _conflict_error(error="portfolio_oversell", message=str(exc))
    except PortfolioBusyError as exc:
        raise _conflict_error(error="portfolio_busy", message=str(exc))
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Commit CSV import failed", exc)


@router.post(
    "/fx/refresh",
    response_model=PortfolioFxRefreshResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Refresh FX cache online with stale fallback",
)
def refresh_fx_rates(
    account_id: Optional[int] = Query(None, description="Optional account id"),
    as_of: Optional[date] = Query(None, description="Rate date, default today"),
) -> PortfolioFxRefreshResponse:
    service = PortfolioService()
    try:
        data = service.refresh_fx_rates(account_id=account_id, as_of=as_of)
        return PortfolioFxRefreshResponse(**data)
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Refresh FX rates failed", exc)


@router.get(
    "/risk",
    response_model=PortfolioRiskResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Get portfolio risk report",
)
def get_risk_report(
    account_id: Optional[int] = Query(None, description="Optional account id"),
    as_of: Optional[date] = Query(None, description="Risk report date, default today"),
    cost_method: str = Query("avg", description="Cost method: fifo or avg"),
    include_realtime: bool = Query(
        True,
        description="Whether today's risk snapshot should try realtime quotes before historical close fallback",
    ),
) -> PortfolioRiskResponse:
    service = PortfolioRiskService()
    try:
        data = service.get_risk_report(
            account_id=account_id,
            as_of=as_of,
            cost_method=cost_method,
            include_realtime=include_realtime,
        )
        return PortfolioRiskResponse(**data)
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception as exc:
        raise _internal_error("Get risk report failed", exc)
