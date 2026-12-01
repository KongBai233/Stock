"""Transactional, paper-only proposal creation and order submission."""
from dataclasses import asdict
from datetime import datetime, timezone, timedelta
import hashlib
import json
from uuid import uuid4

from sqlalchemy import and_, or_, select
from src.core.trading_calendar import _session_open_close_for_today
from src.repositories.portfolio_repo import PortfolioRepository
from src.repositories.paper_trading_repo import (
    _append_guarded_submission, _canonical_decision, _context_versions, paper_orders_for_account,
)
from src.services.trading_context_service import TradingContextService
from src.storage import (
    DatabaseManager, OrderIntentRecord, PaperFillRecord, PaperOrderRecord,
    PortfolioAccount, TradeProposalRecord, TradingAuditRecord,
)
from src.trading.contracts import RiskDecision, TradeProposal
from src.trading.risk_gate import RiskGate

_TZ = timezone(timedelta(hours=8))


def _utc_now():
    return datetime.now(timezone.utc)


def _local_naive(value):
    return value.astimezone(_TZ).replace(tzinfo=None)


def _paper_client_order_id(proposal_id: str) -> str:
    return 'paper:' + hashlib.sha256(proposal_id.encode('utf-8')).hexdigest()


class PaperOrderNotFoundError(ValueError):
    """The order does not belong to the requested paper account."""


class PaperOrderNotCancelableError(ValueError):
    """The order is outside the cancellable pending state."""


