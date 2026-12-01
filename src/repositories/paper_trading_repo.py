"""Session-bound ledger reads for isolated paper-account creation."""
from sqlalchemy import select

from src.repositories.portfolio_repo import PortfolioRepository
from src.storage import OrderIntentRecord, PaperOrderRecord, PortfolioAccount, PortfolioFxRate, TradeProposalRecord


def paper_orders_for_account(account_id: int):
    """Join orders to the persisted account identity through the intent and proposal."""
    return (
        select(PaperOrderRecord, OrderIntentRecord.proposal_id)
        .join(OrderIntentRecord, OrderIntentRecord.intent_id == PaperOrderRecord.intent_id)
        .join(TradeProposalRecord, TradeProposalRecord.proposal_id == OrderIntentRecord.proposal_id)
        .join(PortfolioAccount, PortfolioAccount.id == TradeProposalRecord.account_id)
        .where(PortfolioAccount.id == account_id, PortfolioAccount.broker == 'paper')
    )


class PaperTradingRepository(PortfolioRepository):
    """Bind replay reads to the caller-owned transaction; never commit here."""
    def __init__(self, session, db_manager=None):
        super().__init__(db_manager)
        self.session = session

    def list_trades(self, account_id, as_of):
        return self.list_trades_in_session(session=self.session, account_id=account_id, as_of=as_of)

    def list_cash_ledger(self, account_id, as_of):
        return self.list_cash_ledger_in_session(session=self.session, account_id=account_id, as_of=as_of)

    def list_corporate_actions(self, account_id, as_of):
        return self.list_corporate_actions_in_session(session=self.session, account_id=account_id, as_of=as_of)

    def list_opening_positions(self, *, account_id, as_of):
        return self.list_opening_positions_in_session(session=self.session, account_id=account_id, as_of=as_of)

    def list_opening_cash(self, *, account_id, as_of):
        return self.list_opening_cash_in_session(session=self.session, account_id=account_id, as_of=as_of)

    def list_reversed_event_ids(self, *, account_id, as_of):
        return self.list_reversed_event_ids_in_session(session=self.session, account_id=account_id, as_of=as_of)

    def get_instrument(self, *, market, symbol):
        return self.get_instrument_in_session(session=self.session, market=market, symbol=symbol)

    def get_latest_fx_rate(self, *, from_currency, to_currency, as_of):
        return self.session.execute(
            select(PortfolioFxRate).where(
                PortfolioFxRate.from_currency == from_currency,
                PortfolioFxRate.to_currency == to_currency,
                PortfolioFxRate.rate_date <= as_of,
            ).order_by(PortfolioFxRate.rate_date.desc()).limit(1)
        ).scalar_one_or_none()


def _canonical_decision(proposal, context, decision, versions=None):
    """Canonical auditable evidence; a hash is integrity evidence, not a signature."""
    import dataclasses
    import json
    from datetime import date, datetime
    from decimal import Decimal
    from enum import Enum
    def encode(value):
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, Enum):
            return value.value
        raise TypeError(f'unsupported decision value: {type(value).__name__}')
    return json.dumps({'proposal': dataclasses.asdict(proposal), 'context': dataclasses.asdict(context),
                       'decision': dataclasses.asdict(decision), 'versions': versions}, sort_keys=True, separators=(',', ':'),
                      default=encode, allow_nan=False)


def _context_versions(session, proposal, context):
    """Record identities and revisions for persisted context inputs."""
    from src.storage import (TradingSafetyStateRecord, PortfolioInstrument,
        PaperFeeProfileRecord, PortfolioReconciliationSnapshot)
    from datetime import timezone, timedelta
    safety = session.execute(select(TradingSafetyStateRecord).where(
        TradingSafetyStateRecord.scope_key.in_(['global', f'account:{proposal.account_id}'])
    ).order_by(TradingSafetyStateRecord.scope_key)).scalars().all()
    instrument = session.execute(select(PortfolioInstrument).where(
        PortfolioInstrument.market == proposal.market, PortfolioInstrument.symbol == proposal.symbol
    )).scalar_one_or_none()
    fee = None
    if context.fee_profile is not None:
        fee = session.execute(select(PaperFeeProfileRecord).where(
            PaperFeeProfileRecord.account_id == proposal.account_id,
            PaperFeeProfileRecord.version_hash == context.fee_profile.version_hash,
        )).scalar_one_or_none()
    local = context.as_of.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    reconciliation = session.execute(select(PortfolioReconciliationSnapshot).where(
        PortfolioReconciliationSnapshot.account_id == proposal.account_id,
        PortfolioReconciliationSnapshot.as_of >= midnight,
        PortfolioReconciliationSnapshot.as_of <= local,
        PortfolioReconciliationSnapshot.created_at <= local,
    ).order_by(PortfolioReconciliationSnapshot.as_of.desc(), PortfolioReconciliationSnapshot.id.desc()).limit(1)).scalar_one_or_none()
    return {
        'safety': [{'scope': row.scope_key, 'version': row.version, 'updated_at': row.updated_at} for row in safety],
        'instrument_id': instrument.id if instrument is not None else None,
        'instrument_updated_at': instrument.updated_at if instrument is not None else None,
        'fee_id': fee.id if fee is not None else None,
        'fee_version_hash': fee.version_hash if fee is not None else None,
        'reconciliation_id': reconciliation.id if reconciliation is not None else None,
        'consensus_run_id': proposal.consensus_run_id,
        'evidence_pack_hash': proposal.evidence_pack_hash,
    }


