"""Task 2 required persisted identities must be present."""
from src.storage import (PaperAccountLinkRecord, TradeProposalRecord, OrderIntentRecord,
    PaperOrderRecord, PaperFillRecord, TradingSafetyStateRecord, TradingAuditRecord,
    PaperFeeProfileRecord)


def test_required_storage_models_are_mapped():
    for model in (PaperAccountLinkRecord, TradeProposalRecord, OrderIntentRecord,
                  PaperOrderRecord, PaperFillRecord, TradingSafetyStateRecord,
                  TradingAuditRecord, PaperFeeProfileRecord):
        assert model.__table__.name


def test_identity_constraints_enforced():
    from datetime import datetime
    import pytest
    from sqlalchemy import create_engine
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from src.storage import Base
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    now = datetime(2026, 1, 1)
    rows = [
        lambda: TradeProposalRecord(proposal_id='p', account_id=1, source='manual', payload_json='{}', status='new', expires_at=now),
        lambda: OrderIntentRecord(intent_id='i', proposal_id='p', client_order_id='c', payload_json='{}', risk_decision_hash='a'*64, worst_case_cny_notional=1),
        lambda: PaperOrderRecord(order_id='o', client_order_id='c', intent_id='i', status='pending', submitted_at=now, expires_at=now),
        lambda: PaperFillRecord(fill_id='f', order_id='o', quote_event_id='q', quantity=1, price=1, fees=0, taxes=0, ledger_trade_id=1),
        lambda: TradingAuditRecord(event_key='a', actor='test', entity='x', action='create'),
        lambda: TradingSafetyStateRecord(scope_key='account:1', mode='LIVE_DISABLED', kill_switch=False),
        lambda: PaperFeeProfileRecord(account_id=1, version_hash='a'*64, effective_date=now.date(), policy_json='{}', active=True),
        lambda: PaperAccountLinkRecord(source_account_id=1, paper_account_id=2, snapshot_hash='a'*64, snapshot_date=now.date()),
    ]
    for make_row in rows:
        with Session(engine) as session:
            session.add(make_row())
            session.commit()
            session.add(make_row())
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()


def test_terminal_proposal_cannot_be_mutated():
    from datetime import datetime
    import pytest
    from sqlalchemy import create_engine, update
    from sqlalchemy.exc import DatabaseError
    from sqlalchemy.orm import Session
    from src.storage import Base
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(TradeProposalRecord(proposal_id='p', account_id=1, source='manual', payload_json='{}', status='rejected', expires_at=datetime(2026, 1, 1)))
        session.commit()
        with pytest.raises(DatabaseError):
            session.execute(update(TradeProposalRecord).where(TradeProposalRecord.proposal_id == 'p').values(payload_json='{"changed":true}'))
            session.commit()


def test_preterminal_proposal_payload_is_fixed():
    from datetime import datetime
    import pytest
    from sqlalchemy import create_engine, update
    from sqlalchemy.exc import DatabaseError
    from sqlalchemy.orm import Session
    from src.storage import Base
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(TradeProposalRecord(proposal_id='p', account_id=1, source='manual', payload_json='{}', status='new', expires_at=datetime(2026, 1, 1)))
        session.commit()
        with pytest.raises(DatabaseError):
            session.execute(update(TradeProposalRecord).values(payload_json='{"changed":true}'))
            session.commit()


