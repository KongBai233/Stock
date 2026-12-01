# -*- coding: utf-8 -*-
"""Deterministic schedule tests for Stock Desk monitoring lanes."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from src.services.market_monitor_schedule import MarketMonitorSchedule, MarketSession


def _local_datetime(day: date, hour: int, minute: int) -> datetime:
    return datetime(
        day.year,
        day.month,
        day.day,
        hour,
        minute,
        tzinfo=ZoneInfo("Asia/Shanghai"),
    )


class _FakeCalendarAdapter:
    def __init__(self, sessions):
        self._sessions = {
            (session.market, session.session_date): session
            for session in sessions
        }

    def local_date(self, market: str, now: datetime) -> date:
        del market
        return now.astimezone(ZoneInfo("Asia/Shanghai")).date()

    def session_for_date(self, market: str, session_date: date):
        return self._sessions.get((market, session_date))

    def previous_session(self, market: str, before_date: date):
        candidates = [
            session
            for (candidate_market, candidate_date), session in self._sessions.items()
            if candidate_market == market and candidate_date < before_date
        ]
        return max(candidates, key=lambda session: session.session_date, default=None)


class MarketMonitorScheduleTestCase(unittest.TestCase):
    def setUp(self) -> None:
        friday = date(2026, 1, 2)
        monday = date(2026, 1, 5)
        self.friday = friday
        self.monday = monday
        self.sessions = [
            self._session("cn", friday, close_hour=15, break_start=(11, 30), break_end=(13, 0)),
            self._session("hk", friday, close_hour=16, break_start=(12, 0), break_end=(13, 0)),
            self._session("cn", monday, close_hour=15, break_start=(11, 30), break_end=(13, 0)),
            self._session("hk", monday, close_hour=16, break_start=(12, 0), break_end=(13, 0)),
        ]
        self.schedule = MarketMonitorSchedule(
            calendar_adapter=_FakeCalendarAdapter(self.sessions),
        )

    def _session(
        self,
        market: str,
        session_date: date,
        *,
        close_hour: int,
        break_start: tuple[int, int],
        break_end: tuple[int, int],
    ):
        return MarketSession(
            market=market,
            session_date=session_date,
            opens_at=_local_datetime(session_date, 9, 30).astimezone(timezone.utc),
            break_starts_at=_local_datetime(session_date, *break_start).astimezone(timezone.utc),
            break_ends_at=_local_datetime(session_date, *break_end).astimezone(timezone.utc),
            closes_at=_local_datetime(session_date, close_hour, 0).astimezone(timezone.utc),
        )

    def _due(self, market: str, local_now: datetime, lane: str, **kwargs):
        return self.schedule.due_slots(
            market=market,
            now=local_now.astimezone(timezone.utc),
            lanes=(lane,),
            **kwargs,
        )

    def test_cn_intraday_slots_exclude_lunch_break(self) -> None:
        before_afternoon = self._due(
            "cn",
            _local_datetime(self.monday, 12, 45),
            "quote_10m",
        )
        after_afternoon_open = self._due(
            "cn",
            _local_datetime(self.monday, 13, 7),
            "quote_10m",
        )

        self.assertEqual(len(before_afternoon), 1)
        self.assertEqual(
            before_afternoon[0].scheduled_slot,
            _local_datetime(self.monday, 11, 30).astimezone(timezone.utc),
        )
        self.assertEqual(
            after_afternoon_open[0].scheduled_slot,
            _local_datetime(self.monday, 13, 0).astimezone(timezone.utc),
        )

    def test_hk_slots_are_independent_from_cn_close(self) -> None:
        local_now = _local_datetime(self.monday, 15, 35)

        cn_slots = self._due("cn", local_now, "quote_10m")
        hk_slots = self._due("hk", local_now, "quote_10m")

        self.assertEqual(
            cn_slots[0].scheduled_slot,
            _local_datetime(self.monday, 15, 0).astimezone(timezone.utc),
        )
        self.assertEqual(
            hk_slots[0].scheduled_slot,
            _local_datetime(self.monday, 15, 30).astimezone(timezone.utc),
        )

    def test_weekend_and_holiday_have_no_intraday_slots(self) -> None:
        saturday = _local_datetime(date(2026, 1, 3), 10, 30)
        holiday = _local_datetime(date(2026, 1, 6), 10, 30)

        for local_now in (saturday, holiday):
            self.assertEqual(self._due("cn", local_now, "quote_10m"), ())
            self.assertEqual(self._due("hk", local_now, "news_30m"), ())

    def test_first_quote_slot_is_aligned_from_session_open(self) -> None:
        before_open = self._due(
            "cn",
            _local_datetime(self.monday, 9, 29),
            "quote_10m",
        )
        first_tick = self._due(
            "cn",
            _local_datetime(self.monday, 9, 35),
            "quote_10m",
        )

        self.assertEqual(before_open, ())
        self.assertEqual(len(first_tick), 1)
        self.assertEqual(
            first_tick[0].scheduled_slot,
            _local_datetime(self.monday, 9, 30).astimezone(timezone.utc),
        )

    def test_close_work_is_due_after_twenty_minutes_only_once(self) -> None:
        previous_close = _local_datetime(self.friday, 15, 20).astimezone(timezone.utc)
        before_due = self._due(
            "cn",
            _local_datetime(self.monday, 15, 19),
            "close_deep",
            last_scheduled_slots={"close_deep": previous_close},
        )
        due = self._due(
            "cn",
            _local_datetime(self.monday, 15, 20),
            "close_deep",
            last_scheduled_slots={"close_deep": previous_close},
        )

        self.assertEqual(before_due, ())
        self.assertEqual(len(due), 1)
        self.assertEqual(
            due[0].scheduled_slot,
            _local_datetime(self.monday, 15, 20).astimezone(timezone.utc),
        )
        already_seen = self._due(
            "cn",
            _local_datetime(self.monday, 15, 40),
            "close_deep",
            last_scheduled_slots={"close_deep": due[0].scheduled_slot},
        )
        self.assertEqual(already_seen, ())

    def test_restart_returns_only_latest_current_session_slot(self) -> None:
        slots = self._due(
            "cn",
            _local_datetime(self.monday, 10, 47),
            "quote_10m",
        )

        self.assertEqual(len(slots), 1)
        self.assertEqual(
            slots[0].scheduled_slot,
            _local_datetime(self.monday, 10, 40).astimezone(timezone.utc),
        )

    def test_clock_before_stored_cursor_does_not_duplicate_work(self) -> None:
        slots = self._due(
            "cn",
            _local_datetime(self.monday, 10, 30),
            "quote_10m",
            last_scheduled_slots={
                "quote_10m": _local_datetime(self.monday, 10, 40).astimezone(timezone.utc),
            },
        )

        self.assertEqual(slots, ())

    def test_weekend_can_return_one_missed_close_slot(self) -> None:
        slots = self._due(
            "cn",
            _local_datetime(date(2026, 1, 3), 9, 0),
            "close_deep",
        )

        self.assertEqual(len(slots), 1)
        self.assertEqual(slots[0].session_date, self.friday)
        self.assertEqual(
            slots[0].scheduled_slot,
            _local_datetime(self.friday, 15, 20).astimezone(timezone.utc),
        )

    def test_naive_clock_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            self.schedule.due_slots(
                market="cn",
                now=datetime(2026, 1, 5, 10, 0),
            )


if __name__ == "__main__":
    unittest.main()
