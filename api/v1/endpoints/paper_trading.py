"""Operations on isolated paper accounts and their acceptance reports."""

from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Path, Query, Request

from api.v1.errors import api_error
from api.v1.schemas.paper_trading import (
    PaperAcceptanceReportCreateRequest,
    PaperAcceptanceReportResponse,
    PaperAccountCreatedResponse,
    PaperAccountCreateRequest,
    PaperAccountListResponse,
    PaperAccountScopeRequest,
    PaperAuditListResponse,
    PaperFillListResponse,
    PaperFeeProfileRequest,
    PaperFeeProfileResponse,
    PaperIntentListResponse,
    PaperMatchResponse,
    PaperOrderCancelResponse,
    PaperOrderListResponse,
    PaperProposalCreatedResponse,
    PaperProposalCreateRequest,
    PaperProposalListResponse,
    PaperProposalSubmitRequest,
    PaperProposalSubmitResponse,
    PaperRiskPreviewResponse,
    PaperSafetyOperationRequest,
    PaperSafetyResponse,
    PaperSafetyTransitionResponse,
    PaperSafetyUpdateRequest,
)
from src.repositories.portfolio_repo import PortfolioBusyError
from src.services.order_application_service import (
    OrderApplicationService,
    PaperOrderNotCancelableError,
    PaperOrderNotFoundError,
)
from src.services.paper_acceptance_service import PaperAcceptanceError, PaperAcceptanceService
from src.services.paper_account_service import PaperAccountNotFoundError, PaperAccountService
from src.services.trading_safety_service import (
    GLOBAL_SCOPE,
    SafetyStateStorageError,
    SafetyTransitionRejected,
    TradingSafetyService,
)
from src.storage import PortfolioAccount
from src.trading.contracts import TradeProposal
from src.trading.market_replay import MarketReplay

router = APIRouter()

AccountIdQuery = Annotated[int, Query(gt=0, lt=2**63)]
PageLimitQuery = Annotated[int, Query(ge=1, le=100)]
PageOffsetQuery = Annotated[int, Query(ge=0, lt=2**63)]


@router.post("/accounts", summary="Create a paper account from a reconciled snapshot")
def create_paper_account(request: PaperAccountCreateRequest) -> PaperAccountCreatedResponse:
    try:
        account_id = PaperAccountService().create_from_snapshot(request.source_account_id, request.as_of)
    except PortfolioBusyError as exc:
        raise api_error(409, "portfolio_busy", "Portfolio is busy. Retry the same request.") from exc
    except ValueError as exc:
        raise api_error(400, "paper_account_creation_refused", str(exc)) from exc
    return PaperAccountCreatedResponse(account_id=account_id)


@router.get("/accounts", summary="List active paper accounts and their source snapshots")
def list_paper_accounts() -> PaperAccountListResponse:
    return PaperAccountListResponse(accounts=PaperAccountService().list_accounts())


@router.get("/accounts/{account_id}/fee-profile", summary="Read the current paper fee profile")
def get_paper_fee_profile(account_id: Annotated[int, Path(gt=0, lt=2**63)]) -> PaperFeeProfileResponse:
    try:
        profile = PaperAccountService().get_fee_profile(account_id)
    except PaperAccountNotFoundError as exc:
        raise api_error(404, "paper_account_not_found", str(exc)) from exc
    except ValueError as exc:
        raise api_error(409, "paper_fee_profile_invalid", "Stored paper fee profile is invalid") from exc
    if profile is None:
        raise api_error(404, "paper_fee_profile_missing", "This paper account has no active fee profile")
    return PaperFeeProfileResponse.model_validate(profile)


@router.put("/accounts/{account_id}/fee-profile", summary="Set explicit paper fees and tick size")
def put_paper_fee_profile(
    account_id: Annotated[int, Path(gt=0, lt=2**63)], request: PaperFeeProfileRequest,
) -> PaperFeeProfileResponse:
    try:
        profile = PaperAccountService().put_fee_profile(
            account_id, request.effective_date, request.model_dump(exclude={"effective_date"})
        )
    except PaperAccountNotFoundError as exc:
        raise api_error(404, "paper_account_not_found", str(exc)) from exc
    except PortfolioBusyError as exc:
        raise api_error(409, "portfolio_busy", "Portfolio is busy. Retry the request.") from exc
    except ValueError as exc:
        raise api_error(400, "paper_fee_profile_invalid", str(exc)) from exc
    return PaperFeeProfileResponse.model_validate(profile)


@router.post("/proposals", summary="Create a paper trading proposal")
def create_paper_proposal(request: PaperProposalCreateRequest) -> PaperProposalCreatedResponse:
    try:
        proposal = TradeProposal(**request.model_dump(exclude={"source", "expires_at"}))
        proposal_id = OrderApplicationService().create_proposal(
            proposal, source=request.source, expires_at=request.expires_at
        )
    except PortfolioBusyError as exc:
        raise api_error(409, "portfolio_busy", "Portfolio is busy. Retry the request.") from exc
    except ValueError as exc:
        raise api_error(400, "paper_proposal_refused", str(exc)) from exc
    return PaperProposalCreatedResponse(proposal_id=proposal_id)


