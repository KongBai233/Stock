# -*- coding: utf-8 -*-
"""Market-aware slot calculation for Stock Desk monitoring."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, Protocol, Sequence
from zoneinfo import ZoneInfo


MONITOR_LANES = ("quote_10m", "news_30m", "close_deep")
_INTRADAY_INTERVALS = {
    "quote_10m": timedelta(minutes=10),
    "news_30m": timedelta(minutes=30),
}
_CLOSE_DELAY = timedelta(minutes=20)
_LANE_ORDER = {lane: index for index, lane in enumerate(MONITOR_LANES)}


def _as_utc(value: datetime, *, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class MarketSession:
    """One regular exchange session expressed entirely in aware UTC time."""

    market: str
    session_date: date
    opens_at: datetime
    closes_at: datetime
    break_starts_at: datetime | None = None
    break_ends_at: datetime | None = None

    def __post_init__(self) -> None:
        for field_name in ("opens_at", "closes_at", "break_starts_at", "break_ends_at"):
            value = getattr(self, field_name)
            if value is not None:
                object.__setattr__(self, field_name, _as_utc(value, field_name=field_name))
        if self.market not in {"cn", "hk"}:
            raise ValueError(f"unsupported monitoring market: {self.market}")
        if self.opens_at >= self.closes_at:
            raise ValueError("session open must be before close")
        if (self.break_starts_at is None) != (self.break_ends_at is None):
            raise ValueError("session break requires both start and end")
        if self.break_starts_at is not None:
            if not (
                self.opens_at < self.break_starts_at
                < self.break_ends_at
                < self.closes_at
            ):
                raise ValueError("session break must be inside the regular session")


@dataclass(frozen=True)
class MonitorSlot:
    """Stable identity for one due monitoring lane invocation."""

    lane: str
    market: str
    target: str
    session_date: date
    scheduled_slot: datetime

    def __post_init__(self) -> None:
        if self.lane not in MONITOR_LANES:
            raise ValueError(f"unsupported monitoring lane: {self.lane}")
        if self.market not in {"cn", "hk"}:
            raise ValueError(f"unsupported monitoring market: {self.market}")
        normalized_target = str(self.target or "").strip()
        if not normalized_target:
            raise ValueError("monitoring target is required")
        object.__setattr__(self, "target", normalized_target)
        object.__setattr__(
            self,
            "scheduled_slot",
            _as_utc(self.scheduled_slot, field_name="scheduled_slot"),
        )

    @property
    def job_key(self) -> str:
        return f"{self.lane}:{self.market}:{self.target}"


class CalendarAdapter(Protocol):
    def local_date(self, market: str, now: datetime) -> date:
        ...

    def session_for_date(self, market: str, session_date: date) -> MarketSession | None:
        ...

    def previous_session(self, market: str, before_date: date) -> MarketSession | None:
        ...


class ExchangeCalendarAdapter:
    """Translate exchange-calendars objects into the narrow schedule contract."""

    _MARKET_CONFIG = {
        "cn": ("XSHG", "Asia/Shanghai"),
        "hk": ("XHKG", "Asia/Hong_Kong"),
    }

    def __init__(self, calendars: Mapping[str, Any] | None = None) -> None:
        if calendars is None:
            import exchange_calendars as xcals

            calendars = {
                market: xcals.get_calendar(calendar_name)
                for market, (calendar_name, _timezone_name) in self._MARKET_CONFIG.items()
            }
        missing = set(self._MARKET_CONFIG) - set(calendars)
        if missing:
            raise ValueError(f"missing exchange calendars: {sorted(missing)}")
        self._calendars = dict(calendars)

    def local_date(self, market: str, now: datetime) -> date:
        now_utc = _as_utc(now, field_name="now")
        _calendar_name, timezone_name = self._market_config(market)
        return now_utc.astimezone(ZoneInfo(timezone_name)).date()

    def session_for_date(self, market: str, session_date: date) -> MarketSession | None:
        calendar = self._calendar(market)
        if not bool(calendar.is_session(session_date)):
            return None
        label = calendar.date_to_session(session_date)
        return self._build_session(market, calendar, label)

    def previous_session(self, market: str, before_date: date) -> MarketSession | None:
        calendar = self._calendar(market)
        try:
            if bool(calendar.is_session(before_date)):
                label = calendar.previous_session(calendar.date_to_session(before_date))
            else:
                label = calendar.date_to_session(before_date, direction="previous")
        except (KeyError, ValueError):
            return None
        return self._build_session(market, calendar, label)

    def _market_config(self, market: str) -> tuple[str, str]:
        try:
            return self._MARKET_CONFIG[market]
        except KeyError as exc:
            raise ValueError(f"unsupported monitoring market: {market}") from exc

    def _calendar(self, market: str):
        self._market_config(market)
        return self._calendars[market]

    @staticmethod
    def _calendar_datetime(value: Any) -> datetime | None:
        if value is None:
            return None
        if hasattr(value, "to_pydatetime"):
            value = value.to_pydatetime()
        if not isinstance(value, datetime):
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _build_session(self, market: str, calendar: Any, label: Any) -> MarketSession:
        break_start = self._calendar_datetime(calendar.session_break_start(label))
        break_end = self._calendar_datetime(calendar.session_break_end(label))
        return MarketSession(
            market=market,
            session_date=label.date(),
            opens_at=self._required_calendar_datetime(calendar.session_open(label), "session open"),
            closes_at=self._required_calendar_datetime(calendar.session_close(label), "session close"),
            break_starts_at=break_start,
            break_ends_at=break_end,
        )

    def _required_calendar_datetime(self, value: Any, field_name: str) -> datetime:
        result = self._calendar_datetime(value)
        if result is None:
            raise ValueError(f"exchange calendar returned no {field_name}")
        return result


class MarketMonitorSchedule:
    """Calculate only the latest eligible slot for each requested lane."""

    def __init__(
        self,
        *,
        calendar_adapter: CalendarAdapter | None = None,
        calendars: Mapping[str, Any] | None = None,
    ) -> None:
        if calendar_adapter is not None and calendars is not None:
            raise ValueError("pass calendar_adapter or calendars, not both")
        self.calendar_adapter = calendar_adapter or ExchangeCalendarAdapter(calendars)

    def due_slots(
        self,
        *,
        market: str,
        now: datetime,
        target: str = "market",
        lanes: Sequence[str] = MONITOR_LANES,
        last_scheduled_slots: Mapping[str, datetime] | None = None,
    ) -> tuple[MonitorSlot, ...]:
        now_utc = _as_utc(now, field_name="now")
        if market not in {"cn", "hk"}:
            raise ValueError(f"unsupported monitoring market: {market}")
        requested_lanes = tuple(dict.fromkeys(lanes))
        invalid_lanes = set(requested_lanes) - set(MONITOR_LANES)
        if invalid_lanes:
            raise ValueError(f"unsupported monitoring lanes: {sorted(invalid_lanes)}")

        local_date = self.calendar_adapter.local_date(market, now_utc)
        current_session = self.calendar_adapter.session_for_date(market, local_date)
        candidates: list[MonitorSlot] = []

        if current_session is not None:
            for lane, interval in _INTRADAY_INTERVALS.items():
                if lane not in requested_lanes:
                    continue
                scheduled_slot = self._latest_intraday_slot(current_session, now_utc, interval)
                if scheduled_slot is not None:
                    candidates.append(
                        MonitorSlot(
                            lane=lane,
                            market=market,
                            target=target,
                            session_date=current_session.session_date,
                            scheduled_slot=scheduled_slot,
                        )
                    )

        if "close_deep" in requested_lanes:
            close_session = current_session
            if close_session is None or now_utc < close_session.closes_at + _CLOSE_DELAY:
                close_session = self.calendar_adapter.previous_session(market, local_date)
            if close_session is not None:
                scheduled_slot = close_session.closes_at + _CLOSE_DELAY
                if scheduled_slot <= now_utc:
                    candidates.append(
                        MonitorSlot(
                            lane="close_deep",
                            market=market,
                            target=target,
                            session_date=close_session.session_date,
                            scheduled_slot=scheduled_slot,
                        )
                    )

        last_slots = last_scheduled_slots or {}
        due = [
            slot
            for slot in candidates
            if self._is_after_cursor(slot, last_slots)
        ]
        due.sort(key=lambda slot: (slot.scheduled_slot, _LANE_ORDER[slot.lane]))
        return tuple(due)

    @staticmethod
    def _latest_intraday_slot(
        session: MarketSession,
        now: datetime,
        interval: timedelta,
    ) -> datetime | None:
        segments = [(session.opens_at, session.closes_at)]
        if session.break_starts_at is not None and session.break_ends_at is not None:
            segments = [
                (session.opens_at, session.break_starts_at),
                (session.break_ends_at, session.closes_at),
            ]

        candidates: list[datetime] = []
        interval_seconds = int(interval.total_seconds())
        for starts_at, ends_at in segments:
            if now < starts_at:
                continue
            eligible_until = min(now, ends_at)
            elapsed_seconds = int((eligible_until - starts_at).total_seconds())
            steps = elapsed_seconds // interval_seconds
            candidate = starts_at + (interval * steps)
            if candidate <= ends_at:
                candidates.append(candidate)
        return max(candidates, default=None)

    @staticmethod
    def _is_after_cursor(
        slot: MonitorSlot,
        last_scheduled_slots: Mapping[str, datetime],
    ) -> bool:
        last = last_scheduled_slots.get(slot.job_key)
        if last is None:
            last = last_scheduled_slots.get(slot.lane)
        if last is None:
            return True
        return slot.scheduled_slot > _as_utc(last, field_name="last_scheduled_slot")
