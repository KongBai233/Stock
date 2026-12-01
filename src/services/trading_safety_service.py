"""Audited V1 paper-trading safety state, kill switch, and explicit manual reset.

This service owns the paper safety state rows (``paper_trading_safety_states``)
and their audit trail (``paper_trading_audit``). It deliberately never consults
market data, reconciliation freshness, consensus, or provider health: an
operator must be able to stop trading even while upstream systems are degraded.

Safety rules enforced here:

* only ``local_user`` and ``system`` may change a safety state; a model or
  backend actor can never move the safety state;
* ``system`` may only stop trading: it can halt a scope and engage the kill
  switch, but it can never enable or resume trading. A reset and a kill
  switch release are ``local_user`` acts, and a refused automatic attempt is
  still audited;
* every attempt that can be persisted, accepted or rejected, is appended to the
  audit trail with the old value, the new value, the actor, the reason, and the
  result;
* the V1 mode graph is closed: ``LIVE_CONFIRM_ONLY`` and ``LIVE_LIMITED_AUTO``
  are refused in every case with ``live_execution_not_available``;
* ``PAPER_ELIGIBLE`` stays unreachable in this stage. Task 7 owns the
  30-session acceptance report, and no forgeable stand-in (a flag, a boolean,
  a caller-supplied verdict) is accepted in its place: the attempt is refused
  and audited with a handoff note instead;
* recovery is never automatic. ``HALTED`` returns to ``LIVE_DISABLED`` only
  through an explicit, reasoned reset, and a reset does not disarm the kill
  switch. Only ``local_user`` may perform that reset, and only ``local_user``
  may release the kill switch.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from src.repositories.paper_trading_repo import load_safety_state, upsert_safety_state
from src.repositories.portfolio_repo import PortfolioRepository
from src.storage import (DatabaseManager, PaperFeeProfileRecord, PortfolioAccount,
                         PortfolioReconciliationSnapshot, TradingAuditRecord,
                         TradingSafetyStateRecord)
from src.trading.contracts import TradingSafetyState

_TZ = timezone(timedelta(hours=8))

GLOBAL_SCOPE = 'global'
ALLOWED_ACTORS = ('local_user', 'system')
# Only a local operator may enable or resume trading. ``system`` may stop
# trading (automatic halt, emergency kill switch) but never resume it:
# recovery is an explicit human act, never an automatic one.
RESUME_ACTOR = 'local_user'

LIVE_ONLY_STATES = (TradingSafetyState.LIVE_CONFIRM_ONLY.value,
                     TradingSafetyState.LIVE_LIMITED_AUTO.value)

# V1 mode graph. Every other pair is refused.
_ALLOWED_TRANSITIONS = frozenset({
    (TradingSafetyState.LIVE_DISABLED.value, TradingSafetyState.PAPER_VALIDATION.value),
    (TradingSafetyState.PAPER_VALIDATION.value, TradingSafetyState.PAPER_ELIGIBLE.value),
    (TradingSafetyState.PAPER_VALIDATION.value, TradingSafetyState.HALTED.value),
    (TradingSafetyState.PAPER_ELIGIBLE.value, TradingSafetyState.HALTED.value),
    (TradingSafetyState.LIVE_DISABLED.value, TradingSafetyState.HALTED.value),
    (TradingSafetyState.HALTED.value, TradingSafetyState.LIVE_DISABLED.value),
})

ACCEPTANCE_REPORT_HANDOFF = 'task7_paper_acceptance_report'


class SafetyStateError(Exception):
    """Base class for safety-state failures."""

    code = 'safety_state_error'


class SafetyTransitionRejected(SafetyStateError):
    """A transition attempt was refused. The persisted state is unchanged."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class SafetyStateStorageError(SafetyStateError):
    """The safety state could not be read or persisted; callers must fail closed."""

    code = 'safety_state_storage_unavailable'