@router.get("/proposals", summary="List proposals for one paper account")
def list_paper_proposals(
    account_id: AccountIdQuery,
    limit: PageLimitQuery = 50,
    offset: PageOffsetQuery = 0,
) -> PaperProposalListResponse:
    rows = OrderApplicationService().list_proposals(account_id, limit=limit, offset=offset)
    return PaperProposalListResponse(proposals=rows)


@router.get("/proposals/{proposal_id}/preview", summary="Preview paper trading risk without submitting")
def preview_paper_proposal(proposal_id: Annotated[str, Path(min_length=1, max_length=128)]) -> PaperRiskPreviewResponse:
    try:
        decision = OrderApplicationService().preview_paper_submission(proposal_id)
    except ValueError as exc:
        raise api_error(400, "paper_preview_refused", str(exc)) from exc
    return PaperRiskPreviewResponse.model_validate(decision)


@router.post(
    "/proposals/{proposal_id}/submit",
    response_model_exclude_none=True,
    summary="Submit a confirmed proposal to paper trading",
)
def submit_paper_proposal(
    proposal_id: Annotated[str, Path(min_length=1, max_length=128)],
    request: PaperProposalSubmitRequest,
) -> PaperProposalSubmitResponse:
    if not request.confirm_paper:
        raise api_error(400, "paper_confirmation_required", "Confirm paper trading before submitting")
    try:
        result = OrderApplicationService().submit_to_paper(proposal_id)
    except PortfolioBusyError as exc:
        raise api_error(409, "portfolio_busy", "Portfolio is busy. Retry the same request.") from exc
    except ValueError as exc:
        raise api_error(400, "paper_submission_refused", str(exc)) from exc
    return PaperProposalSubmitResponse.model_validate(result)


@router.get("/orders", summary="List orders for one paper account")
def list_paper_orders(
    account_id: AccountIdQuery,
    limit: PageLimitQuery = 50,
    offset: PageOffsetQuery = 0,
) -> PaperOrderListResponse:
    rows = OrderApplicationService().list_orders(account_id, limit=limit, offset=offset)
    return PaperOrderListResponse(orders=rows)


@router.get("/intents", summary="List order intents for one paper account")
def list_paper_intents(
    account_id: AccountIdQuery, limit: PageLimitQuery = 50, offset: PageOffsetQuery = 0,
) -> PaperIntentListResponse:
    return PaperIntentListResponse(intents=OrderApplicationService().list_intents(account_id, limit=limit, offset=offset))


@router.get("/fills", summary="List fills for one paper account")
def list_paper_fills(
    account_id: AccountIdQuery, limit: PageLimitQuery = 50, offset: PageOffsetQuery = 0,
) -> PaperFillListResponse:
    return PaperFillListResponse(fills=OrderApplicationService().list_fills(account_id, limit=limit, offset=offset))


@router.get("/audit", summary="List audit event metadata for one paper account")
def list_paper_audit(
    account_id: AccountIdQuery, limit: PageLimitQuery = 50, offset: PageOffsetQuery = 0,
) -> PaperAuditListResponse:
    return PaperAuditListResponse(audit=OrderApplicationService().list_audit(account_id, limit=limit, offset=offset))


@router.post("/run-match", response_model_exclude_none=True, summary="Match pending paper orders")
def match_paper_orders(request: PaperAccountScopeRequest) -> PaperMatchResponse:
    try:
        results = MarketReplay().run_pending(request.account_id)
    except PortfolioBusyError as exc:
        raise api_error(409, "portfolio_busy", "Portfolio is busy. Retry the request.") from exc
    except ValueError as exc:
        raise api_error(400, "paper_matching_refused", "Paper matching could not run for this account") from exc
    return PaperMatchResponse(orders=results)


@router.post("/orders/{order_id}/cancel", summary="Cancel a pending paper order")
def cancel_paper_order(
    order_id: Annotated[str, Path(min_length=1, max_length=128)],
    request: PaperAccountScopeRequest,
) -> PaperOrderCancelResponse:
    try:
        OrderApplicationService().cancel_paper_order(request.account_id, order_id)
    except PaperOrderNotFoundError as exc:
        raise api_error(404, "paper_order_not_found", str(exc)) from exc
    except PaperOrderNotCancelableError as exc:
        raise api_error(409, "paper_order_not_pending", str(exc)) from exc
    except PortfolioBusyError as exc:
        raise api_error(409, "portfolio_busy", "Portfolio is busy. Retry the same request.") from exc
    return PaperOrderCancelResponse(order_id=order_id)


