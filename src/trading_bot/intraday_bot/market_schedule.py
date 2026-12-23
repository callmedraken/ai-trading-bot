"""US equity market holiday, early-close, and live-calendar schedule guard.

Two-layer design for Bot 2 Path A (isolated from Bot 1 Portfolio Manager and
frozen ``NYSEMarketCalendar`` contracts):

1. **Deterministic Offline Layer (all US equity exchanges — NYSE/Nasdaq/ARCA):**
   - All 10 annual US market full holidays via ``NYSEMarketCalendar``.
   - All 3 annual 13:00 ET early-close sessions (July 3, Black Friday,
     Christmas Eve) with exact weekend/observance rules.
   - Known special / unscheduled US market closures (e.g. National Days of
     Mourning, Hurricane Sandy) plus optional local overrides.
2. **Live Exchange Calendar & Clock Layer (Alpaca ``/v2/calendar`` & ``/v2/clock``):**
   - Queries authoritative US exchange open/close hours via Windows Credential
     Manager Alpaca keys, automatically detecting any newly announced special
     holiday, National Day of Mourning, emergency closure, or ad-hoc early close.
   - Caches the upcoming calendar window to avoid excessive API calls and falls
     back seamlessly to Layer 1 if offline.
   - Verifies live ``/v2/clock`` (``is_open``) before executing a scheduled cycle
     so unexpected intraday halts or surprise closures fail closed.
"""

from __future__ import annotations

import http.client
import json
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Final
from zoneinfo import ZoneInfo

from trading_bot.domain._validation import normalize_utc
from trading_bot.market_calendar import NYSEMarketCalendar
from trading_bot.review_paper.alpaca_windows_credentials import (
    read_current_product_alpaca_secrets,
)

_ET: Final[ZoneInfo] = ZoneInfo("America/New_York")
_NORMAL_OPEN_ET: Final[time] = time(9, 30)
_NORMAL_CLOSE_ET: Final[time] = time(16, 0)
_EARLY_CLOSE_ET: Final[time] = time(13, 0)

ALPACA_CALENDAR_HOSTS: Final[tuple[str, ...]] = (
    "paper-api.alpaca.markets",
    "api.alpaca.markets",
)

# Documented unscheduled / special US equity market full closures not covered
# by annual holiday formulas (National Days of Mourning, weather emergencies).
KNOWN_SPECIAL_MARKET_CLOSURES: Final[frozenset[date]] = frozenset(
    {
        date(2012, 10, 29),  # Hurricane Sandy
        date(2012, 10, 30),  # Hurricane Sandy
        date(2018, 12, 5),  # National Day of Mourning (George H.W. Bush)
        date(2025, 1, 9),  # National Day of Mourning (Jimmy Carter)
    }
)


@dataclass(frozen=True, slots=True)
class MarketSessionSchedule:
    """Authoritative open/close schedule for one US equity trading day."""

    session_date: date
    open_et: time = _NORMAL_OPEN_ET
    close_et: time = _NORMAL_CLOSE_ET
    source: str = "DETERMINISTIC_US_EQUITIES"

    @property
    def is_early_close(self) -> bool:
        return self.close_et < _NORMAL_CLOSE_ET

    @property
    def open_utc(self) -> datetime:
        return datetime.combine(self.session_date, self.open_et, tzinfo=_ET).astimezone(
            UTC
        )

    @property
    def close_utc(self) -> datetime:
        return datetime.combine(
            self.session_date, self.close_et, tzinfo=_ET
        ).astimezone(UTC)

    def decision_utc(self, *, minutes_before_close: int = 10) -> datetime:
        return self.close_utc - timedelta(minutes=max(1, minutes_before_close))

    def decision_label_et(self, *, minutes_before_close: int = 10) -> str:
        dec_et = self.decision_utc(
            minutes_before_close=minutes_before_close
        ).astimezone(_ET)
        stamp = dec_et.strftime("%H:%M ET")
        if self.is_early_close:
            return f"{stamp} (Early Close)"
        return stamp


