"""Point-in-time risk context and receipt-backed reconciliation for paper trading."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
import json
from math import isfinite
from typing import Any, Mapping, Sequence

from sqlalchemy import and_, desc, or_, select

from src.core.trading_calendar import (
    MARKET_EXCHANGE,
    MarketPhase,
    build_market_phase_context,
)
from src.repositories.paper_trading_repo import PaperTradingRepository
from src.repositories.portfolio_repo import PortfolioRepository, REVERSIBLE_EVENT_SPECS
from src.services.portfolio_service import EPS, PortfolioService
from src.storage import (
    AnalysisEvidencePackRecord,
    ConsensusDecisionRecord,
    ConsensusRunRecord,
    DatabaseManager,
    ModelOpinionRecord,
    OrderIntentRecord,
    PaperAccountLinkRecord,
    PaperFeeProfileRecord,
    PaperFillRecord,
    PaperOrderRecord,
    PaperQuoteEventRecord,
    PortfolioAccount,
    PortfolioFxRate,
    PortfolioInstrument,
    PortfolioEventReversal,
    PortfolioReconciliationSnapshot,
    PortfolioTrade,
    StockDaily,
    TradeProposalRecord,
    TradingSafetyStateRecord,
)
from src.trading.contracts import (
    PAPER_QUOTE_MAX_AGE_SECONDS,
    AccountRiskSnapshot,
    ConsensusEvidenceSnapshot,
    DailyLimitUsageSnapshot,
    FeeProfileSnapshot,
    FxRateSnapshot,
    InstrumentRiskSnapshot,
    MarketQuoteSnapshot,
    MarketSessionSnapshot,
    PaperMarketEvent,
    PositionLotSnapshot,
    PositionRiskSnapshot,
    RecentOrderSnapshot,
    RiskContext,
    TradeProposal,
)

try:
    import exchange_calendars as xcals

    _XCALS_AVAILABLE = True
except ImportError:  # pragma: no cover - optional fallback
    xcals = None
    _XCALS_AVAILABLE = False


_TZ_ASIA_UTC8 = timezone(timedelta(hours=8))
_MARKET_CURRENCY = {"cn": "CNY", "hk": "HKD"}
_TERMINAL_ORDER_STATUSES = frozenset({"filled", "cancelled", "rejected", "expired"})
_CANCELLED_LIKE_ORDER_STATUSES = frozenset({"cancelled", "expired", "rejected"})


@dataclass(frozen=True)
class DailyExecutionStats:
    """Separates submission-time limit reservations from realized EOD trade fills."""

    session_date: date
    submitted_order_count: int = 0
    reserved_cny_notional: float = 0.0
    cancelled_or_expired_order_count: int | None = 0
    filled_trade_count: int | None = 0
    filled_local_notional: float | None = 0.0


@dataclass(frozen=True)
class TradingContextBuildResult:
    """Frozen RiskContext paired with explicit data-source provenance."""

    context: RiskContext
    field_sources: dict[str, str]
    persisted_fields: tuple[str, ...]
    injected_fields: tuple[str, ...]
    derived_fields: tuple[str, ...]
    missing_fields: tuple[str, ...]
    daily_execution_stats: DailyExecutionStats


def _is_aware_datetime(value: object) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def _normalize_db_dt(value: datetime, naive_tz: tzinfo) -> datetime:
    if _is_aware_datetime(value):
        return value
    return value.replace(tzinfo=naive_tz)


def _as_finite_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if isfinite(num) else None


def _next_trading_day(market: str, open_date: date) -> date:
    if _XCALS_AVAILABLE and xcals is not None:
        exchange = MARKET_EXCHANGE.get(market)
        if exchange:
            try:
                cal = xcals.get_calendar(exchange)
                next_ts = cal.date_to_session(
                    open_date + timedelta(days=1),
                    direction="next",
                )
                return next_ts.date()
            except Exception:
                pass
    return open_date + timedelta(days=1)


def _load_json_dict(raw: str | None) -> dict[str, Any] | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


class _SessionBoundContextRepo(PaperTradingRepository):
    """Session-bound repository adapter that prevents nested sessions and excludes future fills."""

    def __init__(
        self,
        session: Any,
        db_manager: DatabaseManager,
        *,
        excluded_trade_ids: set[int],
        intraday_visible_trade_ids: set[int],
        as_of_query: datetime,
        naive_datetime_tz: tzinfo,
        baseline_excluded_trade_ids: set[int] | None = None,
        closed_session: bool = False,
        cloned_opening_recorded_at: datetime | None = None,
    ) -> None:
        super().__init__(session, db_manager)
        self._excluded_trade_ids = excluded_trade_ids
        self._intraday_visible_trade_ids = intraday_visible_trade_ids
        self._baseline_excluded_trade_ids = set(baseline_excluded_trade_ids or ())
        self.as_of_query = as_of_query
        self.naive_datetime_tz = naive_datetime_tz
        self.closed_session = closed_session
        self.cloned_opening_recorded_at = cloned_opening_recorded_at
        self.ambiguous_events = False

    def _visible(self, rows, date_field, *, intraday_visible_ids: set[int] | None = None,
                 cloned_opening: bool = False):
        result = []
        local_day = self.as_of_query.astimezone(_TZ_ASIA_UTC8).date()
        for row in rows:
            recorded = getattr(row, "created_at", None)
            if recorded is None:
                self.ambiguous_events = True
                continue
            recorded_at = _normalize_db_dt(recorded, self.naive_datetime_tz)
            if recorded_at > self.as_of_query:
                continue
            if not self.closed_session and getattr(row, date_field) == local_day:
                if intraday_visible_ids is not None and int(getattr(row, "id", -1)) in intraday_visible_ids:
                    # A proven paper fill carries its own intraday effective time.
                    result.append(row)
                    continue
                if (cloned_opening and self.cloned_opening_recorded_at is not None
                        and recorded_at <= self.cloned_opening_recorded_at):
                    result.append(row)
                    continue
                # Date-only records lack an intraday effective time.
                self.ambiguous_events = True
                continue
            result.append(row)
        return result

    def list_cash_ledger(self, account_id, as_of):
        return self._visible(super().list_cash_ledger(account_id, as_of), "event_date")

    def list_corporate_actions(self, account_id, as_of):
        return self._visible(super().list_corporate_actions(account_id, as_of), "effective_date")

    def list_opening_positions(self, *, account_id, as_of):
        return self._visible(super().list_opening_positions(account_id=account_id, as_of=as_of),
                             "effective_date", cloned_opening=True)

    def list_opening_cash(self, *, account_id, as_of):
        return self._visible(super().list_opening_cash(account_id=account_id, as_of=as_of),
                             "effective_date", cloned_opening=True)

    def list_trades(self, account_id: int, as_of: date) -> list[PortfolioTrade]:
        rows = self.list_trades_in_session(
            session=self.session,
            account_id=account_id,
            as_of=as_of,
        )
        rows = [row for row in rows if int(row.id) not in self._excluded_trade_ids]
        if self._baseline_excluded_trade_ids:
            rows = [row for row in rows if int(row.id) not in self._baseline_excluded_trade_ids]
        return self._visible(rows, "trade_date", intraday_visible_ids=self._intraday_visible_trade_ids)

    def list_reversed_event_ids(self, *, account_id, as_of):
        result = {kind: set() for kind in REVERSIBLE_EVENT_SPECS}
        rows = self.session.execute(select(PortfolioEventReversal).where(
            PortfolioEventReversal.account_id == account_id)).scalars().all()
        for row in rows:
            if row.created_at is None:
                self.ambiguous_events = True
                continue
            if _normalize_db_dt(row.created_at, self.naive_datetime_tz) > self.as_of_query:
                continue
            if row.event_type not in result:
                self.ambiguous_events = True
                continue
            result[row.event_type].add(int(row.event_id))
        return result

    def get_instrument(self, *, market: str, symbol: str) -> PortfolioInstrument | None:
        exact = self.get_instrument_in_session(
            session=self.session,
            market=market,
            symbol=symbol,
        )
        if exact is not None:
            return exact

        candidates: list[str] = []
        for candidate in PortfolioService._build_symbol_filter_values(symbol):
            if candidate not in candidates:
                candidates.append(candidate)
        norm = PortfolioService._normalize_symbol_for_position(symbol)
        if len(norm) >= 8 and norm[:2] in {"SH", "SZ", "BJ"} and norm[2:].isdigit():
            core = norm[2:]
            if core not in candidates:
                candidates.append(core)
        elif norm.startswith("HK") and norm[2:].isdigit():
            core = norm[2:]
            if core not in candidates:
                candidates.append(core)
        for candidate in candidates:
            found = self.get_instrument_in_session(
                session=self.session,
                market=market,
                symbol=candidate,
            )
            if found is not None:
                return found
        return None

    def get_latest_close_with_date(self, symbol: str, as_of: date) -> tuple[float, date] | None:
        row = (
            self.session.execute(
                select(StockDaily)
                .where(
                    and_(
                        StockDaily.code == symbol,
                        StockDaily.date <= as_of,
                    )
                )
                .order_by(desc(StockDaily.date))
                .limit(1)
            )
            .scalar_one_or_none()
        )
        if row is None or row.close is None:
            return None
        return float(row.close), row.date


class TradingContextService:
    """Assemble an immutable point-in-time RiskContext from persisted storage and live injections."""

    def __init__(
        self,
        db_manager: DatabaseManager | None = None,
        *,
        naive_datetime_tz: tzinfo = _TZ_ASIA_UTC8,
        max_quote_age_seconds: float | None = PAPER_QUOTE_MAX_AGE_SECONDS,
        max_fx_age_days: int | None = 3,
        max_evidence_age_seconds: float | None = 86400.0,
    ) -> None:
        self.db = db_manager or DatabaseManager.get_instance()
        self.repo = PortfolioRepository(self.db)
        self.naive_datetime_tz = naive_datetime_tz
        self.max_quote_age_seconds = max_quote_age_seconds
        self.max_fx_age_days = max_fx_age_days
        self.max_evidence_age_seconds = max_evidence_age_seconds

    def build_context(
        self,
        proposal: TradeProposal,
        *,
        as_of: datetime,
        session: Any = None,
        client_order_id: str | None = None,
        quote: MarketQuoteSnapshot | None = None,
        market_events: Sequence[PaperMarketEvent | MarketQuoteSnapshot] = (),
        session_limits: tuple[float, float] | Mapping[str, Any] | None = None,
        session_override: MarketSessionSnapshot | None = None,
        proposal_source: str | None = None,
        proposal_expires_at: datetime | None = None,
        fx_rate_override: FxRateSnapshot | None = None,
        max_quote_age_seconds: float | None = None,
        max_fx_age_days: int | None = None,
        max_evidence_age_seconds: float | None = None,
    ) -> RiskContext:
        return self.build_context_with_provenance(
            proposal,
            as_of=as_of,
            session=session,
            client_order_id=client_order_id,
            quote=quote,
            market_events=market_events,
            session_limits=session_limits,
            session_override=session_override,
            proposal_source=proposal_source,
            proposal_expires_at=proposal_expires_at,
            fx_rate_override=fx_rate_override,
            max_quote_age_seconds=max_quote_age_seconds,
            max_fx_age_days=max_fx_age_days,
            max_evidence_age_seconds=max_evidence_age_seconds,
        ).context

    def build_context_with_provenance(
        self,
        proposal: TradeProposal,
        *,
        as_of: datetime,
        session: Any = None,
        client_order_id: str | None = None,
        quote: MarketQuoteSnapshot | None = None,
        market_events: Sequence[PaperMarketEvent | MarketQuoteSnapshot] = (),
        session_limits: tuple[float, float] | Mapping[str, Any] | None = None,
        session_override: MarketSessionSnapshot | None = None,
        proposal_source: str | None = None,
        proposal_expires_at: datetime | None = None,
        fx_rate_override: FxRateSnapshot | None = None,
        max_quote_age_seconds: float | None = None,
        max_fx_age_days: int | None = None,
        max_evidence_age_seconds: float | None = None,
    ) -> TradingContextBuildResult:
        if not isinstance(proposal, TradeProposal):
            raise TypeError("proposal must be a TradeProposal")
        if not isinstance(as_of, datetime):
            raise TypeError("as_of must be a datetime")

        if session is not None:
            if self.db._is_sqlite_engine:
                connection = session.connection()
                if not connection.connection.driver_connection.in_transaction:
                    raise ValueError("caller must provide an active SQLite transaction")
            return self._build_in_session(
                session,
                proposal=proposal,
                as_of=as_of,
                client_order_id=client_order_id,
                quote=quote,
                market_events=market_events,
                session_limits=session_limits,
                session_override=session_override,
                proposal_source=proposal_source,
                proposal_expires_at=proposal_expires_at,
                fx_rate_override=fx_rate_override,
                max_quote_age_seconds=max_quote_age_seconds,
                max_fx_age_days=max_fx_age_days,
                max_evidence_age_seconds=max_evidence_age_seconds,
            )

        with self.db.get_session() as own_session:
            if self.db._is_sqlite_engine:
                own_session.connection().exec_driver_sql("BEGIN")
            return self._build_in_session(
                own_session,
                proposal=proposal,
                as_of=as_of,
                client_order_id=client_order_id,
                quote=quote,
                market_events=market_events,
                session_limits=session_limits,
                session_override=session_override,
                proposal_source=proposal_source,
                proposal_expires_at=proposal_expires_at,
                fx_rate_override=fx_rate_override,
                max_quote_age_seconds=max_quote_age_seconds,
                max_fx_age_days=max_fx_age_days,
                max_evidence_age_seconds=max_evidence_age_seconds,
            )

    def _build_in_session(
        self,
        session: Any,
        *,
        proposal: TradeProposal,
        as_of: datetime,
        client_order_id: str | None,
        quote: MarketQuoteSnapshot | None,
        market_events: Sequence[PaperMarketEvent | MarketQuoteSnapshot],
        session_limits: tuple[float, float] | Mapping[str, Any] | None,
        session_override: MarketSessionSnapshot | None,
        proposal_source: str | None,
        proposal_expires_at: datetime | None,
        fx_rate_override: FxRateSnapshot | None,
        max_quote_age_seconds: float | None,
        max_fx_age_days: int | None,
        max_evidence_age_seconds: float | None,
    ) -> TradingContextBuildResult:
        as_of_query = as_of if _is_aware_datetime(as_of) else as_of.replace(tzinfo=self.naive_datetime_tz)
        as_of_utc = as_of_query.astimezone(timezone.utc)
        as_of_local_date = as_of_query.astimezone(_TZ_ASIA_UTC8).date()
        expected_currency = _MARKET_CURRENCY[proposal.market]

        field_sources: dict[str, str] = {}

        # 1. Safety states
        global_mode, global_kill, acc_mode, acc_kill, safety_src = self._load_safety_states(
            session, proposal.account_id, as_of_query=as_of_query
        )
        field_sources["safety_state"] = safety_src

        # 2. Instrument metadata & explicit policy JSON
        instrument_snap, inst_src = self._load_instrument(session, proposal.market, proposal.symbol)
        instrument_row = self.repo.get_instrument_in_session(session=session, market=proposal.market, symbol=proposal.symbol)
        if instrument_row is not None and (instrument_row.updated_at is None or _normalize_db_dt(instrument_row.updated_at, self.naive_datetime_tz) > as_of_query):
            instrument_snap, inst_src = None, "historical_metadata_unavailable"
        field_sources["instrument"] = inst_src
        settlement_policy = instrument_snap.settlement_policy if instrument_snap is not None else None

        # 3. Paper fills split into hidden trades and intraday-proven trades
        excluded_trade_ids, intraday_visible_trade_ids = self._classify_paper_fill_trades(
            session, as_of_query)
        clone_timestamp = session.scalar(select(PaperAccountLinkRecord.created_at).where(
            PaperAccountLinkRecord.paper_account_id == proposal.account_id,
            PaperAccountLinkRecord.source_account_id.is_not(None),
            PaperAccountLinkRecord.snapshot_date == as_of_local_date,
        ))
        cloned_opening_at = self._recorded_at(clone_timestamp)
        context_repo = _SessionBoundContextRepo(
            session,
            self.db,
            excluded_trade_ids=excluded_trade_ids,
            intraday_visible_trade_ids=intraday_visible_trade_ids,
            as_of_query=as_of_query,
            naive_datetime_tz=self.naive_datetime_tz,
            cloned_opening_recorded_at=(
                cloned_opening_at if cloned_opening_at is not None and cloned_opening_at <= as_of_query else None
            ),
        )

        # 4. Account snapshot, reconciliation status & ledger FIFO replay
        account_snap, lots_cache, acc_src, recon_src, cash_src = self._load_account_and_replay(
            session,
            context_repo=context_repo,
            account_id=proposal.account_id,
            as_of_query=as_of_query,
            as_of_local_date=as_of_local_date,
        )
        field_sources["account"] = acc_src
        field_sources["reconciliation_status"] = recon_src
        field_sources["cash_by_currency"] = cash_src

        # 5. Fee profile (<= as_of_local_date)
        fee_snap, fee_src = self._load_fee_profile(
            session,
            account_id=proposal.account_id,
            as_of_local_date=as_of_local_date,
            as_of_query=as_of_query,
        )
        field_sources["fee_profile"] = fee_src

        # 6. FX rate to CNY (<= as_of_local_date; CNY->CNY identity fallback; HKD strictly persisted)
        fx_age = self.max_fx_age_days if max_fx_age_days is None else max_fx_age_days
        fx_snap, fx_src = self._load_fx_rate(
            session,
            expected_currency=expected_currency,
            as_of_local_date=as_of_local_date,
            as_of_query=as_of_query,
            max_fx_age_days=fx_age,
            fx_rate_override=fx_rate_override,
        )
        field_sources["fx_rate_to_cny"] = fx_src

        # Persisted snapshots are used only when no explicit test input was supplied.
        quote_age = self.max_quote_age_seconds if max_quote_age_seconds is None else max_quote_age_seconds
        persisted_quote = None
        limits_from_quote = False
        if quote is None and not market_events:
            local_cutoff = as_of_query.astimezone(_TZ_ASIA_UTC8).replace(tzinfo=None)
            row = session.execute(select(PaperQuoteEventRecord).where(
                PaperQuoteEventRecord.market == proposal.market,
                PaperQuoteEventRecord.symbol == proposal.symbol,
                PaperQuoteEventRecord.event_at <= PaperQuoteEventRecord.available_at,
                PaperQuoteEventRecord.available_at <= local_cutoff,
            ).order_by(PaperQuoteEventRecord.event_at.desc(), PaperQuoteEventRecord.id.desc()).limit(1)).scalar_one_or_none()
            if (row is not None and row.quality == 'good' and row.bid is not None and row.ask is not None
                    and row.bid > 0 and row.ask >= row.bid):
                persisted_quote = row
                quote = MarketQuoteSnapshot(market=row.market, symbol=row.symbol,
                    timestamp=_normalize_db_dt(row.event_at, self.naive_datetime_tz),
                    bid=row.bid, ask=row.ask, quality_status='good', max_age_seconds=quote_age)
                if session_limits is None and row.limit_down is not None and row.limit_up is not None:
                    session_limits = (row.limit_down, row.limit_up)
                    limits_from_quote = True

        # 7. Market session calendar and explicit or persisted price limits.
        session_snap, cal_src, limit_src = self._build_session_snapshot(
            proposal=proposal,
            as_of_query=as_of_query,
            session_limits=session_limits,
            session_override=session_override,
        )
        if limits_from_quote:
            limit_src = 'persisted'
        field_sources["session_calendar"] = cal_src
        field_sources["session_price_limits"] = limit_src

        # 8. Market quote from injected snapshot or PaperMarketEvent stream (<= as_of_query)
        quote_snap, quote_src = self._resolve_quote(
            proposal=proposal,
            as_of_query=as_of_query,
            quote=quote,
            market_events=market_events,
            max_quote_age_seconds=quote_age,
        )
        if persisted_quote is not None:
            quote_src = 'persisted'
        field_sources["quote"] = quote_src

        # 9. Proposal record + Evidence Pack + Consensus run/opinions/decision (<= as_of_utc)
        ev_age = self.max_evidence_age_seconds if max_evidence_age_seconds is None else max_evidence_age_seconds
        (
            proposal_status,
            consensus_evidence_snap,
            prop_src,
            consensus_src,
        ) = self._load_proposal_and_consensus_evidence(
            session,
            proposal=proposal,
            as_of_query=as_of_query,
            as_of_utc=as_of_utc,
            proposal_source=proposal_source,
            proposal_expires_at=proposal_expires_at,
            max_evidence_age_seconds=ev_age,
        )
        field_sources["proposal_record"] = prop_src
        field_sources["consensus_evidence"] = consensus_src

        # 10. Order intents, daily limits, cooldown, duplicates, pending sells & EOD trade stats
        (
            position_snap,
            daily_usage_snap,
            recent_orders,
            existing_proposal_ids,
            existing_client_order_ids,
            eod_stats,
            pos_src,
            order_src,
        ) = self._load_orders_and_position(
            session,
            proposal=proposal,
            as_of_query=as_of_query,
            as_of_local_date=as_of_local_date,
            settlement_policy=settlement_policy,
            lots_cache=lots_cache,
            account_exists=account_snap is not None,
            excluded_trade_ids=excluded_trade_ids,
            intraday_visible_trade_ids=intraday_visible_trade_ids,
        )
        field_sources["position"] = pos_src
        field_sources["daily_usage"] = order_src
        field_sources["recent_orders"] = order_src if recent_orders is not None else "missing"
        field_sources["duplicate_guards"] = "persisted"

        context = RiskContext(
            as_of=as_of,
            global_safety_state=global_mode,
            global_kill_switch=global_kill,
            account_safety_state=acc_mode,
            account_kill_switch=acc_kill,
            account=account_snap,
            instrument=instrument_snap,
            session=session_snap,
            quote=quote_snap,
            fx_rate_to_cny=fx_snap,
            fee_profile=fee_snap,
            consensus_evidence=consensus_evidence_snap,
            position=position_snap,
            daily_usage=daily_usage_snap,
            recent_orders=recent_orders,
            existing_proposal_ids=existing_proposal_ids,
            existing_client_order_ids=existing_client_order_ids,
            client_order_id=client_order_id,
            proposal_status=proposal_status,
        )

        return TradingContextBuildResult(
            context=context,
            field_sources=field_sources,
            persisted_fields=tuple(sorted(k for k, v in field_sources.items() if v == "persisted")),
            injected_fields=tuple(sorted(k for k, v in field_sources.items() if v == "injected")),
            derived_fields=tuple(sorted(k for k, v in field_sources.items() if v in {"derived_calendar", "identity"})),
            missing_fields=tuple(sorted(k for k, v in field_sources.items() if v == "missing")),
            daily_execution_stats=eod_stats,
        )

    def _load_safety_states(
        self,
        session: Any,
        account_id: int,
        *, as_of_query: datetime,
    ) -> tuple[str | None, bool | None, str | None, bool | None, str]:
        global_row = (
            session.execute(
                select(TradingSafetyStateRecord)
                .where(TradingSafetyStateRecord.scope_key == "global")
                .limit(1)
            )
            .scalar_one_or_none()
        )
        account_row = (
            session.execute(
                select(TradingSafetyStateRecord)
                .where(TradingSafetyStateRecord.scope_key == f"account:{account_id}")
                .limit(1)
            )
            .scalar_one_or_none()
        )
        if global_row is not None and (global_row.updated_at is None or _normalize_db_dt(global_row.updated_at, self.naive_datetime_tz) > as_of_query):
            global_row = None
        if account_row is not None and (account_row.updated_at is None or _normalize_db_dt(account_row.updated_at, self.naive_datetime_tz) > as_of_query):
            account_row = None
        g_mode = global_row.mode if global_row is not None else None
        g_kill = bool(global_row.kill_switch) if global_row is not None else None
        a_mode = account_row.mode if account_row is not None else None
        a_kill = bool(account_row.kill_switch) if account_row is not None else None
        src = "persisted" if (global_row is not None and account_row is not None) else "missing"
        return g_mode, g_kill, a_mode, a_kill, src

    def _load_instrument(
        self,
        session: Any,
        market: str,
        symbol: str,
    ) -> tuple[InstrumentRiskSnapshot | None, str]:
        row = self.repo.get_instrument_in_session(
            session=session,
            market=market,
            symbol=symbol,
        )
        if row is None:
            return None, "missing"

        meta = _load_json_dict(row.metadata_json)
        if meta is None:
            whitelisted = None
            settlement_policy = None
            odd_lot_sell_policy = None
        else:
            raw_wl = meta.get("whitelisted")
            whitelisted = raw_wl if isinstance(raw_wl, bool) else None
            raw_sp = meta.get("settlement_policy")
            settlement_policy = raw_sp.strip() if isinstance(raw_sp, str) and raw_sp.strip() else None
            raw_ol = meta.get("odd_lot_sell_policy")
            odd_lot_sell_policy = raw_ol.strip() if isinstance(raw_ol, str) and raw_ol.strip() else None

        snap = InstrumentRiskSnapshot(
            market=row.market,
            symbol=row.symbol,
            asset_type=row.asset_type,
            currency=row.currency,
            whitelisted=whitelisted,
            lot_size=row.lot_size,
            settlement_policy=settlement_policy,
            odd_lot_sell_policy=odd_lot_sell_policy,
        )
        return snap, "persisted"

    def _classify_paper_fill_trades(
        self, session: Any, as_of_query: datetime
    ) -> tuple[set[int], set[int]]:
        """Split paper-fill ledger trades into hidden and intraday-proven sets.

        A paper fill binds to its ledger trade by ``ledger_trade_id`` and by the
        ``paper:{fill_id}`` trade UID. Only a fill whose effective time and record
        time are both at or before ``as_of`` proves an intraday execution, so its
        trade may be replayed on its own trading day. A fill that is not yet
        effective or not yet recorded keeps its trade hidden. A legacy fill without
        an effective time, an orphan fill without a ledger trade, and a fill whose
        trade UID does not match keep the date-only rule instead.
        """
        fills = session.execute(select(PaperFillRecord)).scalars().all()
        if not fills:
            return set(), set()
        trade_ids = {int(fill.ledger_trade_id) for fill in fills if fill.ledger_trade_id is not None}
        trades = {
            int(trade.id): trade
            for trade in session.execute(
                select(PortfolioTrade).where(PortfolioTrade.id.in_(trade_ids))
            ).scalars().all()
        }
        excluded: set[int] = set()
        intraday_visible: set[int] = set()
        for fill in fills:
            if fill.ledger_trade_id is None:
                continue
            trade = trades.get(int(fill.ledger_trade_id))
            if trade is None:
                continue  # orphan evidence: no ledger row to show or to hide
            if fill.created_at is None:
                continue  # unknown record time: never intraday-proven
            if _normalize_db_dt(fill.created_at, self.naive_datetime_tz) > as_of_query:
                excluded.add(int(trade.id))  # recorded after the point in time
                continue
            if trade.trade_uid != f'paper:{fill.fill_id}':
                continue  # mismatched evidence: keep the date-only rule
            if fill.effective_at is None:
                continue  # legacy row: effective time unknown, never intraday-proven
            if _normalize_db_dt(fill.effective_at, self.naive_datetime_tz) > as_of_query:
                excluded.add(int(trade.id))  # not effective yet
                continue
            if trade.created_at is None or _normalize_db_dt(
                    trade.created_at, self.naive_datetime_tz) > as_of_query:
                excluded.add(int(trade.id))
                continue
            intraday_visible.add(int(trade.id))
        return excluded, intraday_visible

    def _load_reconciliation_status(
        self,
        session: Any,
        *,
        account_id: int,
        as_of_query: datetime,
        as_of_local_date: date,
    ) -> tuple[str, str]:
        def _latest_for(target_account_id: int) -> PortfolioReconciliationSnapshot | None:
            rows = (
                session.execute(
                    select(PortfolioReconciliationSnapshot)
                    .where(PortfolioReconciliationSnapshot.account_id == target_account_id)
                    .order_by(
                        desc(PortfolioReconciliationSnapshot.as_of),
                        desc(PortfolioReconciliationSnapshot.id),
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                observed_at = _normalize_db_dt(row.as_of, self.naive_datetime_tz)
                if (observed_at <= as_of_query and observed_at.astimezone(_TZ_ASIA_UTC8).date() == as_of_local_date
                    and row.created_at is not None and _normalize_db_dt(row.created_at, self.naive_datetime_tz) <= as_of_query):
                    return row
            return None

        direct = _latest_for(account_id)
        if direct is not None:
            return direct.status, "persisted"

        link = (
            session.execute(
                select(PaperAccountLinkRecord)
                .where(PaperAccountLinkRecord.paper_account_id == account_id)
                .limit(1)
            )
            .scalar_one_or_none()
        )
        if link is not None and link.source_account_id is not None and link.snapshot_date == as_of_local_date:
            inherited = _latest_for(int(link.source_account_id))
            if inherited is not None:
                return inherited.status, "persisted"

        return "missing", "missing"

    def _load_account_and_replay(
        self,
        session: Any,
        *,
        context_repo: _SessionBoundContextRepo,
        account_id: int,
        as_of_query: datetime,
        as_of_local_date: date,
    ) -> tuple[AccountRiskSnapshot | None, list[dict[str, Any]], str, str, str]:
        account_row = self.repo.get_account_in_session(
            session=session,
            account_id=account_id,
            include_inactive=True,
        )
        if account_row is None:
            return None, [], "missing", "missing", "missing"

        recon_status, recon_src = self._load_reconciliation_status(
            session,
            account_id=account_id,
            as_of_query=as_of_query,
            as_of_local_date=as_of_local_date,
        )

        replay = PortfolioService(context_repo)._replay_account(
            account=account_row,
            as_of_date=as_of_local_date,
            cost_method="fifo",
            include_realtime=False,
            unvalued=False,
        )
        if recon_status in ("matched", "warning"):
            direct_rows = session.execute(
                select(PortfolioReconciliationSnapshot)
                .where(PortfolioReconciliationSnapshot.account_id == account_id)
                .order_by(desc(PortfolioReconciliationSnapshot.as_of), desc(PortfolioReconciliationSnapshot.id))
            ).scalars().all()
            current = next((row for row in direct_rows
                if _normalize_db_dt(row.as_of, self.naive_datetime_tz) <= as_of_query
                and _normalize_db_dt(row.as_of, self.naive_datetime_tz).astimezone(_TZ_ASIA_UTC8).date() == as_of_local_date
                and row.created_at is not None and _normalize_db_dt(row.created_at, self.naive_datetime_tz) <= as_of_query), None)
            ok, reason = self._verify_reconciliation_baseline(
                session=session,
                context_repo=context_repo,
                account_row=account_row,
                account_id=account_id,
                current=current,
                as_of_query=as_of_query,
                as_of_local_date=as_of_local_date,
            )
            if not ok:
                recon_status, recon_src = "blocking", reason

        if context_repo.ambiguous_events:
            recon_status, recon_src = "blocking", "ambiguous_event_time"

        cash_items = tuple(
            sorted(
                (str(ccy).strip().upper(), float(amount))
                for ccy, amount in replay["cash_by_currency"].items()
            )
        )
        snap = AccountRiskSnapshot(
            account_id=int(account_row.id),
            broker=account_row.broker or "",
            is_active=bool(account_row.is_active),
            cash_by_currency=cash_items,
            reconciliation_status=recon_status,
        )
        return snap, list(replay.get("lots_cache", [])), "persisted", recon_src, "persisted"

    def _verify_reconciliation_baseline(
        self,
        session: Any,
        *,
        context_repo: _SessionBoundContextRepo,
        account_row: Any,
        account_id: int,
        current: PortfolioReconciliationSnapshot | None,
        as_of_query: datetime,
        as_of_local_date: date,
    ) -> tuple[bool, str]:
        """Prove that the stored same-day baseline still explains the current ledger.

        The reconciliation baseline is the ledger state observed at the snapshot's own
        as-of point. A same-day paper fill that happens afterwards is an explained
        increment: the baseline still holds when every difference between it and the
        current ledger is caused by an immutable, effective and posted fill receipt of
        this paper account. Any other difference keeps the account blocked, and the
        stored evidence is never rewritten.
        """
        from src.services.paper_account_service import PaperAccountService

        if current is None:
            return False, "invalid_or_stale"
        try:
            checked = json.loads(current.calculated_snapshot_json)
        except (TypeError, ValueError):
            return False, "invalid_or_stale"
        if not isinstance(checked, dict):
            return False, "invalid_or_stale"
        if checked.get("as_of") != as_of_local_date.isoformat():
            return False, "invalid_or_stale"

        reversed_trade_ids, reversal_time_unknown = self._reversed_trade_ids(
            session, account_id=account_id, as_of_query=as_of_query,
        )
        if reversal_time_unknown:
            return False, "ambiguous_event_time"
        if reversed_trade_ids and self._same_day_trade_ids(
            session,
            account_id=account_id,
            trade_ids=reversed_trade_ids,
            as_of_local_date=as_of_local_date,
        ):
            return False, "reversed_after_baseline"

        baseline_recorded_at = _normalize_db_dt(current.created_at, self.naive_datetime_tz)
        proven = self._proven_fill_trade_ids(
            session, account_id=account_id, as_of_query=as_of_query,
            as_of_local_date=as_of_local_date,
        )
        # A trade recorded after the baseline snapshot was written cannot be part of
        # that baseline, so it is the increment the baseline does not explain yet.
        baseline_excluded: set[int] = set()
        for trade_id, fill in proven.items():
            recorded_at = self._trade_recorded_at(session, int(trade_id))
            if recorded_at is not None and recorded_at > baseline_recorded_at:
                baseline_excluded.add(int(trade_id))

        if baseline_excluded:
            baseline_repo = _SessionBoundContextRepo(
                session,
                self.db,
                excluded_trade_ids=context_repo._excluded_trade_ids,
                intraday_visible_trade_ids=context_repo._intraday_visible_trade_ids,
                as_of_query=as_of_query,
                naive_datetime_tz=self.naive_datetime_tz,
                baseline_excluded_trade_ids=baseline_excluded,
                cloned_opening_recorded_at=context_repo.cloned_opening_recorded_at,
            )
        else:
            baseline_repo = context_repo

        try:
            snapshot = PortfolioService(baseline_repo)._replay_account(
                account=account_row, as_of_date=as_of_local_date,
                cost_method="avg", include_realtime=False, unvalued=True,
            )
            PaperAccountService._verify_reconciled(snapshot, checked)
        except (ValueError, TypeError, KeyError, OverflowError):
            return False, "invalid_or_stale"
        return True, "persisted"

    def _trade_recorded_at(self, session: Any, trade_id: int) -> datetime | None:
        row = session.get(PortfolioTrade, trade_id)
        if row is None or row.created_at is None:
            return None
        return _normalize_db_dt(row.created_at, self.naive_datetime_tz)

    def _proven_fill_trade_ids(
        self,
        session: Any,
        *,
        account_id: int,
        as_of_query: datetime,
        as_of_local_date: date | None,
    ) -> dict[int, PaperFillRecord]:
        """Map trade ids to the immutable fill receipt that proves them.

        A paper fill proves its ledger trade only when the receipt binds the trade by
        id and by UID, both belong to this paper account, the receipt is effective and
        posted, its amounts match the trade, and the owning order is a filled order of
        the same account. Everything else stays unexplained.
        """
        fills = session.execute(select(PaperFillRecord)).scalars().all()
        if not fills:
            return {}
        trade_ids = {int(fill.ledger_trade_id) for fill in fills if fill.ledger_trade_id is not None}
        if not trade_ids:
            return {}
        trades = {
            int(trade.id): trade
            for trade in session.execute(
                select(PortfolioTrade).where(PortfolioTrade.id.in_(trade_ids))
            ).scalars().all()
        }
        proven: dict[int, PaperFillRecord] = {}
        for fill in fills:
            if fill.ledger_trade_id is None:
                continue
            trade = trades.get(int(fill.ledger_trade_id))
            if trade is None or int(trade.account_id) != int(account_id):
                continue
            if trade.trade_uid != f'paper:{fill.fill_id}':
                continue
            if fill.created_at is None or _normalize_db_dt(
                    fill.created_at, self.naive_datetime_tz) > as_of_query:
                continue
            if fill.effective_at is None or _normalize_db_dt(
                    fill.effective_at, self.naive_datetime_tz) > as_of_query:
                continue
            if trade.created_at is None or _normalize_db_dt(
                    trade.created_at, self.naive_datetime_tz) > as_of_query:
                continue
            if not self._fill_matches_trade(fill, trade):
                continue
            if (trade.trade_date is None
                    or trade.trade_date != _normalize_db_dt(
                        fill.effective_at, self.naive_datetime_tz,
                    ).astimezone(_TZ_ASIA_UTC8).date()
                    or (as_of_local_date is not None and trade.trade_date != as_of_local_date)):
                continue
            frozen = self._fill_order_evidence(
                session, fill=fill, account_id=account_id, as_of_query=as_of_query,
            )
            if frozen is None:
                continue
            if not self._trade_matches_frozen_proposal(trade, frozen):
                continue
            proven[int(trade.id)] = fill
        return proven

    def reconcile_paper_ledger(self, *, account_id: int, as_of: datetime, closed_session: bool) -> str:
        """Advance a trusted paper baseline using only receipt-proven ledger trades."""
        from src.services.paper_account_service import PaperAccountService

        if not _is_aware_datetime(as_of):
            raise ValueError("timezone-aware paper reconciliation time required")
        as_of_utc = as_of.astimezone(timezone.utc)
        cutoff = as_of_utc.astimezone(_TZ_ASIA_UTC8).replace(tzinfo=None)
        with self.repo.portfolio_write_session() as session:
            account = session.get(PortfolioAccount, account_id)
            if account is None or account.broker != "paper" or not account.is_active:
                raise ValueError("active paper account required")
            if closed_session:
                scopes = ("global", f"account:{account_id}")
                states = list(session.scalars(select(TradingSafetyStateRecord).where(
                    TradingSafetyStateRecord.scope_key.in_(scopes),
                    TradingSafetyStateRecord.mode.in_(("PAPER_VALIDATION", "PAPER_ELIGIBLE")),
                    TradingSafetyStateRecord.kill_switch.is_(False),
                    TradingSafetyStateRecord.updated_at <= cutoff,
                )))
                if len(states) != len(scopes):
                    return "validation_not_enabled"
            baseline = session.scalar(select(PortfolioReconciliationSnapshot).where(
                PortfolioReconciliationSnapshot.account_id == account_id,
                PortfolioReconciliationSnapshot.as_of <= cutoff,
                PortfolioReconciliationSnapshot.created_at <= cutoff,
            ).order_by(desc(PortfolioReconciliationSnapshot.as_of),
                       desc(PortfolioReconciliationSnapshot.id)).limit(1))
            if baseline is None or baseline.status not in ("matched", "warning"):
                return "missing_or_blocking_baseline"
            if not closed_session and baseline.as_of.date() == cutoff.date():
                return baseline.status
            checked = _load_json_dict(baseline.calculated_snapshot_json)
            if checked is None or checked.get("as_of") != baseline.as_of.date().isoformat():
                return "invalid_baseline"

            for kind, (model, date_field) in REVERSIBLE_EVENT_SPECS.items():
                if kind == "trade":
                    continue
                event_date = getattr(model, date_field)
                changed = session.scalar(select(model.id).where(
                    model.account_id == account_id, event_date <= cutoff.date(),
                    or_(model.created_at.is_(None), and_(model.created_at <= cutoff, or_(
                        model.created_at > baseline.created_at, event_date > baseline.as_of.date(),
                    ))),
                ).limit(1))
                if changed is not None:
                    return "unexplained_ledger_events"
            reversal = session.scalar(select(PortfolioEventReversal.id).where(
                PortfolioEventReversal.account_id == account_id,
                PortfolioEventReversal.created_at > baseline.created_at,
                PortfolioEventReversal.created_at <= cutoff,
            ).limit(1))
            if reversal is not None:
                return "unexplained_ledger_events"

            increments = set(session.scalars(select(PortfolioTrade.id).where(
                PortfolioTrade.account_id == account_id, PortfolioTrade.trade_date <= cutoff.date(),
                or_(PortfolioTrade.created_at.is_(None), and_(PortfolioTrade.created_at <= cutoff, or_(
                    PortfolioTrade.created_at > baseline.created_at,
                    PortfolioTrade.trade_date > baseline.as_of.date(),
                ))),
            )))
            proven = self._proven_fill_trade_ids(
                session, account_id=account_id, as_of_query=as_of_utc, as_of_local_date=None,
            )
            if not increments.issubset(proven):
                return "unexplained_ledger_trades"
            repository_options = dict(
                excluded_trade_ids=set(), intraday_visible_trade_ids=set(proven),
                as_of_query=as_of_utc, naive_datetime_tz=self.naive_datetime_tz,
                closed_session=closed_session,
            )
            prior_repo = _SessionBoundContextRepo(
                session, self.db, baseline_excluded_trade_ids=increments, **repository_options,
            )
            current_repo = _SessionBoundContextRepo(session, self.db, **repository_options)
            replay_options = dict(
                account=account, as_of_date=cutoff.date(), cost_method="avg",
                include_realtime=False, unvalued=True,
            )
            try:
                prior = PortfolioService(prior_repo)._replay_account(**replay_options)
                PaperAccountService._verify_reconciled(prior, checked)
                current = PortfolioService(current_repo)._replay_account(**replay_options)
            except (ValueError, TypeError, KeyError, OverflowError):
                return "ledger_does_not_match_baseline"
            if prior_repo.ambiguous_events or current_repo.ambiguous_events:
                return "ambiguous_event_time"

            session.add(PortfolioReconciliationSnapshot(
                account_id=account_id, as_of=cutoff, created_at=cutoff, status=baseline.status,
                broker_snapshot_json=json.dumps({
                    "source": "paper_ledger", "baseline_id": baseline.id,
                    "verified_trade_ids": sorted(increments), "closed_session": closed_session,
                }),
                calculated_snapshot_json=json.dumps({"as_of": cutoff.date().isoformat(), **current},
                                                   sort_keys=True, allow_nan=False),
                differences_json=baseline.differences_json,
            ))
            return baseline.status

    @staticmethod
    def _fill_matches_trade(fill: PaperFillRecord, trade: PortfolioTrade) -> bool:
        pairs = (
            (fill.quantity, trade.quantity),
            (fill.price, trade.price),
            (fill.fees, trade.fee if trade.fee is not None else 0.0),
            (fill.taxes, trade.tax if trade.tax is not None else 0.0),
        )
        for left, right in pairs:
            amount = _as_finite_float(left)
            expected = _as_finite_float(right)
            if amount is None or expected is None or abs(amount - expected) > 1e-9:
                return False
        if str(trade.side or "").strip().lower() not in ("buy", "sell"):
            return False
        if not str(trade.currency or "").strip():
            return False
        return True

    def _fill_order_evidence(
        self,
        session: Any,
        *,
        fill: PaperFillRecord,
        account_id: int,
        as_of_query: datetime,
    ) -> dict[str, Any] | None:
        """The frozen proposal that authorised the fill, or None when it cannot be proven.

        The owning order, its intent and the proposal must all exist, belong to this
        paper account, be recorded no later than the queried point in time and be
        ordered proposal -> intent -> order -> fill inside the order validity. The
        intent and the proposal must carry the same frozen trade fields, so that a
        receipt cannot be authorised by a different or by a later proposal.
        """
        order = session.execute(
            select(PaperOrderRecord).where(PaperOrderRecord.order_id == fill.order_id)
        ).scalar_one_or_none()
        if order is None or str(order.status or "").strip().lower() != "filled":
            return None
        intent = session.execute(
            select(OrderIntentRecord).where(OrderIntentRecord.intent_id == order.intent_id)
        ).scalar_one_or_none()
        if intent is None:
            return None
        proposal_row = session.execute(
            select(TradeProposalRecord).where(
                TradeProposalRecord.proposal_id == intent.proposal_id
            )
        ).scalar_one_or_none()
        if proposal_row is None or int(proposal_row.account_id) != int(account_id):
            return None
        proposal_created = self._recorded_at(proposal_row.created_at)
        intent_created = self._recorded_at(intent.created_at)
        order_created = self._recorded_at(order.created_at)
        submitted_at = self._recorded_at(order.submitted_at)
        expires_at = self._recorded_at(order.expires_at)
        effective_at = self._recorded_at(fill.effective_at)
        if None in (proposal_created, intent_created, order_created,
                    submitted_at, expires_at, effective_at):
            return None
        if proposal_created > as_of_query or intent_created > as_of_query:
            return None
        if order_created > as_of_query or submitted_at > as_of_query:
            return None
        if effective_at > as_of_query:
            return None
        if proposal_created > intent_created or intent_created > submitted_at:
            return None
        if submitted_at > effective_at or effective_at > expires_at:
            return None
        frozen = self._frozen_trade_fields(proposal_row.payload_json)
        if frozen is None:
            return None
        if self._frozen_trade_fields(intent.payload_json) != frozen:
            return None
        return frozen

    def _recorded_at(self, value: Any) -> datetime | None:
        """The record time of a stored row, in the configured timezone."""
        if value is None:
            return None
        return _normalize_db_dt(value, self.naive_datetime_tz)

    @staticmethod
    def _frozen_trade_fields(payload_json: str | None) -> dict[str, Any] | None:
        """The trade fields frozen in a persisted proposal or intent payload."""
        parsed = _load_json_dict(payload_json)
        if parsed is None:
            return None
        symbol = str(parsed.get("symbol") or "").strip()
        market = str(parsed.get("market") or "").strip().lower()
        side = str(parsed.get("side") or "").strip().lower()
        quantity = _as_finite_float(parsed.get("quantity"))
        if not symbol or side not in ("buy", "sell"):
            return None
        if quantity is None or quantity <= 0:
            return None
        return {"symbol": symbol, "market": market, "side": side, "quantity": quantity}

    @staticmethod
    def _trade_matches_frozen_proposal(trade: PortfolioTrade, frozen: dict[str, Any]) -> bool:
        """The ledger trade must agree with the frozen proposal and the currency contract."""
        if str(trade.symbol or "").strip() != frozen["symbol"]:
            return False
        if str(trade.market or "").strip().lower() != frozen["market"]:
            return False
        if str(trade.side or "").strip().lower() != frozen["side"]:
            return False
        quantity = _as_finite_float(trade.quantity)
        if quantity is None or abs(quantity - frozen["quantity"]) > 1e-9:
            return False
        expected_currency = _MARKET_CURRENCY.get(frozen["market"])
        if expected_currency is None:
            return False
        if str(trade.currency or "").strip().upper() != expected_currency:
            return False
        return True

    def _reversed_trade_ids(
        self,
        session: Any,
        *,
        account_id: int,
        as_of_query: datetime,
    ) -> tuple[set[int], bool]:
        rows = session.execute(
            select(PortfolioEventReversal).where(
                PortfolioEventReversal.account_id == account_id,
                PortfolioEventReversal.event_type == "trade",
            )
        ).scalars().all()
        trade_ids: set[int] = set()
        time_unknown = False
        for row in rows:
            if row.created_at is None:
                time_unknown = True
                continue
            if _normalize_db_dt(row.created_at, self.naive_datetime_tz) > as_of_query:
                continue
            trade_ids.add(int(row.event_id))
        return trade_ids, time_unknown

    def _same_day_trade_ids(
        self,
        session: Any,
        *,
        account_id: int,
        trade_ids: set[int],
        as_of_local_date: date,
    ) -> set[int]:
        if not trade_ids:
            return set()
        rows = session.execute(
            select(PortfolioTrade).where(
                PortfolioTrade.account_id == account_id,
                PortfolioTrade.id.in_(trade_ids),
            )
        ).scalars().all()
        return {int(row.id) for row in rows if row.trade_date == as_of_local_date}

    def _load_fee_profile(
        self,
        session: Any,
        *,
        account_id: int,
        as_of_local_date: date,
        as_of_query: datetime,
    ) -> tuple[FeeProfileSnapshot | None, str]:
        row = (
            session.execute(
                select(PaperFeeProfileRecord)
                .where(
                    and_(
                        PaperFeeProfileRecord.account_id == account_id,
                        PaperFeeProfileRecord.effective_date <= as_of_local_date,
                        PaperFeeProfileRecord.active.is_(True),
                    )
                )
                .order_by(
                    desc(PaperFeeProfileRecord.effective_date),
                    desc(PaperFeeProfileRecord.id),
                )
                .limit(1)
            )
            .scalar_one_or_none()
        )
        if row is None:
            row = (
                session.execute(
                    select(PaperFeeProfileRecord)
                    .where(
                        and_(
                            PaperFeeProfileRecord.account_id == account_id,
                            PaperFeeProfileRecord.effective_date <= as_of_local_date,
                        )
                    )
                    .order_by(
                        desc(PaperFeeProfileRecord.effective_date),
                        desc(PaperFeeProfileRecord.id),
                    )
                    .limit(1)
                )
                .scalar_one_or_none()
            )
        if row is None:
            return None, "missing"

        if row.created_at is None or row.updated_at is None or any(
            _normalize_db_dt(value, self.naive_datetime_tz) > as_of_query
            for value in (row.created_at, row.updated_at)
        ):
            return None, "historical_fee_unavailable"
        policy = _load_json_dict(row.policy_json)
        if policy is None:
            return None, "missing"

        currency = policy.get("currency")
        if not isinstance(currency, str) or not currency.strip():
            return None, "missing"

        required_numeric_fields = (
            "commission_rate",
            "min_commission",
            "transfer_fee_rate",
            "levy_rate",
            "stamp_duty_buy_rate",
            "stamp_duty_sell_rate",
            "fixed_fee",
        )
        rates: dict[str, float] = {}
        for field_name in required_numeric_fields:
            parsed = _as_finite_float(policy.get(field_name))
            if parsed is None:
                return None, "missing"
            rates[field_name] = parsed

        snap = FeeProfileSnapshot(
            version_hash=row.version_hash,
            account_id=int(row.account_id),
            currency=currency.strip().upper(),
            effective_date=row.effective_date,
            active=bool(row.active),
            commission_rate=rates["commission_rate"],
            min_commission=rates["min_commission"],
            transfer_fee_rate=rates["transfer_fee_rate"],
            levy_rate=rates["levy_rate"],
            stamp_duty_buy_rate=rates["stamp_duty_buy_rate"],
            stamp_duty_sell_rate=rates["stamp_duty_sell_rate"],
            fixed_fee=rates["fixed_fee"],
        )
        return snap, "persisted"

    def _load_fx_rate(
        self,
        session: Any,
        *,
        expected_currency: str,
        as_of_local_date: date,
        as_of_query: datetime,
        max_fx_age_days: int | None,
        fx_rate_override: FxRateSnapshot | None,
    ) -> tuple[FxRateSnapshot | None, str]:
        if fx_rate_override is not None:
            return fx_rate_override, "injected"

        row = (
            session.execute(
                select(PortfolioFxRate)
                .where(
                    and_(
                        PortfolioFxRate.from_currency == expected_currency,
                        PortfolioFxRate.to_currency == "CNY",
                        PortfolioFxRate.rate_date <= as_of_local_date,
                    )
                )
                .order_by(desc(PortfolioFxRate.rate_date), desc(PortfolioFxRate.id))
                .limit(1)
            )
            .scalar_one_or_none()
        )
        if row is not None:
            if row.updated_at is None or _normalize_db_dt(row.updated_at, self.naive_datetime_tz) > as_of_query:
                return None, "historical_fx_unavailable"
            snap = FxRateSnapshot(
                from_currency=row.from_currency,
                to_currency=row.to_currency,
                rate=float(row.rate),
                rate_date=row.rate_date,
                is_stale=bool(row.is_stale),
                max_age_days=max_fx_age_days,
            )
            return snap, "persisted"

        if expected_currency == "CNY":
            snap = FxRateSnapshot(
                from_currency="CNY",
                to_currency="CNY",
                rate=1.0,
                rate_date=as_of_local_date,
                is_stale=False,
                max_age_days=max_fx_age_days,
            )
            return snap, "identity"

        return None, "missing"

    def _build_session_snapshot(
        self,
        *,
        proposal: TradeProposal,
        as_of_query: datetime,
        session_limits: tuple[float, float] | Mapping[str, Any] | None,
        session_override: MarketSessionSnapshot | None,
    ) -> tuple[MarketSessionSnapshot, str, str]:
        if session_override is not None:
            return session_override, "injected", "injected"

        phase_ctx = build_market_phase_context(
            market=proposal.market,
            current_time=as_of_query,
        )
        has_cal_issue = (
            phase_ctx.phase == MarketPhase.UNKNOWN
            or "calendar_unavailable" in phase_ctx.warnings
            or "calendar_error" in phase_ctx.warnings
            or "unknown_market" in phase_ctx.warnings
        )
        if has_cal_issue:
            is_trading_day: bool | None = None
            is_open: bool | None = None
            phase_str = "unknown"
            cal_src = "missing"
        elif phase_ctx.phase == MarketPhase.INTRADAY:
            is_trading_day = True
            is_open = True
            phase_str = "intraday"
            cal_src = "derived_calendar"
        elif phase_ctx.phase == MarketPhase.CLOSING_AUCTION:
            is_trading_day = True
            is_open = False
            phase_str = "closed"
            cal_src = "derived_calendar"
        else:
            is_trading_day = phase_ctx.is_trading_day
            is_open = False
            phase_str = phase_ctx.phase.value
            cal_src = "derived_calendar"

        limit_up_price: float | None = None
        limit_down_price: float | None = None
        price_limit_enabled = proposal.market == "cn"
        limit_src = "derived_calendar" if not price_limit_enabled else "missing"

        if session_limits is not None:
            if isinstance(session_limits, Mapping):
                if isinstance(session_limits.get("price_limit_enabled"), bool):
                    price_limit_enabled = session_limits["price_limit_enabled"]
                else:
                    price_limit_enabled = True
                limit_down_price = _as_finite_float(session_limits.get("limit_down_price"))
                limit_up_price = _as_finite_float(session_limits.get("limit_up_price"))
            elif isinstance(session_limits, (tuple, list)) and len(session_limits) == 2:
                price_limit_enabled = True
                limit_down_price = _as_finite_float(session_limits[0])
                limit_up_price = _as_finite_float(session_limits[1])
            limit_src = "injected"

        snap = MarketSessionSnapshot(
            market=proposal.market,
            session_date=phase_ctx.session_date,
            is_trading_day=is_trading_day,
            is_open=is_open,
            phase=phase_str,
            price_limit_enabled=price_limit_enabled,
            limit_up_price=limit_up_price,
            limit_down_price=limit_down_price,
        )
        return snap, cal_src, limit_src

    def _resolve_quote(
        self,
        *,
        proposal: TradeProposal,
        as_of_query: datetime,
        quote: MarketQuoteSnapshot | None,
        market_events: Sequence[PaperMarketEvent | MarketQuoteSnapshot],
        max_quote_age_seconds: float | None,
    ) -> tuple[MarketQuoteSnapshot | None, str]:
        if quote is not None:
            return quote, "injected"

        candidates: list[MarketQuoteSnapshot] = []
        for item in market_events:
            if isinstance(item, MarketQuoteSnapshot):
                if (
                    item.market == proposal.market
                    and item.symbol == proposal.symbol
                    and _is_aware_datetime(item.timestamp)
                    and item.timestamp <= as_of_query
                ):
                    candidates.append(item)
            elif isinstance(item, PaperMarketEvent):
                if (
                    item.market == proposal.market
                    and item.symbol == proposal.symbol
                    and _is_aware_datetime(item.timestamp)
                    and item.timestamp <= as_of_query
                ):
                    candidates.append(
                        MarketQuoteSnapshot(
                            market=item.market,
                            symbol=item.symbol,
                            timestamp=item.timestamp,
                            bid=item.bid,
                            ask=item.ask,
                            quality_status="good",
                            is_stale=False,
                            is_fallback=False,
                            has_conflict=False,
                            is_limit_locked=False,
                            max_age_seconds=max_quote_age_seconds,
                        )
                    )

        if not candidates:
            return None, "missing"

        latest = max(candidates, key=lambda q: q.timestamp)
        return latest, "injected"

    def _load_proposal_and_consensus_evidence(
        self,
        session: Any,
        *,
        proposal: TradeProposal,
        as_of_query: datetime,
        as_of_utc: datetime,
        proposal_source: str | None,
        proposal_expires_at: datetime | None,
        max_evidence_age_seconds: float | None,
    ) -> tuple[str | None, ConsensusEvidenceSnapshot | None, str, str]:
        prop_row = (
            session.execute(
                select(TradeProposalRecord)
                .where(TradeProposalRecord.proposal_id == proposal.proposal_id)
                .limit(1)
            )
            .scalar_one_or_none()
        )

        resolved_source: str | None = proposal_source
        resolved_expires_at: datetime | None = proposal_expires_at
        proposal_status: str | None = None
        prop_src = "missing"

        if prop_row is not None:
            prop_src = "persisted"
            prop_created = _normalize_db_dt(prop_row.created_at, self.naive_datetime_tz)
            if prop_created > as_of_query:
                proposal_status = "future"
            elif int(prop_row.account_id) != int(proposal.account_id):
                proposal_status = "account_mismatch"
            elif not self._proposal_payload_matches(prop_row.payload_json, proposal):
                proposal_status = "payload_mismatch"
            else:
                proposal_status = prop_row.status

            if resolved_source is None:
                resolved_source = prop_row.source
            if resolved_expires_at is None and prop_row.expires_at is not None:
                resolved_expires_at = _normalize_db_dt(prop_row.expires_at, self.naive_datetime_tz)
        elif proposal_source is not None or proposal_expires_at is not None:
            prop_src = "injected"

        ev_row = (
            session.execute(
                select(AnalysisEvidencePackRecord)
                .where(AnalysisEvidencePackRecord.sha256 == proposal.evidence_pack_hash.lower())
                .limit(1)
            )
            .scalar_one_or_none()
        )
        if ev_row is None or resolved_source is None:
            return proposal_status, None, prop_src, "missing"

        ev_quality = ev_row.quality_status
        ev_payload = _load_json_dict(ev_row.canonical_payload)
        if ev_payload is not None:
            warnings = ev_payload.get("warnings")
            if isinstance(warnings, list) and "material_evidence_conflict" in warnings:
                ev_quality = "poor"

        ev_as_of = _normalize_db_dt(ev_row.as_of, timezone.utc)

        consensus_status: str | None = None
        guardrail_state: str | None = None
        opinion_count = 0

        if resolved_source == "consensus":
            run_row = (
                session.execute(
                    select(ConsensusRunRecord)
                    .where(ConsensusRunRecord.id == proposal.consensus_run_id)
                    .limit(1)
                )
                .scalar_one_or_none()
            )
            if run_row is None:
                consensus_status = None
                guardrail_state = None
            elif (
                run_row.evidence_pack_hash.lower() != ev_row.sha256.lower()
                or run_row.subject_market != proposal.market
                or run_row.subject_symbol != proposal.symbol
            ):
                consensus_status = "incomplete"
                guardrail_state = "blocked"
            else:
                run_started = _normalize_db_dt(run_row.started_at, timezone.utc)
                run_finished = (
                    _normalize_db_dt(run_row.finished_at, timezone.utc)
                    if run_row.finished_at is not None
                    else None
                )
                if run_started > as_of_utc:
                    consensus_status = "created"
                    guardrail_state = None
                    opinion_count = 0
                else:
                    opinions = (
                        session.execute(
                            select(ModelOpinionRecord).where(ModelOpinionRecord.run_id == run_row.id)
                        )
                        .scalars()
                        .all()
                    )
                    opinion_count = sum(
                        1
                        for op in opinions
                        if op.status == "succeeded"
                        and op.opinion_json is not None
                        and _normalize_db_dt(op.created_at, timezone.utc) <= as_of_utc
                    )
                    decision_row = (
                        session.execute(
                            select(ConsensusDecisionRecord)
                            .where(ConsensusDecisionRecord.run_id == run_row.id)
                            .limit(1)
                        )
                        .scalar_one_or_none()
                    )
                    decision_ready = (
                        decision_row is not None
                        and _normalize_db_dt(decision_row.created_at, timezone.utc) <= as_of_utc
                        and decision_row.judge_status == "succeeded"
                    )
                    if (
                        run_finished is None
                        or run_finished > as_of_utc
                        or not decision_ready
                    ):
                        consensus_status = "collecting"
                        guardrail_state = None
                    else:
                        consensus_status = run_row.status
                        guardrail_state = decision_row.guardrail_state
        else:
            # Manual proposals still carry evidence pack but do not require 3-agent consensus
            guardrail_state = "passed" if resolved_source == "manual" else None

        snap = ConsensusEvidenceSnapshot(
            source=resolved_source,
            consensus_run_id=proposal.consensus_run_id if resolved_source == "consensus" else None,
            subject_market=ev_row.subject_market,
            subject_symbol=ev_row.subject_symbol,
            evidence_pack_hash=ev_row.sha256,
            evidence_as_of=ev_as_of,
            evidence_quality_status=ev_quality,
            consensus_status=consensus_status,
            guardrail_state=guardrail_state,
            opinion_count=opinion_count,
            proposal_expires_at=resolved_expires_at,
            max_evidence_age_seconds=max_evidence_age_seconds,
        )
        return proposal_status, snap, prop_src, "persisted"

    @staticmethod
    def _proposal_payload_matches(payload_json: str, proposal: TradeProposal) -> bool:
        parsed = _load_json_dict(payload_json)
        if parsed is None:
            return False
        if not parsed:
            return True
        comparisons: list[tuple[str, Any]] = [
            ("account_id", proposal.account_id),
            ("symbol", proposal.symbol),
            ("market", proposal.market),
            ("side", proposal.side),
            ("consensus_run_id", proposal.consensus_run_id),
        ]
        for key, expected in comparisons:
            if key in parsed and parsed[key] != expected:
                return False
        if "evidence_pack_hash" in parsed:
            raw_hash = parsed["evidence_pack_hash"]
            if not isinstance(raw_hash, str) or raw_hash.strip().lower() != proposal.evidence_pack_hash.lower():
                return False
        for key, expected in (("quantity", proposal.quantity), ("limit_price", proposal.limit_price)):
            if key in parsed:
                val = _as_finite_float(parsed[key])
                if val is None or abs(val - expected) > 1e-9:
                    return False
        return True

    def _load_orders_and_position(
        self,
        session: Any,
        *,
        proposal: TradeProposal,
        as_of_query: datetime,
        as_of_local_date: date,
        settlement_policy: str | None,
        lots_cache: Sequence[Mapping[str, Any]],
        account_exists: bool,
        excluded_trade_ids: set[int],
        intraday_visible_trade_ids: set[int],
    ) -> tuple[
        PositionRiskSnapshot | None,
        DailyLimitUsageSnapshot,
        tuple[RecentOrderSnapshot, ...] | None,
        tuple[str, ...],
        tuple[str, ...],
        DailyExecutionStats,
        str,
        str,
    ]:
        stmt = (
            select(OrderIntentRecord, PaperOrderRecord, TradeProposalRecord)
            .outerjoin(
                PaperOrderRecord,
                PaperOrderRecord.intent_id == OrderIntentRecord.intent_id,
            )
            .outerjoin(
                TradeProposalRecord,
                TradeProposalRecord.proposal_id == OrderIntentRecord.proposal_id,
            )
        )
        rows = session.execute(stmt).all()

        # Precompute filled quantities <= as_of_query by order_id for pending-sell accuracy
        fill_rows = session.execute(
            select(PaperFillRecord.order_id, PaperFillRecord.quantity, PaperFillRecord.created_at)
        ).all()
        filled_by_order_id: dict[str, float] = {}
        for f_order_id, f_qty, f_created in fill_rows:
            if f_created is not None and _normalize_db_dt(f_created, self.naive_datetime_tz) <= as_of_query:
                filled_by_order_id[f_order_id] = filled_by_order_id.get(f_order_id, 0.0) + float(f_qty)

        existing_proposal_ids: list[str] = []
        existing_client_order_ids: list[str] = []
        daily_order_count = 0
        daily_cny_notional = 0.0
        cancelled_or_expired_count = 0
        status_unknown = False
        recent_orders: list[RecentOrderSnapshot] = []
        recent_corrupt = False
        pending_sell_quantity = 0.0
        target_norm_sym = PortfolioService._normalize_symbol_for_position(proposal.symbol)

        for intent_row, order_row, prop_row in rows:
            if intent_row.created_at is None or _normalize_db_dt(intent_row.created_at, self.naive_datetime_tz) > as_of_query:
                continue
            if order_row is not None and (order_row.created_at is None or order_row.submitted_at is None or
                    _normalize_db_dt(order_row.created_at, self.naive_datetime_tz) > as_of_query or
                    _normalize_db_dt(order_row.submitted_at, self.naive_datetime_tz) > as_of_query):
                order_row = None
            # The immutable intent reserves limits at its creation, even before an order exists.
            effective_ts = _normalize_db_dt(intent_row.created_at, self.naive_datetime_tz)
            if effective_ts > as_of_query:
                continue

            existing_proposal_ids.append(intent_row.proposal_id)
            existing_client_order_ids.append(intent_row.client_order_id)

            payload = _load_json_dict(intent_row.payload_json)
            if payload is None and prop_row is not None:
                payload = _load_json_dict(prop_row.payload_json)

            row_account_id: int | None = None
            if prop_row is not None:
                row_account_id = int(prop_row.account_id)
            elif payload is not None and isinstance(payload.get("account_id"), int):
                row_account_id = int(payload["account_id"])

            if row_account_id != proposal.account_id:
                continue

            # Current status is mutable. A later update cannot establish its historical value.
            if order_row is not None and (order_row.updated_at is None or
                    _normalize_db_dt(order_row.updated_at, self.naive_datetime_tz) > as_of_query):
                recent_corrupt = True
                status_unknown = True

            if effective_ts.astimezone(_TZ_ASIA_UTC8).date() == as_of_local_date:
                daily_order_count += 1
                daily_cny_notional += float(intent_row.worst_case_cny_notional)
                if not status_unknown and order_row is not None and str(order_row.status).strip().lower() in _CANCELLED_LIKE_ORDER_STATUSES:
                    cancelled_or_expired_count += 1

            if payload is None:
                recent_corrupt = True
                continue

            o_market = payload.get("market")
            o_symbol = payload.get("symbol")
            o_side = payload.get("side")
            if (
                not isinstance(o_market, str)
                or not o_market.strip()
                or not isinstance(o_symbol, str)
                or not o_symbol.strip()
                or not isinstance(o_side, str)
                or not o_side.strip()
            ):
                recent_corrupt = True
                continue

            norm_o_symbol = PortfolioService._normalize_symbol_for_position(o_symbol)
            recent_orders.append(
                RecentOrderSnapshot(
                    market=o_market.strip().lower(),
                    symbol=(proposal.symbol if (o_market.strip().lower() == proposal.market and norm_o_symbol == target_norm_sym) else o_symbol.strip()),
                    side=o_side.strip().lower(),
                    submitted_at=effective_ts,
                )
            )

            if (
                o_market.strip().lower() == proposal.market
                and norm_o_symbol == target_norm_sym
                and o_side.strip().lower() == "sell"
            ):
                o_status = str(order_row.status).strip().lower() if order_row is not None else "submitted"
                if o_status not in _TERMINAL_ORDER_STATUSES:
                    intent_qty = _as_finite_float(payload.get("quantity")) or 0.0
                    already_filled = filled_by_order_id.get(order_row.order_id, 0.0) if order_row is not None else 0.0
                    pending_sell_quantity += max(0.0, intent_qty - already_filled)

        # Realized EOD trade count / local notional on as_of_local_date (kept strictly separate)
        eod_trades = self.repo.list_trades_in_session(
            session=session,
            account_id=proposal.account_id,
            as_of=as_of_local_date,
        )
        reversed_ids = set()
        reversal_rows = session.execute(select(PortfolioEventReversal).where(
            PortfolioEventReversal.account_id == proposal.account_id,
            PortfolioEventReversal.event_type == "trade",
        )).scalars().all()
        reversal_unknown = False
        for reversal in reversal_rows:
            if reversal.created_at is None:
                reversal_unknown = True
            elif _normalize_db_dt(reversal.created_at, self.naive_datetime_tz) <= as_of_query:
                reversed_ids.add(int(reversal.event_id))
        stats_unknown = reversal_unknown
        filled_trade_count = 0
        filled_local_notional = 0.0
        for trade in eod_trades:
            if trade.trade_date != as_of_local_date or int(trade.id) in reversed_ids or int(trade.id) in excluded_trade_ids:
                continue
            if int(trade.id) in intraday_visible_trade_ids:
                # A proven paper fill carries its own effective and record time.
                filled_trade_count += 1
                filled_local_notional += (
                    float(trade.quantity) * float(trade.price)
                    + float(trade.fee or 0.0) + float(trade.tax or 0.0))
                continue
            if trade.created_at is None:
                stats_unknown = True
            elif _normalize_db_dt(trade.created_at, self.naive_datetime_tz) <= as_of_query:
                # Neither a date-only trade nor PaperFill.created_at proves execution time.
                stats_unknown = True

        eod_stats = DailyExecutionStats(
            session_date=as_of_local_date,
            submitted_order_count=daily_order_count,
            reserved_cny_notional=daily_cny_notional,
            cancelled_or_expired_order_count=None if status_unknown else cancelled_or_expired_count,
            filled_trade_count=None if stats_unknown else filled_trade_count,
            filled_local_notional=None if stats_unknown else filled_local_notional,
        )

        daily_usage = DailyLimitUsageSnapshot(
            session_date=as_of_local_date,
            order_count=daily_order_count,
            cny_notional_used=daily_cny_notional,
        )

        if not account_exists:
            return (
                None,
                daily_usage,
                None if recent_corrupt else tuple(recent_orders),
                tuple(sorted(set(existing_proposal_ids))),
                tuple(sorted(set(existing_client_order_ids))),
                eod_stats,
                "missing",
                "persisted",
            )

        pos_lots: list[PositionLotSnapshot] = []
        norm_policy = settlement_policy.strip().lower() if isinstance(settlement_policy, str) else None
        for lot in lots_cache:
            if str(lot.get("market", "")).strip().lower() != proposal.market:
                continue
            lot_norm_sym = PortfolioService._normalize_symbol_for_position(str(lot.get("symbol", "")))
            if lot_norm_sym != target_norm_sym:
                continue
            rem_qty = float(lot.get("remaining_quantity", 0.0))
            if rem_qty <= EPS:
                continue
            open_date = lot["open_date"]
            if norm_policy == "same_day":
                eligible_date: date | None = open_date
            elif norm_policy == "t_plus_1":
                eligible_date = _next_trading_day(proposal.market, open_date)
            else:
                eligible_date = None
            pos_lots.append(
                PositionLotSnapshot(
                    quantity=rem_qty,
                    open_date=open_date,
                    eligible_sell_date=eligible_date,
                )
            )

        position_snap = None if status_unknown else PositionRiskSnapshot(
            market=proposal.market,
            symbol=proposal.symbol,
            lots=tuple(pos_lots),
            pending_sell_quantity=pending_sell_quantity,
        )
        return (
            position_snap,
            daily_usage,
            None if recent_corrupt else tuple(recent_orders),
            tuple(sorted(set(existing_proposal_ids))),
            tuple(sorted(set(existing_client_order_ids))),
            eod_stats,
            "persisted",
            "persisted",
        )