def _loopback(host: str | None) -> bool:
    if host is None:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _require_local_operator(request: Request) -> None:
    origin = request.headers.get("origin")
    try:
        origin_is_local = origin is None or _loopback(urlsplit(origin).hostname)
        host_is_local = _loopback(request.url.hostname)
    except ValueError:
        origin_is_local = host_is_local = False
    if (
        request.client is None
        or not _loopback(request.client.host)
        or not host_is_local
        or not origin_is_local
        or any(header in request.headers for header in ("forwarded", "x-forwarded-for", "x-real-ip"))
    ):
        raise api_error(403, "paper_local_operator_required", "Use the local Stock Desk to change paper safety")


def _safety_scope(service: TradingSafetyService, account_id: int | None) -> str:
    if account_id is None:
        return GLOBAL_SCOPE
    with service.db.get_session() as session:
        account = session.get(PortfolioAccount, account_id)
        if account is None or account.broker != "paper":
            raise api_error(404, "paper_account_not_found", "Paper account not found")
    return f"account:{account_id}"


@router.get("/safety", summary="Read a paper safety scope")
def get_paper_safety(
    account_id: Annotated[int | None, Query(gt=0, lt=2**63)] = None,
) -> PaperSafetyResponse:
    service = TradingSafetyService()
    scope = _safety_scope(service, account_id)
    try:
        return PaperSafetyResponse(scope_key=scope, state=service.read_state(scope))
    except SafetyStateStorageError as exc:
        raise api_error(503, exc.code, "Paper safety storage is unavailable") from exc


def _apply_safety_action(action: str, request: PaperSafetyOperationRequest) -> PaperSafetyTransitionResponse:
    service = TradingSafetyService()
    scope = _safety_scope(service, request.account_id)
    handlers = {
        "initialize": service.ensure_scope,
        "enable_validation": service.enable_paper_validation,
        "promote": service.promote_to_paper_eligible,
        "engage_kill_switch": service.activate_kill_switch,
        "release_kill_switch": service.release_kill_switch,
        "halt": service.halt,
        "reset": service.reset,
    }
    try:
        result = handlers[action](scope, reason=request.reason)
    except SafetyTransitionRejected as exc:
        raise api_error(409, exc.code, exc.message) from exc
    except SafetyStateStorageError as exc:
        raise api_error(503, exc.code, "Paper safety storage is unavailable") from exc
    return PaperSafetyTransitionResponse.model_validate(result)


@router.post("/safety", dependencies=[Depends(_require_local_operator)], summary="Update paper safety")
def update_paper_safety(request: PaperSafetyUpdateRequest) -> PaperSafetyTransitionResponse:
    return _apply_safety_action(request.action, request)


@router.post("/safety/halt", dependencies=[Depends(_require_local_operator)], summary="Halt paper trading")
def halt_paper_trading(request: PaperSafetyOperationRequest) -> PaperSafetyTransitionResponse:
    return _apply_safety_action("halt", request)


@router.post("/safety/reset", dependencies=[Depends(_require_local_operator)], summary="Reset halted paper trading")
def reset_paper_trading(request: PaperSafetyOperationRequest) -> PaperSafetyTransitionResponse:
    return _apply_safety_action("reset", request)


@router.post("/acceptance-reports", summary="Generate a paper acceptance report")
def create_acceptance_report(request: PaperAcceptanceReportCreateRequest) -> PaperAcceptanceReportResponse:
    now = datetime.now(timezone.utc)
    local_today = now.astimezone(timezone(timedelta(hours=8))).date()
    if request.window_start is not None and request.window_start > local_today:
        raise api_error(400, "invalid_window_start", "Window start must not be in the future")
    try:
        result = PaperAcceptanceService().build_report(request.account_id, now, window_start=request.window_start)
    except PortfolioBusyError as exc:
        raise api_error(409, "portfolio_busy", "Portfolio is busy. Retry the request.") from exc
    except PaperAcceptanceError as exc:
        status = {"paper_account_invalid": 400, "report_integrity_conflict": 409}.get(exc.code, 500)
        raise api_error(status, exc.code, "Could not generate a paper acceptance report") from exc
    return PaperAcceptanceReportResponse.model_validate(result)


@router.get("/acceptance-reports", summary="Read a verified paper acceptance report")
def get_acceptance_report(
    account_id: AccountIdQuery,
    report_id: Annotated[int | None, Query(gt=0, lt=2**63)] = None,
) -> PaperAcceptanceReportResponse:
    try:
        result = PaperAcceptanceService().get_report(account_id, report_id=report_id)
    except PaperAcceptanceError as exc:
        status = 404 if exc.code == "report_not_found" else 409
        raise api_error(status, exc.code, exc.message) from exc
    return PaperAcceptanceReportResponse.model_validate(result)
