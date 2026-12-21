"""Tests for Phase 1 continuous multi-session shadow loop, equity curve, and backups."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from trading_bot.portfolio_manager.gui_auto_refresh import AutoRefreshResult
from trading_bot.portfolio_manager.gui_autonomous_loop import (
    ContinuousLoopState,
    ContinuousShadowController,
    is_fatal_auth_or_safety_error,
    load_persisted_equity_curve,
    record_shadow_equity_point,
    run_post_session_maintenance,
)
from trading_bot.portfolio_manager.gui_preferences import (
    PortfolioManagerPreferences,
    resolve_data_dirs,
)

_FP = "a" * 64


def _fake_service(
    *,
    equity: Decimal = Decimal("1000.00"),
    cash: Decimal = Decimal("250.00"),
) -> object:
    obs = SimpleNamespace(
        broker_reported_equity=equity,
        locally_computed_equity=equity,
        cash=cash,
    )
    snap = SimpleNamespace(observation=obs)
    return SimpleNamespace(snapshot=lambda: snap)


def _make_refresh_result(
    tmp_path: Path,
    *,
    refreshed_at_utc: datetime,
    valuation_session: str,
    equity: Decimal = Decimal("1000.00"),
    cash: Decimal = Decimal("250.00"),
    spy_price: str = "600.00",
    fingerprint: str = _FP,
    orders_placed: int = 0,
) -> AutoRefreshResult:
    run_dir = (
        tmp_path
        / "runs"
        / f"shadow-refresh-{valuation_session}-{refreshed_at_utc.hour}"
    )
    packet_dir = run_dir / "alpaca-packet"
    packet_dir.mkdir(parents=True, exist_ok=True)
    obs_file = run_dir / "rh-shadow-observation.json"
    obs_file.write_text(
        json.dumps({"quotes": {"SPY": {"last_trade_price": spy_price}}}),
        encoding="utf-8",
    )
    return AutoRefreshResult(
        packet_dir=packet_dir,
        observation_file=obs_file,
        refreshed_at_utc=refreshed_at_utc,
        valuation_session=valuation_session,
        account_fingerprint=fingerprint,
        quotes_count=4,
        orders_placed=orders_placed,
        service=_fake_service(equity=equity, cash=cash),  # type: ignore[arg-type]
    )


def test_record_shadow_equity_point_persists_returns_and_is_idempotent(
    tmp_path: Path,
) -> None:
    r1 = _make_refresh_result(
        tmp_path,
        refreshed_at_utc=datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
        valuation_session="2026-12-11",
        equity=Decimal("1000.00"),
        cash=Decimal("100.00"),
        spy_price="500.00",
    )
    pts1 = record_shadow_equity_point(tmp_path, r1)
    assert len(pts1) == 1
    assert pts1[0].portfolio_equity == Decimal("1000.00")
    assert pts1[0].benchmark_symbol == "SPY"
    assert pts1[0].benchmark_close == Decimal("500.00")
    assert pts1[0].portfolio_return_pct == Decimal("0")

    # Re-recording the exact same timestamp is handled gracefully (no crash).
    pts_dup = record_shadow_equity_point(tmp_path, r1)
    assert len(pts_dup) == 1

    # Second session records cumulative portfolio & SPY returns.
    r2 = _make_refresh_result(
        tmp_path,
        refreshed_at_utc=datetime(2026, 12, 15, 15, 0, tzinfo=UTC),
        valuation_session="2026-12-14",
        equity=Decimal("1050.00"),
        cash=Decimal("100.00"),
        spy_price="510.00",
    )
    pts2 = record_shadow_equity_point(tmp_path, r2)
    assert len(pts2) == 2
    assert pts2[1].portfolio_return_pct == Decimal("5")
    assert pts2[1].benchmark_return_pct == Decimal("2")

    loaded = load_persisted_equity_curve(tmp_path, _FP)
    assert len(loaded) == 2
    assert loaded[-1].portfolio_equity == Decimal("1050.00")


def test_post_session_maintenance_backs_up_sqlite_and_prunes_old_dirs(
    tmp_path: Path,
) -> None:
    dirs = resolve_data_dirs(tmp_path)
    dirs.ensure_exists()

    # Create a valid SQLite DB via record_shadow_equity_point.
    r1 = _make_refresh_result(
        tmp_path,
        refreshed_at_utc=datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
        valuation_session="2026-12-11",
    )
    record_shadow_equity_point(tmp_path, r1)

    # Seed 5 old shadow-refresh dirs plus an unrelated primed-live dir.
    for i in range(5):
        d = dirs.runs_dir / f"shadow-refresh-old-{i:02d}"
        d.mkdir(parents=True, exist_ok=True)
    primed = dirs.runs_dir / "primed-live"
    primed.mkdir(parents=True, exist_ok=True)

    # Seed 4 old backup dirs.
    for i in range(4):
        b = dirs.backups_dir / f"backup-2026010{i}T000000Z-aaaa{i:04d}"
        b.mkdir(parents=True, exist_ok=True)

    summary = run_post_session_maintenance(
        tmp_path,
        account_fingerprint=_FP,
        now_utc=datetime(2026, 12, 14, 21, 5, tzinfo=UTC),
        max_backups=2,
        max_run_dirs=2,
    )
    assert summary["backup_file_count"] == 1
    assert summary["pruned_backups"] == 3  # 4 seeded + 1 new - 2 kept = 3 pruned
    assert summary["pruned_run_dirs"] >= 3
    assert primed.exists()
    remaining_backups = [p for p in dirs.backups_dir.iterdir() if p.is_dir()]
    assert len(remaining_backups) == 2


def test_continuous_shadow_multi_session_deduplicates_and_backs_up(
    tmp_path: Path,
) -> None:
    # Simulate: Sunday closed -> Monday open (tick 1) -> Monday open (tick 2, dedup!)
    # -> Monday after-hours -> Tuesday open (tick 3) -> completes 2 sessions.
    timestamps = iter(
        [
            datetime(2026, 12, 13, 18, 0, tzinfo=UTC),  # Sunday closed
            datetime(2026, 12, 14, 15, 0, tzinfo=UTC),  # Monday open (session 1)
            datetime(
                2026, 12, 14, 16, 0, tzinfo=UTC
            ),  # Monday still open (must dedup!)
            datetime(2026, 12, 14, 22, 0, tzinfo=UTC),  # Monday after hours
            datetime(2026, 12, 15, 15, 0, tzinfo=UTC),  # Tuesday open (session 2)
        ]
    )
    last_ts = [datetime(2026, 12, 15, 15, 0, tzinfo=UTC)]

    def fake_clock() -> datetime:
        try:
            ts = next(timestamps)
            last_ts[0] = ts
            return ts
        except StopIteration:
            return last_ts[0]

    refresh_calls: list[datetime] = []

    def fake_refresh() -> AutoRefreshResult:
        now = last_ts[0]
        refresh_calls.append(now)
        eq = Decimal("1000.00") if len(refresh_calls) == 1 else Decimal("1020.00")
        return _make_refresh_result(
            tmp_path,
            refreshed_at_utc=now,
            valuation_session=now.date().isoformat(),
            equity=eq,
            spy_price="500.00" if len(refresh_calls) == 1 else "505.00",
        )

    controller = ContinuousShadowController(
        data_root=tmp_path,
        refresh_fn=fake_refresh,
        poll_interval_seconds=0.01,
        clock=fake_clock,
        max_sessions=2,
    )
    final = controller.run_forever()
    assert final.sessions_completed == 2
    assert len(refresh_calls) == 2
    assert final.last_completed_session is not None
    assert final.last_completed_session.isoformat() == "2026-12-15"
    assert final.last_backup_file_count == 1

    curve = load_persisted_equity_curve(tmp_path, _FP)
    assert len(curve) == 2
    assert curve[-1].portfolio_return_pct == Decimal("2")


def test_continuous_shadow_retries_transient_error_and_halts_on_auth_error(
    tmp_path: Path,
) -> None:
    assert is_fatal_auth_or_safety_error(RuntimeError("HTTP 403 Forbidden"))
    assert is_fatal_auth_or_safety_error(RuntimeError("OAuth token EXPIRED"))
    assert not is_fatal_auth_or_safety_error(TimeoutError("temporary socket timeout"))

    # Transient error recovers on attempt 2.
    attempts = {"count": 0}

    def flaky_refresh() -> AutoRefreshResult:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise ConnectionError("temporary network blip")
        return _make_refresh_result(
            tmp_path,
            refreshed_at_utc=datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
            valuation_session="2026-12-11",
        )

    ctrl_ok = ContinuousShadowController(
        data_root=tmp_path,
        refresh_fn=flaky_refresh,
        poll_interval_seconds=0.01,
        retry_backoff_seconds=(0.01, 0.01),
        clock=lambda: datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
        max_sessions=1,
    )
    snap_ok = ctrl_ok.run_forever()
    assert snap_ok.sessions_completed == 1
    assert attempts["count"] == 2

    # Auth error halts immediately without retrying.
    auth_calls = {"count": 0}

    def auth_fail_refresh() -> AutoRefreshResult:
        auth_calls["count"] += 1
        raise RuntimeError("Alpaca HTTP error status=403")

    ctrl_halt = ContinuousShadowController(
        data_root=tmp_path,
        refresh_fn=auth_fail_refresh,
        poll_interval_seconds=0.01,
        retry_backoff_seconds=(0.01, 0.01),
        clock=lambda: datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
        max_sessions=1,
    )
    snap_halt = ctrl_halt.run_forever()
    assert snap_halt.state is ContinuousLoopState.HALTED_ERROR
    assert auth_calls["count"] == 1


def test_continuous_shadow_halts_immediately_on_kill_switch(tmp_path: Path) -> None:
    called = {"count": 0}

    def should_not_run() -> AutoRefreshResult:
        called["count"] += 1
        raise AssertionError("refresh must not execute when kill switch is engaged")

    ctrl = ContinuousShadowController(
        data_root=tmp_path,
        refresh_fn=should_not_run,
        poll_interval_seconds=0.01,
        clock=lambda: datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
        kill_switch_checker=lambda: (True, "Owner emergency stop"),
    )
    snap = ctrl.run_forever()
    assert snap.state is ContinuousLoopState.HALTED_KILL_SWITCH
    assert "Owner emergency stop" in snap.message
    assert called["count"] == 0


def test_window_continuous_shadow_button_and_persisted_overview_summary(
    tmp_path: Path,
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QPushButton

    from trading_bot.portfolio_manager.application import build_application_service
    from trading_bot.portfolio_manager.operational_window import PortfolioManagerWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    # Build a synthetic service and seed persisted equity curve for its fingerprint.
    from argparse import Namespace

    args = Namespace(
        demo="pm1",
        mode="shadow",
        state_root=tmp_path / "state",
        research_interval=0.0,
        theme="dark",
        market_inputs_dir=None,
        shadow_observation_json=None,
        shadow_strategy="low_turn_dual_trend",
        withdrawal_reserve_pct=Decimal("10"),
        universe="SPY,QQQ,SHY,IEF",
        open_buffer_minutes=5,
        close_buffer_minutes=5,
        whole_shares_only=False,
        pivot_evidence_json=None,
    )
    service = build_application_service(args)
    snap = service.snapshot()
    fp = snap.account_fingerprint

    # Persist 2 equity points for the active account fingerprint.
    r1 = _make_refresh_result(
        tmp_path,
        refreshed_at_utc=datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
        valuation_session="2026-12-11",
        equity=Decimal("100.00"),
        cash=Decimal("100.00"),
        spy_price="500.00",
        fingerprint=fp,
    )
    r2 = _make_refresh_result(
        tmp_path,
        refreshed_at_utc=datetime(2026, 12, 15, 15, 0, tzinfo=UTC),
        valuation_session="2026-12-14",
        equity=Decimal("103.50"),
        cash=Decimal("103.50"),
        spy_price="505.00",
        fingerprint=fp,
    )
    record_shadow_equity_point(tmp_path, r1)
    record_shadow_equity_point(tmp_path, r2)

    prefs = PortfolioManagerPreferences(poll_interval_seconds=1.0)
    window = PortfolioManagerWindow(
        service,
        data_root=tmp_path,
        preferences=prefs,
        standby_clock=lambda: datetime(
            2026, 12, 13, 18, 0, tzinfo=UTC
        ),  # closed Sunday
        auto_refresh_fn=lambda _p: r2,
    )
    try:
        btn = window.findChild(QPushButton, "pmContinuousShadow")
        assert btn is not None
        assert btn.text() == "Start continuous shadow"

        # Overview performance summary should reflect the SPY Buy & Hold comparison.
        perf_text = window._performance_summary.text()
        assert "Portfolio Manager: $103.50 (+3.50%)" in perf_text
        assert "If SPY Buy & Hold: $101.00 (+1.00%)" in perf_text
        assert "Edge vs SPY: +$2.50 (+2.50%)" in perf_text
        assert "2 session(s)" in perf_text

        # Start and stop continuous shadow cleanly.
        btn.click()
        app.processEvents()
        assert window._continuous_controller is not None
        assert btn.text() == "Stop continuous"

        btn.click()
        app.processEvents()
        assert window._continuous_controller is not None
        assert window._continuous_controller._stop_event.is_set()
    finally:
        window.close()
        app.processEvents()
