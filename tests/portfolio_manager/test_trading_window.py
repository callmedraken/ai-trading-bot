"""Tests for the standalone NYSE trading window evaluator."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from trading_bot.market_calendar.nyse import NYSEMarketCalendar
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowAssessment,
    TradingWindowError,
    TradingWindowEvaluator,
    TradingWindowState,
    resolve_latest_settled_session,
)

_NEW_YORK = ZoneInfo("America/New_York")


def test_regular_session_boundaries_edt() -> None:
    evaluator = TradingWindowEvaluator()
    # 2026-06-10 Wed EDT (UTC-4): 09:30 ET = 13:30 UTC, 16:00 ET = 20:00 UTC.
    expected_open = datetime(2026, 6, 10, 13, 30, tzinfo=UTC)
    expected_close = datetime(2026, 6, 10, 20, 0, tzinfo=UTC)
    expected_next_open = datetime(2026, 6, 11, 13, 30, tzinfo=UTC)

    # 1 second before open -> PRE_MARKET
    pre = evaluator.evaluate(datetime(2026, 6, 10, 13, 29, 59, tzinfo=UTC))
    assert pre == TradingWindowAssessment(
        evaluated_at_utc=datetime(2026, 6, 10, 13, 29, 59, tzinfo=UTC),
        state=TradingWindowState.PRE_MARKET,
        is_within_trading_window=False,
        session_date=date(2026, 6, 10),
        window_open_utc=expected_open,
        window_close_utc=expected_close,
        next_window_open_utc=expected_open,
        reason_code="PRE_MARKET_BEFORE_WINDOW_OPEN",
    )

    # Exact open -> OPEN_TRADING_WINDOW
    at_open = evaluator.evaluate(expected_open)
    assert at_open.state is TradingWindowState.OPEN_TRADING_WINDOW
    assert at_open.is_within_trading_window is True
    assert at_open.session_date == date(2026, 6, 10)
    assert at_open.window_open_utc == expected_open
    assert at_open.window_close_utc == expected_close
    assert at_open.next_window_open_utc is None
    assert at_open.reason_code == "OPEN_TRADING_WINDOW"

    # Midday -> OPEN_TRADING_WINDOW
    midday = evaluator.evaluate(datetime(2026, 6, 10, 16, 45, tzinfo=UTC))
    assert midday.state is TradingWindowState.OPEN_TRADING_WINDOW
    assert midday.is_within_trading_window is True
    assert midday.next_window_open_utc is None

    # 1 second before close -> OPEN_TRADING_WINDOW
    before_close = evaluator.evaluate(datetime(2026, 6, 10, 19, 59, 59, tzinfo=UTC))
    assert before_close.state is TradingWindowState.OPEN_TRADING_WINDOW
    assert before_close.is_within_trading_window is True

    # Exact close -> AFTER_HOURS
    at_close = evaluator.evaluate(expected_close)
    assert at_close == TradingWindowAssessment(
        evaluated_at_utc=expected_close,
        state=TradingWindowState.AFTER_HOURS,
        is_within_trading_window=False,
        session_date=date(2026, 6, 10),
        window_open_utc=expected_open,
        window_close_utc=expected_close,
        next_window_open_utc=expected_next_open,
        reason_code="AFTER_HOURS_AT_OR_AFTER_WINDOW_CLOSE",
    )


def test_regular_session_dst_est_vs_edt() -> None:
    evaluator = TradingWindowEvaluator()

    # Winter EST (UTC-5): 2026-01-14 Wed -> 09:30 ET = 14:30 UTC, 16:00 ET = 21:00 UTC.
    est = evaluator.evaluate(datetime(2026, 1, 14, 14, 30, tzinfo=UTC))
    assert est.state is TradingWindowState.OPEN_TRADING_WINDOW
    assert est.window_open_utc == datetime(2026, 1, 14, 14, 30, tzinfo=UTC)
    assert est.window_close_utc == datetime(2026, 1, 14, 21, 0, tzinfo=UTC)

    # 14:00 UTC is pre-market in EST (09:00 ET) but open in EDT (10:00 ET).
    est_pre = evaluator.evaluate(datetime(2026, 1, 14, 14, 0, tzinfo=UTC))
    assert est_pre.state is TradingWindowState.PRE_MARKET
    edt_open = evaluator.evaluate(datetime(2026, 7, 15, 14, 0, tzinfo=UTC))
    assert edt_open.state is TradingWindowState.OPEN_TRADING_WINDOW

    # Non-UTC aware datetime is normalized to UTC.
    ny_dt = datetime(2026, 1, 14, 10, 0, tzinfo=_NEW_YORK)
    normalized = evaluator.evaluate(ny_dt)
    assert normalized.evaluated_at_utc == datetime(2026, 1, 14, 15, 0, tzinfo=UTC)
    assert normalized.evaluated_at_utc.tzinfo is UTC
    assert normalized.is_within_trading_window is True


def test_weekend_and_friday_after_hours() -> None:
    evaluator = TradingWindowEvaluator()
    # 2026-06-12 is Friday (EDT). Next session is Mon 2026-06-15 09:30 EDT = 13:30 UTC.
    monday_open = datetime(2026, 6, 15, 13, 30, tzinfo=UTC)

    friday_after = evaluator.evaluate(datetime(2026, 6, 12, 20, 30, tzinfo=UTC))
    assert friday_after.state is TradingWindowState.AFTER_HOURS
    assert friday_after.is_within_trading_window is False
    assert friday_after.next_window_open_utc == monday_open

    saturday = evaluator.evaluate(datetime(2026, 6, 13, 15, 0, tzinfo=UTC))
    assert saturday == TradingWindowAssessment(
        evaluated_at_utc=datetime(2026, 6, 13, 15, 0, tzinfo=UTC),
        state=TradingWindowState.CLOSED_WEEKEND_OR_HOLIDAY,
        is_within_trading_window=False,
        session_date=None,
        window_open_utc=None,
        window_close_utc=None,
        next_window_open_utc=monday_open,
        reason_code="CLOSED_WEEKEND_OR_HOLIDAY",
    )

    sunday = evaluator.evaluate(datetime(2026, 6, 14, 15, 0, tzinfo=UTC))
    assert sunday.state is TradingWindowState.CLOSED_WEEKEND_OR_HOLIDAY
    assert sunday.next_window_open_utc == monday_open


def test_nyse_holidays() -> None:
    evaluator = TradingWindowEvaluator()

    # Thanksgiving 2026-11-26 (Thu, EST) -> next session is Fri 2026-11-27 14:30 UTC.
    thanksgiving = evaluator.evaluate(datetime(2026, 11, 26, 16, 0, tzinfo=UTC))
    assert thanksgiving.state is TradingWindowState.CLOSED_WEEKEND_OR_HOLIDAY
    assert thanksgiving.is_within_trading_window is False
    assert thanksgiving.session_date is None
    assert thanksgiving.next_window_open_utc == datetime(
        2026, 11, 27, 14, 30, tzinfo=UTC
    )

    # Christmas 2026-12-25 (Friday, EST) -> next session is Monday 2026-12-28 14:30 UTC.
    christmas = evaluator.evaluate(datetime(2026, 12, 25, 16, 0, tzinfo=UTC))
    assert christmas.state is TradingWindowState.CLOSED_WEEKEND_OR_HOLIDAY
    assert christmas.next_window_open_utc == datetime(2026, 12, 28, 14, 30, tzinfo=UTC)

    # Independence Day 2026-07-04 is Sat -> observed Fri 2026-07-03 (full holiday).
    july4_observed = evaluator.evaluate(datetime(2026, 7, 3, 15, 0, tzinfo=UTC))
    assert july4_observed.state is TradingWindowState.CLOSED_WEEKEND_OR_HOLIDAY
    assert july4_observed.next_window_open_utc == datetime(
        2026, 7, 6, 13, 30, tzinfo=UTC
    )


def test_early_close_sessions() -> None:
    evaluator = TradingWindowEvaluator()

    # Day after Thanksgiving 2026-11-27 (Fri, EST): 09:30-13:00 ET = 14:30-18:00 UTC.
    black_friday_open = evaluator.evaluate(
        datetime(2026, 11, 27, 17, 59, 59, tzinfo=UTC)
    )
    assert black_friday_open.state is TradingWindowState.OPEN_TRADING_WINDOW
    assert black_friday_open.window_open_utc == datetime(
        2026, 11, 27, 14, 30, tzinfo=UTC
    )
    assert black_friday_open.window_close_utc == datetime(
        2026, 11, 27, 18, 0, tzinfo=UTC
    )

    black_friday_closed = evaluator.evaluate(datetime(2026, 11, 27, 18, 0, tzinfo=UTC))
    assert black_friday_closed.state is TradingWindowState.AFTER_HOURS
    assert black_friday_closed.is_within_trading_window is False
    assert black_friday_closed.next_window_open_utc == datetime(
        2026, 11, 30, 14, 30, tzinfo=UTC
    )

    # Christmas Eve 2026-12-24 (Thursday, EST): 09:30-13:00 ET = 14:30-18:00 UTC.
    xmas_eve = evaluator.evaluate(datetime(2026, 12, 24, 18, 0, tzinfo=UTC))
    assert xmas_eve.state is TradingWindowState.AFTER_HOURS
    assert xmas_eve.window_close_utc == datetime(2026, 12, 24, 18, 0, tzinfo=UTC)
    assert xmas_eve.next_window_open_utc == datetime(2026, 12, 28, 14, 30, tzinfo=UTC)

    # July 3, 2025 (Thursday, EDT): 09:30-13:00 ET = 13:30-17:00 UTC.
    july3 = evaluator.evaluate(datetime(2025, 7, 3, 17, 0, tzinfo=UTC))
    assert july3.state is TradingWindowState.AFTER_HOURS
    assert july3.window_close_utc == datetime(2025, 7, 3, 17, 0, tzinfo=UTC)


def test_open_and_close_buffers() -> None:
    evaluator = TradingWindowEvaluator(
        calendar=NYSEMarketCalendar(),
        open_buffer_minutes=15,
        close_buffer_minutes=10,
    )
    assert evaluator.open_buffer_minutes == 15
    assert evaluator.close_buffer_minutes == 10

    # 2026-06-10 (EDT): regular 13:30-20:00 UTC -> buffered 13:45-19:50 UTC.
    before_buf_open = evaluator.evaluate(datetime(2026, 6, 10, 13, 44, 59, tzinfo=UTC))
    assert before_buf_open.state is TradingWindowState.PRE_MARKET
    assert before_buf_open.next_window_open_utc == datetime(
        2026, 6, 10, 13, 45, tzinfo=UTC
    )

    at_buf_open = evaluator.evaluate(datetime(2026, 6, 10, 13, 45, tzinfo=UTC))
    assert at_buf_open.state is TradingWindowState.OPEN_TRADING_WINDOW
    assert at_buf_open.window_open_utc == datetime(2026, 6, 10, 13, 45, tzinfo=UTC)
    assert at_buf_open.window_close_utc == datetime(2026, 6, 10, 19, 50, tzinfo=UTC)

    at_buf_close = evaluator.evaluate(datetime(2026, 6, 10, 19, 50, tzinfo=UTC))
    assert at_buf_close.state is TradingWindowState.AFTER_HOURS
    assert at_buf_close.next_window_open_utc == datetime(
        2026, 6, 11, 13, 45, tzinfo=UTC
    )


def test_buffers_collapsing_early_close_fail_closed() -> None:
    # Early-close session is 210 min (09:30-13:00 ET). 120 + 90 = 210 -> empty window.
    evaluator = TradingWindowEvaluator(
        open_buffer_minutes=120,
        close_buffer_minutes=90,
    )
    # Regular session (390 min) still succeeds:
    regular = evaluator.evaluate(datetime(2026, 6, 10, 16, 0, tzinfo=UTC))
    assert regular.is_within_trading_window is True

    # Early-close session fails closed:
    with pytest.raises(TradingWindowError, match="buffered trading window is empty"):
        evaluator.evaluate(datetime(2026, 11, 27, 16, 0, tzinfo=UTC))


@pytest.mark.parametrize(
    ("open_buf", "close_buf"),
    [
        (-1, 0),
        (0, -1),
        (180, 0),
        (0, 180),
        (True, 0),
        (0, False),
        (1.5, 0),  # type: ignore[arg-type]
        ("5", 0),  # type: ignore[arg-type]
    ],
)
def test_invalid_buffer_minutes_rejected(open_buf: object, close_buf: object) -> None:
    with pytest.raises(TradingWindowError):
        TradingWindowEvaluator(
            open_buffer_minutes=open_buf,  # type: ignore[arg-type]
            close_buffer_minutes=close_buf,  # type: ignore[arg-type]
        )


def test_invalid_calendar_rejected() -> None:
    with pytest.raises(TradingWindowError, match="NYSEMarketCalendar"):
        TradingWindowEvaluator(calendar="not-a-calendar")  # type: ignore[arg-type]


def test_naive_and_invalid_timestamps_rejected() -> None:
    evaluator = TradingWindowEvaluator()

    with pytest.raises(TradingWindowError):
        evaluator.evaluate(datetime(2026, 6, 10, 15, 0))

    with pytest.raises(TradingWindowError):
        evaluator.evaluate("2026-06-10T15:00:00Z")  # type: ignore[arg-type]


def test_out_of_range_dates_fail_closed() -> None:
    evaluator = TradingWindowEvaluator()

    with pytest.raises(TradingWindowError):
        evaluator.evaluate(datetime(1997, 12, 31, 15, 0, tzinfo=UTC))

    with pytest.raises(TradingWindowError):
        evaluator.evaluate(datetime(2101, 1, 3, 15, 0, tzinfo=UTC))

    # Last day of 2100 after close: next_session is in 2101 -> fail closed.
    with pytest.raises(TradingWindowError):
        evaluator.evaluate(datetime(2100, 12, 31, 22, 0, tzinfo=UTC))


def test_resolve_latest_settled_session_pre_and_post_midnight_utc() -> None:
    # Pre-midnight UTC on Tue 2026-12-08 -> Mon 2026-12-07.
    assert resolve_latest_settled_session(
        datetime(2026, 12, 8, 23, 17, tzinfo=UTC)
    ) == date(2026, 12, 7)
    assert resolve_latest_settled_session(
        datetime(2026, 12, 8, 23, 59, 59, tzinfo=UTC)
    ) == date(2026, 12, 7)

    # Exact midnight and post-midnight UTC on Wed 2026-12-09 -> Tue 2026-12-08.
    assert resolve_latest_settled_session(
        datetime(2026, 12, 9, 0, 0, tzinfo=UTC)
    ) == date(2026, 12, 8)
    assert resolve_latest_settled_session(
        datetime(2026, 12, 9, 0, 5, tzinfo=UTC)
    ) == date(2026, 12, 8)

    # Non-UTC aware datetime (Tue 19:05 EST = Wed 00:05 UTC) normalizes to UTC.
    ny_after_utc_midnight = datetime(2026, 12, 8, 19, 5, tzinfo=_NEW_YORK)
    assert resolve_latest_settled_session(ny_after_utc_midnight) == date(2026, 12, 8)


def test_resolve_latest_settled_session_weekend_and_post_holiday() -> None:
    calendar = NYSEMarketCalendar()

    # Weekend and Monday -> prior Friday 2026-12-11.
    assert resolve_latest_settled_session(
        datetime(2026, 12, 12, 12, 0, tzinfo=UTC), calendar=calendar
    ) == date(2026, 12, 11)
    assert resolve_latest_settled_session(
        datetime(2026, 12, 13, 15, 0, tzinfo=UTC), calendar=calendar
    ) == date(2026, 12, 11)
    assert resolve_latest_settled_session(
        datetime(2026, 12, 14, 15, 0, tzinfo=UTC), calendar=calendar
    ) == date(2026, 12, 11)

    # Tuesday 2026-01-20 after Monday MLK Day holiday (2026-01-19) -> Fri 2026-01-16.
    assert resolve_latest_settled_session(
        datetime(2026, 1, 20, 14, 0, tzinfo=UTC), calendar=calendar
    ) == date(2026, 1, 16)

    # Friday 2026-11-27 after Thursday Thanksgiving (2026-11-26) -> Wed 2026-11-25.
    assert resolve_latest_settled_session(
        datetime(2026, 11, 27, 14, 0, tzinfo=UTC), calendar=calendar
    ) == date(2026, 11, 25)


def test_resolve_latest_settled_session_fail_closed() -> None:
    # Naive datetime rejected.
    with pytest.raises(TradingWindowError):
        resolve_latest_settled_session(datetime(2026, 12, 9, 0, 5))

    # Non-datetime rejected.
    with pytest.raises(TradingWindowError):
        resolve_latest_settled_session("2026-12-09T00:05:00Z")  # type: ignore[arg-type]

    # Invalid calendar rejected.
    with pytest.raises(TradingWindowError, match="NYSEMarketCalendar"):
        resolve_latest_settled_session(
            datetime(2026, 12, 9, 0, 5, tzinfo=UTC),
            calendar="not-a-calendar",  # type: ignore[arg-type]
        )

    # Out-of-range dates fail closed.
    with pytest.raises(TradingWindowError):
        resolve_latest_settled_session(datetime(1997, 12, 31, 15, 0, tzinfo=UTC))

    # 1998-01-01 is New Year's Day, so previous session before 1998-01-02 is in 1997.
    with pytest.raises(TradingWindowError):
        resolve_latest_settled_session(datetime(1998, 1, 2, 0, 5, tzinfo=UTC))

    with pytest.raises(TradingWindowError):
        resolve_latest_settled_session(datetime(2101, 1, 1, 0, 5, tzinfo=UTC))


def test_early_close_propagation_to_lifecycle_sleep_guard_and_runtime(
    tmp_path,
) -> None:
    """Verify 13:00 ET early closes propagate across lifecycle, sleep guard, runtime."""
    from trading_bot.portfolio_manager.autonomous_runtime import (
        _session_close_utc as runtime_session_close_utc,
    )
    from trading_bot.portfolio_manager.live_order_lifecycle import (
        _session_pre_close_cutoff_utc,
    )
    from trading_bot.portfolio_manager.trading_window import (
        nyse_session_close_local,
        nyse_session_close_utc,
    )
    from trading_bot.portfolio_manager.windows_resilience import (
        is_market_sleep_guard_window,
    )

    cal = NYSEMarketCalendar()
    # Christmas Eve 2026-12-24 (Thursday, EST): 13:00 ET = 18:00 UTC.
    assert nyse_session_close_local(date(2026, 12, 24)).hour == 13
    assert nyse_session_close_utc(date(2026, 12, 24), calendar=cal) == datetime(
        2026, 12, 24, 18, 0, tzinfo=UTC
    )
    # Day after Thanksgiving 2026-11-27 (Friday, EST): 13:00 ET = 18:00 UTC.
    assert nyse_session_close_local(date(2026, 11, 27)).hour == 13
    assert _session_pre_close_cutoff_utc(
        datetime(2026, 11, 27, 15, 0, tzinfo=UTC), cal, 15
    ) == datetime(2026, 11, 27, 17, 45, tzinfo=UTC)
    # Regular session 2026-12-23 (Wednesday, EST): 16:00 ET = 21:00 UTC.
    assert nyse_session_close_local(date(2026, 12, 23)).hour == 16
    assert nyse_session_close_utc(date(2026, 12, 23), calendar=cal) == datetime(
        2026, 12, 23, 21, 0, tzinfo=UTC
    )

    # Pre-close auto-cancel cutoff (15 min before close):
    # Dec 24 -> 12:45 ET (17:45 UTC); Dec 23 -> 15:45 ET (20:45 UTC).
    assert _session_pre_close_cutoff_utc(
        datetime(2026, 12, 24, 15, 0, tzinfo=UTC), cal, 15
    ) == datetime(2026, 12, 24, 17, 45, tzinfo=UTC)
    assert _session_pre_close_cutoff_utc(
        datetime(2026, 12, 23, 15, 0, tzinfo=UTC), cal, 15
    ) == datetime(2026, 12, 23, 20, 45, tzinfo=UTC)

    # Autonomous runtime session close rolls over at 13:00 ET on Dec 24.
    assert runtime_session_close_utc(date(2026, 12, 24), cal) == datetime(
        2026, 12, 24, 18, 0, tzinfo=UTC
    )

    # Windows sleep guard releases at 13:10 ET on Dec 24, and is off on Dec 25.
    assert (
        is_market_sleep_guard_window(
            datetime(2026, 12, 24, 18, 5, tzinfo=UTC), calendar=cal
        )
        is True
    )
    assert (
        is_market_sleep_guard_window(
            datetime(2026, 12, 24, 18, 15, tzinfo=UTC), calendar=cal
        )
        is False
    )
    assert (
        is_market_sleep_guard_window(
            datetime(2026, 12, 25, 16, 0, tzinfo=UTC), calendar=cal
        )
        is False
    )


def test_weekly_research_runs_on_last_session_before_holiday_friday(tmp_path) -> None:
    """When Friday is an NYSE holiday (e.g. Christmas), run weekly research Thu."""
    from trading_bot.portfolio_manager.gui_autonomous_live_loop import (
        ContinuousLiveConfig,
        ContinuousLiveController,
    )
    from trading_bot.portfolio_manager.gui_preferences import resolve_data_dirs
    from trading_bot.portfolio_manager.research_daemon import (
        LATEST_PIVOT_EVIDENCE_FILENAME,
    )

    fp = "a" * 64
    dirs = resolve_data_dirs(tmp_path)
    dirs.ensure_exists()
    (dirs.state_dir / LATEST_PIVOT_EVIDENCE_FILENAME).write_text("{}", encoding="utf-8")

    ctrl = ContinuousLiveController(
        data_root=tmp_path,
        account_fingerprint=fp,
        armed_at_utc=datetime(2026, 12, 23, 14, 0, tzinfo=UTC),
        config=ContinuousLiveConfig(research_cadence="weekly", research_weekday=4),
        execute_session_fn=lambda: {},
    )
    # Normal week (Fri 2026-12-18 is a trading session): Thu False, Fri True.
    assert ctrl._should_run_research(date(2026, 12, 17)) is False
    assert ctrl._should_run_research(date(2026, 12, 18)) is True

    # Christmas week (Fri 2026-12-25 is a holiday): Wed False, Thu True.
    assert ctrl._should_run_research(date(2026, 12, 23)) is False
    assert ctrl._should_run_research(date(2026, 12, 24)) is True

    # Good Friday week (Fri 2026-04-03 is a holiday): Wed False, Thu True.
    assert ctrl._should_run_research(date(2026, 4, 1)) is False
    assert ctrl._should_run_research(date(2026, 4, 2)) is True
