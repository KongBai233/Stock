"""Persisted bid/ask selection and atomic paper-fill ledger application."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import math
from typing import Callable
from uuid import uuid4

from sqlalchemy import select
from src.core.trading_calendar import build_market_phase_context, MarketPhase
from src.repositories.paper_trading_repo import paper_orders_for_account
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.trading_context_service import TradingContextService
from src.storage import (DatabaseManager, OrderIntentRecord, PaperOrderRecord, PaperFillRecord,
    PaperQuoteEventRecord, PaperFeeProfileRecord, TradeProposalRecord, TradingSafetyStateRecord,
    TradingAuditRecord, PortfolioAccount)
from src.trading.contracts import (
    PAPER_QUOTE_MAX_AGE_SECONDS, TradeProposal, OrderIntent, PaperOrder, PaperMarketEvent,
)
from src.trading.fee_models import PaperFeePolicy
from src.trading.paper_broker import PaperBroker

_TZ = timezone(timedelta(hours=8))


def _utc_now():
    return datetime.now(timezone.utc)


def _local(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('timezone-aware timestamp required')
    return value.astimezone(_TZ).replace(tzinfo=None)


def _policy(row):
    if row is None or hashlib.sha256(row.policy_json.encode()).hexdigest() != row.version_hash:
        raise ValueError('fee policy missing or hash mismatch')
    return PaperFeePolicy.from_policy_json(json.loads(row.policy_json))


class MarketReplay:
    def __init__(self, db_manager=None, *, clock: Callable[[], datetime] | None = None):
        self.db = db_manager or DatabaseManager.get_instance()
        self.repo = PortfolioRepository(self.db)
        self._clock = clock or _utc_now

    def run_pending(self, account_id: int, *, as_of: datetime | None = None,
                    expires_by: datetime | None = None):
        """Process one paper account's pending orders using persisted market data."""
        cutoff = _local(as_of or self._clock())
        with self.db.get_session() as session:
            account = session.get(PortfolioAccount, account_id)
            if account is None or account.broker != 'paper' or not account.is_active:
                raise ValueError('active paper account required')
            query = paper_orders_for_account(account_id).where(
                PaperOrderRecord.status == 'submitted',
                PaperOrderRecord.submitted_at <= cutoff,
            )
            if expires_by is not None:
                query = query.where(PaperOrderRecord.expires_at <= min(_local(expires_by), cutoff))
            query = query.order_by(PaperOrderRecord.submitted_at, PaperOrderRecord.id)
            order_ids = [order.order_id for order in session.scalars(query)]
        return [
            {'order_id': order_id, **self.run_order(order_id, account_id=account_id, as_of=as_of)}
            for order_id in order_ids
        ]

    def run_quote(self, *, market: str, symbol: str, available_at: datetime):
        """Match pending orders for the instrument whose new quote was persisted."""
        cutoff = _local(available_at)
        with self.db.get_session() as session:
            rows = session.execute(
                select(PaperOrderRecord.order_id, TradeProposalRecord.account_id,
                       TradeProposalRecord.payload_json)
                .join(OrderIntentRecord, OrderIntentRecord.intent_id == PaperOrderRecord.intent_id)
                .join(TradeProposalRecord, TradeProposalRecord.proposal_id == OrderIntentRecord.proposal_id)
                .join(PortfolioAccount, PortfolioAccount.id == TradeProposalRecord.account_id)
                .where(PortfolioAccount.broker == 'paper', PortfolioAccount.is_active.is_(True),
                       PortfolioAccount.market == market, PaperOrderRecord.status == 'submitted',
                       PaperOrderRecord.submitted_at < cutoff, PaperOrderRecord.expires_at > cutoff)
                .order_by(PaperOrderRecord.submitted_at, PaperOrderRecord.id)
            ).all()
        for order_id, account_id, payload_json in rows:
            payload = json.loads(payload_json)
            if payload.get('symbol') == symbol and payload.get('market') == market:
                self.run_order(order_id, account_id=account_id)

    def run_order(self, order_id: str, *, account_id: int | None = None, as_of: datetime | None = None):
        with self.repo.portfolio_write_session() as session:
            as_of = as_of or self._clock()
            cutoff = _local(as_of)
            query = select(PaperOrderRecord) if account_id is None else paper_orders_for_account(account_id)
            order = session.scalars(query.where(PaperOrderRecord.order_id == order_id)).one_or_none()
            if order is None:
                raise ValueError('paper order not found')
            existing = session.execute(select(PaperFillRecord).where(PaperFillRecord.order_id == order_id)).scalar_one_or_none()
            if existing is not None:
                return {'status': 'filled', 'fill_id': existing.fill_id}
            if order.status != 'submitted':
                return {'status': order.status}
            intent = session.execute(select(OrderIntentRecord).where(OrderIntentRecord.intent_id == order.intent_id)).scalar_one()
            proposal_row = session.execute(select(TradeProposalRecord).where(TradeProposalRecord.proposal_id == intent.proposal_id)).scalar_one()
            proposal = TradeProposal(**json.loads(proposal_row.payload_json))
            if proposal.account_id != proposal_row.account_id:
                return {'status': 'wait', 'reason': 'proposal_account_mismatch'}
            account = session.get(PortfolioAccount, proposal.account_id)
            if account is None or account.broker != 'paper' or not account.is_active:
                return {'status': 'wait', 'reason': 'account_not_paper'}
            if cutoff < order.submitted_at:
                return {'status': 'wait', 'reason': 'before_submission'}
            if cutoff >= order.expires_at:
                order.status = 'expired'; order.updated_at = cutoff
                session.add(TradingAuditRecord(event_key=f'paper-expire:{order_id}', actor='paper', entity=order_id,
                    action='expire', after_json=json.dumps({'at': cutoff.isoformat()}), created_at=cutoff))
                return {'status': 'expired'}
            if cutoff.date() != order.submitted_at.date():
                return {'status': 'wait', 'reason': 'session_date_mismatch'}
            current_phase = build_market_phase_context(market=proposal.market, current_time=as_of.astimezone(_TZ))
            if current_phase.phase != MarketPhase.INTRADAY or current_phase.is_trading_day is not True:
                return {'status': 'wait', 'reason': 'market_not_open'}
            for scope in ('global', f'account:{proposal.account_id}'):
                state = session.execute(select(TradingSafetyStateRecord).where(TradingSafetyStateRecord.scope_key == scope)).scalar_one_or_none()
                if (state is None or state.kill_switch is not False or state.mode not in ('PAPER_VALIDATION','PAPER_ELIGIBLE')
                        or state.updated_at is None or state.updated_at > cutoff):
                    return {'status': 'wait', 'reason': 'safety_state_unavailable'}
            audit = session.execute(select(TradingAuditRecord).where(TradingAuditRecord.event_key == f'proposal-decision:{proposal.proposal_id}', TradingAuditRecord.action == 'submit')).scalar_one_or_none()
            if audit is None:
                return {'status': 'wait', 'reason': 'decision_missing'}
            try:
                saved = json.loads(audit.after_json)
                proof = json.dumps(saved['decision_payload'], sort_keys=True, separators=(',', ':'), allow_nan=False)
                if hashlib.sha256(proof.encode()).hexdigest() != intent.risk_decision_hash or saved['decision_hash'] != intent.risk_decision_hash:
                    raise ValueError('decision hash mismatch')
                frozen_context = saved['decision_payload']['context']
                fee_hash = frozen_context['fee_profile']['version_hash']
                fx_rate = Decimal(str(frozen_context['fx_rate_to_cny']['rate']))
                if not fx_rate.is_finite() or fx_rate <= 0:
                    raise ValueError('invalid frozen FX')
                fee_row = session.execute(select(PaperFeeProfileRecord).where(PaperFeeProfileRecord.account_id == proposal.account_id, PaperFeeProfileRecord.version_hash == fee_hash)).scalar_one_or_none()
                fee = _policy(fee_row)
                if fee_row.effective_date > order.submitted_at.date():
                    raise ValueError('fee not effective')
            except (ValueError, KeyError, TypeError, ArithmeticError):
                return {'status': 'wait', 'reason': 'fee_or_decision_invalid'}
            candidates = session.execute(select(PaperQuoteEventRecord).where(
                PaperQuoteEventRecord.market == proposal.market, PaperQuoteEventRecord.symbol == proposal.symbol,
                PaperQuoteEventRecord.event_at > order.submitted_at,
                PaperQuoteEventRecord.event_at < order.expires_at,
                PaperQuoteEventRecord.event_at >= cutoff - timedelta(seconds=PAPER_QUOTE_MAX_AGE_SECONDS),
                PaperQuoteEventRecord.event_at <= PaperQuoteEventRecord.available_at,
                PaperQuoteEventRecord.available_at <= cutoff,
                PaperQuoteEventRecord.quality == 'good',
            ).order_by(PaperQuoteEventRecord.event_at, PaperQuoteEventRecord.id)).scalars().all()
            selected = None
            for item in candidates:
                if (item.event_at.date() != order.submitted_at.date() or item.bid is None or item.ask is None
                        or not math.isfinite(item.bid) or not math.isfinite(item.ask) or item.bid <= 0 or item.ask < item.bid):
                    continue
                phase = build_market_phase_context(market=item.market, current_time=item.event_at.replace(tzinfo=_TZ))
                if phase.phase == MarketPhase.INTRADAY and phase.is_trading_day is True:
                    selected = item
                    break
            if selected is None:
                return {'status': 'wait', 'reason': 'eligible_quote_missing'}
            if proposal.market == 'cn':
                if (selected.limit_down is None or selected.limit_up is None or
                        not math.isfinite(selected.limit_down) or not math.isfinite(selected.limit_up) or
                        not (0 < selected.limit_down < selected.limit_up) or
                        selected.bid < selected.limit_down or selected.ask > selected.limit_up or
                        (selected.bid == selected.ask and selected.bid in (selected.limit_down, selected.limit_up))):
                    return {'status': 'wait', 'reason': 'price_band_unknown_or_locked'}
            order_intent = OrderIntent(intent_id=intent.intent_id, proposal_id=proposal.proposal_id,
                client_order_id=intent.client_order_id, account_id=proposal.account_id, symbol=proposal.symbol,
                market=proposal.market, side=proposal.side, quantity=proposal.quantity, limit_price=proposal.limit_price)
            order_data = PaperOrder(order_id=order_id, intent=order_intent, submitted_at=order.submitted_at.replace(tzinfo=_TZ))
            quote = PaperMarketEvent(event_id=selected.event_id, market=selected.market, symbol=selected.symbol,
                timestamp=selected.event_at.replace(tzinfo=_TZ), bid=selected.bid, ask=selected.ask)
            decision = PaperBroker().simulate(order_data, quote, fee)
            if decision.status != 'fill':
                return {'status': 'wait', 'reason': decision.reason, 'quote_event_id': selected.event_id}
            if proposal.market == 'cn' and not (Decimal(str(selected.limit_down)) <= decision.price <= Decimal(str(selected.limit_up))):
                return {'status': 'wait', 'reason': 'fill_outside_price_band'}
            actual_cny = (decision.quantity * decision.price + decision.fees + decision.taxes) * fx_rate
            if actual_cny > Decimal(str(intent.worst_case_cny_notional)):
                return {'status': 'wait', 'reason': 'cost_exceeds_reservation'}
            # Reconcile current cash and holdings within the same write transaction.
            ctx = TradingContextService(self.db).build_context(proposal, as_of=as_of, session=session,
                client_order_id=intent.client_order_id)
            if ctx.account is None or ctx.account.reconciliation_status not in ('matched', 'warning'):
                return {'status': 'wait', 'reason': 'reconciliation_unavailable'}
            instrument = ctx.instrument
            if instrument is None or not instrument.currency or json.loads(fee_row.policy_json).get('currency') != instrument.currency:
                return {'status': 'wait', 'reason': 'currency_or_instrument_unavailable'}
            trade_currency = instrument.currency
            if proposal.side == 'buy':
                cash = dict(ctx.account.cash_by_currency).get(trade_currency)
                if cash is None or Decimal(str(cash)) < decision.quantity * decision.price + decision.fees + decision.taxes:
                    return {'status': 'wait', 'reason': 'insufficient_cash'}
            else:
                if ctx.position is None:
                    return {'status': 'wait', 'reason': 'position_unavailable'}
                eligible = sum(Decimal(str(lot.quantity)) for lot in ctx.position.lots if lot.eligible_sell_date is not None and lot.eligible_sell_date <= cutoff.date())
                if eligible < Decimal(str(ctx.position.pending_sell_quantity)):
                    return {'status': 'wait', 'reason': 'insufficient_settled_position'}
            fill_id = str(uuid4())
            trade = self.repo.add_trade_in_session(session=session, account_id=proposal.account_id,
                trade_uid=f'paper:{fill_id}', symbol=proposal.symbol, market=proposal.market, currency=trade_currency,
                trade_date=selected.event_at.date(), side=proposal.side, quantity=float(decision.quantity),
                price=float(decision.price), fee=float(decision.fees), tax=float(decision.taxes))
            trade.created_at = cutoff
            session.add(PaperFillRecord(fill_id=fill_id, order_id=order_id, quote_event_id=selected.event_id,
                quantity=float(decision.quantity), price=float(decision.price), fees=float(decision.fees), taxes=float(decision.taxes),
                ledger_trade_id=trade.id, effective_at=selected.event_at, created_at=cutoff))
            order.status = 'filled'; order.updated_at = cutoff
            session.add(TradingAuditRecord(event_key=f'paper-fill:{fill_id}', actor='paper', entity=order_id,
                action='fill', after_json=json.dumps({'quote_event_id': selected.event_id, 'trade_id': trade.id}), created_at=cutoff))
            session.flush()
            return {'status': 'filled', 'fill_id': fill_id}