def test_reopen_restores_missing_paper_triggers(tmp_path, monkeypatch):
    from datetime import datetime
    import pytest
    from sqlalchemy import text
    from sqlalchemy.exc import DatabaseError
    from src.storage import DatabaseManager, DatabaseSchemaMigration, CURRENT_SCHEMA_VERSION
    db_path = tmp_path / 'repair.db'
    monkeypatch.setenv('ENV_FILE', str(tmp_path / 'empty.env'))
    monkeypatch.setenv('DATABASE_PATH', str(db_path))
    from src.config import Config
    Config.reset_instance()
    DatabaseManager.reset_instance()
    try:
        db = DatabaseManager.get_instance()
        def names():
            with db._engine.connect() as connection:
                return set(connection.execute(text("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'trg_paper_%'")).scalars())
        expected = names()
        assert len(expected) == 12
        with db._engine.connect() as conn:
            migrations_before = conn.execute(text("SELECT version, description FROM schema_migrations ORDER BY version")).all()
        with db._engine.begin() as conn:
            conn.execute(text("INSERT INTO paper_trade_proposals (proposal_id, account_id, source, payload_json, status, expires_at, created_at, updated_at) VALUES ('p', 1, 'manual', '{}', 'rejected', :t, :t, :t)"), {'t': datetime(2026, 1, 1)})
            conn.execute(text("INSERT INTO paper_trading_audit (event_key, actor, entity, action, created_at) VALUES ('a', 'test', 'test', 'test', :t)"), {'t': datetime(2026, 1, 1)})
            conn.execute(text("CREATE TRIGGER unrelated_trigger AFTER INSERT ON paper_trading_audit BEGIN SELECT 1; END"))
            for name in expected:
                conn.exec_driver_sql(f'DROP TRIGGER "{name}"')
        DatabaseManager.reset_instance()
        db = DatabaseManager.get_instance()
        assert names() == expected
        with db._engine.connect() as conn:
            assert conn.execute(text("SELECT version, description FROM schema_migrations ORDER BY version")).all() == migrations_before
            assert conn.execute(text("SELECT count(*) FROM schema_migrations WHERE version=:v"), {'v': CURRENT_SCHEMA_VERSION}).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM paper_trade_proposals WHERE proposal_id='p'")).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM sqlite_master WHERE type='trigger' AND name='unrelated_trigger'")).scalar_one() == 1
        for sql in ("UPDATE paper_trade_proposals SET status='new' WHERE proposal_id='p'", "DELETE FROM paper_trade_proposals WHERE proposal_id='p'", "UPDATE paper_trading_audit SET action='changed' WHERE event_key='a'", "DELETE FROM paper_trading_audit WHERE event_key='a'"):
            with pytest.raises(DatabaseError):
                with db._engine.begin() as conn:
                    conn.exec_driver_sql(sql)
        with db._engine.begin() as conn:
            conn.exec_driver_sql(f'DROP TRIGGER "{sorted(expected)[0]}"')
        DatabaseManager.reset_instance()
        db = DatabaseManager.get_instance()
        assert names() == expected
        DatabaseManager.reset_instance()
        db = DatabaseManager.get_instance()
        assert names() == expected
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_conflicting_named_trigger_fails_initialization_without_overwrite(tmp_path, monkeypatch):
    import pytest
    from sqlalchemy import text
    from src.config import Config
    from src.storage import DatabaseManager
    monkeypatch.setenv('ENV_FILE', str(tmp_path / 'empty.env'))
    monkeypatch.setenv('DATABASE_PATH', str(tmp_path / 'conflict.db'))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    try:
        db = DatabaseManager.get_instance()
        name = 'trg_paper_trade_proposals_immutable_update'
        with db._engine.begin() as conn:
            conn.exec_driver_sql(f'DROP TRIGGER "{name}"')
            conn.exec_driver_sql(f'CREATE TRIGGER "{name}" BEFORE UPDATE ON paper_trade_proposals BEGIN SELECT 1; END')
        DatabaseManager.reset_instance()
        with pytest.raises(RuntimeError, match='conflicts with expected definition'):
            DatabaseManager.get_instance()
        import sqlite3
        with sqlite3.connect(tmp_path / 'conflict.db') as conn:
            stored = conn.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?", (name,)).fetchone()[0]
            assert 'SELECT 1' in stored
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_trigger_install_failure_fails_initialization(tmp_path, monkeypatch):
    import pytest
    from sqlalchemy import event
    from src.config import Config
    from src.storage import DatabaseManager
    monkeypatch.setenv('ENV_FILE', str(tmp_path / 'empty.env'))
    monkeypatch.setenv('DATABASE_PATH', str(tmp_path / 'failure.db'))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    try:
        db = DatabaseManager.get_instance()
        with db._engine.begin() as conn:
            conn.exec_driver_sql('DROP TRIGGER trg_paper_trade_proposals_immutable_update')
        DatabaseManager.reset_instance()
        from sqlalchemy.engine import Engine
        def fail_create(conn, cursor, statement, parameters, context, executemany):
            if 'CREATE TRIGGER IF NOT EXISTS trg_paper_trade_proposals_immutable_update' in statement:
                raise RuntimeError('simulated trigger installation failure')
        event.listen(Engine, 'before_cursor_execute', fail_create)
        try:
            with pytest.raises(RuntimeError, match='simulated trigger installation failure'):
                DatabaseManager.get_instance()
        finally:
            event.remove(Engine, 'before_cursor_execute', fail_create)
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()
