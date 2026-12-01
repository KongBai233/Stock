"""Direct empty-DB and legacy-DB migration tests for Task 7 paper acceptance tables."""
from __future__ import annotations

from datetime import date, datetime, timezone
import sqlite3

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DatabaseError, IntegrityError

from src.config import Config
from src.storage import DatabaseManager


def _reset_singletons() -> None:
    DatabaseManager.reset_instance()
    Config.reset_instance()


def _open_isolated_db(tmp_path, monkeypatch, filename: str) -> DatabaseManager:
    db_path = tmp_path / filename
    monkeypatch.setenv("ENV_FILE", str(tmp_path / f"{filename}.empty.env"))
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    _reset_singletons()
    return DatabaseManager.get_instance()


def test_empty_db_creates_acceptance_tables_constraints_and_triggers(tmp_path, monkeypatch):
    from src.storage import PaperAcceptanceReportRecord, PaperValidationDayRecord

    db = _open_isolated_db(tmp_path, monkeypatch, "empty_acceptance.db")
    try:
        inspector = inspect(db._engine)
        tables = set(inspector.get_table_names())
        assert "paper_validation_days" in tables
        assert "paper_acceptance_reports" in tables

        day_columns = {col["name"] for col in inspector.get_columns("paper_validation_days")}
        assert {
            "id",
            "account_id",
            "market",
            "session_date",
            "exchange",
            "session_closes_at",
            "monitor_run_id",
            "reconciliation_snapshot_id",
            "ledger_reconciliation_status",
            "integrity_status",
            "metrics_json",
            "created_at",
            "updated_at",
        }.issubset(day_columns)

        report_columns = {col["name"] for col in inspector.get_columns("paper_acceptance_reports")}
        assert {
            "id",
            "account_id",
            "as_of",
            "window_start",
            "window_end",
            "qualifying_counts_json",
            "rule_results_json",
            "metrics_json",
            "passed",
            "report_hash",
            "canonical_payload_json",
            "created_at",
        }.issubset(report_columns)

        with db._engine.connect() as conn:
            trigger_names = set(
                conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='trigger'")
                ).scalars()
            )
            assert "trg_acceptance_report_immutable_update" in trigger_names
            assert "trg_acceptance_report_immutable_delete" in trigger_names

        # Verify unique constraint on (account_id, market, session_date) and immutable report triggers.
        now_utc = datetime(2026, 4, 30, 8, 0, tzinfo=timezone.utc)
        with db.get_session() as session:
            from src.storage import MonitorRunRecord, PortfolioAccount

            acct = PortfolioAccount(name="paper-empty", broker="paper", market="cn", base_currency="CNY")
            session.add(acct)
            session.flush()
            run = MonitorRunRecord(
                lane="close_deep",
                market="cn",
                target="market",
                scheduled_slot=datetime(2026, 4, 30, 7, 20, tzinfo=timezone.utc),
                status="succeeded",
                started_at=datetime(2026, 4, 30, 7, 20, tzinfo=timezone.utc),
                finished_at=datetime(2026, 4, 30, 7, 25, tzinfo=timezone.utc),
                diagnostics_json="{}",
            )
            session.add(run)
            session.flush()

            session.add(
                PaperValidationDayRecord(
                    account_id=acct.id,
                    market="cn",
                    session_date=date(2026, 4, 30),
                    exchange="XSHG",
                    session_closes_at=datetime(2026, 4, 30, 7, 0, tzinfo=timezone.utc),
                    monitor_run_id=run.id,
                    ledger_reconciliation_status="matched",
                    integrity_status="ok",
                    metrics_json="{}",
                )
            )
            session.commit()

            session.add(
                PaperValidationDayRecord(
                    account_id=acct.id,
                    market="cn",
                    session_date=date(2026, 4, 30),
                    exchange="XSHG",
                    session_closes_at=datetime(2026, 4, 30, 7, 0, tzinfo=timezone.utc),
                    monitor_run_id=run.id,
                    ledger_reconciliation_status="matched",
                    integrity_status="ok",
                    metrics_json="{}",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            report = PaperAcceptanceReportRecord(
                account_id=acct.id,
                as_of=now_utc,
                window_start=date(2026, 4, 30),
                window_end=date(2026, 4, 30),
                qualifying_counts_json='{"cn":1}',
                rule_results_json="{}",
                metrics_json="{}",
                passed=False,
                report_hash="a" * 64,
                canonical_payload_json='{"account_id":1}',
                created_at=now_utc,
            )
            session.add(report)
            session.commit()
            report_id = report.id

        for sql in (
            f"UPDATE paper_acceptance_reports SET passed = 1 WHERE id = {report_id}",
            f"DELETE FROM paper_acceptance_reports WHERE id = {report_id}",
        ):
            with pytest.raises(DatabaseError):
                with db._engine.begin() as conn:
                    conn.exec_driver_sql(sql)
    finally:
        _reset_singletons()


def test_legacy_db_migration_adds_acceptance_tables_preserves_rows_and_installs_triggers(
    tmp_path, monkeypatch
):
    from src.storage import CURRENT_SCHEMA_VERSION, PaperAcceptanceReportRecord

    db_path = tmp_path / "legacy_pre_task7.db"
    # Build a legacy SQLite database without paper_validation_days or paper_acceptance_reports.
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE schema_migrations (
                version VARCHAR(64) PRIMARY KEY,
                description VARCHAR(255) NOT NULL,
                applied_at DATETIME NOT NULL
            );
            CREATE TABLE portfolio_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id VARCHAR(64),
                name VARCHAR(64) NOT NULL,
                broker VARCHAR(64),
                market VARCHAR(8) NOT NULL DEFAULT 'cn',
                base_currency VARCHAR(8) NOT NULL DEFAULT 'CNY',
                is_active BOOLEAN NOT NULL DEFAULT 1,
                created_at DATETIME,
                updated_at DATETIME
            );
            CREATE TABLE monitor_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lane VARCHAR(16) NOT NULL,
                market VARCHAR(8) NOT NULL,
                target VARCHAR(128) NOT NULL,
                scheduled_slot DATETIME NOT NULL,
                status VARCHAR(16) NOT NULL DEFAULT 'claimed',
                started_at DATETIME NOT NULL,
                finished_at DATETIME,
                evidence_pack_id INTEGER,
                consensus_run_id INTEGER,
                diagnostics_json TEXT NOT NULL DEFAULT '{}',
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE paper_trade_proposals (
                id INTEGER PRIMARY KEY,
                proposal_id VARCHAR(128) NOT NULL UNIQUE,
                account_id INTEGER NOT NULL,
                source VARCHAR(16) NOT NULL,
                payload_json TEXT NOT NULL,
                status VARCHAR(24) NOT NULL,
                expires_at DATETIME NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE paper_trading_audit (
                id INTEGER PRIMARY KEY,
                event_key VARCHAR(128) NOT NULL UNIQUE,
                actor VARCHAR(128) NOT NULL,
                entity VARCHAR(128) NOT NULL,
                action VARCHAR(64) NOT NULL,
                before_json TEXT,
                after_json TEXT,
                created_at DATETIME NOT NULL
            );
            CREATE TABLE paper_fills (
                id INTEGER PRIMARY KEY,
                fill_id VARCHAR(128) NOT NULL UNIQUE,
                order_id VARCHAR(128) NOT NULL UNIQUE,
                quote_event_id VARCHAR(128) NOT NULL,
                quantity FLOAT NOT NULL,
                price FLOAT NOT NULL,
                fees FLOAT NOT NULL,
                taxes FLOAT NOT NULL,
                ledger_trade_id INTEGER NOT NULL UNIQUE,
                created_at DATETIME NOT NULL
            );
            INSERT INTO schema_migrations (version, description, applied_at)
            VALUES ('2026-11-22-paper-quote-fill-times', 'legacy pre-task7', '2026-11-22 00:00:00');
            INSERT INTO portfolio_accounts (id, name, broker, market, base_currency, is_active)
            VALUES (1, 'legacy-paper', 'paper', 'cn', 'CNY', 1);
            INSERT INTO paper_trade_proposals
                (id, proposal_id, account_id, source, payload_json, status, expires_at, created_at, updated_at)
            VALUES
                (1, 'legacy-prop-1', 1, 'manual', '{"market":"cn"}', 'rejected',
                 '2026-04-30 15:00:00', '2026-04-30 10:00:00', '2026-04-30 10:00:00');
            INSERT INTO paper_trading_audit
                (id, event_key, actor, entity, action, after_json, created_at)
            VALUES
                (1, 'legacy-audit-1', 'local_user', 'account:1', 'create', '{}', '2026-04-30 10:00:00');
            """
        )

    db = _open_isolated_db(tmp_path, monkeypatch, "legacy_pre_task7.db")
    try:
        inspector = inspect(db._engine)
        tables = set(inspector.get_table_names())
        assert "paper_validation_days" in tables
        assert "paper_acceptance_reports" in tables

        with db._engine.connect() as conn:
            # Legacy rows preserved intact.
            assert conn.execute(text("SELECT name FROM portfolio_accounts WHERE id = 1")).scalar_one() == "legacy-paper"
            assert conn.execute(text("SELECT proposal_id FROM paper_trade_proposals WHERE id = 1")).scalar_one() == "legacy-prop-1"
            assert conn.execute(text("SELECT event_key FROM paper_trading_audit WHERE id = 1")).scalar_one() == "legacy-audit-1"

            migrations = set(conn.execute(text("SELECT version FROM schema_migrations")).scalars())
            assert "2026-11-22-paper-quote-fill-times" in migrations
            assert CURRENT_SCHEMA_VERSION in migrations

            trigger_names = set(
                conn.execute(text("SELECT name FROM sqlite_master WHERE type='trigger'")).scalars()
            )
            assert "trg_acceptance_report_immutable_update" in trigger_names
            assert "trg_acceptance_report_immutable_delete" in trigger_names

        # Drop acceptance triggers and reopen -> startup repair restores them idempotently.
        with db._engine.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER trg_acceptance_report_immutable_update")
            conn.exec_driver_sql("DROP TRIGGER trg_acceptance_report_immutable_delete")

        DatabaseManager.reset_instance()
        db = DatabaseManager.get_instance()
        with db._engine.connect() as conn:
            trigger_names = set(
                conn.execute(text("SELECT name FROM sqlite_master WHERE type='trigger'")).scalars()
            )
            assert "trg_acceptance_report_immutable_update" in trigger_names
            assert "trg_acceptance_report_immutable_delete" in trigger_names

        # Verify restored triggers actively enforce immutability on migrated DB.
        now_utc = datetime(2026, 4, 30, 8, 0, tzinfo=timezone.utc)
        with db.get_session() as session:
            row = PaperAcceptanceReportRecord(
                account_id=1,
                as_of=now_utc,
                window_start=None,
                window_end=None,
                qualifying_counts_json="{}",
                rule_results_json="{}",
                metrics_json="{}",
                passed=False,
                report_hash="b" * 64,
                canonical_payload_json='{"account_id":1}',
                created_at=now_utc,
            )
            session.add(row)
            session.commit()
            rid = row.id

        with pytest.raises(DatabaseError):
            with db._engine.begin() as conn:
                conn.exec_driver_sql(f"UPDATE paper_acceptance_reports SET passed = 1 WHERE id = {rid}")
        with pytest.raises(DatabaseError):
            with db._engine.begin() as conn:
                conn.exec_driver_sql(f"DELETE FROM paper_acceptance_reports WHERE id = {rid}")
    finally:
        _reset_singletons()
