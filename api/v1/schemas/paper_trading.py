"""Paper trading API schemas."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat, StrictBool


class PaperAccountCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_account_id: int = Field(gt=0, lt=2**63, strict=True)
    as_of: date = Field(lt=date.max)


class PaperAccountCreatedResponse(BaseModel):
    account_id: int


class PaperAccountItem(BaseModel):
    id: int
    name: str
    market: str
    base_currency: str
    source_account_id: int | None
    snapshot_date: date


class PaperAccountListResponse(BaseModel):
    accounts: list[PaperAccountItem]


FeeRate = Annotated[Decimal, Field(ge=0, le=1, max_digits=16, decimal_places=8)]
FeeAmount = Annotated[Decimal, Field(ge=0, max_digits=16, decimal_places=8)]


class PaperFeeProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    effective_date: date
    currency: Literal["CNY", "HKD"]
    tick: Decimal = Field(gt=0, max_digits=16, decimal_places=8)
    currency_places: int = Field(ge=0, le=8, strict=True)
    commission_rate: FeeRate
    min_commission: FeeAmount
    transfer_fee_rate: FeeRate
    levy_rate: FeeRate
    stamp_duty_buy_rate: FeeRate
    stamp_duty_sell_rate: FeeRate
    fixed_fee: FeeAmount


class PaperFeeProfileResponse(BaseModel):
    account_id: int
    effective_date: date
    version_hash: str
    policy: dict[str, Any]


class PaperAcceptanceReportCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: int = Field(gt=0, lt=2**63, strict=True)
    window_start: date | None = None


class PaperAcceptanceReportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    account_id: int
    as_of: datetime
    window_start: date | None
    window_end: date | None
    represented_markets: list[str]
    qualifying_counts: dict[str, int]
    rule_results: dict[str, dict[str, Any]]
    metrics: dict[str, Any]
    passed: bool
    report_hash: str
    integrity_kind: str
    created_at: datetime


class PaperProposalCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: str = Field(min_length=1, max_length=96, pattern=r"^[A-Za-z0-9._-]+$")
    account_id: int = Field(gt=0, lt=2**63, strict=True)
    symbol: str = Field(min_length=1, max_length=32)
    market: Literal["cn", "hk"]
    side: Literal["buy", "sell"]
    quantity: FiniteFloat = Field(gt=0, strict=True)
    limit_price: FiniteFloat = Field(gt=0, strict=True)
    evidence_pack_hash: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    consensus_run_id: int = Field(gt=0, lt=2**63, strict=True)
    source: Literal["manual", "consensus"] = "manual"
    expires_at: AwareDatetime


class PaperProposalItem(BaseModel):
    proposal_id: str
    account_id: int
    symbol: str
    market: str
    side: str
    quantity: FiniteFloat
    limit_price: FiniteFloat
    evidence_pack_hash: str
    consensus_run_id: int
    source: str
    expires_at: datetime
    status: str
    reason_codes: list[str] = Field(default_factory=list)


class PaperProposalCreatedResponse(BaseModel):
    proposal_id: str


class PaperProposalListResponse(BaseModel):
    proposals: list[PaperProposalItem]


class PaperProposalSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_paper: StrictBool


class PaperProposalSubmitResponse(BaseModel):
    status: Literal["submitted", "rejected"]
    proposal_id: str
    intent_id: str | None = None
    order_id: str | None = None
    client_order_id: str | None = None
    reason_codes: list[str] | None = None


class PaperRiskReason(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    message: str


class PaperRiskPreviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    allowed: bool
    reasons: list[PaperRiskReason]
    worst_case_cny: Decimal | None


class PaperOrderItem(BaseModel):
    order_id: str
    client_order_id: str
    intent_id: str
    proposal_id: str
    status: str
    submitted_at: datetime
    expires_at: datetime


class PaperOrderListResponse(BaseModel):
    orders: list[PaperOrderItem]


class PaperIntentItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    intent_id: str
    proposal_id: str
    client_order_id: str
    risk_decision_hash: str
    worst_case_cny_notional: FiniteFloat
    created_at: datetime


class PaperIntentListResponse(BaseModel):
    intents: list[PaperIntentItem]


class PaperFillItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    fill_id: str
    order_id: str
    ledger_trade_id: int
    quote_event_id: str
    quantity: FiniteFloat
    price: FiniteFloat
    fees: FiniteFloat
    taxes: FiniteFloat
    effective_at: datetime | None
    created_at: datetime


class PaperFillListResponse(BaseModel):
    fills: list[PaperFillItem]


class PaperAuditItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    actor: str
    entity: str
    action: str
    created_at: datetime


class PaperAuditListResponse(BaseModel):
    audit: list[PaperAuditItem]


class PaperAccountScopeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: int = Field(gt=0, lt=2**63, strict=True)


class PaperOrderCancelResponse(BaseModel):
    order_id: str
    status: Literal["cancelled"] = "cancelled"


class PaperMatchResult(BaseModel):
    order_id: str
    status: str
    reason: str | None = None
    fill_id: str | None = None
    quote_event_id: str | None = None


class PaperMatchResponse(BaseModel):
    orders: list[PaperMatchResult]


class PaperSafetySnapshot(BaseModel):
    mode: str | None
    kill_switch: bool | None
    version: int | None
    updated_at: str | None


class PaperSafetyResponse(BaseModel):
    scope_key: str
    state: PaperSafetySnapshot | None


class PaperSafetyOperationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: int | None = Field(default=None, gt=0, lt=2**63, strict=True)
    reason: str = Field(min_length=1, max_length=256, pattern=r"\S")


class PaperSafetyUpdateRequest(PaperSafetyOperationRequest):
    action: Literal["initialize", "enable_validation", "promote", "engage_kill_switch", "release_kill_switch"]


class PaperSafetyTransitionResponse(BaseModel):
    scope_key: str
    action: str
    accepted: bool
    code: str
    message: str
    before: PaperSafetySnapshot
    after: PaperSafetySnapshot