def _local_naive(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('timezone-aware timestamp required')
    return value.astimezone(_TZ).replace(tzinfo=None)


def _snapshot(row: TradingSafetyStateRecord | None) -> dict:
    if row is None:
        return {'mode': None, 'kill_switch': None, 'version': None, 'updated_at': None}
    return {
        'mode': row.mode,
        'kill_switch': bool(row.kill_switch),
        'version': int(row.version or 0),
        'updated_at': row.updated_at.isoformat() if row.updated_at is not None else None,
    }


def _parse_scope(scope_key: str) -> tuple[str, int | None]:
    if not isinstance(scope_key, str) or not scope_key.strip():
        raise SafetyTransitionRejected('invalid_scope', 'scope key must be a nonempty string')
    key = scope_key.strip()
    if key == GLOBAL_SCOPE:
        return key, None
    if key.startswith('account:'):
        suffix = key[len('account:'):]
        if suffix.isdigit() and int(suffix) > 0:
            return key, int(suffix)
    raise SafetyTransitionRejected('invalid_scope', 'unsupported safety scope: {0}'.format(scope_key))


class TradingSafetyService:
    """Owner of the paper safety state machine and its append-only audit trail."""

    def __init__(self, db_manager=None):
        self.db = db_manager or DatabaseManager.get_instance()
        self.repo = PortfolioRepository(self.db)

    # ------------------------------------------------------------------
    # Read side
    # ------------------------------------------------------------------
    def read_state(self, scope_key: str) -> dict | None:
        """Return the persisted scope state, or None when no row exists.

        A storage failure raises ``SafetyStateStorageError`` instead of
        returning None, so a caller can tell "no state" apart from "state could
        not be read" and fail closed in both cases.
        """
        scope, _account_id = _parse_scope(scope_key)
        try:
            with self.db.get_session() as session:
                row = load_safety_state(session, scope)
        except SQLAlchemyError as exc:
            raise SafetyStateStorageError('safety state could not be read') from exc
        return _snapshot(row) if row is not None else None

    def ensure_scope(self, scope_key: str, *, reason: str, actor: str = 'local_user',
                     now: datetime | None = None) -> dict:
        """Create the initial LIVE_DISABLED row for a scope, if it does not exist.

        The global scope row is created by nobody else in the codebase, and the
        risk gate refuses to trade without one. Creating it explicitly keeps
        the closed world fail-closed: the new row starts in LIVE_DISABLED.
        """
        scope, _account_id = _parse_scope(scope_key)
        stamp = _local_naive(now or datetime.now(timezone.utc))
        reason = reason.strip() if isinstance(reason, str) else ''
        try:
            with self.repo.portfolio_write_session() as session:
                row = load_safety_state(session, scope)
                before = _snapshot(row)
                if row is not None:
                    after = before
                    accepted = False
                    code = 'scope_already_initialized'
                    message = 'safety state row already exists for this scope'
                else:
                    row = upsert_safety_state(session, scope, mode='LIVE_DISABLED',
                                              kill_switch=False, reason=reason, version=1,
                                              updated_at=stamp)
                    after = _snapshot(row)
                    accepted = True
                    code = 'scope_initialized'
                    message = 'safety state row initialized in LIVE_DISABLED'
                self._append_audit(session, scope, 'safety_initialize', actor, reason, before,
                                   after, accepted=accepted, code=code, message=message)
                session.flush()
        except SQLAlchemyError as exc:
            raise SafetyStateStorageError('safety scope could not be initialized') from exc
        result = {'scope_key': scope, 'action': 'safety_initialize', 'accepted': accepted,
                  'code': code, 'message': message, 'before': before, 'after': after}
        if not accepted:
            raise SafetyTransitionRejected(code, message)
        return result

    # ------------------------------------------------------------------
    # Write side
    # ------------------------------------------------------------------
    def transition(self, scope_key: str, target_mode: str, *, reason: str,
                   actor: str = 'local_user', now: datetime | None = None) -> dict:
        """Move one scope to ``target_mode`` along the allowed V1 graph.

        Enabling or resuming trading is a ``local_user`` act: a ``system`` actor
        may only halt a scope.
        """
        scope, account_id = _parse_scope(scope_key)
        if target_mode not in {state.value for state in TradingSafetyState}:
            raise SafetyTransitionRejected('unknown_target_state',
                                           'unsupported safety state: {0}'.format(target_mode))
        stamp = _local_naive(now or datetime.now(timezone.utc))
        reason = reason.strip() if isinstance(reason, str) else ''

        def decide(session, row, before, reason_text, actor_value):
            if target_mode in LIVE_ONLY_STATES:
                return False, 'live_execution_not_available', (
                    'live execution safety states are not available in V1'), None
            if actor_value not in ALLOWED_ACTORS:
                return False, 'invalid_actor', (
                    'only {0} may change a safety state'.format(ALLOWED_ACTORS)), None
            if not reason_text:
                return False, 'reason_required', 'a nonempty reason is required', None
            current_mode = row.mode if row is not None else None
            if current_mode is None:
                return False, 'unknown_current_state', (
                    'no safety state row exists for this scope'), None
            if (current_mode, target_mode) not in _ALLOWED_TRANSITIONS:
                return False, 'transition_not_allowed', (
                    '{0} -> {1} is not an allowed V1 transition'.format(current_mode, target_mode)), None
            if (target_mode != TradingSafetyState.HALTED.value
                    and actor_value != RESUME_ACTOR):
                return False, 'automatic_resume_not_allowed', (
                    'only {0} may enable or resume trading'.format(RESUME_ACTOR)), None
            if (current_mode, target_mode) == (TradingSafetyState.LIVE_DISABLED.value,
                                               TradingSafetyState.PAPER_VALIDATION.value):
                ready, ready_code, ready_message = self._paper_ready(session, account_id)
                if not ready:
                    return False, ready_code, ready_message, None
            if (current_mode, target_mode) == (TradingSafetyState.PAPER_VALIDATION.value,
                                               TradingSafetyState.PAPER_ELIGIBLE.value):
                return False, 'acceptance_report_unavailable', (
                    'the 30-session acceptance report is not implemented yet'), None
            version = int(row.version or 0) + 1
            new_state = {'mode': target_mode, 'kill_switch': bool(row.kill_switch),
                         'reason': reason_text, 'version': version, 'updated_at': stamp}
            return True, 'transition_accepted', '{0} -> {1}'.format(current_mode, target_mode), new_state

        return self._apply(scope_key, 'safety_transition', reason=reason, actor=actor,
                           decide=decide, handoff=ACCEPTANCE_REPORT_HANDOFF)

    def enable_paper_validation(self, scope_key: str, *, reason: str,
                                actor: str = 'local_user', now: datetime | None = None) -> dict:
        """LIVE_DISABLED -> PAPER_VALIDATION, gated on paper readiness."""
        return self.transition(scope_key, TradingSafetyState.PAPER_VALIDATION.value,
                               reason=reason, actor=actor, now=now)

    def promote_to_paper_eligible(self, scope_key: str, *, reason: str,
                                   actor: str = 'local_user', now: datetime | None = None) -> dict:
        """PAPER_VALIDATION -> PAPER_ELIGIBLE.

        Task 7 owns the 30-session acceptance report. This stage has no
        verifiable report source, so the transition is refused and audited with
        a handoff note; no caller-supplied verdict can stand in for the report.
        """
        return self.transition(scope_key, TradingSafetyState.PAPER_ELIGIBLE.value,
                               reason=reason, actor=actor, now=now)

    def halt(self, scope_key: str, *, reason: str, actor: str = 'local_user',
             now: datetime | None = None) -> dict:
        """Move a scope to HALTED. Always allowed from a V1 reachable state.

        A ``system`` actor may halt: an automatic stop must never be blocked.
        """
        return self.transition(scope_key, TradingSafetyState.HALTED.value,
                               reason=reason, actor=actor, now=now)

    def reset(self, scope_key: str, *, reason: str, actor: str = 'local_user',
              now: datetime | None = None) -> dict:
        """HALTED -> LIVE_DISABLED through an explicit reset reason.

        The reset never restores a paper-enabled state and never disarms the
        kill switch: recovery stays a sequence of explicit human steps. Only
        ``local_user`` may reset a halted scope.
        """
        return self.transition(scope_key, TradingSafetyState.LIVE_DISABLED.value,
                               reason=reason, actor=actor, now=now)

    def activate_kill_switch(self, scope_key: str, *, reason: str, actor: str = 'local_user',
                             now: datetime | None = None) -> dict:
        """Latch the kill switch. Independent of quotes, reconciliation, and provider health."""
        return self._kill_switch(scope_key, True, reason=reason, actor=actor, now=now)

    def release_kill_switch(self, scope_key: str, *, reason: str, actor: str = 'local_user',
                            now: datetime | None = None) -> dict:
        """Explicitly release the kill switch.

        Never automatic: only ``local_user`` may release the latch.
        """
        return self._kill_switch(scope_key, False, reason=reason, actor=actor, now=now)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _kill_switch(self, scope_key: str, engaged: bool, *, reason: str, actor: str,
                     now: datetime | None) -> dict:
        scope, _account_id = _parse_scope(scope_key)
        stamp = _local_naive(now or datetime.now(timezone.utc))
        reason = reason.strip() if isinstance(reason, str) else ''

        def decide(session, row, before, reason_text, actor_value):
            if actor_value not in ALLOWED_ACTORS:
                return False, 'invalid_actor', (
                    'only {0} may change a safety state'.format(ALLOWED_ACTORS)), None
            if not reason_text:
                return False, 'reason_required', 'a nonempty reason is required', None
            if not engaged and actor_value != RESUME_ACTOR:
                return False, 'automatic_release_not_allowed', (
                    'only {0} may release the kill switch'.format(RESUME_ACTOR)), None
            if row is not None and bool(row.kill_switch) == engaged:
                return False, 'kill_switch_already_in_requested_state', (
                    'kill switch already in the requested state'), None
            mode = row.mode if row is not None else TradingSafetyState.LIVE_DISABLED.value
            version = int(row.version or 0) + 1 if row is not None else 1
            new_state = {'mode': mode, 'kill_switch': engaged, 'reason': reason_text,
                         'version': version, 'updated_at': stamp}
            code = 'kill_switch_engaged' if engaged else 'kill_switch_released'
            return True, code, ('kill switch engaged' if engaged else 'kill switch released'), new_state

        return self._apply(scope_key, 'kill_switch', reason=reason, actor=actor, decide=decide)

    def _apply(self, scope_key: str, action: str, *, reason: str, actor: str,
               decide, handoff: str | None = None) -> dict:
        scope, _account_id = _parse_scope(scope_key)
        try:
            with self.repo.portfolio_write_session() as session:
                row = load_safety_state(session, scope)
                before = _snapshot(row)
                accepted, code, message, new_state = decide(session, row, before, reason, actor)
                after = before
                if accepted and new_state is not None:
                    row = upsert_safety_state(session, scope, **new_state)
                    after = _snapshot(row)
                note = handoff if (not accepted and code == 'acceptance_report_unavailable') else None
                self._append_audit(session, scope, action, actor, reason, before, after,
                                   accepted=accepted, code=code, message=message, handoff=note)
                session.flush()
        except SQLAlchemyError as exc:
            raise SafetyStateStorageError('safety state change could not be persisted') from exc
        result = {'scope_key': scope, 'action': action, 'accepted': accepted, 'code': code,
                  'message': message, 'before': before, 'after': after}
        if not accepted:
            raise SafetyTransitionRejected(code, message)
        return result

    def _paper_ready(self, session, account_id: int | None) -> tuple[bool, str, str]:
        """Check that a paper account, fee profile, and baseline reconciliation exist."""
        if account_id is None:
            accounts = session.execute(
                select(PortfolioAccount).where(
                    PortfolioAccount.broker == 'paper', PortfolioAccount.is_active.is_(True))
            ).scalars().all()
            if not accounts:
                return False, 'paper_account_missing', 'no active paper account exists'
            for account in accounts:
                ready, code, message = self._account_ready(session, account.id)
                if ready:
                    return True, code, message
            return False, 'paper_account_not_ready', (
                'no active paper account is ready for paper validation')
        return self._account_ready(session, account_id)

    @staticmethod
    def _account_ready(session, account_id: int) -> tuple[bool, str, str]:
        account = session.get(PortfolioAccount, account_id)
        if account is None:
            return False, 'paper_account_missing', 'paper account does not exist'
        if account.broker != 'paper' or not account.is_active:
            return False, 'paper_account_not_ready', 'paper account is not an active paper account'
        fee = session.execute(
            select(PaperFeeProfileRecord).where(
                PaperFeeProfileRecord.account_id == account_id,
                PaperFeeProfileRecord.active.is_(True))
        ).scalars().first()
        if fee is None:
            return False, 'fee_profile_missing', 'no active fee profile exists for the paper account'
        reconciliation = session.execute(
            select(PortfolioReconciliationSnapshot).where(
                PortfolioReconciliationSnapshot.account_id == account_id)
            .order_by(PortfolioReconciliationSnapshot.as_of.desc(),
                      PortfolioReconciliationSnapshot.id.desc()).limit(1)
        ).scalar_one_or_none()
        if reconciliation is None:
            return False, 'baseline_reconciliation_missing', 'no baseline reconciliation exists'
        if reconciliation.status not in ('matched', 'warning'):
            return False, 'baseline_reconciliation_blocking', 'the baseline reconciliation is blocking'
        return True, 'paper_ready', 'paper account is ready'

    @staticmethod
    def _append_audit(session, scope: str, action: str, actor: str, reason: str, before: dict,
                      after: dict, *, accepted: bool, code: str, message: str,
                      handoff: str | None = None) -> None:
        """Append one audit row describing the attempt, whoever made it."""
        recorded_actor = actor if actor in ALLOWED_ACTORS else 'system'
        payload = {'result': 'accepted' if accepted else 'rejected', 'code': code,
                   'message': message, 'reason': reason}
        if recorded_actor != actor:
            # An untrusted actor never owns a safety transition; the attempt is
            # still recorded, attributed to the system, with the requester named.
            payload['attempted_actor'] = actor
        if handoff:
            payload['handoff'] = handoff
        session.add(TradingAuditRecord(
            event_key='safety:{0}:{1}:{2}'.format(action, scope, uuid4().hex),
            actor=recorded_actor,
            entity=scope,
            action=action,
            before_json=json.dumps(before, sort_keys=True, separators=(',', ':')),
            after_json=json.dumps(dict(after, **payload), sort_keys=True, separators=(',', ':')),
        ))
