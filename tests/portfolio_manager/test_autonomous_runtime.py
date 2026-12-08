from __future__ import annotations

import decimal
import hashlib
import sqlite3
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from trading_bot.domain import Symbol
from trading_bot.portfolio_manager.autonomous_runtime import (
    AutonomousCycleResult,
    AutonomousDesktopScheduler,
    AutonomousRuntimeError,
    EquityCurveStore,
    OAuthTokenExpiryStatus,
    ScheduledCycleAction,
    TradingWindowEvaluator,
    TradingWindowState,
    evaluate_oauth_token_expiry,
    verify_state_backup_integrity,
)
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationCoverage,
    ObservationProvenance,
    OrderCoverage,
    OrderObservation,
    OrderOwnership,
    PortfolioObservation,
    PositionObservation,
)
from trading_bot.portfolio_manager.supervised_execution import (
    SupervisedExecutionCoordinator,
    SupervisedExecutionPolicy,
    SupervisedExecutionStore,
)

_ACCOUNT = hashlib.sha256(b"autonomous-runtime-test-account/v1").hexdigest()
_OTHER_ACCOUNT = hashlib.sha256(b"autonomous-runtime-other-account/v1").hexdigest()
_STAGE1_EXPIRY = datetime(2026, 12, 14, 19, 19, 59, tzinfo=UTC)


class _FakeExecutionTransport:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def review_equity_order(
        self,
        *,
        account_fingerprint: str,
        symbol: str,
        side: str,
        quantity: int,
        limit_price: Decimal,
        time_in_force: str,
        market_hours: str,
    ) -> Mapping[str, object]:
        self.calls.append("review")
        return {"ok": True}

    def place_equity_order(
        self,
        *,
        account_fingerprint: str,
        symbol: str,
        side: str,
        quantity: int,
        limit_price: Decimal,
        time_in_force: str,
        market_hours: str,
        ref_id: str,
    ) -> Mapping[str, object]:
        self.calls.append("place")
        return {"order_id": "should-never-run"}

    def cancel_equity_order(
        self,
        *,
        account_fingerprint: str,
        provider_order_id: str,
    ) -> Mapping[str, object]:
        self.calls.append("cancel")
        return {"cancelled": True}


def _observation(
    *,
    account_fingerprint: str = _ACCOUNT,
    observed_at: datetime = datetime(2026, 12, 8, 21, 5, tzinfo=UTC),
    cash: Decimal = Decimal("4000"),
    unleveraged_buying_power: Decimal = Decimal("4000"),
    broker_reported_equity: Decimal = Decimal("6500"),
    spy_price: Decimal = Decimal("500"),
    orders: tuple[OrderObservation, ...] = (),
) -> PortfolioObservation:
    return PortfolioObservation(
        observed_at=observed_at,
        account_fingerprint=account_fingerprint,
        observed_account_fingerprint=account_fingerprint,
        broker_reported_equity=broker_reported_equity,
        cash=cash,
        buying_power=unleveraged_buying_power,
        unleveraged_buying_power=unleveraged_buying_power,
        positions=(
            PositionObservation(
                symbol=Symbol("SPY"),
                quantity=Decimal("5"),
                available_to_sell=Decimal("5"),
                average_cost=Decimal("480"),
                current_price=spy_price,
                price_observed_at=observed_at,
                supported=True,
            ),
        ),
        orders=orders,
        coverage=ObservationCoverage(
            account_bound=True,
            portfolio_complete=True,
            positions_complete=True,
            quotes_complete=True,
            pagination_complete=True,
            order_scope=OrderCoverage.SYNTHETIC_COMPLETE,
        ),
        provenance=ObservationProvenance.SYNTHETIC,
    )


def _coordinator(
    state_root: Path,
) -> tuple[
    SupervisedExecutionCoordinator,
    SupervisedExecutionStore,
    _FakeExecutionTransport,
]:
    store = SupervisedExecutionStore(state_root, _ACCOUNT)
    transport = _FakeExecutionTransport()
    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT),
        policy=SupervisedExecutionPolicy(
            live_order_dispatch_enabled=False,
            max_order_notional_usd=Decimal("1500"),
            max_equity_drift_usd=Decimal("0"),
            approved_symbols=frozenset({Symbol("SPY"), Symbol("TLT")}),
        ),
        store=store,
        transport=transport,
    )
    return coordinator, store, transport