@dataclass(frozen=True, slots=True)
class MarketClockStatus:
    """Live US exchange clock snapshot from ``/v2/clock``."""

    is_open: bool
    timestamp_utc: datetime
    next_open_utc: datetime | None = None
    next_close_utc: datetime | None = None
    source: str = "ALPACA_CLOCK"


def deterministic_us_early_close_dates(year: int) -> frozenset[date]:
    """Return the standard US equity 13:00 ET early-close dates for ``year``.

    Covers all three annual US equity half-days:
    - July 3 (day before Independence Day, when Mon-Thu; if July 4 is Sat,
      July 3 is a full observed holiday instead).
    - Black Friday (Friday after the 4th Thursday of November).
    - Christmas Eve (Dec 24, when Mon-Thu; if Dec 25 is Sat, Dec 24 is a
      full observed holiday instead).
    """
    early: set[date] = set()

    july_3 = date(year, 7, 3)
    if july_3.weekday() in (0, 1, 2, 3):  # Mon-Thu (Fri means July 4 is Sat -> closed)
        early.add(july_3)

    # Thanksgiving is the 4th Thursday of November -> Black Friday is +1 day.
    nov_1 = date(year, 11, 1)
    thu_offset = (3 - nov_1.weekday()) % 7
    thanksgiving = nov_1 + timedelta(days=thu_offset + 21)
    early.add(thanksgiving + timedelta(days=1))

    dec_24 = date(year, 12, 24)
    if dec_24.weekday() in (0, 1, 2, 3):  # Mon-Thu (Fri means Dec 25 is Sat -> closed)
        early.add(dec_24)

    return frozenset(early)


def deterministic_us_market_session(
    day: date,
    *,
    calendar: NYSEMarketCalendar | None = None,
    extra_closed_dates: frozenset[date] = frozenset(),
    extra_early_closes: Mapping[date, time] | None = None,
) -> MarketSessionSchedule | None:
    """Return deterministic US equity session hours for ``day``, or None if closed."""
    if day.weekday() >= 5:
        return None
    if day in KNOWN_SPECIAL_MARKET_CLOSURES or day in extra_closed_dates:
        return None
    cal = calendar or NYSEMarketCalendar()
    midday_utc = datetime.combine(day, time(12, 0), tzinfo=_ET).astimezone(UTC)
    if not cal.is_trading_session(midday_utc):
        return None

    if extra_early_closes and day in extra_early_closes:
        close_t = extra_early_closes[day]
    elif day in deterministic_us_early_close_dates(day.year):
        close_t = _EARLY_CLOSE_ET
    else:
        close_t = _NORMAL_CLOSE_ET
    return MarketSessionSchedule(
        session_date=day,
        open_et=_NORMAL_OPEN_ET,
        close_et=close_t,
        source="DETERMINISTIC_US_EQUITIES",
    )


def _parse_hhmm(raw: str) -> time:
    parts = raw.strip().split(":")
    return time(int(parts[0]), int(parts[1]))


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(cleaned)
    return normalize_utc(dt, "clock_timestamp")