def _append_guarded_submission(session, proposal, context, decision, proof, digest, *, intent_id,
                               client_order_id, order_id, created_at, expires_at):
    """Private insertion boundary: recompute gate and verify its canonical evidence."""
    import hashlib
    import json
    from decimal import Decimal, ROUND_CEILING
    from src.storage import OrderIntentRecord, PaperOrderRecord, TradeProposalRecord, TradingAuditRecord
    from src.services.trading_context_service import TradingContextService
    from src.core.trading_calendar import _session_open_close_for_today
    from datetime import timezone, timedelta
    from src.trading.risk_gate import RiskGate
    row = session.execute(select(TradeProposalRecord).where(TradeProposalRecord.proposal_id == proposal.proposal_id)).scalar_one_or_none()
    if row is None or row.status != 'new' or row.account_id != proposal.account_id:
        raise ValueError('new persisted proposal required')
    from src.trading.contracts import TradeProposal
    try:
        stored_proposal = TradeProposal(**json.loads(row.payload_json))
    except (TypeError, ValueError) as exc:
        raise ValueError('invalid persisted proposal') from exc
    if stored_proposal != proposal or stored_proposal.proposal_id != row.proposal_id or stored_proposal.account_id != row.account_id:
        raise ValueError('proposal differs from immutable persisted payload')
    proposal = stored_proposal
    fresh = TradingContextService().build_context_with_provenance(
        proposal, as_of=context.as_of, session=session, client_order_id=client_order_id, proposal_source='consensus').context
    if fresh != context:
        raise ValueError('supplied risk context differs from transaction snapshot')
    if context.client_order_id != client_order_id:
        raise ValueError('client order id differs from risk context')
    local_time = context.as_of.astimezone(timezone(timedelta(hours=8)))
    _, official_close = _session_open_close_for_today(proposal.market, local_time)
    if (created_at != local_time.replace(tzinfo=None) or official_close is None or
            expires_at != official_close.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)):
        raise ValueError('order timestamps do not match decision session')
    expected = RiskGate().evaluate(proposal, fresh)
    if not expected.allowed or expected != decision or expected.worst_case_cny is None:
        raise ValueError('allowed risk decision required')
    expected_proof = _canonical_decision(proposal, context, expected, _context_versions(session, proposal, context))
    if proof != expected_proof or digest != hashlib.sha256(expected_proof.encode('utf-8')).hexdigest():
        raise ValueError('risk decision evidence mismatch')
    # Round the reservation up to cents so the persisted float cannot under-reserve.
    amount = expected.worst_case_cny.quantize(Decimal('0.01'), rounding=ROUND_CEILING)
    import dataclasses
    payload = json.dumps(dataclasses.asdict(proposal), sort_keys=True, separators=(',', ':'))
    session.add(OrderIntentRecord(intent_id=intent_id, proposal_id=proposal.proposal_id,
        client_order_id=client_order_id, payload_json=payload, risk_decision_hash=digest,
        worst_case_cny_notional=float(amount), created_at=created_at))
    session.add(PaperOrderRecord(order_id=order_id, client_order_id=client_order_id,
        intent_id=intent_id, status='submitted', submitted_at=created_at, expires_at=expires_at,
        created_at=created_at, updated_at=created_at))
    result = {'status': 'submitted', 'proposal_id': proposal.proposal_id, 'intent_id': intent_id,
              'order_id': order_id, 'client_order_id': client_order_id}
    row.status = 'submitted'
    row.updated_at = created_at
    session.add(TradingAuditRecord(event_key=f'proposal-decision:{proposal.proposal_id}', actor='paper',
        entity=proposal.proposal_id, action='submit', after_json=json.dumps({'result': result,
        'decision_hash': digest, 'decision_payload': json.loads(proof)}, sort_keys=True, separators=(',', ':'))))
    session.flush()
    return result


def load_safety_state(session, scope_key):
    """Read one paper safety scope row inside the caller-owned transaction."""
    from src.storage import TradingSafetyStateRecord
    return session.execute(
        select(TradingSafetyStateRecord).where(TradingSafetyStateRecord.scope_key == scope_key)
    ).scalar_one_or_none()


def upsert_safety_state(session, scope_key, *, mode, kill_switch, reason, version, updated_at):
    """Create or update one paper safety scope row inside the caller-owned transaction.

    The update is issued as an explicit statement so that every managed column
    is written even when a value does not change. An ORM flush would omit an
    unchanged ``updated_at`` and let the column-level ``onupdate`` default write
    the wall clock instead, which would break the point-in-time reading of the
    safety state.
    """
    from sqlalchemy import update
    from src.storage import TradingSafetyStateRecord
    row = load_safety_state(session, scope_key)
    if row is None:
        row = TradingSafetyStateRecord(scope_key=scope_key, mode=mode, kill_switch=kill_switch,
                                       reason=reason, version=version, updated_at=updated_at)
        session.add(row)
        session.flush()
        return row
    session.execute(
        update(TradingSafetyStateRecord)
        .where(TradingSafetyStateRecord.scope_key == scope_key)
        .values(mode=mode, kill_switch=kill_switch, reason=reason, version=version,
                updated_at=updated_at)
        .execution_options(synchronize_session=False)
    )
    session.expire(row)
    session.refresh(row)
    return row
