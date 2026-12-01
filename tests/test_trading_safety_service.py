"""Task 6: persistent safety state, kill switch, and explicit manual reset.

Every test uses an isolated temporary SQLite database, synthetic fixtures, and a
fixed clock. No network, provider, real account, or real database is touched.
"""
from datetime import timedelta
import hashlib
import json
from unittest.mock import patch

import pytest
from sqlalchemy import event, func, select

from src.services.trading_context_service import TradingContextService
from src.services.trading_safety_service import (SafetyStateStorageError,
                                                 SafetyTransitionRejected,
                                                 TradingSafetyService)
from src.storage import (OrderIntentRecord, PaperFeeProfileRecord, PaperFillRecord,
                         PaperOrderRecord, PaperQuoteEventRecord,
                         PortfolioReconciliationSnapshot, PortfolioTrade,
                         TradingAuditRecord,
                         TradingSafetyStateRecord)
from tests.test_trading_context_service import (AS_OF, _cn_market_events,
                                                _setup_full_cn_world, isolated_db)

pytestmark = pytest.mark.usefixtures('isolated_db')


def _service(db):
    return TradingSafetyService(db)


def _scope(account_id):
    return 'account:{0}'.format(account_id)


def _transition_audits(db, scope):
    with db.get_session() as session:
        return session.execute(
            select(TradingAuditRecord).where(
                TradingAuditRecord.entity == scope,
                TradingAuditRecord.action.in_(('safety_transition', 'kill_switch')),
            ).order_by(TradingAuditRecord.id)).scalars().all()


def _safety_row(db, scope):
    with db.get_session() as session:
        return session.execute(
            select(TradingSafetyStateRecord).where(TradingSafetyStateRecord.scope_key == scope)
        ).scalar_one_or_none()


def _set_mode(db, scope, mode, kill_switch=False):
    with db.get_session() as session:
        row = session.execute(
            select(TradingSafetyStateRecord).where(TradingSafetyStateRecord.scope_key == scope)
        ).scalar_one()
        row.mode = mode
        row.kill_switch = kill_switch
        row.updated_at = (AS_OF - timedelta(minutes=1)).replace(tzinfo=None)
        session.commit()


def _insert_proposal(db, proposal):
    """Persist a second proposal row so a fresh safety state is evaluated."""
    from dataclasses import asdict
    from src.storage import TradeProposalRecord
    with db.get_session() as session:
        session.add(TradeProposalRecord(
            proposal_id=proposal.proposal_id,
            account_id=proposal.account_id,
            source='consensus',
            payload_json=json.dumps(asdict(proposal), sort_keys=True, separators=(',', ':')),
            status='new',
            expires_at=AS_OF + timedelta(minutes=30),
            created_at=(AS_OF - timedelta(minutes=5)).replace(tzinfo=None),
        ))
        session.commit()
    return proposal


def _submit(db, proposal, at=AS_OF):
    """Submit through the real order application path with a fixed clock."""
    from src.services.order_application_service import OrderApplicationService
    original = TradingContextService.build_context_with_provenance

    def synthetic(self, prop, **kwargs):
        kwargs.setdefault('market_events', _cn_market_events())
        kwargs.setdefault('session_limits', (8.55, 10.45))
        return original(self, prop, **kwargs)

    with patch('src.services.order_application_service._utc_now', return_value=at), \
            patch.object(TradingContextService, 'build_context_with_provenance', synthetic):
        return OrderApplicationService(db).submit_to_paper(proposal.proposal_id)


# ----------------------------------------------------------------------
# Kill switch: blocks the real submission and matching entries
# ----------------------------------------------------------------------
def test_global_kill_switch_blocks_real_submission_and_survives_reopen(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)

    service.activate_kill_switch('global', reason='operator emergency stop', now=AS_OF)

    result = _submit(isolated_db, proposal)
    assert result['status'] == 'rejected'
    assert 'GLOBAL_KILL_SWITCH_ACTIVE' in result['reason_codes']

    with isolated_db.get_session() as session:
        assert session.execute(select(func.count()).select_from(OrderIntentRecord)).scalar_one() == 0
        assert session.execute(select(func.count()).select_from(PaperOrderRecord)).scalar_one() == 0

    # Reopen the isolated database: the latched kill switch must still block.
    from src.config import Config
    from src.storage import DatabaseManager
    DatabaseManager.reset_instance()
    Config.reset_instance()
    reopened = DatabaseManager.get_instance()
    assert _service(reopened).read_state('global')['kill_switch'] is True
    again = _submit(reopened, proposal)
    assert again['status'] == 'rejected'
    assert 'GLOBAL_KILL_SWITCH_ACTIVE' in again['reason_codes']


