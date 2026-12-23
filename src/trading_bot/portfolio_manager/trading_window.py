"""Standalone deterministic NYSE trading window evaluator.

Evaluates whether a UTC timestamp falls inside an active NYSE regular trading
window (accounting for weekends, NYSE holidays, standard 13:00 ET early-close
sessions, America/New_York DST transitions, and optional open/close buffers).

This module performs no network calls, clock reads, or broker/trading effects.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Final
from zoneinfo import ZoneInfo

from trading_bot.domain._validation import normalize_utc
from trading_bot.market_calendar.exceptions import (
    CalendarDateOutOfRangeError,
    InvalidCalendarInputError,
)
from trading_bot.market_calendar.nyse import NYSEMarketCalendar
from trading_bot.portfolio_manager.market_data import XNYS_REGULAR_CLOSE_LOCAL

_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")
XNYS_REGULAR_OPEN_LOCAL: Final[time] = time(9, 30)
XNYS_EARLY_CLOSE_LOCAL: Final[time] = time(13, 0)
_MAX_BUFFER_MINUTES_EXCLUSIVE: Final[int] = 180


class TradingWindowError(RuntimeError):
    """Raised when trading window configuration or evaluation fails closed."""


class TradingWindowState(StrEnum):
    """Classification of a UTC timestamp against the NYSE trading window."""

    OPEN_TRADING_WINDOW = "OPEN_TRADING_WINDOW"
    PRE_MARKET = "PRE_MARKET"
    AFTER_HOURS = "AFTER_HOURS"
    CLOSED_WEEKEND_OR_HOLIDAY = "CLOSED_WEEKEND_OR_HOLIDAY"


@dataclass(frozen=True, slots=True)
class TradingWindowAssessment:
    """Immutable result of evaluating a UTC timestamp against NYSE hours."""

    evaluated_at_utc: datetime
    state: TradingWindowState
    is_within_trading_window: bool
    session_date: date | None
    window_open_utc: datetime | None
    window_close_utc: datetime | None
    next_window_open_utc: datetime | None
    reason_code: str


def _validate_buffer_minutes(value: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TradingWindowError(f"{field_name} must be an int")
    if value < 0 or value >= _MAX_BUFFER_MINUTES_EXCLUSIVE:
        raise TradingWindowError(
            f"{field_name} must be in range [0, {_MAX_BUFFER_MINUTES_EXCLUSIVE})"
        )
    return value


def _fourth_thursday_of_november(year: int) -> date:
    first = date(year, 11, 1)
    offset = (3 - first.weekday()) % 7
    return first + timedelta(days=offset + 21)


def is_nyse_early_close(session_date: date) -> bool:
    """Return True for standard NYSE 13:00 ET early-close trading sessions.

    Assumes ``session_date`` is already confirmed to be a valid NYSE trading
    session (so observed full-day holidays on July 3 or December 24 are
    already excluded).
    """
    # Day after Thanksgiving (Friday after 4th Thursday in November).
    if session_date == _fourth_thursday_of_november(session_date.year) + timedelta(
        days=1
    ):
        return True
    # Christmas Eve (Dec 24) when it is a trading session (Mon-Thu).
    if session_date.month == 12 and session_date.day == 24:
        return True
    # Day before Independence Day (Jul 3) when it is a trading session (Mon-Thu).
    if session_date.month == 7 and session_date.day == 3:
        return True
    return False


_is_nyse_early_close = is_nyse_early_close


def nyse_session_close_local(session_date: date) -> time:
    """Return the local ``America/New_York`` close time for an NYSE session."""
    return (
        XNYS_EARLY_CLOSE_LOCAL
        if is_nyse_early_close(session_date)
        else XNYS_REGULAR_CLOSE_LOCAL
    )


def nyse_session_close_utc(
    session_date: date,
    *,
    calendar: NYSEMarketCalendar | None = None,
) -> datetime:
    """Return the UTC close timestamp for an NYSE session (early-close aware)."""
    custom = (
        getattr(calendar, "session_close_utc", None) if calendar is not None else None
    )
    if callable(custom):
        return normalize_utc(custom(session_date), "session_close_utc")
    return datetime.combine(
        session_date,
        nyse_session_close_local(session_date),
        tzinfo=_NEW_YORK,
    ).astimezone(UTC)


class TradingWindowEvaluator:
    """Deterministic NYSE trading window evaluator with optional buffers."""

    def __init__(
        self,
        *,
        calendar: NYSEMarketCalendar | None = None,
        open_buffer_minutes: int = 0,
        close_buffer_minutes: int = 0,
    ) -> None:
        if calendar is None:
            resolved_calendar = NYSEMarketCalendar()
        elif isinstance(calendar, NYSEMarketCalendar):
            resolved_calendar = calendar
        else:
            raise TradingWindowError("calendar must be an NYSEMarketCalendar or None")
        self._calendar = resolved_calendar
        self._open_buffer_minutes = _validate_buffer_minutes(
            open_buffer_minutes, "open_buffer_minutes"
        )
        self._close_buffer_minutes = _validate_buffer_minutes(
            close_buffer_minutes, "close_buffer_minutes"
        )

    @property
    def open_buffer_minutes(self) -> int:
        return self._open_buffer_minutes

    @property
    def close_buffer_minutes(self) -> int:
        return self._close_buffer_minutes

    def evaluate(self, now_utc: datetime) -> TradingWindowAssessment:
        """Evaluate ``now_utc`` against the NYSE trading window."""
        try:
            evaluated_at = normalize_utc(now_utc, "now_utc")
        except (TypeError, ValueError) as error:
            raise TradingWindowError(str(error)) from error

        local_date = evaluated_at.astimezone(_NEW_YORK).date()

        try:
            is_session = self._calendar.is_trading_session(evaluated_at)
        except (CalendarDateOutOfRangeError, InvalidCalendarInputError) as error:
            raise TradingWindowError(str(error)) from error

        if not is_session:
            next_open = self._next_session_window_open(evaluated_at)
            return TradingWindowAssessment(
                evaluated_at_utc=evaluated_at,
                state=TradingWindowState.CLOSED_WEEKEND_OR_HOLIDAY,
                is_within_trading_window=False,
                session_date=None,
                window_open_utc=None,
                window_close_utc=None,
                next_window_open_utc=next_open,
                reason_code="CLOSED_WEEKEND_OR_HOLIDAY",
            )

        window_open_utc, window_close_utc = self._session_window_bounds(local_date)

        if evaluated_at < window_open_utc:
            return TradingWindowAssessment(
                evaluated_at_utc=evaluated_at,
                state=TradingWindowState.PRE_MARKET,
                is_within_trading_window=False,
                session_date=local_date,
                window_open_utc=window_open_utc,
                window_close_utc=window_close_utc,
                next_window_open_utc=window_open_utc,
                reason_code="PRE_MARKET_BEFORE_WINDOW_OPEN",
            )

        if evaluated_at < window_close_utc:
            return TradingWindowAssessment(
                evaluated_at_utc=evaluated_at,
                state=TradingWindowState.OPEN_TRADING_WINDOW,
                is_within_trading_window=True,
                session_date=local_date,
                window_open_utc=window_open_utc,
                window_close_utc=window_close_utc,
                next_window_open_utc=None,
                reason_code="OPEN_TRADING_WINDOW",
            )

        next_open = self._next_session_window_open(evaluated_at)
        return TradingWindowAssessment(
            evaluated_at_utc=evaluated_at,
            state=TradingWindowState.AFTER_HOURS,
            is_within_trading_window=False,
            session_date=local_date,
            window_open_utc=window_open_utc,
            window_close_utc=window_close_utc,
            next_window_open_utc=next_open,
            reason_code="AFTER_HOURS_AT_OR_AFTER_WINDOW_CLOSE",
        )

    def _session_window_bounds(self, session_date: date) -> tuple[datetime, datetime]:
        close_local_time = nyse_session_close_local(session_date)
        open_utc = datetime.combine(
            session_date, XNYS_REGULAR_OPEN_LOCAL, tzinfo=_NEW_YORK
        ).astimezone(UTC) + timedelta(minutes=self._open_buffer_minutes)
        close_utc = datetime.combine(
            session_date, close_local_time, tzinfo=_NEW_YORK
        ).astimezone(UTC) - timedelta(minutes=self._close_buffer_minutes)
        if open_utc >= close_utc:
            raise TradingWindowError(
                "buffered trading window is empty for session "
                f"{session_date.isoformat()}"
            )
        return open_utc, close_utc

    def _next_session_window_open(self, evaluated_at: datetime) -> datetime:
        try:
            next_session = self._calendar.next_session(evaluated_at)
        except (CalendarDateOutOfRangeError, InvalidCalendarInputError) as error:
            raise TradingWindowError(str(error)) from error
        next_open, _ = self._session_window_bounds(next_session.session_date)
        return next_open


def resolve_latest_settled_session(
    now_utc: datetime,
    *,
    calendar: NYSEMarketCalendar | None = None,
) -> date:
    """Resolve the latest NYSE trading session date settled as of ``now_utc``.

    On Alpaca free-tier SIP, a NYSE session ``D`` is settled once the UTC
    calendar date advances past ``D`` (``D < now_utc.date()``).
    """
    try:
        evaluated_at = normalize_utc(now_utc, "now_utc")
    except (TypeError, ValueError) as error:
        raise TradingWindowError(str(error)) from error

    if calendar is None:
        resolved_calendar = NYSEMarketCalendar()
    elif isinstance(calendar, NYSEMarketCalendar):
        resolved_calendar = calendar
    else:
        raise TradingWindowError("calendar must be an NYSEMarketCalendar or None")

    # Anchor at 12:00 America/New_York on the UTC calendar date so that
    # NYSEMarketCalendar.previous_session() steps strictly before now_utc.date().
    utc_date = evaluated_at.date()
    anchor_utc = datetime.combine(utc_date, time(12, 0), tzinfo=_NEW_YORK).astimezone(
        UTC
    )
    try:
        return resolved_calendar.previous_session(anchor_utc).session_date
    except (CalendarDateOutOfRangeError, InvalidCalendarInputError) as error:
        raise TradingWindowError(str(error)) from error


__all__ = [
    "TradingWindowAssessment",
    "TradingWindowError",
    "TradingWindowEvaluator",
    "TradingWindowState",
    "XNYS_EARLY_CLOSE_LOCAL",
    "XNYS_REGULAR_OPEN_LOCAL",
    "is_nyse_early_close",
    "nyse_session_close_local",
    "nyse_session_close_utc",
    "resolve_latest_settled_session",
]
