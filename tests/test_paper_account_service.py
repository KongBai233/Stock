"""Task 2 acceptance: cloning requires a matching reconciliation."""
from datetime import date, datetime
from pathlib import Path
import os
import tempfile
import unittest

from src.config import Config
from src.services.portfolio_service import PortfolioService
from src.services.paper_account_service import PaperAccountService
from src.storage import DatabaseManager


class PaperAccountAcceptance(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        env = root / '.env'
        env.write_text('STOCK_LIST=600519\nADMIN_AUTH_ENABLED=false\n', encoding='utf-8')
        os.environ['ENV_FILE'] = str(env)
        os.environ['DATABASE_PATH'] = str(root / 'paper.db')
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        self.portfolio = PortfolioService()
        self.source = self.portfolio.create_account(name='source', broker='synthetic', market='cn', base_currency='CNY')['id']
        self.portfolio.record_opening_cash(account_id=self.source, currency='CNY', effective_date=date(2026, 1, 1), amount=5000)
        self.paper = PaperAccountService()

    def tearDown(self):
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop('ENV_FILE', None)
        os.environ.pop('DATABASE_PATH', None)
        self.temp.cleanup()

    def test_no_reconciliation_refuses_creation(self):
        with self.assertRaises(ValueError):
            self.paper.create_from_snapshot(self.source, date(2026, 1, 2))
        self.assertEqual(len(self.portfolio.list_accounts()), 1)

    def test_blocking_reconciliation_refuses_creation(self):
        self.portfolio.repo.create_reconciliation_snapshot(account_id=self.source, batch_id=None,
            as_of=datetime(2026, 1, 2), broker_snapshot_json='{}', calculated_snapshot_json='{}',
            differences_json='{}', status='blocking')
        with self.assertRaises(ValueError):
            self.paper.create_from_snapshot(self.source, date(2026, 1, 2))
        self.assertEqual(len(self.portfolio.list_accounts()), 1)

    def _reconcile(self, cash=5000, positions=None):
        from src.services.portfolio_reconciliation_service import PortfolioReconciliationService
        return PortfolioReconciliationService().compare(account_id=self.source, observation={
            'as_of': datetime(2026, 1, 2), 'cash_by_currency': {'CNY': cash},
            'positions': positions or {}})

    def test_clone_isolated_idempotent_and_restart(self):
        self.portfolio.upsert_instrument(market='cn', symbol='600519', asset_type='stock',
            currency='CNY', lot_size=100, name='test', metadata={})
        self.portfolio.record_opening_position(account_id=self.source, market='cn', symbol='600519',
            effective_date=date(2026, 1, 1), quantity=200, unit_cost=10)
        report = self._reconcile(positions={('cn', '600519'): {
            'quantity': 200, 'unit_cost': 10, 'market_value': 2000, 'currency': 'CNY'}})
        self.assertNotEqual(report['status'], 'blocking')
        account = self.paper.create_from_snapshot(self.source, date(2026, 1, 2))
        self.assertNotEqual(account, self.source)
        self.assertEqual(account, self.paper.create_from_snapshot(self.source, date(2026, 1, 2)))
        cash = self.portfolio.list_opening_cash(account_id=account)
        positions = self.portfolio.list_opening_positions(account_id=account)
        self.assertEqual(cash[0]['amount'], 5000)
        self.assertEqual((positions[0]['quantity'], positions[0]['unit_cost']), (200, 10))
        self.portfolio.record_cash_ledger(account_id=account, event_date=date(2026, 1, 3),
            direction='out', amount=100, currency='CNY')
        self.assertEqual(self.portfolio.get_portfolio_snapshot(account_id=self.source,
            as_of=date(2026, 1, 3), include_realtime=False)['accounts'][0]['total_cash'], 5000)
        DatabaseManager.reset_instance()
        self.assertEqual(PaperAccountService().create_from_snapshot(self.source, date(2026, 1, 2)), account)

    def test_stale_reconciliation_rejected(self):
        self._reconcile()
        self.portfolio.record_cash_ledger(account_id=self.source, event_date=date(2026, 1, 2),
            direction='out', amount=100, currency='CNY')
        with self.assertRaises(ValueError):
            self.paper.create_from_snapshot(self.source, date(2026, 1, 2))
        self.assertEqual(len(self.portfolio.list_accounts()), 1)

    def test_cloned_account_can_enable_validation_after_fee_configuration(self):
        from src.services.trading_safety_service import TradingSafetyService

        day = date(2026, 1, 2)
        self._reconcile()
        account_id = self.paper.create_from_snapshot(self.source, day)
        self.paper.put_fee_profile(account_id, day, {
            'currency': 'CNY', 'tick': '0.01', 'currency_places': 2,
            'commission_rate': 0, 'min_commission': 0, 'transfer_fee_rate': 0,
            'levy_rate': 0, 'stamp_duty_buy_rate': 0, 'stamp_duty_sell_rate': 0,
            'fixed_fee': 0,
        })
        state = TradingSafetyService(self.db).enable_paper_validation(
            f'account:{account_id}', reason='isolated validation',
        )
        self.assertEqual(state['after']['mode'], 'PAPER_VALIDATION')

    def test_retry_of_legacy_clone_repairs_missing_baseline(self):
        from sqlalchemy import delete, func, select
        from src.storage import PortfolioReconciliationSnapshot

        day = date(2026, 1, 2)
        self._reconcile()
        account_id = self.paper.create_from_snapshot(self.source, day)
        own_snapshots = PortfolioReconciliationSnapshot.account_id == account_id
        with self.db.get_session() as session:
            session.execute(delete(PortfolioReconciliationSnapshot).where(own_snapshots))
            session.commit()

        for _ in range(2):
            self.assertEqual(self.paper.create_from_snapshot(self.source, day), account_id)
        with self.db.get_session() as session:
            self.assertEqual(session.scalar(
                select(func.count()).select_from(PortfolioReconciliationSnapshot).where(own_snapshots),
            ), 1)

    def test_failure_rolls_back_whole_clone(self):
        from unittest.mock import patch
        from src.repositories.paper_trading_repo import PaperTradingRepository
        self._reconcile()
        with patch.object(PaperTradingRepository, 'add_opening_cash_in_session', side_effect=RuntimeError('injected')):
            with self.assertRaisesRegex(RuntimeError, 'injected'):
                self.paper.create_from_snapshot(self.source, date(2026, 1, 2))
        self.assertEqual(len(self.portfolio.list_accounts()), 1)

    def test_concurrent_retries_create_one_account(self):
        from concurrent.futures import ThreadPoolExecutor
        from sqlalchemy import func, select
        from src.storage import PaperAccountLinkRecord
        self._reconcile()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.paper.create_from_snapshot(self.source, date(2026, 1, 2)), range(2)))
        self.assertEqual(results[0], results[1])
        with self.db.get_session() as session:
            self.assertEqual(session.execute(select(func.count()).select_from(PaperAccountLinkRecord)).scalar_one(), 1)

    def test_initial_state_and_link_are_committed(self):
        from sqlalchemy import select
        from src.storage import PaperAccountLinkRecord, TradingSafetyStateRecord
        self._reconcile()
        account = self.paper.create_from_snapshot(self.source, date(2026, 1, 2))
        with self.db.get_session() as session:
            link = session.execute(select(PaperAccountLinkRecord).where(PaperAccountLinkRecord.paper_account_id == account)).scalar_one()
            state = session.execute(select(TradingSafetyStateRecord).where(TradingSafetyStateRecord.scope_key == f'account:{account}')).scalar_one()
            self.assertEqual(link.snapshot_date, date(2026, 1, 2))
            self.assertEqual(len(link.snapshot_hash), 64)
            self.assertEqual((state.mode, state.kill_switch), ('LIVE_DISABLED', False))

    def test_late_failure_rolls_back_account_opening_link_and_state(self):
        from sqlalchemy import event, func, select
        from src.storage import PaperAccountLinkRecord, PortfolioAccount, PortfolioOpeningCashBalance, TradingSafetyStateRecord, TradingAuditRecord
        self._reconcile()
        def fail(mapper, connection, target):
            raise RuntimeError('late audit failure')
        event.listen(TradingAuditRecord, 'before_insert', fail)
        try:
            with self.assertRaisesRegex(RuntimeError, 'late audit failure'):
                self.paper.create_from_snapshot(self.source, date(2026, 1, 2))
        finally:
            event.remove(TradingAuditRecord, 'before_insert', fail)
        with self.db.get_session() as session:
            self.assertEqual(session.execute(select(func.count()).select_from(PortfolioAccount)).scalar_one(), 1)
            self.assertEqual(session.execute(select(func.count()).select_from(PortfolioOpeningCashBalance)).scalar_one(), 1)
            for model in (PaperAccountLinkRecord, TradingSafetyStateRecord, TradingAuditRecord):
                self.assertEqual(session.execute(select(func.count()).select_from(model)).scalar_one(), 0)

    def test_existing_database_reopen_retains_schema_and_triggers(self):
        from sqlalchemy import inspect, text
        from src.storage import PaperAccountLinkRecord
        self._reconcile()
        account = self.paper.create_from_snapshot(self.source, date(2026, 1, 2))
        DatabaseManager.reset_instance()
        reopened = DatabaseManager.get_instance()
        self.assertIn(PaperAccountLinkRecord.__tablename__, inspect(reopened._engine).get_table_names())
        with reopened.get_session() as session:
            triggers = session.execute(text("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'trg_paper_%'")).scalars().all()
            self.assertGreaterEqual(len(triggers), 10)
        self.assertEqual(PaperAccountService().create_from_snapshot(self.source, date(2026, 1, 2)), account)

    def test_legacy_database_upgrades_without_erasing_existing_rows(self):
        import sqlite3
        from src.storage import PaperAccountLinkRecord
        from sqlalchemy import inspect, text
        DatabaseManager.reset_instance()
        old_path = Path(self.temp.name) / 'legacy.db'
        conn = sqlite3.connect(old_path)
        try:
            conn.execute('CREATE TABLE legacy_marker (value TEXT NOT NULL)')
            conn.execute("INSERT INTO legacy_marker VALUES ('retained')")
            conn.commit()
        finally:
            conn.close()
        os.environ['DATABASE_PATH'] = str(old_path)
        Config.reset_instance()
        db = DatabaseManager.get_instance()
        self.assertIn(PaperAccountLinkRecord.__tablename__, inspect(db._engine).get_table_names())
        with db.get_session() as session:
            self.assertEqual(session.execute(text('SELECT value FROM legacy_marker')).scalar_one(), 'retained')
            self.assertGreaterEqual(session.execute(text("SELECT count(*) FROM sqlite_master WHERE type='trigger' AND name LIKE 'trg_paper_%'")).scalar_one(), 10)