def test_oauth_token_expiry_fresh_expiring_soon_and_stage1_cutoff() -> None:
    fresh = evaluate_oauth_token_expiry(
        expires_at_utc=_STAGE1_EXPIRY,
        now_utc=datetime(2026, 12, 12, 19, 19, 59, tzinfo=UTC),
    )
    assert fresh.status == "FRESH"
    assert fresh.reauth_required is False
    assert fresh.remaining_seconds == 172_800
    assert fresh.warning_threshold_seconds == 86_400

    at_boundary = evaluate_oauth_token_expiry(
        expires_at_utc=_STAGE1_EXPIRY,
        now_utc=datetime(2026, 12, 13, 19, 19, 59, tzinfo=UTC),
    )
    assert at_boundary.status == "EXPIRING_SOON"
    assert at_boundary.reauth_required is False
    assert at_boundary.remaining_seconds == 86_400

    at_cutoff = evaluate_oauth_token_expiry(
        expires_at_utc=_STAGE1_EXPIRY,
        now_utc=_STAGE1_EXPIRY,
    )
    assert at_cutoff.status == "EXPIRED"
    assert at_cutoff.reauth_required is True
    assert at_cutoff.remaining_seconds == 0

    past_cutoff = evaluate_oauth_token_expiry(
        expires_at_utc=_STAGE1_EXPIRY,
        now_utc=datetime(2026, 12, 14, 20, 0, 0, tzinfo=UTC),
    )
    assert past_cutoff.status == "EXPIRED"
    assert past_cutoff.reauth_required is True
    assert past_cutoff.remaining_seconds == -2401

    offset_tz = timezone(timedelta(hours=-5))
    aware_normalized = evaluate_oauth_token_expiry(
        expires_at_utc=_STAGE1_EXPIRY,
        now_utc=datetime(2026, 12, 14, 14, 19, 59, tzinfo=offset_tz),
    )
    assert aware_normalized.status == "EXPIRED"
    assert aware_normalized.checked_at_utc == _STAGE1_EXPIRY

    with pytest.raises(ValueError):
        evaluate_oauth_token_expiry(
            expires_at_utc=_STAGE1_EXPIRY,
            now_utc=datetime(2026, 12, 14, 19, 0, 0),
        )
    with pytest.raises(ValueError):
        evaluate_oauth_token_expiry(
            expires_at_utc=_STAGE1_EXPIRY,
            now_utc=datetime(2026, 12, 14, 19, 0, 0, tzinfo=UTC),
            warning_threshold=timedelta(0),
        )


def test_equity_curve_store_persistence_monotonicity_and_context_isolation(
    tmp_path: Path,
) -> None:
    store = EquityCurveStore(tmp_path / "equity-state", _ACCOUNT)
    assert store.path == tmp_path / "equity-state" / _ACCOUNT / "equity-curve.sqlite3"
    assert not store.path.exists()
    assert store.list_points() == ()

    with decimal.localcontext(decimal.Context(prec=4)):
        first = store.record_snapshot(
            observed_at_utc=datetime(2026, 11, 30, 21, 5, tzinfo=UTC),
            session_date=date(2026, 11, 30),
            portfolio_equity=Decimal("10000.123456"),
            cash=Decimal("2500.00"),
            benchmark_symbol="SPY",
            benchmark_close=Decimal("500.00"),
        )
        second = store.record_snapshot(
            observed_at_utc=datetime(2026, 12, 1, 21, 5, tzinfo=UTC),
            session_date=date(2026, 12, 1),
            portfolio_equity=Decimal("11234.567891"),
            cash=Decimal("2500.00"),
            benchmark_symbol="SPY",
            benchmark_close=Decimal("512.50"),
        )

    assert first.portfolio_return_pct == Decimal("0")
    assert first.benchmark_return_pct == Decimal("0")

    expected_ctx = decimal.Context(prec=50)
    with decimal.localcontext(expected_ctx):
        expected_port_ret = (
            (Decimal("11234.567891") - Decimal("10000.123456"))
            / Decimal("10000.123456")
        ) * Decimal("100")
        expected_bench_ret = (
            (Decimal("512.50") - Decimal("500.00")) / Decimal("500.00")
        ) * Decimal("100")

    assert second.portfolio_return_pct == expected_port_ret
    assert second.benchmark_return_pct == expected_bench_ret

    with pytest.raises(AutonomousRuntimeError, match="strictly greater"):
        store.record_snapshot(
            observed_at_utc=datetime(2026, 12, 1, 21, 5, tzinfo=UTC),
            session_date=date(2026, 12, 1),
            portfolio_equity=Decimal("11300"),
            cash=Decimal("2500"),
        )

    with pytest.raises(AutonomousRuntimeError, match="strictly greater"):
        store.record_snapshot(
            observed_at_utc=datetime(2026, 12, 1, 20, 0, tzinfo=UTC),
            session_date=date(2026, 12, 1),
            portfolio_equity=Decimal("11300"),
            cash=Decimal("2500"),
        )

    reopened = EquityCurveStore(tmp_path / "equity-state", _ACCOUNT)
    with decimal.localcontext(decimal.Context(prec=4)):
        points = reopened.list_points()
    assert len(points) == 2
    assert points[0] == first
    assert points[1] == second