def test_account_kill_switch_blocks_that_account_submission(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)

    service.activate_kill_switch(_scope(paper_id), reason='account emergency stop', now=AS_OF)

    result = _submit(isolated_db, proposal)
    assert result['status'] == 'rejected'
    assert 'ACCOUNT_KILL_SWITCH_ACTIVE' in result['reason_codes']


def test_matching_entry_refuses_while_account_is_halted(isolated_db):
    """A submitted order must not be filled after the account is halted."""
    from src.trading.market_replay import MarketReplay
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        fee = session.execute(
            select(PaperFeeProfileRecord).where(PaperFeeProfileRecord.account_id == paper_id)
        ).scalar_one()
        policy = json.loads(fee.policy_json)
        policy['tick'] = '0.01'
        policy['currency_places'] = 2
        fee.policy_json = json.dumps(policy, sort_keys=True, separators=(',', ':'))
        fee.version_hash = hashlib.sha256(fee.policy_json.encode()).hexdigest()
        fee.updated_at = (AS_OF - timedelta(seconds=20)).replace(tzinfo=None)
        for name, seconds in [('before', -10), ('after', 10)]:
            session.add(PaperQuoteEventRecord(
                event_id=name, market='cn', symbol='600519', source='synthetic-test',
                event_at=(AS_OF + timedelta(seconds=seconds)).replace(tzinfo=None),
                available_at=(AS_OF + timedelta(seconds=seconds + 1)).replace(tzinfo=None),
                bid=9.48, ask=9.49, limit_down=8.55, limit_up=10.45, quality='good'))
        session.commit()

    submitted = _submit(isolated_db, proposal)
    assert submitted['status'] == 'submitted', submitted

    _service(isolated_db).halt(_scope(paper_id), reason='ledger mismatch found', now=AS_OF)

    with patch('src.trading.market_replay._utc_now', return_value=AS_OF + timedelta(seconds=12)):
        outcome = MarketReplay(isolated_db).run_order(submitted['order_id'])
    assert outcome == {'status': 'wait', 'reason': 'safety_state_unavailable'}
    with isolated_db.get_session() as session:
        assert session.execute(select(func.count()).select_from(PaperFillRecord)).scalar_one() == 0


# ----------------------------------------------------------------------
# State graph
# ----------------------------------------------------------------------
@pytest.mark.parametrize('target', ['LIVE_CONFIRM_ONLY', 'LIVE_LIMITED_AUTO'])
def test_live_execution_states_are_refused_in_every_case(isolated_db, target):
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    for start_mode in ('LIVE_DISABLED', 'PAPER_VALIDATION', 'HALTED'):
        _set_mode(isolated_db, scope, start_mode)

        with pytest.raises(SafetyTransitionRejected) as excinfo:
            service.transition(scope, target, reason='attempt live', actor='local_user', now=AS_OF)
        assert excinfo.value.code == 'live_execution_not_available'
        assert _safety_row(isolated_db, scope).mode == start_mode


def test_state_graph_refuses_edges_outside_the_v1_allowlist(isolated_db):
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    _set_mode(isolated_db, scope, 'PAPER_VALIDATION')

    with pytest.raises(SafetyTransitionRejected) as excinfo:
        service.transition(scope, 'LIVE_DISABLED', reason='downgrade', actor='local_user', now=AS_OF)
    assert excinfo.value.code == 'transition_not_allowed'
    assert _safety_row(isolated_db, scope).mode == 'PAPER_VALIDATION'