class AlpacaMarketCalendarClient:
    """Read-only Alpaca ``/v2/calendar`` & ``/v2/clock`` client using WinCredMan."""

    def __init__(
        self,
        *,
        hosts: tuple[str, ...] = ALPACA_CALENDAR_HOSTS,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._hosts = hosts
        self._timeout_seconds = timeout_seconds

    def _get_json(self, path: str) -> object:
        secrets = read_current_product_alpaca_secrets()
        last_status: int | None = None
        last_err: Exception | None = None
        for host in self._hosts:
            try:

                def _fetch(
                    key: str,
                    secret: str,
                    *,
                    _host: str = host,
                    _path: str = path,
                ) -> tuple[int, str]:
                    conn = http.client.HTTPSConnection(
                        _host, timeout=self._timeout_seconds
                    )
                    try:
                        conn.request(
                            "GET",
                            _path,
                            headers={
                                "APCA-API-KEY-ID": key,
                                "APCA-API-SECRET-KEY": secret,
                                "Accept": "application/json",
                            },
                        )
                        resp = conn.getresponse()
                        body = resp.read().decode("utf-8", errors="replace")
                        return int(resp.status), body
                    finally:
                        conn.close()

                status, body = secrets.use(_fetch)
            except Exception as exc:
                last_err = exc
                continue
            if status == 200:
                return json.loads(body)
            last_status = status
        if last_status is not None:
            raise RuntimeError(f"ALPACA_CALENDAR_HTTP_{last_status}")
        err_name = type(last_err).__name__ if last_err else "UNKNOWN"
        raise RuntimeError(f"ALPACA_CALENDAR_UNAVAILABLE:{err_name}")

    def fetch_calendar(
        self, start_date: date, end_date: date
    ) -> dict[date, MarketSessionSchedule]:
        qs = urllib.parse.urlencode(
            {"start": start_date.isoformat(), "end": end_date.isoformat()}
        )
        payload = self._get_json(f"/v2/calendar?{qs}")
        if not isinstance(payload, list):
            raise RuntimeError("ALPACA_CALENDAR_INVALID_PAYLOAD")
        sessions: dict[date, MarketSessionSchedule] = {}
        for row in payload:
            if not isinstance(row, dict):
                continue
            d_raw = row.get("date")
            o_raw = row.get("open")
            c_raw = row.get("close")
            if (
                not isinstance(d_raw, str)
                or not isinstance(o_raw, str)
                or not isinstance(c_raw, str)
            ):
                continue
            sd = date.fromisoformat(d_raw)
            sessions[sd] = MarketSessionSchedule(
                session_date=sd,
                open_et=_parse_hhmm(o_raw),
                close_et=_parse_hhmm(c_raw),
                source="ALPACA_LIVE",
            )
        return sessions

    def fetch_clock(self) -> MarketClockStatus:
        payload = self._get_json("/v2/clock")
        if not isinstance(payload, dict) or "is_open" not in payload:
            raise RuntimeError("ALPACA_CLOCK_INVALID_PAYLOAD")
        ts = _parse_iso_utc(payload.get("timestamp")) or datetime.now(UTC)
        return MarketClockStatus(
            is_open=bool(payload["is_open"]),
            timestamp_utc=ts,
            next_open_utc=_parse_iso_utc(payload.get("next_open")),
            next_close_utc=_parse_iso_utc(payload.get("next_close")),
            source="ALPACA_CLOCK",
        )


class USMarketScheduleProvider:
    """Two-layer US equity schedule provider (live exchange + offline fallback)."""

    def __init__(
        self,
        *,
        calendar: NYSEMarketCalendar | None = None,
        live_calendar_fetcher: Callable[
            [date, date], Mapping[date, MarketSessionSchedule]
        ]
        | None = None,
        live_clock_fetcher: Callable[[], MarketClockStatus] | None = None,
        extra_closed_dates: frozenset[date] = frozenset(),
        extra_early_closes: Mapping[date, time] | None = None,
        cache_ttl: timedelta = timedelta(hours=6),
    ) -> None:
        self._calendar = calendar or NYSEMarketCalendar()
        self._live_calendar_fetcher = live_calendar_fetcher
        self._live_clock_fetcher = live_clock_fetcher
        self._extra_closed_dates = extra_closed_dates
        self._extra_early_closes = dict(extra_early_closes or {})
        self._cache_ttl = cache_ttl

        self._cached_range: tuple[date, date] | None = None
        self._cached_sessions: dict[date, MarketSessionSchedule] = {}
        self._cached_at_utc: datetime | None = None
        self._last_live_error: str | None = None

    @property
    def last_live_error(self) -> str | None:
        return self._last_live_error

    @property
    def has_live_calendar(self) -> bool:
        return self._live_calendar_fetcher is not None

    def _ensure_live_cache(self, anchor_day: date, now_utc: datetime) -> bool:
        if self._live_calendar_fetcher is None:
            return False
        if (
            self._cached_range is not None
            and self._cached_at_utc is not None
            and self._cached_range[0] <= anchor_day <= self._cached_range[1]
            and (now_utc - self._cached_at_utc) < self._cache_ttl
        ):
            return True
        start = anchor_day - timedelta(days=10)
        end = anchor_day + timedelta(days=45)
        try:
            fetched = dict(self._live_calendar_fetcher(start, end))
        except Exception as exc:
            self._last_live_error = f"{type(exc).__name__}: {exc}"
            return False
        self._cached_sessions = fetched
        self._cached_range = (start, end)
        self._cached_at_utc = now_utc
        self._last_live_error = None
        return True

    def session_for_date(
        self, day: date, *, now_utc: datetime | None = None
    ) -> MarketSessionSchedule | None:
        """Return session hours for ``day`` or None if the US market is closed."""
        obs_utc = normalize_utc(now_utc or datetime.now(UTC), "now_utc")
        if day in self._extra_closed_dates:
            return None
        if self._ensure_live_cache(day, obs_utc):
            if self._cached_range and (
                self._cached_range[0] <= day <= self._cached_range[1]
            ):
                # Authoritative live exchange calendar: absence means CLOSED
                # (catches National Days of Mourning & unscheduled holidays).
                sess = self._cached_sessions.get(day)
                if sess is None:
                    return None
                if day in self._extra_early_closes and (
                    self._extra_early_closes[day] < sess.close_et
                ):
                    return MarketSessionSchedule(
                        session_date=day,
                        open_et=sess.open_et,
                        close_et=self._extra_early_closes[day],
                        source=sess.source,
                    )
                return sess
        return deterministic_us_market_session(
            day,
            calendar=self._calendar,
            extra_closed_dates=self._extra_closed_dates,
            extra_early_closes=self._extra_early_closes,
        )

    def is_trading_day(self, now_utc: datetime) -> bool:
        now_norm = normalize_utc(now_utc, "now_utc")
        return (
            self.session_for_date(now_norm.astimezone(_ET).date(), now_utc=now_norm)
            is not None
        )

    def next_session(
        self, day: date, *, now_utc: datetime | None = None
    ) -> MarketSessionSchedule:
        obs_utc = normalize_utc(now_utc or datetime.now(UTC), "now_utc")
        probe = day + timedelta(days=1)
        for _ in range(30):
            sess = self.session_for_date(probe, now_utc=obs_utc)
            if sess is not None:
                return sess
            probe += timedelta(days=1)
        raise RuntimeError(f"NO_TRADING_SESSION_WITHIN_30_DAYS:{day.isoformat()}")

    def previous_session(
        self, day: date, *, now_utc: datetime | None = None
    ) -> MarketSessionSchedule:
        obs_utc = normalize_utc(now_utc or datetime.now(UTC), "now_utc")
        probe = day - timedelta(days=1)
        for _ in range(30):
            sess = self.session_for_date(probe, now_utc=obs_utc)
            if sess is not None:
                return sess
            probe -= timedelta(days=1)
        raise RuntimeError(f"NO_PRIOR_TRADING_SESSION_WITHIN_30_DAYS:{day.isoformat()}")

    def verify_market_open_for_execution(
        self, *, require_live_clock: bool = False
    ) -> tuple[bool, str]:
        """Verify live exchange ``/v2/clock`` before executing a daily cycle.

        Fails closed when ``/v2/clock`` reports ``is_open=False`` (e.g. an
        unscheduled market halt or special closure). If ``/v2/clock`` is
        unreachable, fails closed when ``require_live_clock=True`` (LIVE_ARMED)
        and logs a fallback warning in shadow mode.
        """
        if self._live_clock_fetcher is None:
            return True, "CLOCK_CHECK_NOT_CONFIGURED"
        try:
            clock = self._live_clock_fetcher()
        except Exception as exc:
            self._last_live_error = f"{type(exc).__name__}: {exc}"
            if require_live_clock:
                return False, f"LIVE_CLOCK_UNAVAILABLE:{type(exc).__name__}"
            return True, f"CLOCK_FALLBACK:{type(exc).__name__}"
        if not clock.is_open:
            return False, "EXCHANGE_CLOCK_CLOSED"
        return True, "EXCHANGE_CLOCK_OPEN"