def test_scheduler_daily_dedup_month_end_and_preclose_resolution(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    equity_store = EquityCurveStore(state_root, _ACCOUNT)
    coordinator, _, transport = _coordinator(state_root)
    observe_calls = 0
    preview_calls: list[tuple[UUID, datetime]] = []
    current_now = datetime(2026, 11, 30, 21, 5, tzinfo=UTC)

    def observe() -> PortfolioObservation:
        nonlocal observe_calls
        observe_calls += 1
        return _observation(observed_at=current_now)

    def preview(obs: PortfolioObservation, evaluated_at: datetime) -> dict[str, str]:
        preview_calls.append((obs.snapshot_id, evaluated_at))
        return {"status": "shadow-only"}

    scheduler = AutonomousDesktopScheduler(
        account_binding=AccountBinding(_ACCOUNT),
        equity_store=equity_store,
        oauth_expires_at_utc=datetime(2026, 12, 20, 0, 0, tzinfo=UTC),
        observe_fn=observe,
        preview_fn=preview,
        coordinator=coordinator,
        benchmark_close_fn=lambda session: (
            "SPY",
            Decimal("590.00") if session == date(2026, 11, 30) else Decimal("595.00"),
        ),
    )

    # Pre-close intraday on Dec 1 (10:00 ET = 15:00 UTC) -> 2026-11-30 (month-end)
    preclose_session, preclose_month_end = scheduler.latest_closed_session(
        datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    )
    assert preclose_session == date(2026, 11, 30)
    assert preclose_month_end is True

    # Run month-end session after 16:00 ET on 2026-11-30 (21:05 UTC)
    month_end_result = scheduler.run_cycle(
        now_utc=datetime(2026, 11, 30, 21, 5, tzinfo=UTC)
    )
    assert (
        month_end_result.action is ScheduledCycleAction.RUN_MONTH_END_REBALANCE_PREVIEW
    )
    assert month_end_result.latest_closed_session == date(2026, 11, 30)
    assert month_end_result.is_month_end_session is True
    assert month_end_result.reconciliation_clean is True
    assert month_end_result.kill_switch_engaged is False
    assert month_end_result.equity_recorded is True
    assert month_end_result.preview_generated is True
    assert month_end_result.dispatch_authorized is False
    assert observe_calls == 1
    assert len(preview_calls) == 1

    # Duplicate run for the same closed session (even at pre-close Dec 1) is skipped
    duplicate_result = scheduler.run_cycle(
        now_utc=datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    )
    assert duplicate_result.action is ScheduledCycleAction.SKIP_ALREADY_RAN_SESSION
    assert duplicate_result.latest_closed_session == date(2026, 11, 30)
    assert duplicate_result.equity_recorded is False
    assert duplicate_result.preview_generated is False
    assert duplicate_result.dispatch_authorized is False
    assert observe_calls == 1
    assert len(preview_calls) == 1

    # force=True allows re-evaluating the same closed session at a later timestamp
    current_now = datetime(2026, 12, 1, 15, 5, tzinfo=UTC)
    forced_result = scheduler.run_cycle(
        now_utc=current_now,
        force=True,
    )
    assert forced_result.action is ScheduledCycleAction.RUN_MONTH_END_REBALANCE_PREVIEW
    assert forced_result.cycle_id == month_end_result.cycle_id
    assert forced_result.equity_recorded is True
    assert forced_result.preview_generated is True
    assert forced_result.dispatch_authorized is False
    assert observe_calls == 2
    assert len(preview_calls) == 2

    # Holiday (Thanksgiving 2026-11-26) and weekend resolve to prior trading day
    holiday_session, holiday_month_end = scheduler.latest_closed_session(
        datetime(2026, 11, 26, 22, 0, tzinfo=UTC)
    )
    assert holiday_session == date(2026, 11, 25)
    assert holiday_month_end is False

    weekend_session, weekend_month_end = scheduler.latest_closed_session(
        datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    )
    assert weekend_session == date(2026, 12, 4)
    assert weekend_month_end is False

    # Ordinary daily session on 2026-12-08 after close (21:10 UTC)
    current_now = datetime(2026, 12, 8, 21, 10, tzinfo=UTC)
    daily_result = scheduler.run_cycle(now_utc=current_now)
    assert daily_result.action is ScheduledCycleAction.RUN_DAILY_HEALTH_AND_SHADOW
    assert daily_result.latest_closed_session == date(2026, 12, 8)
    assert daily_result.is_month_end_session is False
    assert daily_result.equity_recorded is True
    assert daily_result.preview_generated is True
    assert daily_result.dispatch_authorized is False
    assert observe_calls == 3
    assert len(preview_calls) == 3
    assert transport.calls == []


def test_scheduler_halts_on_kill_switch_expired_token_and_dirty_reconciliation(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    equity_store = EquityCurveStore(state_root, _ACCOUNT)
    coordinator, exec_store, transport = _coordinator(state_root)
    observe_calls = 0
    preview_calls = 0

    def clean_observe() -> PortfolioObservation:
        nonlocal observe_calls
        observe_calls += 1
        return _observation()

    def preview(obs: PortfolioObservation, evaluated_at: datetime) -> None:
        nonlocal preview_calls
        preview_calls += 1

    # 1. Kill switch engaged -> HALT_KILL_SWITCH with zero observe/preview calls
    exec_store.engage_kill_switch(
        "operator halt",
        actor="owner",
        at=datetime(2026, 12, 8, 20, 0, tzinfo=UTC),
    )
    scheduler_ks = AutonomousDesktopScheduler(
        account_binding=AccountBinding(_ACCOUNT),
        equity_store=equity_store,
        oauth_expires_at_utc=_STAGE1_EXPIRY,
        observe_fn=clean_observe,
        preview_fn=preview,
        coordinator=coordinator,
    )
    ks_result = scheduler_ks.run_cycle(now_utc=datetime(2026, 12, 8, 21, 5, tzinfo=UTC))
    assert ks_result.action is ScheduledCycleAction.HALT_KILL_SWITCH
    assert ks_result.kill_switch_engaged is True
    assert ks_result.equity_recorded is False
    assert ks_result.preview_generated is False
    assert ks_result.dispatch_authorized is False
    assert observe_calls == 0
    assert preview_calls == 0

    # Reset kill switch with clean reconciliation report
    clean_report = coordinator.reconcile_broker_state(
        _observation(), as_of=datetime(2026, 12, 8, 21, 6, tzinfo=UTC)
    )
    coordinator.reset_kill_switch(
        actor="owner",
        at=datetime(2026, 12, 8, 21, 6, tzinfo=UTC),
        reconciliation_report=clean_report,
    )

    # 2. Expired OAuth token -> HALT_TOKEN_EXPIRED with zero observe/preview calls
    expired_result = scheduler_ks.run_cycle(now_utc=_STAGE1_EXPIRY)
    assert expired_result.action is ScheduledCycleAction.HALT_TOKEN_EXPIRED
    assert expired_result.oauth_status.status == "EXPIRED"
    assert expired_result.oauth_status.reauth_required is True
    assert expired_result.dispatch_authorized is False
    assert observe_calls == 0
    assert preview_calls == 0

    # 3. Dirty reconciliation (external order present) -> HALT_RECONCILIATION_BLOCKED
    dirty_obs = _observation(
        orders=(
            OrderObservation(
                order_id="external-order-99",
                symbol=Symbol("SPY"),
                side="buy",
                state="open",
                quantity=Decimal("1"),
                filled_quantity=Decimal("0"),
                created_at=datetime(2026, 12, 8, 20, 30, tzinfo=UTC),
                ownership=OrderOwnership.EXTERNAL,
            ),
        )
    )

    def dirty_observe() -> PortfolioObservation:
        nonlocal observe_calls
        observe_calls += 1
        return dirty_obs

    scheduler_dirty = AutonomousDesktopScheduler(
        account_binding=AccountBinding(_ACCOUNT),
        equity_store=equity_store,
        oauth_expires_at_utc=_STAGE1_EXPIRY,
        observe_fn=dirty_observe,
        preview_fn=preview,
        coordinator=coordinator,
    )
    dirty_result = scheduler_dirty.run_cycle(
        now_utc=datetime(2026, 12, 8, 21, 10, tzinfo=UTC)
    )
    assert dirty_result.action is ScheduledCycleAction.HALT_RECONCILIATION_BLOCKED
    assert dirty_result.reconciliation_clean is False
    assert dirty_result.equity_recorded is False
    assert dirty_result.preview_generated is False
    assert dirty_result.dispatch_authorized is False
    assert observe_calls == 1
    assert preview_calls == 0
    assert equity_store.list_points() == ()
    assert transport.calls == []


def test_cycle_result_dispatch_guard_and_account_mismatch_fail_closed(
    tmp_path: Path,
) -> None:
    oauth_status = OAuthTokenExpiryStatus(
        expires_at_utc=_STAGE1_EXPIRY,
        checked_at_utc=datetime(2026, 12, 8, 21, 0, tzinfo=UTC),
        remaining_seconds=512_399,
        warning_threshold_seconds=86_400,
        status="FRESH",
        reauth_required=False,
        summary="fresh",
    )
    with pytest.raises(AutonomousRuntimeError, match="dispatch"):
        AutonomousCycleResult(
            cycle_id=str(UUID(int=1)),
            evaluated_at_utc=datetime(2026, 12, 8, 21, 0, tzinfo=UTC),
            latest_closed_session=date(2026, 12, 8),
            action=ScheduledCycleAction.RUN_DAILY_HEALTH_AND_SHADOW,
            is_month_end_session=False,
            oauth_status=oauth_status,
            reconciliation_clean=True,
            kill_switch_engaged=False,
            equity_recorded=True,
            preview_generated=True,
            dispatch_authorized=True,
            diagnostic="should reject",
        )

    equity_store = EquityCurveStore(tmp_path / "state", _ACCOUNT)
    scheduler = AutonomousDesktopScheduler(
        account_binding=AccountBinding(_ACCOUNT),
        equity_store=equity_store,
        oauth_expires_at_utc=_STAGE1_EXPIRY,
        observe_fn=lambda: _observation(account_fingerprint=_OTHER_ACCOUNT),
        preview_fn=lambda obs, dt: None,
    )
    with pytest.raises(AutonomousRuntimeError, match="ACCOUNT_FINGERPRINT_MISMATCH"):
        scheduler.run_cycle(now_utc=datetime(2026, 12, 8, 21, 10, tzinfo=UTC))


def test_verify_state_backup_integrity_backs_up_dbs_and_leaves_sources_untouched(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    equity_store = EquityCurveStore(state_root, _ACCOUNT)
    equity_store.record_snapshot(
        observed_at_utc=datetime(2026, 12, 8, 21, 5, tzinfo=UTC),
        session_date=date(2026, 12, 8),
        portfolio_equity=Decimal("6500"),
        cash=Decimal("4000"),
        benchmark_symbol="SPY",
        benchmark_close=Decimal("500"),
    )
    _, exec_store, _ = _coordinator(state_root)
    exec_store.engage_kill_switch(
        "backup-fixture",
        actor="owner",
        at=datetime(2026, 12, 8, 21, 5, tzinfo=UTC),
    )

    source_equity_before = equity_store.path.read_bytes()
    source_exec_before = exec_store.path.read_bytes()

    backup_dir = tmp_path / "backups" / "snap-001"
    manifest = verify_state_backup_integrity(
        state_root=state_root,
        account_fingerprint=_ACCOUNT,
        backup_dir=backup_dir,
    )

    assert manifest["account_fingerprint"] == _ACCOUNT
    assert manifest["file_count"] == 2
    files = manifest["files"]
    assert isinstance(files, list)
    assert [entry["filename"] for entry in files] == [
        "equity-curve.sqlite3",
        "supervised-execution.sqlite3",
    ]

    for entry in files:
        backup_file = backup_dir / str(entry["filename"])
        raw = backup_file.read_bytes()
        assert entry["integrity_check"] == "ok"
        assert entry["size_bytes"] == len(raw)
        assert entry["sha256"] == hashlib.sha256(raw).hexdigest()
        conn = sqlite3.connect(backup_file)
        try:
            assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        finally:
            conn.close()

    # Source DB bytes remain untouched
    assert equity_store.path.read_bytes() == source_equity_before
    assert exec_store.path.read_bytes() == source_exec_before

    # Fails closed if backup_dir already exists
    with pytest.raises(AutonomousRuntimeError, match="already exists"):
        verify_state_backup_integrity(
            state_root=state_root,
            account_fingerprint=_ACCOUNT,
            backup_dir=backup_dir,
        )

    # Fails closed on corrupt sqlite3 file
    corrupt_dir = tmp_path / "corrupt-state"
    corrupt_acct = corrupt_dir / _ACCOUNT
    corrupt_acct.mkdir(parents=True)
    (corrupt_acct / "broken.sqlite3").write_bytes(b"not a valid sqlite database")
    with pytest.raises(AutonomousRuntimeError):
        verify_state_backup_integrity(
            state_root=corrupt_dir,
            account_fingerprint=_ACCOUNT,
            backup_dir=tmp_path / "backups" / "corrupt-snap",
        )


def test_scheduler_restart_deduplicates_session_and_no_coordinator_reconciliation(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "restart-state"
    equity_store = EquityCurveStore(state_root, _ACCOUNT)
    assert equity_store.latest_session_date() is None
    assert not equity_store.path.exists()

    observe_calls = 0
    preview_calls = 0

    def observe() -> PortfolioObservation:
        nonlocal observe_calls
        observe_calls += 1
        return _observation()

    def preview(obs: PortfolioObservation, evaluated_at: datetime) -> None:
        nonlocal preview_calls
        preview_calls += 1

    # Without coordinator attached, reconciliation_clean must be False.
    scheduler_first = AutonomousDesktopScheduler(
        account_binding=AccountBinding(_ACCOUNT),
        equity_store=equity_store,
        oauth_expires_at_utc=datetime(2026, 12, 20, 0, 0, tzinfo=UTC),
        observe_fn=observe,
        preview_fn=preview,
        coordinator=None,
    )
    first_result = scheduler_first.run_cycle(
        now_utc=datetime(2026, 12, 8, 21, 5, tzinfo=UTC)
    )
    assert first_result.action is ScheduledCycleAction.RUN_DAILY_HEALTH_AND_SHADOW
    assert first_result.reconciliation_clean is False
    assert first_result.equity_recorded is True
    assert first_result.preview_generated is True
    assert first_result.dispatch_authorized is False
    assert equity_store.latest_session_date() == date(2026, 12, 8)
    assert len(equity_store.list_points()) == 1
    assert observe_calls == 1
    assert preview_calls == 1

    # Simulate desktop app restart with a fresh EquityCurveStore & Scheduler instance.
    reopened_store = EquityCurveStore(state_root, _ACCOUNT)
    assert reopened_store.latest_session_date() == date(2026, 12, 8)
    scheduler_restarted = AutonomousDesktopScheduler(
        account_binding=AccountBinding(_ACCOUNT),
        equity_store=reopened_store,
        oauth_expires_at_utc=datetime(2026, 12, 20, 0, 0, tzinfo=UTC),
        observe_fn=observe,
        preview_fn=preview,
        coordinator=None,
    )
    restarted_result = scheduler_restarted.run_cycle(
        now_utc=datetime(2026, 12, 8, 21, 30, tzinfo=UTC)
    )
    assert restarted_result.action is ScheduledCycleAction.SKIP_ALREADY_RAN_SESSION
    assert restarted_result.latest_closed_session == date(2026, 12, 8)
    assert restarted_result.equity_recorded is False
    assert restarted_result.preview_generated is False
    assert observe_calls == 1
    assert preview_calls == 1
    assert len(reopened_store.list_points()) == 1


def test_scheduler_evaluate_trading_window_sessions_and_custom_evaluator(
    tmp_path: Path,
) -> None:
    equity_store = EquityCurveStore(tmp_path / "window-state", _ACCOUNT)
    scheduler = AutonomousDesktopScheduler(
        account_binding=AccountBinding(_ACCOUNT),
        equity_store=equity_store,
        oauth_expires_at_utc=_STAGE1_EXPIRY,
        observe_fn=lambda: _observation(),
        preview_fn=lambda obs, dt: None,
    )

    # Regular hours: Tuesday 2026-12-08 11:00 EST (16:00 UTC)
    regular = scheduler.evaluate_trading_window(
        datetime(2026, 12, 8, 16, 0, tzinfo=UTC)
    )
    assert regular.state is TradingWindowState.OPEN_TRADING_WINDOW
    assert regular.is_within_trading_window is True
    assert regular.session_date == date(2026, 12, 8)

    # Pre-market: Tuesday 2026-12-08 08:30 EST (13:30 UTC)
    pre_market = scheduler.evaluate_trading_window(
        datetime(2026, 12, 8, 13, 30, tzinfo=UTC)
    )
    assert pre_market.state is TradingWindowState.PRE_MARKET
    assert pre_market.is_within_trading_window is False
    assert pre_market.session_date == date(2026, 12, 8)
    assert pre_market.next_window_open_utc == datetime(2026, 12, 8, 14, 30, tzinfo=UTC)

    # After-hours: Tuesday 2026-12-08 16:05 EST (21:05 UTC)
    after_hours = scheduler.evaluate_trading_window(
        datetime(2026, 12, 8, 21, 5, tzinfo=UTC)
    )
    assert after_hours.state is TradingWindowState.AFTER_HOURS
    assert after_hours.is_within_trading_window is False
    assert after_hours.session_date == date(2026, 12, 8)
    assert after_hours.next_window_open_utc == datetime(2026, 12, 9, 14, 30, tzinfo=UTC)

    # Weekend: Sunday 2026-12-06 12:00 UTC
    weekend = scheduler.evaluate_trading_window(
        datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    )
    assert weekend.state is TradingWindowState.CLOSED_WEEKEND_OR_HOLIDAY
    assert weekend.is_within_trading_window is False
    assert weekend.session_date is None
    assert weekend.next_window_open_utc == datetime(2026, 12, 7, 14, 30, tzinfo=UTC)

    # Early-close day: Black Friday 2026-11-27 closes at 13:00 EST (18:00 UTC)
    early_open = scheduler.evaluate_trading_window(
        datetime(2026, 11, 27, 17, 59, tzinfo=UTC)
    )
    assert early_open.state is TradingWindowState.OPEN_TRADING_WINDOW
    assert early_open.is_within_trading_window is True
    assert early_open.window_close_utc == datetime(2026, 11, 27, 18, 0, tzinfo=UTC)

    early_after = scheduler.evaluate_trading_window(
        datetime(2026, 11, 27, 18, 0, tzinfo=UTC)
    )
    assert early_after.state is TradingWindowState.AFTER_HOURS
    assert early_after.is_within_trading_window is False
    assert early_after.window_close_utc == datetime(2026, 11, 27, 18, 0, tzinfo=UTC)

    # Custom evaluator with open buffer
    buffered_scheduler = AutonomousDesktopScheduler(
        account_binding=AccountBinding(_ACCOUNT),
        equity_store=equity_store,
        oauth_expires_at_utc=_STAGE1_EXPIRY,
        observe_fn=lambda: _observation(),
        preview_fn=lambda obs, dt: None,
        trading_window_evaluator=TradingWindowEvaluator(open_buffer_minutes=15),
    )
    buffered_pre = buffered_scheduler.evaluate_trading_window(
        datetime(2026, 12, 8, 14, 40, tzinfo=UTC)
    )
    assert buffered_pre.state is TradingWindowState.PRE_MARKET
    assert buffered_pre.is_within_trading_window is False
    assert buffered_pre.window_open_utc == datetime(2026, 12, 8, 14, 45, tzinfo=UTC)

    # Invalid trading_window_evaluator type fails closed
    with pytest.raises(TypeError, match="trading_window_evaluator"):
        AutonomousDesktopScheduler(
            account_binding=AccountBinding(_ACCOUNT),
            equity_store=equity_store,
            oauth_expires_at_utc=_STAGE1_EXPIRY,
            observe_fn=lambda: _observation(),
            preview_fn=lambda obs, dt: None,
            trading_window_evaluator="not-an-evaluator",  # type: ignore[arg-type]
        )