def test_paper_eligible_requires_a_real_acceptance_report_and_records_handoff(isolated_db):
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    with pytest.raises(SafetyTransitionRejected) as excinfo:
        service.promote_to_paper_eligible(scope, reason='claim eligible', actor='local_user', now=AS_OF)
    assert excinfo.value.code == 'acceptance_report_unavailable'
    assert _safety_row(isolated_db, scope).mode == 'PAPER_VALIDATION'

    rows = _transition_audits(isolated_db, scope)
    assert rows, 'a refused attempt must still be audited'
    payload = json.loads(rows[-1].after_json)
    assert payload['result'] == 'rejected'
    assert payload['code'] == 'acceptance_report_unavailable'
    assert payload['handoff'] == 'task7_paper_acceptance_report'


def test_enable_paper_validation_requires_account_fee_profile_and_reconciliation(isolated_db):
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    _set_mode(isolated_db, scope, 'LIVE_DISABLED')
    with isolated_db.get_session() as session:
        session.query(PaperFeeProfileRecord).filter(
            PaperFeeProfileRecord.account_id == paper_id).delete()
        session.query(PortfolioReconciliationSnapshot).filter(
            PortfolioReconciliationSnapshot.account_id == paper_id).delete()
        session.commit()

    with pytest.raises(SafetyTransitionRejected) as excinfo:
        service.enable_paper_validation(scope, reason='start validation', actor='local_user', now=AS_OF)
    assert excinfo.value.code == 'fee_profile_missing'
    assert _safety_row(isolated_db, scope).mode == 'LIVE_DISABLED'