class OrderApplicationService:
    """No live broker or production market-data injection is exposed."""
    def __init__(self, db_manager=None):
        self.db = db_manager or DatabaseManager.get_instance()
        self.repo = PortfolioRepository(self.db)

    def create_proposal(self, proposal: TradeProposal, *, source: str, expires_at: datetime):
        if not isinstance(proposal, TradeProposal) or source not in ('manual', 'consensus'):
            raise ValueError('invalid proposal or source')
        now = _utc_now()
        if expires_at.tzinfo is None or expires_at <= now:
            raise ValueError('an unexpired timezone-aware expiry is required')
        with self.repo.portfolio_write_session() as session:
            account = session.get(PortfolioAccount, proposal.account_id)
            if account is None or not account.is_active or account.broker != 'paper' or account.market != proposal.market:
                raise ValueError('an active paper account for the proposal market is required')
            if session.execute(select(TradeProposalRecord).where(TradeProposalRecord.proposal_id == proposal.proposal_id)).scalar_one_or_none():
                raise ValueError('duplicate proposal')
            context_service = TradingContextService(self.db)
            _, evidence, _, _ = context_service._load_proposal_and_consensus_evidence(
                session, proposal=proposal, as_of_query=now, as_of_utc=now.astimezone(timezone.utc),
                proposal_source='consensus', proposal_expires_at=expires_at, max_evidence_age_seconds=900.0)
            from src.trading.contracts import RiskContext
            failures = []
            RiskGate()._check_consensus_evidence(proposal, RiskContext(as_of=now, consensus_evidence=evidence), True,
                                                  lambda code, message: failures.append(code))
            if failures:
                raise ValueError('proposal consensus or evidence is invalid')
            session.add(TradeProposalRecord(proposal_id=proposal.proposal_id, account_id=proposal.account_id,
                source=source, payload_json=json.dumps(asdict(proposal), sort_keys=True, separators=(',', ':')),
                status='new', expires_at=_local_naive(expires_at), created_at=_local_naive(now), updated_at=_local_naive(now)))
            session.add(TradingAuditRecord(event_key=f'proposal-create:{proposal.proposal_id}', actor='paper',
                entity=proposal.proposal_id, action='create', after_json=json.dumps({'source': source})))
            session.flush()
            return proposal.proposal_id

    def list_proposals(self, account_id: int, *, limit: int, offset: int):
        query = (
            select(TradeProposalRecord)
            .join(PortfolioAccount, PortfolioAccount.id == TradeProposalRecord.account_id)
            .where(TradeProposalRecord.account_id == account_id, PortfolioAccount.broker == 'paper')
            .order_by(TradeProposalRecord.id.desc())
            .offset(offset)
            .limit(limit)
        )
        with self.db.get_session() as session:
            rows = session.scalars(query).all()
            rejected_keys = [f'proposal-decision:{row.proposal_id}' for row in rows if row.status == 'rejected']
            reasons = {}
            if rejected_keys:
                rejected = session.scalars(select(TradingAuditRecord).where(
                    TradingAuditRecord.event_key.in_(rejected_keys),
                    TradingAuditRecord.actor == 'paper',
                    TradingAuditRecord.action == 'reject',
                ))
                reasons = {
                    audit.entity: json.loads(audit.after_json)['result'].get('reason_codes', [])
                    for audit in rejected
                }
            return [
                {
                    **json.loads(row.payload_json),
                    'proposal_id': row.proposal_id,
                    'account_id': row.account_id,
                    'source': row.source,
                    'expires_at': row.expires_at.replace(tzinfo=_TZ),
                    'status': row.status,
                    'reason_codes': reasons.get(row.proposal_id, []),
                }
                for row in rows
            ]

    def list_orders(self, account_id: int, *, limit: int, offset: int):
        query = paper_orders_for_account(account_id).order_by(PaperOrderRecord.id.desc()).offset(offset).limit(limit)
        with self.db.get_session() as session:
            return [
                {
                    'order_id': order.order_id,
                    'client_order_id': order.client_order_id,
                    'intent_id': order.intent_id,
                    'proposal_id': proposal_id,
                    'status': order.status,
                    'submitted_at': order.submitted_at.replace(tzinfo=_TZ),
                    'expires_at': order.expires_at.replace(tzinfo=_TZ),
                }
                for order, proposal_id in session.execute(query)
            ]

    def list_intents(self, account_id: int, *, limit: int, offset: int):
        query = (
            select(OrderIntentRecord)
            .join(TradeProposalRecord, TradeProposalRecord.proposal_id == OrderIntentRecord.proposal_id)
            .join(PortfolioAccount, PortfolioAccount.id == TradeProposalRecord.account_id)
            .where(PortfolioAccount.id == account_id, PortfolioAccount.broker == 'paper')
            .order_by(OrderIntentRecord.id.desc()).offset(offset).limit(limit)
        )
        with self.db.get_session() as session:
            return list(session.scalars(query))

    def list_fills(self, account_id: int, *, limit: int, offset: int):
        query = (
            paper_orders_for_account(account_id)
            .join(PaperFillRecord, PaperFillRecord.order_id == PaperOrderRecord.order_id)
            .with_only_columns(PaperFillRecord)
            .order_by(PaperFillRecord.id.desc()).offset(offset).limit(limit)
        )
        with self.db.get_session() as session:
            return list(session.scalars(query))

    def list_audit(self, account_id: int, *, limit: int, offset: int):
        proposals = select(TradeProposalRecord.proposal_id).where(TradeProposalRecord.account_id == account_id)
        orders = paper_orders_for_account(account_id).with_only_columns(PaperOrderRecord.order_id)
        audit = TradingAuditRecord
        query = (
            select(audit)
            .where(or_(
                audit.event_key == f'paper-account-created:{account_id}',
                and_(audit.entity == f'account:{account_id}', audit.event_key.startswith('safety:')),
                and_(
                    audit.entity == f'paper-account:{account_id}',
                    audit.action.in_(['acceptance_day', 'fee_profile_changed']),
                ),
                and_(audit.entity.in_(proposals), audit.event_key.startswith('proposal-')),
                and_(audit.entity.in_(orders), or_(
                    audit.event_key.startswith('paper-expire:'),
                    audit.event_key.startswith('paper-cancel:'),
                    audit.event_key.startswith('paper-fill:'),
                )),
            ))
            .order_by(audit.id.desc()).offset(offset).limit(limit)
        )
        with self.db.get_session() as session:
            account = session.get(PortfolioAccount, account_id)
            if account is None or account.broker != 'paper':
                return []
            return list(session.scalars(query))

    def cancel_paper_order(self, account_id: int, order_id: str) -> None:
        with self.repo.portfolio_write_session() as session:
            query = paper_orders_for_account(account_id).where(PaperOrderRecord.order_id == order_id)
            order = session.scalars(query).one_or_none()
            if order is None:
                raise PaperOrderNotFoundError('paper order not found')
            if order.status == 'cancelled':
                return
            now = _local_naive(_utc_now())
            if order.status != 'submitted' or not order.submitted_at <= now < order.expires_at:
                raise PaperOrderNotCancelableError('paper order is no longer pending')
            order.status = 'cancelled'
            order.updated_at = now
            session.add(TradingAuditRecord(
                event_key=f'paper-cancel:{order_id}', actor='paper', entity=order_id,
                action='cancel', before_json=json.dumps({'status': 'submitted'}),
                after_json=json.dumps({'status': 'cancelled', 'account_id': account_id}), created_at=now,
            ))

    def preview_paper_submission(self, proposal_id: str) -> RiskDecision:
        """Evaluate persisted inputs without creating a decision audit, intent, or order."""
        with self.db.get_session() as session:
            if self.db._is_sqlite_engine:
                session.connection().exec_driver_sql('BEGIN')
            row = session.scalars(select(TradeProposalRecord).where(
                TradeProposalRecord.proposal_id == proposal_id,
            )).one_or_none()
            if row is None or row.status != 'new':
                raise ValueError('a pending proposal is required')
            proposal = TradeProposal(**json.loads(row.payload_json))
            if proposal.proposal_id != proposal_id or proposal.account_id != row.account_id:
                raise ValueError('proposal identity mismatch')
            context = TradingContextService(self.db).build_context(
                proposal, as_of=_utc_now(), session=session,
                client_order_id=_paper_client_order_id(proposal_id), proposal_source='consensus',
            )
            return RiskGate().evaluate(proposal, context)

    def submit_to_paper(self, proposal_id: str):
        if not isinstance(proposal_id, str) or not proposal_id.strip():
            raise ValueError('proposal id required')
        with self.repo.portfolio_write_session() as session:
            now = _utc_now()
            prior = session.execute(select(TradingAuditRecord).where(
                TradingAuditRecord.event_key == f'proposal-decision:{proposal_id}')).scalar_one_or_none()
            if prior is not None:
                return json.loads(prior.after_json)['result']
            row = session.execute(select(TradeProposalRecord).where(TradeProposalRecord.proposal_id == proposal_id)).scalar_one_or_none()
            if row is None:
                raise ValueError('proposal not found')
            proposal = TradeProposal(**json.loads(row.payload_json))
            if proposal.proposal_id != proposal_id or proposal.account_id != row.account_id:
                raise ValueError('proposal identity mismatch')
            client_order_id = _paper_client_order_id(proposal_id)
            built = TradingContextService(self.db).build_context_with_provenance(
                proposal, as_of=now, session=session, client_order_id=client_order_id, proposal_source='consensus')
            context = built.context
            decision = RiskGate().evaluate(proposal, context)
            proof = _canonical_decision(proposal, context, decision, _context_versions(session, proposal, context))
            digest = hashlib.sha256(proof.encode('utf-8')).hexdigest()
            if not decision.allowed:
                result = {'status': 'rejected', 'proposal_id': proposal_id,
                          'reason_codes': [reason.code for reason in decision.reasons]}
                row.status = 'rejected'
                action = 'reject'
            else:
                _, close = _session_open_close_for_today(proposal.market, now.astimezone(_TZ))
                if close is None or close <= now:
                    raise ValueError('official session close is unavailable')
                intent_id, order_id = str(uuid4()), str(uuid4())
                return _append_guarded_submission(session, proposal, context, decision, proof, digest,
                    intent_id=intent_id, client_order_id=client_order_id, order_id=order_id,
                    created_at=_local_naive(now), expires_at=_local_naive(close))
            row.updated_at = _local_naive(now)
            session.add(TradingAuditRecord(event_key=f'proposal-decision:{proposal_id}', actor='paper',
                entity=proposal_id, action=action, after_json=json.dumps({'result': result, 'decision_hash': digest,
                'decision_payload': json.loads(proof)}, sort_keys=True, separators=(',', ':'))))
            session.flush()
            return result
