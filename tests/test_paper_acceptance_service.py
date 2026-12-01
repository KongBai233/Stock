"""Isolated end-to-end tests for Task 7 PaperAcceptanceService precondition layer."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import inspect
import json

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DatabaseError

from src.config import Config
from src.services.market_monitor_schedule import ExchangeCalendarAdapter, _CLOSE_DELAY
from src.storage import (
    DatabaseManager,
    MonitorRunRecord,
    OrderIntentRecord,
    PaperFillRecord,
    PaperOrderRecord,
    PaperValidationDayRecord,
    PortfolioAccount,
    PortfolioReconciliationSnapshot,
    PortfolioTrade,
    TradeProposalRecord,
    TradingAuditRecord,
)

_TZ8 = timezone(timedelta(hours=8))


def _local_naive(dt_utc: datetime) -> datetime:
    return dt_utc.astimezone(_TZ8).replace(tzinfo=None)


def _canonical_json(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256_canonical(payload: dict) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _official_sessions(market: str, count: int, *, start: date = date(2026, 1, 5)):
    adapter = ExchangeCalendarAdapter()
    sessions = []
    cursor = start
    while len(sessions) < count:
        sess = adapter.session_for_date(market, cursor)
        if sess is not None:
            sessions.append(sess)
        cursor += timedelta(days=1)
    return sessions


def _setup_db(tmp_path, monkeypatch, name: str = "paper_acceptance.db") -> tuple[DatabaseManager, int]:
    db_path = tmp_path / name
    monkeypatch.setenv("ENV_FILE", str(tmp_path / f"{name}.empty.env"))
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    DatabaseManager.reset_instance()
    Config.reset_instance()
    db = DatabaseManager.get_instance()
    with db.get_session() as session:
        acct = PortfolioAccount(
            name="paper-acceptance-acct",
            broker="paper",
            market="cn",
            base_currency="CNY",
            is_active=True,
        )
        session.add(acct)
        session.flush()
        session.add(
            PortfolioReconciliationSnapshot(
                account_id=acct.id,
                as_of=datetime(2026, 1, 2, 16, 0, 0),
                broker_snapshot_json="{}",
                calculated_snapshot_json="{}",
                differences_json="[]",
                status="matched",
                created_at=datetime(2026, 1, 2, 16, 0, 0),
            )
        )
        session.commit()
        account_id = acct.id
    return db, account_id


def _create_additional_paper_account(db, *, market: str, name: str) -> int:
    currency = "CNY" if market == "cn" else "HKD"
    with db.get_session() as session:
        account = PortfolioAccount(
            name=name,
            broker="paper",
            market=market,
            base_currency=currency,
            is_active=True,
        )
        session.add(account)
        session.flush()
        session.add(
            PortfolioReconciliationSnapshot(
                account_id=account.id,
                as_of=datetime(2026, 1, 2, 16, 0, 0),
                broker_snapshot_json="{}",
                calculated_snapshot_json="{}",
                differences_json="[]",
                status="matched",
                created_at=datetime(2026, 1, 2, 16, 0, 0),
            )
        )
        session.commit()
        return int(account.id)


def _insert_close_run(
    db: DatabaseManager,
    *,
    market: str,
    closes_at: datetime,
    target: str = "market",
    status: str = "succeeded",
    lane: str = "close_deep",
    slot_override: datetime | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> int:
    scheduled_slot = slot_override if slot_override is not None else closes_at + _CLOSE_DELAY
    start_ts = started_at if started_at is not None else scheduled_slot + timedelta(seconds=5)
    finish_ts = finished_at if finished_at is not None else start_ts + timedelta(minutes=2)
    with db.get_session() as session:
        row = MonitorRunRecord(
            lane=lane,
            market=market,
            target=target,
            scheduled_slot=scheduled_slot,
            status=status,
            started_at=start_ts,
            finished_at=finish_ts if status != "claimed" else None,
            diagnostics_json=json.dumps({"lane": lane, "market": market}),
        )
        session.add(row)
        session.commit()
        return row.id


def _insert_proposal_with_valid_fill(
    db: DatabaseManager,
    *,
    account_id: int,
    proposal_id: str,
    market: str,
    symbol: str,
    side: str,
    quantity: float,
    price: float,
    fees: float,
    taxes: float,
    session_date: date,
    event_utc: datetime,
    corrupt_risk_hash: bool = False,
    ledger_price_override: float | None = None,
) -> dict[str, str | int]:
    currency = "CNY" if market == "cn" else "HKD"
    local_ts = _local_naive(event_utc)
    expires_ts = local_ts + timedelta(hours=2)
    proposal_payload = {
        "proposal_id": proposal_id,
        "account_id": account_id,
        "symbol": symbol,
        "market": market,
        "side": side,
        "quantity": quantity,
        "limit_price": price,
    }
    decision_payload = {
        "proposal": proposal_payload,
        "decision": {"allowed": True, "reasons": [], "worst_case_cny": quantity * price + fees + taxes},
        "context": {"as_of": event_utc.isoformat()},
    }
    digest = _sha256_canonical(decision_payload)
    intent_id = f"intent-{proposal_id}"
    order_id = f"order-{proposal_id}"
    client_order_id = f"paper:{proposal_id}"
    fill_id = f"fill-{proposal_id}"
    stored_hash = ("0" * 64) if corrupt_risk_hash else digest

    with db.get_session() as session:
        session.add(
            TradeProposalRecord(
                proposal_id=proposal_id,
                account_id=account_id,
                source="consensus",
                payload_json=_canonical_json(proposal_payload),
                status="submitted",
                expires_at=expires_ts,
                created_at=local_ts,
                updated_at=local_ts,
            )
        )
        session.add(
            OrderIntentRecord(
                intent_id=intent_id,
                proposal_id=proposal_id,
                client_order_id=client_order_id,
                payload_json=_canonical_json(proposal_payload),
                risk_decision_hash=stored_hash,
                worst_case_cny_notional=float(quantity * price + fees + taxes),
                created_at=local_ts,
            )
        )
        session.add(
            PaperOrderRecord(
                order_id=order_id,
                client_order_id=client_order_id,
                intent_id=intent_id,
                status="filled",
                submitted_at=local_ts,
                expires_at=expires_ts,
                created_at=local_ts,
                updated_at=local_ts + timedelta(minutes=1),
            )
        )
        trade = PortfolioTrade(
            account_id=account_id,
            trade_uid=f"paper:{fill_id}",
            symbol=symbol,
            market=market,
            currency=currency,
            trade_date=session_date,
            side=side,
            quantity=quantity,
            price=ledger_price_override if ledger_price_override is not None else price,
            fee=fees,
            tax=taxes,
            created_at=local_ts + timedelta(minutes=1),
        )
        session.add(trade)
        session.flush()
        session.add(
            PaperFillRecord(
                fill_id=fill_id,
                order_id=order_id,
                quote_event_id=f"quote-{proposal_id}",
                quantity=quantity,
                price=price,
                fees=fees,
                taxes=taxes,
                ledger_trade_id=trade.id,
                effective_at=local_ts + timedelta(seconds=30),
                created_at=local_ts + timedelta(minutes=1),
            )
        )
        session.add(
            TradingAuditRecord(
                event_key=f"proposal-decision:{proposal_id}",
                actor="paper",
                entity=proposal_id,
                action="submit",
                after_json=_canonical_json(
                    {
                        "result": {"status": "submitted", "proposal_id": proposal_id},
                        "decision_hash": digest,
                        "decision_payload": decision_payload,
                    }
                ),
                created_at=local_ts,
            )
        )
        session.commit()
        return {"fill_id": fill_id, "trade_id": trade.id, "order_id": order_id}


def _insert_kill_switch_drill(
    db: DatabaseManager,
    *,
    account_id: int,
    proposal_id: str,
    market: str,
    symbol: str,
    engaged_utc: datetime,
    rejected_utc: datetime,
    released_utc: datetime | None = None,
) -> None:
    engaged_local = _local_naive(engaged_utc)
    rejected_local = _local_naive(rejected_utc)
    proposal_payload = {
        "proposal_id": proposal_id,
        "account_id": account_id,
        "symbol": symbol,
        "market": market,
        "side": "buy",
        "quantity": 100,
        "limit_price": 10.0,
    }
    decision_payload = {
        "proposal": proposal_payload,
        "decision": {
            "allowed": False,
            "reasons": [{"code": "GLOBAL_KILL_SWITCH_ACTIVE", "message": "kill switch active"}],
        },
    }
    digest = _sha256_canonical(decision_payload)
    with db.get_session() as session:
        session.add(
            TradingAuditRecord(
                event_key=f"safety:kill_switch:global:{proposal_id}:engage",
                actor="local_user",
                entity="global",
                action="kill_switch",
                before_json=_canonical_json({"mode": "PAPER_VALIDATION", "kill_switch": False}),
                after_json=_canonical_json(
                    {
                        "mode": "PAPER_VALIDATION",
                        "kill_switch": True,
                        "result": "accepted",
                        "code": "kill_switch_engaged",
                        "reason": "acceptance drill",
                    }
                ),
                created_at=engaged_local,
            )
        )
        if released_utc is not None:
            session.add(
                TradingAuditRecord(
                    event_key=f"safety:kill_switch:global:{proposal_id}:release",
                    actor="local_user",
                    entity="global",
                    action="kill_switch",
                    before_json=_canonical_json({"mode": "PAPER_VALIDATION", "kill_switch": True}),
                    after_json=_canonical_json(
                        {
                            "mode": "PAPER_VALIDATION",
                            "kill_switch": False,
                            "result": "accepted",
                            "code": "kill_switch_released",
                            "reason": "drill complete",
                        }
                    ),
                    created_at=_local_naive(released_utc),
                )
            )
        session.add(
            TradeProposalRecord(
                proposal_id=proposal_id,
                account_id=account_id,
                source="manual",
                payload_json=_canonical_json(proposal_payload),
                status="rejected",
                expires_at=rejected_local + timedelta(hours=1),
                created_at=rejected_local,
                updated_at=rejected_local,
            )
        )
        session.add(
            TradingAuditRecord(
                event_key=f"proposal-decision:{proposal_id}",
                actor="paper",
                entity=proposal_id,
                action="reject",
                after_json=_canonical_json(
                    {
                        "result": {
                            "status": "rejected",
                            "proposal_id": proposal_id,
                            "reason_codes": ["GLOBAL_KILL_SWITCH_ACTIVE"],
                        },
                        "decision_hash": digest,
                        "decision_payload": decision_payload,
                    }
                ),
                created_at=rejected_local,
            )
        )
        session.commit()


def test_record_validation_day_persists_and_deduplicates_same_market_same_session(
    tmp_path, monkeypatch
):
    from src.services.paper_acceptance_service import PaperAcceptanceService
    from src.storage import PaperValidationDayRecord

    db, account_id = _setup_db(tmp_path, monkeypatch, "dedup.db")
    try:
        sess = _official_sessions("cn", 1)[0]
        run1 = _insert_close_run(db, market="cn", closes_at=sess.closes_at, target="market")
        run2 = _insert_close_run(db, market="cn", closes_at=sess.closes_at, target="market:retry")
        as_of = sess.closes_at + timedelta(hours=1)

        svc = PaperAcceptanceService(db)
        first = svc.record_validation_day(
            account_id=account_id,
            market="cn",
            session_date=sess.session_date,
            monitor_run_id=run1,
            as_of=as_of,
        )
        assert first.deduplicated is False
        assert first.exchange == "XSHG"
        assert first.integrity_status == "ok"
        assert first.ledger_reconciliation_status == "matched"
        assert first.monitor_run_id == run1

        # Re-recording with a duplicate close run on same market+session deduplicates to 1 row.
        second = svc.record_validation_day(
            account_id=account_id,
            market="cn",
            session_date=sess.session_date,
            monitor_run_id=run2,
            as_of=as_of,
        )
        assert second.deduplicated is True
        assert second.id == first.id
        assert second.monitor_run_id == run2

        with db.get_session() as session:
            rows = session.execute(select(PaperValidationDayRecord)).scalars().all()
            assert len(rows) == 1
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_rejects_weekend_holiday_unknown_calendar_and_unfinished_session(tmp_path, monkeypatch):
    from src.services.paper_acceptance_service import (
        InvalidAcceptanceSessionError,
        PaperAcceptanceService,
    )

    db, account_id = _setup_db(tmp_path, monkeypatch, "calendar_reject.db")
    try:
        cn_sess = _official_sessions("cn", 1, start=date(2026, 4, 30))[0]
        run_id = _insert_close_run(db, market="cn", closes_at=cn_sess.closes_at)
        svc = PaperAcceptanceService(db)

        # Weekend (Saturday 2026-05-02)
        with pytest.raises(InvalidAcceptanceSessionError) as exc_wknd:
            svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=date(2026, 5, 2),
                monitor_run_id=run_id,
                as_of=datetime(2026, 5, 2, 12, 0, tzinfo=timezone.utc),
            )
        assert exc_wknd.value.code == "non_trading_day"

        # Official exchange holiday (Labor Day 2026-05-01 for CN & HK)
        for mkt in ("cn", "hk"):
            with pytest.raises(InvalidAcceptanceSessionError) as exc_hol:
                svc.record_validation_day(
                    account_id=account_id,
                    market=mkt,
                    session_date=date(2026, 5, 1),
                    monitor_run_id=run_id,
                    as_of=datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc),
                )
            assert exc_hol.value.code == "non_trading_day"

        # Out-of-bounds / unknown official calendar date
        with pytest.raises(InvalidAcceptanceSessionError) as exc_oob:
            svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=date(2035, 1, 2),
                monitor_run_id=run_id,
                as_of=datetime(2035, 1, 2, 12, 0, tzinfo=timezone.utc),
            )
        assert exc_oob.value.code == "calendar_out_of_bounds"

        # Unsupported market (no official acceptance calendar / currency contract)
        with pytest.raises(InvalidAcceptanceSessionError) as exc_mkt:
            svc.record_validation_day(
                account_id=account_id,
                market="us",
                session_date=date(2026, 4, 30),
                monitor_run_id=run_id,
                as_of=datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc),
            )
        assert exc_mkt.value.code == "unsupported_market"

        # Unfinished official session (as_of before official close)
        with pytest.raises(InvalidAcceptanceSessionError) as exc_open:
            svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=cn_sess.session_date,
                monitor_run_id=run_id,
                as_of=cn_sess.closes_at - timedelta(minutes=5),
            )
        assert exc_open.value.code == "session_not_closed"

        # Broken/unavailable calendar adapter MUST fail closed (never Mon-Fri fallback)
        class _BrokenCalendar:
            def local_date(self, market, now):
                raise RuntimeError("calendar unavailable")

            def session_for_date(self, market, session_date):
                raise RuntimeError("calendar unavailable")

            def previous_session(self, market, before_date):
                raise RuntimeError("calendar unavailable")

        broken_svc = PaperAcceptanceService(db, calendar_adapter=_BrokenCalendar())
        with pytest.raises(InvalidAcceptanceSessionError) as exc_cal:
            broken_svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=cn_sess.session_date,
                monitor_run_id=run_id,
                as_of=cn_sess.closes_at + timedelta(hours=1),
            )
        assert exc_cal.value.code == "calendar_unavailable"
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_rejects_unbound_failed_intraday_or_mismatched_monitor_run(tmp_path, monkeypatch):
    from src.services.paper_acceptance_service import (
        InvalidAcceptanceSessionError,
        PaperAcceptanceService,
    )

    db, account_id = _setup_db(tmp_path, monkeypatch, "monitor_binding.db")
    try:
        cn_sess = _official_sessions("cn", 2)
        s0, s1 = cn_sess[0], cn_sess[1]
        hk_sess = _official_sessions("hk", 1, start=s0.session_date)[0]
        as_of = s1.closes_at + timedelta(hours=2)
        svc = PaperAcceptanceService(db)

        # Missing monitor_run_id
        with pytest.raises(InvalidAcceptanceSessionError) as e_missing:
            svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=s0.session_date,
                monitor_run_id=999999,
                as_of=as_of,
            )
        assert e_missing.value.code == "monitor_run_not_found"

        # Intraday lane instead of close_deep
        intraday_id = _insert_close_run(
            db, market="cn", closes_at=s0.closes_at, lane="quote_10m", target="intraday"
        )
        with pytest.raises(InvalidAcceptanceSessionError) as e_lane:
            svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=s0.session_date,
                monitor_run_id=intraday_id,
                as_of=as_of,
            )
        assert e_lane.value.code == "monitor_run_not_close_lane"

        # Wrong market
        hk_run = _insert_close_run(db, market="hk", closes_at=hk_sess.closes_at, target="hk-m")
        with pytest.raises(InvalidAcceptanceSessionError) as e_mkt:
            svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=s0.session_date,
                monitor_run_id=hk_run,
                as_of=as_of,
            )
        assert e_mkt.value.code == "monitor_run_market_mismatch"

        # Failed / skipped / claimed monitor run
        for bad_status in ("failed", "skipped", "claimed"):
            bad_id = _insert_close_run(
                db,
                market="cn",
                closes_at=s0.closes_at,
                status=bad_status,
                target=f"status-{bad_status}",
            )
            with pytest.raises(InvalidAcceptanceSessionError) as e_stat:
                svc.record_validation_day(
                    account_id=account_id,
                    market="cn",
                    session_date=s0.session_date,
                    monitor_run_id=bad_id,
                    as_of=as_of,
                )
            assert e_stat.value.code == "monitor_run_not_succeeded"

        # Arbitrary timestamp slot that does not match official close_deep slot
        wrong_slot_id = _insert_close_run(
            db,
            market="cn",
            closes_at=s0.closes_at,
            slot_override=s0.closes_at + timedelta(minutes=5),
            target="wrong-slot",
        )
        with pytest.raises(InvalidAcceptanceSessionError) as e_slot:
            svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=s0.session_date,
                monitor_run_id=wrong_slot_id,
                as_of=as_of,
            )
        assert e_slot.value.code == "monitor_run_slot_mismatch"

        # Monitor run finished in the future relative to as_of
        future_finish_id = _insert_close_run(
            db,
            market="cn",
            closes_at=s0.closes_at,
            target="future-finish",
            finished_at=as_of + timedelta(minutes=10),
        )
        with pytest.raises(InvalidAcceptanceSessionError) as e_time:
            svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=s0.session_date,
                monitor_run_id=future_finish_id,
                as_of=as_of,
            )
        assert e_time.value.code == "monitor_run_timing_invalid"
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_rejects_paper_account_market_mismatch_without_recording_a_day(
    tmp_path, monkeypatch
):
    from src.services.paper_acceptance_service import (
        InvalidAcceptanceSessionError,
        PaperAcceptanceService,
    )

    db, cn_account_id = _setup_db(tmp_path, monkeypatch, "account_market_mismatch.db")
    try:
        hk_session = _official_sessions("hk", 1)[0]
        hk_run_id = _insert_close_run(db, market="hk", closes_at=hk_session.closes_at)
        service = PaperAcceptanceService(db)

        with pytest.raises(InvalidAcceptanceSessionError) as error:
            service.record_validation_day(
                account_id=cn_account_id,
                market="hk",
                session_date=hk_session.session_date,
                monitor_run_id=hk_run_id,
                as_of=hk_session.closes_at + timedelta(hours=1),
            )

        assert error.value.code == "paper_account_market_mismatch"
        with db.get_session() as session:
            account = session.get(PortfolioAccount, cn_account_id)
            days = session.execute(
                select(PaperValidationDayRecord).where(
                    PaperValidationDayRecord.account_id == cn_account_id
                )
            ).scalars().all()
            assert account.market == "cn"
            assert days == []
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_per_market_29_vs_30_boundary_and_no_cross_market_pooling(tmp_path, monkeypatch):
    from src.services.paper_acceptance_service import PaperAcceptanceService

    db, account_id = _setup_db(tmp_path, monkeypatch, "boundaries.db")
    try:
        hk_account_id = _create_additional_paper_account(
            db, market="hk", name="paper-acceptance-hk"
        )
        cn_sessions = _official_sessions("cn", 30)
        hk_sessions = _official_sessions("hk", 30)
        svc = PaperAcceptanceService(db)

        # Seed 29 CN official sessions
        for sess in cn_sessions[:29]:
            run_id = _insert_close_run(db, market="cn", closes_at=sess.closes_at)
            svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=sess.session_date,
                monitor_run_id=run_id,
                as_of=sess.closes_at + timedelta(hours=1),
            )

        as_of_29 = cn_sessions[28].closes_at + timedelta(hours=2)
        rep29 = svc.build_report(account_id, as_of_29)
        assert rep29.qualifying_counts == {"cn": 29}
        assert rep29.rule_results["qualifying_sessions_per_market"]["passed"] is False
        assert rep29.passed is False

        # Add 30th CN official session -> per-market session count rule passes for CN,
        # but overall report STILL defaults to fail-closed (uncontracted drills/regression missing).
        sess30 = cn_sessions[29]
        run30 = _insert_close_run(db, market="cn", closes_at=sess30.closes_at)
        svc.record_validation_day(
            account_id=account_id,
            market="cn",
            session_date=sess30.session_date,
            monitor_run_id=run30,
            as_of=sess30.closes_at + timedelta(hours=1),
        )
        as_of_30 = sess30.closes_at + timedelta(hours=2)
        rep30 = svc.build_report(account_id, as_of_30)
        assert rep30.qualifying_counts == {"cn": 30}
        assert rep30.rule_results["qualifying_sessions_per_market"]["passed"] is True
        assert rep30.passed is False

        # A separate HK account cannot borrow the CN account's qualifying sessions.
        for sess in hk_sessions[:29]:
            run_id = _insert_close_run(db, market="hk", closes_at=sess.closes_at)
            svc.record_validation_day(
                account_id=hk_account_id,
                market="hk",
                session_date=sess.session_date,
                monitor_run_id=run_id,
                as_of=sess.closes_at + timedelta(hours=1),
            )
        as_of_mixed = max(cn_sessions[29].closes_at, hk_sessions[28].closes_at) + timedelta(hours=2)
        rep_mixed_cn = svc.build_report(account_id, as_of_mixed)
        rep_mixed_hk = svc.build_report(hk_account_id, as_of_mixed)
        assert rep_mixed_cn.qualifying_counts == {"cn": 30}
        assert rep_mixed_cn.rule_results["qualifying_sessions_per_market"]["passed"] is True
        assert rep_mixed_hk.qualifying_counts == {"hk": 29}
        assert rep_mixed_hk.rule_results["qualifying_sessions_per_market"]["passed"] is False
        assert rep_mixed_cn.passed is False
        assert rep_mixed_hk.passed is False

        # Add 30th HK session; it only changes the HK account's count.
        hk30 = hk_sessions[29]
        run_hk30 = _insert_close_run(db, market="hk", closes_at=hk30.closes_at)
        svc.record_validation_day(
            account_id=hk_account_id,
            market="hk",
            session_date=hk30.session_date,
            monitor_run_id=run_hk30,
            as_of=hk30.closes_at + timedelta(hours=1),
        )
        as_of_both = max(cn_sessions[29].closes_at, hk30.closes_at) + timedelta(hours=2)
        rep_both_cn = svc.build_report(account_id, as_of_both)
        rep_both_hk = svc.build_report(hk_account_id, as_of_both)
        assert rep_both_cn.qualifying_counts == {"cn": 30}
        assert rep_both_hk.qualifying_counts == {"hk": 30}
        assert rep_both_cn.rule_results["qualifying_sessions_per_market"]["passed"] is True
        assert rep_both_hk.rule_results["qualifying_sessions_per_market"]["passed"] is True
        assert rep_both_cn.passed is False
        assert rep_both_hk.passed is False
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_no_cross_market_pooling_when_18_plus_18_equals_36(tmp_path, monkeypatch):
    from src.services.paper_acceptance_service import PaperAcceptanceService

    db, account_id = _setup_db(tmp_path, monkeypatch, "no_pooling.db")
    try:
        hk_account_id = _create_additional_paper_account(
            db, market="hk", name="paper-no-pooling-hk"
        )
        cn_sessions = _official_sessions("cn", 18)
        hk_sessions = _official_sessions("hk", 18)
        svc = PaperAcceptanceService(db)
        for sess in cn_sessions:
            rid = _insert_close_run(db, market="cn", closes_at=sess.closes_at)
            svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=sess.session_date,
                monitor_run_id=rid,
                as_of=sess.closes_at + timedelta(hours=1),
            )
        for sess in hk_sessions:
            rid = _insert_close_run(db, market="hk", closes_at=sess.closes_at)
            svc.record_validation_day(
                account_id=hk_account_id,
                market="hk",
                session_date=sess.session_date,
                monitor_run_id=rid,
                as_of=sess.closes_at + timedelta(hours=1),
            )
        as_of = max(cn_sessions[-1].closes_at, hk_sessions[-1].closes_at) + timedelta(hours=2)
        cn_report = svc.build_report(account_id, as_of)
        hk_report = svc.build_report(hk_account_id, as_of)
        assert cn_report.qualifying_counts == {"cn": 18}
        assert hk_report.qualifying_counts == {"hk": 18}
        assert cn_report.rule_results["qualifying_sessions_per_market"]["passed"] is False
        assert hk_report.rule_results["qualifying_sessions_per_market"]["passed"] is False
        assert cn_report.passed is False
        assert hk_report.passed is False
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_no_caller_boolean_override_and_missing_evidence_stays_failed(tmp_path, monkeypatch):
    from src.services.paper_acceptance_service import PaperAcceptanceService

    db, account_id = _setup_db(tmp_path, monkeypatch, "no_bools.db")
    try:
        svc = PaperAcceptanceService(db)
        for fn in (svc.record_validation_day, svc.build_report):
            params = set(inspect.signature(fn).parameters.keys())
            forbidden = {
                "risk_gate_passed",
                "drill_passed",
                "kill_switch_passed",
                "restart_drill_passed",
                "disconnect_drill_passed",
                "force_pass",
                "override_pass",
                "reconciliation_ok",
                "integrity_ok",
            }
            assert params.isdisjoint(forbidden)

        with pytest.raises(TypeError):
            svc.build_report(account_id, datetime(2026, 4, 30, 10, 0, tzinfo=timezone.utc), risk_gate_passed=True)  # type: ignore[call-arg]

        report = svc.build_report(account_id, datetime(2026, 4, 30, 10, 0, tzinfo=timezone.utc))
        assert report.passed is False
        for missing_rule in (
            "kill_switch_rejection_drill",
            "paper_rejection_or_expiry_drill",
            "restart_idempotency_drill",
            "data_disconnect_fail_closed_drill",
            "risk_gate_regression_passing",
        ):
            assert report.rule_results[missing_rule]["passed"] is False
            assert report.rule_results[missing_rule]["status"] == "missing_evidence"
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_factual_evidence_checks_risk_hash_ledger_reconciliation_and_kill_switch_ordering(
    tmp_path, monkeypatch
):
    from src.services.paper_acceptance_service import PaperAcceptanceService

    db, account_id = _setup_db(tmp_path, monkeypatch, "factual_checks.db")
    try:
        sessions = _official_sessions("cn", 3)
        s0, s1, s2 = sessions
        svc = PaperAcceptanceService(db)

        # Clean fill + valid risk hash + kill switch engaged THEN rejected.
        _insert_proposal_with_valid_fill(
            db,
            account_id=account_id,
            proposal_id="prop-clean-1",
            market="cn",
            symbol="600519",
            side="buy",
            quantity=100,
            price=10.0,
            fees=5.0,
            taxes=0.0,
            session_date=s0.session_date,
            event_utc=s0.opens_at + timedelta(minutes=30),
        )
        _insert_kill_switch_drill(
            db,
            account_id=account_id,
            proposal_id="prop-ks-1",
            market="cn",
            symbol="600519",
            engaged_utc=s1.opens_at + timedelta(minutes=10),
            rejected_utc=s1.opens_at + timedelta(minutes=20),
            released_utc=s1.opens_at + timedelta(minutes=30),
        )
        for s in (s0, s1):
            rid = _insert_close_run(db, market="cn", closes_at=s.closes_at)
            svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=s.session_date,
                monitor_run_id=rid,
                as_of=s.closes_at + timedelta(hours=1),
            )

        clean_rep = svc.build_report(account_id, s1.closes_at + timedelta(hours=2))
        assert clean_rep.rule_results["valid_risk_decision_hashes"]["passed"] is True
        assert clean_rep.rule_results["unique_identities"]["passed"] is True
        assert clean_rep.rule_results["order_fill_ledger_reconciliation"]["passed"] is True
        assert clean_rep.rule_results["zero_blocking_reconciliations"]["passed"] is True
        assert clean_rep.rule_results["kill_switch_rejection_drill"]["passed"] is True
        assert clean_rep.rule_results["paper_rejection_or_expiry_drill"]["passed"] is True
        assert clean_rep.passed is False  # Missing sessions + uncontracted drills/regression

        # Inject a corrupted risk-decision hash AND a ledger price mismatch AND a blocking reconciliation.
        _insert_proposal_with_valid_fill(
            db,
            account_id=account_id,
            proposal_id="prop-bad-1",
            market="cn",
            symbol="600519",
            side="sell",
            quantity=100,
            price=12.0,
            fees=5.0,
            taxes=1.2,
            session_date=s2.session_date,
            event_utc=s2.opens_at + timedelta(minutes=30),
            corrupt_risk_hash=True,
            ledger_price_override=12.5,
        )
        with db.get_session() as session:
            session.add(
                PortfolioReconciliationSnapshot(
                    account_id=account_id,
                    as_of=_local_naive(s2.closes_at),
                    broker_snapshot_json="{}",
                    calculated_snapshot_json="{}",
                    differences_json='[{"field":"cash"}]',
                    status="blocking",
                    created_at=_local_naive(s2.closes_at),
                )
            )
            session.commit()

        bad_rep = svc.build_report(account_id, s2.closes_at + timedelta(hours=2))
        assert bad_rep.rule_results["valid_risk_decision_hashes"]["passed"] is False
        assert bad_rep.rule_results["order_fill_ledger_reconciliation"]["passed"] is False
        assert bad_rep.rule_results["zero_blocking_reconciliations"]["passed"] is False
        assert bad_rep.passed is False
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_profit_independence_losing_window_keeps_operational_checks_green_while_profitable_bypass_fails(
    tmp_path, monkeypatch
):
    from src.services.paper_acceptance_service import PaperAcceptanceService

    # Losing window: buy @ 10.0, sell @ 8.0 (realized loss + drawdown)
    db_loss, acct_loss = _setup_db(tmp_path, monkeypatch, "losing.db")
    try:
        sessions = _official_sessions("cn", 30)
        svc = PaperAcceptanceService(db_loss)
        _insert_proposal_with_valid_fill(
            db_loss,
            account_id=acct_loss,
            proposal_id="loss-buy",
            market="cn",
            symbol="600519",
            side="buy",
            quantity=100,
            price=10.0,
            fees=5.0,
            taxes=0.0,
            session_date=sessions[0].session_date,
            event_utc=sessions[0].opens_at + timedelta(minutes=20),
        )
        _insert_proposal_with_valid_fill(
            db_loss,
            account_id=acct_loss,
            proposal_id="loss-sell",
            market="cn",
            symbol="600519",
            side="sell",
            quantity=100,
            price=8.0,
            fees=5.0,
            taxes=0.8,
            session_date=sessions[1].session_date,
            event_utc=sessions[1].opens_at + timedelta(minutes=20),
        )
        _insert_kill_switch_drill(
            db_loss,
            account_id=acct_loss,
            proposal_id="loss-ks",
            market="cn",
            symbol="600519",
            engaged_utc=sessions[2].opens_at + timedelta(minutes=10),
            rejected_utc=sessions[2].opens_at + timedelta(minutes=20),
        )
        for sess in sessions:
            rid = _insert_close_run(db_loss, market="cn", closes_at=sess.closes_at)
            svc.record_validation_day(
                account_id=acct_loss,
                market="cn",
                session_date=sess.session_date,
                monitor_run_id=rid,
                as_of=sess.closes_at + timedelta(hours=1),
            )
        loss_rep = svc.build_report(acct_loss, sessions[-1].closes_at + timedelta(hours=2))
        assert loss_rep.metrics["realized_pnl_by_currency"]["CNY"] < 0
        assert loss_rep.metrics["win_rate"] == 0.0
        assert loss_rep.metrics["max_drawdown_by_currency"]["CNY"] > 0
        # All 7 DB-verifiable operational rules pass despite losing money!
        for rule_name in (
            "qualifying_sessions_per_market",
            "valid_risk_decision_hashes",
            "unique_identities",
            "order_fill_ledger_reconciliation",
            "zero_blocking_reconciliations",
            "kill_switch_rejection_drill",
            "paper_rejection_or_expiry_drill",
        ):
            assert loss_rep.rule_results[rule_name]["passed"] is True
        # Overall stays False ONLY because the 3 uncontracted drill/regression rules are absent.
        assert loss_rep.passed is False
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()

    # Profitable window with a risk-hash bypass -> operational gate fails despite profit.
    db_win, acct_win = _setup_db(tmp_path, monkeypatch, "profitable_bypass.db")
    try:
        sessions = _official_sessions("cn", 3)
        svc = PaperAcceptanceService(db_win)
        _insert_proposal_with_valid_fill(
            db_win,
            account_id=acct_win,
            proposal_id="win-buy",
            market="cn",
            symbol="600519",
            side="buy",
            quantity=100,
            price=10.0,
            fees=5.0,
            taxes=0.0,
            session_date=sessions[0].session_date,
            event_utc=sessions[0].opens_at + timedelta(minutes=20),
        )
        _insert_proposal_with_valid_fill(
            db_win,
            account_id=acct_win,
            proposal_id="win-sell-bypass",
            market="cn",
            symbol="600519",
            side="sell",
            quantity=100,
            price=15.0,
            fees=5.0,
            taxes=1.5,
            session_date=sessions[1].session_date,
            event_utc=sessions[1].opens_at + timedelta(minutes=20),
            corrupt_risk_hash=True,
        )
        win_rep = svc.build_report(acct_win, sessions[1].closes_at + timedelta(hours=2))
        assert win_rep.metrics["realized_pnl_by_currency"]["CNY"] > 0
        assert win_rep.rule_results["valid_risk_decision_hashes"]["passed"] is False
        assert win_rep.passed is False
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


@pytest.mark.parametrize("tampered_field", ["passed", "window_start", "window_end"])
def test_report_immutability_deterministic_hash_and_tamper_detection(
    tmp_path, monkeypatch, tampered_field
):
    from src.services.paper_acceptance_service import (
        REPORT_INTEGRITY_KIND,
        PaperAcceptanceError,
        PaperAcceptanceService,
    )

    db, account_id = _setup_db(tmp_path, monkeypatch, "immutability.db")
    try:
        sess = _official_sessions("cn", 1)[0]
        rid = _insert_close_run(db, market="cn", closes_at=sess.closes_at)
        as_of = sess.closes_at + timedelta(hours=2)
        svc = PaperAcceptanceService(db)
        svc.record_validation_day(
            account_id=account_id,
            market="cn",
            session_date=sess.session_date,
            monitor_run_id=rid,
            as_of=as_of,
        )

        r1 = svc.build_report(account_id, as_of)
        r2 = svc.build_report(account_id, as_of)
        assert r1.report_hash == r2.report_hash
        assert r1.canonical_payload_json == r2.canonical_payload_json
        assert r1.id == r2.id
        assert r1.reused_existing is False
        assert r2.reused_existing is True
        assert r1.integrity_kind == REPORT_INTEGRITY_KIND
        assert "not_signature" in r1.integrity_kind
        assert r1.passed is False

        check_ok = svc.verify_report(report_hash=r1.report_hash)
        assert check_ok["valid"] is True
        assert check_ok["passed"] is False
        assert check_ok["integrity_kind"] == REPORT_INTEGRITY_KIND

        # Immutability triggers block UPDATE and DELETE.
        with pytest.raises(DatabaseError):
            with db._engine.begin() as conn:
                conn.exec_driver_sql(
                    f"UPDATE paper_acceptance_reports SET passed = 1 WHERE id = {r1.id}"
                )
        with pytest.raises(DatabaseError):
            with db._engine.begin() as conn:
                conn.exec_driver_sql(
                    f"DELETE FROM paper_acceptance_reports WHERE id = {r1.id}"
                )

        # Simulate offline tampering after dropping trigger -> verify_report catches hash/field mismatch.
        tampered_value = 1 if tampered_field == "passed" else "2000-01-01"
        with db._engine.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER trg_acceptance_report_immutable_update")
            conn.exec_driver_sql(
                f"UPDATE paper_acceptance_reports SET {tampered_field} = ? WHERE id = ?",
                (tampered_value, r1.id),
            )
        check_tampered = svc.verify_report(report_id=r1.id)
        assert check_tampered["valid"] is False
        assert check_tampered["reason"] == "mirrored_column_mismatch"
        with pytest.raises(PaperAcceptanceError) as error:
            svc.build_report(account_id, as_of)
        assert error.value.code == "report_integrity_conflict"
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_build_report_revalidates_direct_db_tampered_validation_days(tmp_path, monkeypatch):
    from src.services.paper_acceptance_service import PaperAcceptanceService
    from src.storage import PaperValidationDayRecord

    db, account_id = _setup_db(tmp_path, monkeypatch, "tampered_days.db")
    try:
        sess = _official_sessions("cn", 1, start=date(2026, 4, 30))[0]
        failed_run = _insert_close_run(db, market="cn", closes_at=sess.closes_at, status="failed")
        ok_run = _insert_close_run(
            db, market="cn", closes_at=sess.closes_at, status="succeeded", target="ok-run"
        )
        # Directly insert invalid rows bypassing service: holiday (2026-05-01) and failed monitor run.
        with db.get_session() as session:
            session.add(
                PaperValidationDayRecord(
                    account_id=account_id,
                    market="cn",
                    session_date=date(2026, 5, 1),  # Labor Day holiday
                    exchange="XSHG",
                    session_closes_at=datetime(2026, 5, 1, 7, 0, tzinfo=timezone.utc),
                    monitor_run_id=ok_run,
                    ledger_reconciliation_status="matched",
                    integrity_status="ok",
                    metrics_json="{}",
                )
            )
            session.add(
                PaperValidationDayRecord(
                    account_id=account_id,
                    market="cn",
                    session_date=sess.session_date,
                    exchange="XSHG",
                    session_closes_at=sess.closes_at,
                    monitor_run_id=failed_run,
                    ledger_reconciliation_status="matched",
                    integrity_status="ok",
                    metrics_json="{}",
                )
            )
            session.commit()

        svc = PaperAcceptanceService(db)
        rep = svc.build_report(account_id, datetime(2026, 5, 2, 12, 0, tzinfo=timezone.utc))
        assert rep.qualifying_counts == {"cn": 0}
        excluded = rep.rule_results["qualifying_sessions_per_market"]["details"]["excluded_validation_days"]
        assert len(excluded) == 2
        assert rep.passed is False
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_kill_switch_rejection_ordering_and_unsupported_market_proposal_fail_closed(
    tmp_path, monkeypatch
):
    from src.services.paper_acceptance_service import PaperAcceptanceService

    db, account_id = _setup_db(tmp_path, monkeypatch, "ks_ordering_and_us.db")
    try:
        sess = _official_sessions("cn", 1)[0]
        # Kill switch released BEFORE rejection -> does NOT satisfy kill_switch_rejection_drill!
        _insert_kill_switch_drill(
            db,
            account_id=account_id,
            proposal_id="prop-ks-after-release",
            market="cn",
            symbol="600519",
            engaged_utc=sess.opens_at + timedelta(minutes=5),
            released_utc=sess.opens_at + timedelta(minutes=10),
            rejected_utc=sess.opens_at + timedelta(minutes=15),
        )
        # Proposal in unsupported market ('us') -> fails closed on represented market calendar.
        with db.get_session() as session:
            session.add(
                TradeProposalRecord(
                    proposal_id="prop-us-1",
                    account_id=account_id,
                    source="manual",
                    payload_json=_canonical_json(
                        {
                            "proposal_id": "prop-us-1",
                            "account_id": account_id,
                            "symbol": "AAPL",
                            "market": "us",
                            "side": "buy",
                            "quantity": 1,
                            "limit_price": 100.0,
                        }
                    ),
                    status="rejected",
                    expires_at=_local_naive(sess.closes_at),
                    created_at=_local_naive(sess.opens_at + timedelta(minutes=20)),
                    updated_at=_local_naive(sess.opens_at + timedelta(minutes=20)),
                )
            )
            session.commit()

        svc = PaperAcceptanceService(db)
        rep = svc.build_report(account_id, sess.closes_at + timedelta(hours=2))
        assert rep.rule_results["kill_switch_rejection_drill"]["passed"] is False
        assert "us" in rep.represented_markets
        assert rep.rule_results["qualifying_sessions_per_market"]["passed"] is False
        assert "us" in rep.rule_results["qualifying_sessions_per_market"]["details"]["unsupported_markets"]
        assert rep.passed is False
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_expired_order_drill_and_pre_window_drill_exclusion(tmp_path, monkeypatch):
    from src.services.paper_acceptance_service import PaperAcceptanceService

    db, account_id = _setup_db(tmp_path, monkeypatch, "expiry_and_window.db")
    try:
        sessions = _official_sessions("cn", 3)
        s0, s1, s2 = sessions
        svc = PaperAcceptanceService(db)

        # Record validation days starting on s1 and s2 (so window starts at s1).
        for s in (s1, s2):
            rid = _insert_close_run(db, market="cn", closes_at=s.closes_at)
            svc.record_validation_day(
                account_id=account_id,
                market="cn",
                session_date=s.session_date,
                monitor_run_id=rid,
                as_of=s.closes_at + timedelta(hours=1),
            )

        # Kill-switch drill occurred BEFORE window start (on s0) -> MUST NOT count for window [s1, s2]!
        _insert_kill_switch_drill(
            db,
            account_id=account_id,
            proposal_id="prop-ks-before-window",
            market="cn",
            symbol="600519",
            engaged_utc=s0.opens_at + timedelta(minutes=10),
            rejected_utc=s0.opens_at + timedelta(minutes=20),
        )

        # Expired paper order inside window (on s1) -> satisfies paper_rejection_or_expiry_drill.
        exp_local = _local_naive(s1.closes_at)
        sub_local = _local_naive(s1.opens_at + timedelta(minutes=30))
        p_payload = {
            "proposal_id": "prop-exp-1",
            "account_id": account_id,
            "symbol": "600519",
            "market": "cn",
            "side": "buy",
            "quantity": 100,
            "limit_price": 10.0,
        }
        d_payload = {
            "proposal": p_payload,
            "decision": {"allowed": True, "reasons": [], "worst_case_cny": 1005.0},
            "context": {"as_of": (s1.opens_at + timedelta(minutes=30)).isoformat()},
        }
        digest = _sha256_canonical(d_payload)
        with db.get_session() as session:
            session.add(
                TradeProposalRecord(
                    proposal_id="prop-exp-1",
                    account_id=account_id,
                    source="consensus",
                    payload_json=_canonical_json(p_payload),
                    status="submitted",
                    expires_at=exp_local,
                    created_at=sub_local,
                    updated_at=sub_local,
                )
            )
            session.add(
                OrderIntentRecord(
                    intent_id="intent-exp-1",
                    proposal_id="prop-exp-1",
                    client_order_id="paper:prop-exp-1",
                    payload_json=_canonical_json(p_payload),
                    risk_decision_hash=digest,
                    worst_case_cny_notional=1005.0,
                    created_at=sub_local,
                )
            )
            session.add(
                PaperOrderRecord(
                    order_id="order-exp-1",
                    client_order_id="paper:prop-exp-1",
                    intent_id="intent-exp-1",
                    status="expired",
                    submitted_at=sub_local,
                    expires_at=exp_local,
                    created_at=sub_local,
                    updated_at=exp_local + timedelta(minutes=1),
                )
            )
            session.add(
                TradingAuditRecord(
                    event_key="proposal-decision:prop-exp-1",
                    actor="paper",
                    entity="prop-exp-1",
                    action="submit",
                    after_json=_canonical_json(
                        {
                            "result": {"status": "submitted", "proposal_id": "prop-exp-1"},
                            "decision_hash": digest,
                            "decision_payload": d_payload,
                        }
                    ),
                    created_at=sub_local,
                )
            )
            session.commit()

        rep = svc.build_report(account_id, s2.closes_at + timedelta(hours=2))
        assert rep.window_start == s1.session_date
        assert rep.window_end == s2.session_date
        assert rep.rule_results["kill_switch_rejection_drill"]["passed"] is False
        assert rep.rule_results["paper_rejection_or_expiry_drill"]["passed"] is True
        assert "order-exp-1" in rep.rule_results["paper_rejection_or_expiry_drill"]["details"]["expired_order_ids"]
        assert rep.passed is False
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()