# ----------------------------------------------------------------------
# Halt, explicit reset, and no automatic recovery
# ----------------------------------------------------------------------
def test_halt_then_explicit_reset_and_no_automatic_recovery(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    service.halt(scope, reason='broker disconnect', actor='local_user', now=AS_OF)
    assert _safety_row(isolated_db, scope).mode == 'HALTED'

    blocked = _submit(isolated_db, proposal)
    assert blocked['status'] == 'rejected'
    assert 'ACCOUNT_SAFETY_HALTED' in blocked['reason_codes']

    with pytest.raises(SafetyTransitionRejected) as excinfo:
        service.reset(scope, reason='   ', actor='local_user', now=AS_OF)
    assert excinfo.value.code == 'reason_required'
    assert _safety_row(isolated_db, scope).mode == 'HALTED'

    service.reset(scope, reason='reconciled with the broker', actor='local_user', now=AS_OF)
    assert _safety_row(isolated_db, scope).mode == 'LIVE_DISABLED'

    # A reset never restores paper trading by itself, and never disarms the latch.
    from dataclasses import replace
    fresh = _insert_proposal(isolated_db, replace(proposal, proposal_id='prop-cn-after-reset'))
    still_blocked = _submit(isolated_db, fresh)
    assert still_blocked['status'] == 'rejected'
    assert 'ACCOUNT_SAFETY_NOT_PAPER_ENABLED' in still_blocked['reason_codes']


def test_kill_switch_stays_latched_until_explicitly_released(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)

    service.activate_kill_switch('global', reason='emergency stop', now=AS_OF)
    assert _safety_row(isolated_db, 'global').kill_switch is True

    service.halt('global', reason='incident', actor='local_user', now=AS_OF)
    service.reset('global', reason='incident reviewed', actor='local_user', now=AS_OF)
    assert _safety_row(isolated_db, 'global').kill_switch is True
    result = _submit(isolated_db, proposal)
    assert result['status'] == 'rejected'
    assert 'GLOBAL_KILL_SWITCH_ACTIVE' in result['reason_codes']

    service.release_kill_switch('global', reason='incident closed', actor='local_user', now=AS_OF)
    assert _safety_row(isolated_db, 'global').kill_switch is False


# ----------------------------------------------------------------------
# Audit, actor authority, atomicity, and storage faults
# ----------------------------------------------------------------------
def test_every_accepted_and_rejected_attempt_is_audited(isolated_db):
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    service.halt(scope, reason='first halt', actor='local_user', now=AS_OF)
    with pytest.raises(SafetyTransitionRejected):
        service.enable_paper_validation(scope, reason='illegal edge', actor='local_user', now=AS_OF)

    rows = _transition_audits(isolated_db, scope)
    assert len(rows) == 2
    accepted, rejected = rows
    assert json.loads(accepted.before_json)['mode'] == 'PAPER_VALIDATION'
    assert json.loads(accepted.after_json)['mode'] == 'HALTED'
    assert json.loads(accepted.after_json)['result'] == 'accepted'
    assert json.loads(accepted.after_json)['reason'] == 'first halt'
    assert accepted.actor == 'local_user'
    assert json.loads(rejected.after_json)['result'] == 'rejected'
    assert json.loads(rejected.after_json)['code'] == 'transition_not_allowed'
    assert rejected.actor == 'local_user'


def test_a_model_actor_cannot_change_the_safety_state(isolated_db):
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    with pytest.raises(SafetyTransitionRejected) as excinfo:
        service.halt(scope, reason='model asked', actor='model', now=AS_OF)
    assert excinfo.value.code == 'invalid_actor'
    assert _safety_row(isolated_db, scope).mode == 'PAPER_VALIDATION'

    rows = _transition_audits(isolated_db, scope)
    assert len(rows) == 1
    assert rows[0].actor == 'system'
    payload = json.loads(rows[0].after_json)
    assert payload['result'] == 'rejected'
    assert payload['code'] == 'invalid_actor'
    assert payload['attempted_actor'] == 'model'


def test_late_audit_failure_rolls_back_the_state_change(isolated_db):
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    def fail(mapper, connection, target):
        if target.action == 'safety_transition':
            raise RuntimeError('late audit failure')

    event.listen(TradingAuditRecord, 'before_insert', fail)
    try:
        with pytest.raises(RuntimeError, match='late audit failure'):
            service.halt(scope, reason='audit will fail', actor='local_user', now=AS_OF)
    finally:
        event.remove(TradingAuditRecord, 'before_insert', fail)

    assert _safety_row(isolated_db, scope).mode == 'PAPER_VALIDATION'
    assert _transition_audits(isolated_db, scope) == []


def test_storage_failure_is_reported_and_never_claimed_as_persisted(isolated_db):
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    from sqlalchemy.exc import OperationalError
    import src.services.trading_safety_service as module

    def broken(*args, **kwargs):
        raise OperationalError('UPDATE paper_trading_safety_states', {},
                               Exception('unable to write database file'))

    with patch.object(module, 'upsert_safety_state', broken):
        with pytest.raises(SafetyStateStorageError):
            service.halt(scope, reason='storage broken', actor='local_user', now=AS_OF)

    assert _safety_row(isolated_db, scope).mode == 'PAPER_VALIDATION'

    with patch.object(module, 'load_safety_state', broken):
        with pytest.raises(SafetyStateStorageError):
            service.read_state(scope)


def test_unknown_or_missing_safety_state_fails_closed(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)

    with isolated_db.get_session() as session:
        session.query(TradingSafetyStateRecord).filter(
            TradingSafetyStateRecord.scope_key == 'global').delete()
        session.commit()

    result = _submit(isolated_db, proposal)
    assert result['status'] == 'rejected'
    assert 'MISSING_GLOBAL_SAFETY_STATE' in result['reason_codes']


def test_kill_switch_is_visible_to_a_second_connection_and_orders_before_submission(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)

    # A preview taken before the emergency stop is still allowed ...
    original = TradingContextService.build_context_with_provenance

    def synthetic(self, prop, **kwargs):
        kwargs.setdefault('market_events', _cn_market_events())
        kwargs.setdefault('session_limits', (8.55, 10.45))
        return original(self, prop, **kwargs)

    with patch.object(TradingContextService, 'build_context_with_provenance', synthetic):
        preview = TradingContextService(isolated_db).build_context(
            proposal, as_of=AS_OF, market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    from src.trading.risk_gate import RiskGate
    assert RiskGate().evaluate(proposal, preview).allowed

    # ... and the latch is visible to an independent connection.
    service.activate_kill_switch('global', reason='emergency stop', now=AS_OF)
    with isolated_db._engine.connect() as connection:
        seen = connection.execute(
            select(TradingSafetyStateRecord.kill_switch).where(
                TradingSafetyStateRecord.scope_key == 'global')).scalar_one()
    assert seen is True

    # The submission that follows the latch is refused.
    result = _submit(isolated_db, proposal)
    assert result['status'] == 'rejected'
    assert 'GLOBAL_KILL_SWITCH_ACTIVE' in result['reason_codes']


def test_repeated_attempts_each_leave_their_own_audit_trail(isolated_db):
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    for index in range(3):
        with pytest.raises(SafetyTransitionRejected):
            service.enable_paper_validation(scope, reason='attempt {0}'.format(index),
                                            actor='local_user', now=AS_OF)

    rows = _transition_audits(isolated_db, scope)
    assert len(rows) == 3
    assert len({row.event_key for row in rows}) == 3
    assert [json.loads(row.after_json)['reason'] for row in rows] == [
        'attempt 0', 'attempt 1', 'attempt 2']


def test_kill_switch_does_not_retract_an_already_submitted_order(isolated_db):
    """The latch blocks new orders; it never rewrites accepted history."""
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    submitted = _submit(isolated_db, proposal)
    assert submitted['status'] == 'submitted', submitted

    _service(isolated_db).activate_kill_switch('global', reason='emergency stop', now=AS_OF)

    with isolated_db.get_session() as session:
        order = session.execute(
            select(PaperOrderRecord).where(PaperOrderRecord.order_id == submitted['order_id'])
        ).scalar_one()
        assert order.status == 'submitted'


def test_unknown_safety_state_blocks_matching_as_well_as_submission(isolated_db):
    """An unreadable or absent safety state must close both entries."""
    from src.trading.market_replay import MarketReplay
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        fee = session.execute(
            select(PaperFeeProfileRecord).where(PaperFeeProfileRecord.account_id == paper_id)
        ).scalar_one()
        policy = json.loads(fee.policy_json)
        policy['tick'] = '0.01'
        policy['currency_places'] = 2
        fee.policy_json = json.dumps(policy, sort_keys=True, separators=(',', ':'))
        fee.version_hash = hashlib.sha256(fee.policy_json.encode()).hexdigest()
        fee.updated_at = (AS_OF - timedelta(seconds=20)).replace(tzinfo=None)
        for name, seconds in [('before', -10), ('after', 10)]:
            session.add(PaperQuoteEventRecord(
                event_id=name, market='cn', symbol='600519', source='synthetic-test',
                event_at=(AS_OF + timedelta(seconds=seconds)).replace(tzinfo=None),
                available_at=(AS_OF + timedelta(seconds=seconds + 1)).replace(tzinfo=None),
                bid=9.48, ask=9.49, limit_down=8.55, limit_up=10.45, quality='good'))
        session.commit()

    submitted = _submit(isolated_db, proposal)
    assert submitted['status'] == 'submitted', submitted

    # The account safety row disappears: the state is unknown, so both entries close.
    with isolated_db.get_session() as session:
        session.query(TradingSafetyStateRecord).filter(
            TradingSafetyStateRecord.scope_key == _scope(paper_id)).delete()
        session.commit()

    with patch('src.trading.market_replay._utc_now', return_value=AS_OF + timedelta(seconds=12)):
        outcome = MarketReplay(isolated_db).run_order(submitted['order_id'])
    assert outcome == {'status': 'wait', 'reason': 'safety_state_unavailable'}
    with isolated_db.get_session() as session:
        assert session.execute(select(func.count()).select_from(PaperFillRecord)).scalar_one() == 0

    from dataclasses import replace
    fresh = _insert_proposal(isolated_db, replace(proposal, proposal_id='prop-cn-unknown-state'))
    rejected = _submit(isolated_db, fresh)
    assert rejected['status'] == 'rejected'
    assert 'MISSING_ACCOUNT_SAFETY_STATE' in rejected['reason_codes']


# ----------------------------------------------------------------------
# Manual recovery: only a local operator may enable or resume trading
# ----------------------------------------------------------------------
def test_system_cannot_reset_a_halted_scope(isolated_db):
    """An automatic actor may stop trading, but it can never resume it."""
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    service.halt(scope, reason='blocking reconciliation detected', actor='system', now=AS_OF)
    assert _safety_row(isolated_db, scope).mode == 'HALTED'

    with pytest.raises(SafetyTransitionRejected) as excinfo:
        service.reset(scope, reason='automatic recovery attempt', actor='system', now=AS_OF)
    assert excinfo.value.code == 'automatic_resume_not_allowed'
    assert _safety_row(isolated_db, scope).mode == 'HALTED'

    # The generic transition entry refuses it too, not only reset().
    with pytest.raises(SafetyTransitionRejected) as excinfo:
        service.transition(scope, 'LIVE_DISABLED', reason='automatic recovery attempt',
                           actor='system', now=AS_OF)
    assert excinfo.value.code == 'automatic_resume_not_allowed'
    assert _safety_row(isolated_db, scope).mode == 'HALTED'

    rows = _transition_audits(isolated_db, scope)
    rejected = [row for row in rows if json.loads(row.after_json)['result'] == 'rejected']
    assert len(rejected) == 2
    assert rejected[-1].actor == 'system'
    assert json.loads(rejected[-1].after_json)['code'] == 'automatic_resume_not_allowed'


def test_system_cannot_release_the_kill_switch(isolated_db):
    """The latch is released by a human, never by an automatic actor."""
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)

    service.activate_kill_switch('global', reason='emergency stop', actor='system', now=AS_OF)
    assert _safety_row(isolated_db, 'global').kill_switch is True

    with pytest.raises(SafetyTransitionRejected) as excinfo:
        service.release_kill_switch('global', reason='automatic release attempt',
                                    actor='system', now=AS_OF)
    assert excinfo.value.code == 'automatic_release_not_allowed'
    assert _safety_row(isolated_db, 'global').kill_switch is True

    rows = _transition_audits(isolated_db, 'global')
    rejected = [row for row in rows if json.loads(row.after_json)['result'] == 'rejected']
    assert len(rejected) == 1
    assert json.loads(rejected[-1].after_json)['code'] == 'automatic_release_not_allowed'


def test_system_may_still_stop_trading(isolated_db):
    """Automatic halt and the emergency stop stay available to the system actor."""
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    halted = service.halt(scope, reason='blocking reconciliation', actor='system', now=AS_OF)
    assert halted['accepted'] is True
    assert _safety_row(isolated_db, scope).mode == 'HALTED'

    engaged = service.activate_kill_switch(scope, reason='emergency stop', actor='system', now=AS_OF)
    assert engaged['accepted'] is True
    assert _safety_row(isolated_db, scope).kill_switch is True


def test_system_cannot_enable_paper_validation(isolated_db):
    """Enabling paper trading is a user act, not an automatic one."""
    paper_id, _proposal = _setup_full_cn_world(isolated_db)
    service = _service(isolated_db)
    scope = _scope(paper_id)

    _set_mode(isolated_db, scope, 'LIVE_DISABLED')
    with pytest.raises(SafetyTransitionRejected) as excinfo:
        service.enable_paper_validation(scope, reason='automatic enable attempt',
                                        actor='system', now=AS_OF)
    assert excinfo.value.code == 'automatic_resume_not_allowed'
    assert _safety_row(isolated_db, scope).mode == 'LIVE_DISABLED'

    # The same scope can still be enabled by a local operator.
    service.enable_paper_validation(scope, reason='operator starts validation',
                                    actor='local_user', now=AS_OF)
    assert _safety_row(isolated_db, scope).mode == 'PAPER_VALIDATION'


# ----------------------------------------------------------------------
# Kill switch vs the real matching path, across an isolated SQLite reopen
# ----------------------------------------------------------------------
def _prepare_matching_fixture(db, paper_id):
    """Round the fee policy and persist quotes that are eligible after submission."""
    with db.get_session() as session:
        fee = session.execute(
            select(PaperFeeProfileRecord).where(PaperFeeProfileRecord.account_id == paper_id)
        ).scalar_one()
        policy = json.loads(fee.policy_json)
        policy['tick'] = '0.01'
        policy['currency_places'] = 2
        fee.policy_json = json.dumps(policy, sort_keys=True, separators=(',', ':'))
        fee.version_hash = hashlib.sha256(fee.policy_json.encode()).hexdigest()
        fee.updated_at = (AS_OF - timedelta(seconds=20)).replace(tzinfo=None)
        for name, seconds in [('before', -10), ('after', 10)]:
            session.add(PaperQuoteEventRecord(
                event_id='kill-switch-' + name, market='cn', symbol='600519',
                source='synthetic-test',
                event_at=(AS_OF + timedelta(seconds=seconds)).replace(tzinfo=None),
                available_at=(AS_OF + timedelta(seconds=seconds + 1)).replace(tzinfo=None),
                bid=9.48, ask=9.49, limit_down=8.55, limit_up=10.45, quality='good'))
        session.commit()


def _fill_and_trade_counts(db):
    with db.get_session() as session:
        fills = session.execute(select(func.count()).select_from(PaperFillRecord)).scalar_one()
        trades = session.execute(select(func.count()).select_from(PortfolioTrade)).scalar_one()
    return fills, trades


def test_qualifying_persisted_quote_fills_when_no_kill_switch_is_engaged(isolated_db):
    """Control: the fixture really is a qualifying order, so a later refusal is meaningful."""
    from src.trading.market_replay import MarketReplay
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    _prepare_matching_fixture(isolated_db, paper_id)
    fills_before, trades_before = _fill_and_trade_counts(isolated_db)

    submitted = _submit(isolated_db, proposal)
    assert submitted['status'] == 'submitted', submitted

    with patch('src.trading.market_replay._utc_now', return_value=AS_OF + timedelta(seconds=12)):
        outcome = MarketReplay(isolated_db).run_order(submitted['order_id'])
    assert outcome['status'] == 'filled', outcome
    assert _fill_and_trade_counts(isolated_db) == (fills_before + 1, trades_before + 1)


@pytest.mark.parametrize('scope_kind', ['global', 'account'])
def test_kill_switch_blocks_matching_after_reopen_and_manual_release_restores_it(
        isolated_db, scope_kind):
    """An engaged latch closes the matching path, even after the database is reopened."""
    from src.trading.market_replay import MarketReplay
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    scope = 'global' if scope_kind == 'global' else _scope(paper_id)
    _prepare_matching_fixture(isolated_db, paper_id)
    fills_before, trades_before = _fill_and_trade_counts(isolated_db)

    submitted = _submit(isolated_db, proposal)
    assert submitted['status'] == 'submitted', submitted

    service = _service(isolated_db)
    service.activate_kill_switch(scope, reason='emergency stop', actor='local_user', now=AS_OF)
    row = _safety_row(isolated_db, scope)
    assert row.kill_switch is True
    assert row.mode == 'PAPER_VALIDATION', 'the latch does not change the mode'

    # Reopen the isolated database: the latched kill switch must still block matching.
    from src.config import Config
    from src.storage import DatabaseManager
    DatabaseManager.reset_instance()
    Config.reset_instance()
    reopened = DatabaseManager.get_instance()
    assert _service(reopened).read_state(scope)['kill_switch'] is True

    with patch('src.trading.market_replay._utc_now', return_value=AS_OF + timedelta(seconds=12)):
        outcome = MarketReplay(reopened).run_order(submitted['order_id'])
    assert outcome == {'status': 'wait', 'reason': 'safety_state_unavailable'}
    assert _fill_and_trade_counts(reopened) == (fills_before, trades_before)
    with reopened.get_session() as session:
        order = session.execute(
            select(PaperOrderRecord).where(PaperOrderRecord.order_id == submitted['order_id'])
        ).scalar_one()
        assert order.status == 'submitted'

    # Only a local operator may release the latch; trading resumes afterwards.
    _service(reopened).release_kill_switch(scope, reason='incident closed',
                                          actor='local_user', now=AS_OF)
    released = _safety_row(reopened, scope)
    assert released.kill_switch is False
    assert released.mode == 'PAPER_VALIDATION'

    with patch('src.trading.market_replay._utc_now', return_value=AS_OF + timedelta(seconds=12)):
        outcome = MarketReplay(reopened).run_order(submitted['order_id'])
    assert outcome['status'] == 'filled', outcome
    assert _fill_and_trade_counts(reopened) == (fills_before + 1, trades_before + 1)
