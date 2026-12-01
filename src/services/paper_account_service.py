"""Create isolated paper accounts from a reconciled ledger snapshot."""
import hashlib
import json
import math
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from src.repositories.paper_trading_repo import PaperTradingRepository
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.portfolio_service import PortfolioService
from src.storage import (DatabaseManager, PaperAccountLinkRecord, PaperFeeProfileRecord, PortfolioAccount,
    PortfolioReconciliationSnapshot, TradingSafetyStateRecord, TradingAuditRecord)
from src.trading.fee_models import PaperFeePolicy


class PaperAccountNotFoundError(ValueError):
    """The requested account is outside paper trading."""


class PaperAccountService:
    def __init__(self, db_manager=None):
        self.db = db_manager or DatabaseManager.get_instance()
        self.repo = PortfolioRepository(self.db)

    def list_accounts(self):
        """Return active paper accounts with their persisted snapshot provenance."""
        query = (
            select(
                PortfolioAccount.id,
                PortfolioAccount.name,
                PortfolioAccount.market,
                PortfolioAccount.base_currency,
                PaperAccountLinkRecord.source_account_id,
                PaperAccountLinkRecord.snapshot_date,
            )
            .join(PaperAccountLinkRecord, PaperAccountLinkRecord.paper_account_id == PortfolioAccount.id)
            .where(PortfolioAccount.broker == "paper", PortfolioAccount.is_active.is_(True))
            .order_by(PortfolioAccount.id)
        )
        with self.db.get_session() as session:
            return [dict(row) for row in session.execute(query).mappings()]

    def get_fee_profile(self, account_id: int) -> dict | None:
        with self.db.get_session() as session:
            self._require_paper_account(session, account_id)
            profile = session.scalars(
                select(PaperFeeProfileRecord).where(
                    PaperFeeProfileRecord.account_id == account_id,
                    PaperFeeProfileRecord.active.is_(True),
                ).order_by(PaperFeeProfileRecord.effective_date.desc(), PaperFeeProfileRecord.id.desc())
            ).first()
            return self._fee_profile_payload(profile) if profile is not None else None

    def put_fee_profile(self, account_id: int, effective_date: date, policy: dict) -> dict:
        PaperFeePolicy.from_policy_json(policy)
        content = {
            key: format(value.normalize(), 'f') if isinstance(value, Decimal) else value
            for key, value in policy.items()
        }
        content['effective_date'] = effective_date.isoformat()
        canonical = json.dumps(content, sort_keys=True, separators=(',', ':'), allow_nan=False)
        digest = hashlib.sha256(canonical.encode('utf-8')).hexdigest()
        with self.repo.portfolio_write_session() as session:
            account = self._require_paper_account(session, account_id)
            currency = {'cn': 'CNY', 'hk': 'HKD'}.get(account.market)
            if currency is None or policy['currency'] != currency:
                raise ValueError('fee currency does not match the paper market')
            now = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
            if effective_date > now.date():
                raise ValueError('fee profile cannot become active before its effective date')

            profiles = list(session.scalars(select(PaperFeeProfileRecord).where(
                PaperFeeProfileRecord.account_id == account_id,
                (PaperFeeProfileRecord.active.is_(True) | (PaperFeeProfileRecord.version_hash == digest)),
            )))
            profile = next((row for row in profiles if row.version_hash == digest), None)
            if profile is not None and profile.policy_json != canonical:
                raise ValueError('fee profile version content does not match')
            if profile is not None and profile.active and len(profiles) == 1:
                return self._fee_profile_payload(profile)

            for previous in profiles:
                if previous is not profile and previous.active:
                    previous.active = False
                    previous.updated_at = now
            if profile is None:
                profile = PaperFeeProfileRecord(
                    account_id=account_id, version_hash=digest, policy_json=canonical,
                    effective_date=effective_date, created_at=now, updated_at=now, active=True,
                )
                session.add(profile)
            else:
                profile.active = True
                profile.updated_at = now
            session.add(TradingAuditRecord(
                event_key=f'paper-fee:{account_id}:{uuid4().hex}', actor='paper',
                entity=f'paper-account:{account_id}', action='fee_profile_changed',
                after_json=json.dumps({'version_hash': digest, 'effective_date': effective_date.isoformat()}),
                created_at=now,
            ))
            session.flush()
            return self._fee_profile_payload(profile)

    @staticmethod
    def _require_paper_account(session, account_id: int) -> PortfolioAccount:
        account = session.get(PortfolioAccount, account_id)
        if account is None or account.broker != 'paper' or not account.is_active:
            raise PaperAccountNotFoundError('active paper account not found')
        return account

    @staticmethod
    def _fee_profile_payload(profile: PaperFeeProfileRecord) -> dict:
        if hashlib.sha256(profile.policy_json.encode('utf-8')).hexdigest() != profile.version_hash:
            raise ValueError('fee profile version hash does not match')
        policy = json.loads(profile.policy_json)
        if not isinstance(policy, dict):
            raise ValueError('fee profile policy must be an object')
        policy.pop('effective_date', None)
        return {
            'account_id': profile.account_id, 'effective_date': profile.effective_date,
            'version_hash': profile.version_hash, 'policy': policy,
        }

    def create_from_snapshot(self, source_account_id: int, as_of: date):
        if not isinstance(as_of, date) or isinstance(as_of, datetime):
            raise ValueError('as_of must be a date')
        with self.repo.portfolio_write_session() as session:
            source = self.repo.get_account_in_session(session=session, account_id=source_account_id)
            if source is None or not source.is_active or source.broker == 'paper':
                raise ValueError('active non-paper source account required')
            day_start = datetime.combine(as_of, time.min)
            reconciliation = session.execute(select(PortfolioReconciliationSnapshot).where(
                PortfolioReconciliationSnapshot.account_id == source_account_id,
                PortfolioReconciliationSnapshot.as_of >= day_start,
                PortfolioReconciliationSnapshot.as_of < day_start + timedelta(days=1),
            ).order_by(PortfolioReconciliationSnapshot.as_of.desc(), PortfolioReconciliationSnapshot.id.desc()).limit(1)).scalar_one_or_none()
            if reconciliation is None or reconciliation.status not in ('matched', 'warning'):
                raise ValueError('non-blocking reconciliation required for snapshot date')
            repo = PaperTradingRepository(session, self.db)
            replay = PortfolioService(repo)._replay_account(account=source, as_of_date=as_of,
                cost_method='avg', include_realtime=False, unvalued=True)
            try:
                checked = json.loads(reconciliation.calculated_snapshot_json)
                if checked.get('as_of') != as_of.isoformat():
                    raise ValueError('reconciliation date mismatch')
                self._verify_reconciled(replay, checked)
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ValueError('reconciliation does not match current ledger') from exc
            payload = {'source_account_id': source_account_id, 'as_of': as_of.isoformat(),
                       'cash_by_currency': replay['cash_by_currency'], 'positions': replay['positions']}
            canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False)
            digest = hashlib.sha256(canonical.encode('utf-8')).hexdigest()
            existing = session.execute(select(PaperAccountLinkRecord).where(
                PaperAccountLinkRecord.source_account_id == source_account_id,
                PaperAccountLinkRecord.snapshot_hash == digest)).scalar_one_or_none()
            if existing is not None:
                account = session.get(PortfolioAccount, existing.paper_account_id)
                if account is not None and account.broker == 'paper' and account.is_active:
                    baseline_id = session.scalar(select(PortfolioReconciliationSnapshot.id).where(
                        PortfolioReconciliationSnapshot.account_id == account.id,
                    ).limit(1))
                    if baseline_id is None:
                        self._record_opening_baseline(repo, account, reconciliation, checked)
                        session.add(TradingAuditRecord(
                            event_key=f'paper-baseline-restored:{account.id}',
                            actor='paper_account_service', entity=f'account:{account.id}',
                            action='restore_opening_reconciliation',
                            after_json=json.dumps({'source_reconciliation_id': reconciliation.id}),
                        ))
                return existing.paper_account_id
            account = PortfolioAccount(owner_id=source.owner_id, name=f'Paper {source.name}'[:64],
                broker='paper', market=source.market, base_currency=source.base_currency, is_active=True)
            session.add(account)
            session.flush()
            for currency, amount in sorted(replay['cash_by_currency'].items()):
                if not math.isfinite(amount) or amount < 0:
                    raise ValueError('invalid opening cash')
                repo.add_opening_cash_in_session(session=session, values={'account_id': account.id,
                    'currency': currency, 'effective_date': as_of, 'amount': amount})
            for item in replay['positions']:
                if not (math.isfinite(item['quantity']) and item['quantity'] > 0 and math.isfinite(item['avg_cost']) and item['avg_cost'] >= 0):
                    raise ValueError('invalid opening position')
                repo.add_opening_position_in_session(session=session, values={'account_id': account.id,
                    'market': item['market'], 'symbol': item['symbol'], 'effective_date': as_of,
                    'quantity': item['quantity'], 'unit_cost': item['avg_cost']})
            self._record_opening_baseline(repo, account, reconciliation, checked)
            session.add(PaperAccountLinkRecord(paper_account_id=account.id, source_account_id=source_account_id,
                snapshot_hash=digest, snapshot_date=as_of))
            session.add(TradingSafetyStateRecord(scope_key=f'account:{account.id}', mode='LIVE_DISABLED',
                kill_switch=False, version=1))
            session.add(TradingAuditRecord(event_key=f'paper-account-created:{account.id}',
                actor='paper_account_service', entity=f'account:{account.id}', action='create',
                after_json=json.dumps({'source_account_id': source_account_id,
                                       'source_reconciliation_id': reconciliation.id, 'snapshot_hash': digest,
                                       'snapshot_date': as_of.isoformat()}, sort_keys=True)))
            session.flush()
            return account.id

    def _record_opening_baseline(self, repo, account, reconciliation, checked):
        cloned = PortfolioService(repo)._replay_account(
            account=account, as_of_date=reconciliation.as_of.date(), cost_method='avg',
            include_realtime=False, unvalued=True,
        )
        self._verify_reconciled(cloned, checked)
        repo.session.add(PortfolioReconciliationSnapshot(
            account_id=account.id, as_of=reconciliation.as_of,
            broker_snapshot_json=reconciliation.broker_snapshot_json,
            calculated_snapshot_json=reconciliation.calculated_snapshot_json,
            differences_json=reconciliation.differences_json, status=reconciliation.status,
        ))

    @staticmethod
    def _verify_reconciled(replay, checked):
        cash = checked['cash_by_currency']
        positions = checked['positions']
        if not isinstance(cash, dict) or not isinstance(positions, list):
            raise ValueError('invalid reconciliation')
        actual_cash = replay['cash_by_currency']
        for currency in set(cash) | set(actual_cash):
            a, b = float(cash.get(currency, 0)), float(actual_cash.get(currency, 0))
            if not math.isfinite(a) or not math.isfinite(b) or abs(a - b) > 1e-8:
                raise ValueError('cash changed')
        def index(rows):
            result = {}
            for row in rows:
                key = (row['market'], row['symbol'], row['currency'])
                if key in result:
                    raise ValueError('duplicate position')
                qty, cost = float(row['quantity']), float(row['avg_cost'])
                if not math.isfinite(qty) or not math.isfinite(cost):
                    raise ValueError('nonfinite position')
                result[key] = (qty, cost)
            return result
        observed, current = index(positions), index(replay['positions'])
        if observed.keys() != current.keys():
            raise ValueError('positions changed')
        for key in current:
            if any(abs(a - b) > 1e-8 for a, b in zip(observed[key], current[key])):
                raise ValueError('position changed')
