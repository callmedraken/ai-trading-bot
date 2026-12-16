"""Focused tests for Bot 2 Phase 5 (SQLite shadow burn-in) & Phase 6 (Desktop/Discord).

Zero network calls, zero real-money broker calls, zero changes to Bot 1.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from trading_bot.experiments.arch153_intraday_universe import SparseMinuteBar
from trading_bot.experiments.arch153_strategy_families import (
    Arch153StrategySpec,
    StrategyFamily,
    UniverseSlice,
    make_strategy_spec,
)
from trading_bot.intraday_bot import (
    BOT2_DISCORD_PREFIX,
    Bot2AccountSnapshot,
    Bot2DashboardSnapshot,
    EodPhase,
    ExecutionMode,
    FeedHealthState,
    IntradayDiscordNotifier,
    IntradayExecutionCoordinator,
    IntradayRiskEngine,
    IntradaySessionRunner,
    IntradayStateStore,
    LiveFeedConfig,
    LiveMinuteFeedCoordinator,
    LiveSignalEngine,
    ManagedIntradayPosition,
    RobinhoodQuoteSnapshot,
    ShadowBurnInPolicy,
    SingleInstanceLock,
    compute_eod_countdown,
    create_intraday_bot_window,
)
from trading_bot.intraday_bot.desktop_app import main as desktop_main
from trading_bot.portfolio_manager.bot_isolation import SharedOrderOwnershipRegistry


class _RecordingDiscordTransport:
    def __init__(self, *, should_raise: bool = False) -> None:
        self.calls: list[tuple[str, Mapping[str, object]]] = []
        self._should_raise = should_raise

    def post_json(
        self,
        *,
        webhook_url: str,
        payload: Mapping[str, object],
        timeout_seconds: float,
    ) -> bool:
        del timeout_seconds
        if self._should_raise:
            raise RuntimeError(f"boom with secret {webhook_url}")
        self.calls.append((webhook_url, payload))
        return True


def _bar(sym: str, ts: datetime, close: str, vol: int = 10000) -> SparseMinuteBar:
    px = Decimal(close)
    return SparseMinuteBar(
        symbol=sym,
        timestamp_utc=ts,
        open=px,
        high=px + Decimal("0.20"),
        low=px - Decimal("0.20"),
        close=px,
        volume=vol,
    )


def _quote(sym: str, mid: str, ts: datetime) -> RobinhoodQuoteSnapshot:
    m = Decimal(mid)
    return RobinhoodQuoteSnapshot(
        symbol=sym,
        bid_price=m - Decimal("0.02"),
        ask_price=m + Decimal("0.02"),
        observed_at_utc=ts,
    )


def _orb_spec() -> Arch153StrategySpec:
    return make_strategy_spec(
        spec_id="bot2-p56-test-f1",
        family=StrategyFamily.F1_GAP_RVOL_CONTINUATION,
        universe_slice=UniverseSlice.ETF_ONLY,
        params={
            "or_minutes": 10,
            "min_gap_pct": "0.01",
            "min_rvol": "1.2",
            "max_hold_minutes": 5,
        },
    )


def _account() -> Bot2AccountSnapshot:
    return Bot2AccountSnapshot(
        account_equity_usd=Decimal("10000.00"),
        available_buying_power_usd=Decimal("5000.00"),
        open_positions_notional_usd=Decimal("0.00"),
        realized_session_pnl_usd=Decimal("0.00"),
        unrealized_session_pnl_usd=Decimal("0.00"),
        trades_executed_today=0,
    )


def test_state_store_burnin_streak_and_failure_reset(tmp_path: Path) -> None:
    db_path = tmp_path / "bot2_test.sqlite3"
    with IntradayStateStore(db_path) as store:
        base_day = date(2025, 1, 6)
        for i in range(10):
            s_day = base_day + timedelta(days=i)
            o_utc = datetime(s_day.year, s_day.month, s_day.day, 14, 30, tzinfo=UTC)
            c_utc = o_utc + timedelta(hours=6, minutes=30)
            store.record_session_start(
                session_date=s_day,
                execution_mode=ExecutionMode.READ_ONLY_SHADOW,
                spec_id="spec-1",
                spec_sha256="abc123",
                opens_at_utc=o_utc,
                closes_at_utc=c_utc,
                started_at_utc=o_utc,
            )
            store.record_session_close(
                session_date=s_day,
                closed_at_utc=c_utc,
                bars_processed=390,
                backfilled_minutes=0,
                unhealed_gap_minutes=0,
                raw_signals=1,
                approved_intents=1,
                rejected_signals=0,
                entries_executed=1,
                exits_executed=1,
                realized_pnl_usd=Decimal("5.00"),
                eod_flat_verified=True,
                kill_switch_triggered=False,
                parity_drift_bps=Decimal("1.5"),
                clean_session=True,
            )

        verdict = store.evaluate_shadow_burnin(
            ShadowBurnInPolicy(min_consecutive_clean_sessions=10)
        )
        assert verdict.passed is True
        assert verdict.consecutive_clean_sessions == 10

        # Add a session with an unhealed gap; streak must reset to 0 and fail.
        bad_day = base_day + timedelta(days=10)
        o_utc = datetime(bad_day.year, bad_day.month, bad_day.day, 14, 30, tzinfo=UTC)
        c_utc = o_utc + timedelta(hours=6, minutes=30)
        store.record_session_start(
            session_date=bad_day,
            execution_mode=ExecutionMode.READ_ONLY_SHADOW,
            spec_id="spec-1",
            spec_sha256="abc123",
            opens_at_utc=o_utc,
            closes_at_utc=c_utc,
            started_at_utc=o_utc,
        )
        store.record_session_close(
            session_date=bad_day,
            closed_at_utc=c_utc,
            bars_processed=388,
            backfilled_minutes=0,
            unhealed_gap_minutes=2,
            raw_signals=0,
            approved_intents=0,
            rejected_signals=0,
            entries_executed=0,
            exits_executed=0,
            realized_pnl_usd=Decimal("0"),
            eod_flat_verified=True,
            kill_switch_triggered=False,
            parity_drift_bps=Decimal("0"),
            clean_session=False,
        )
        failed = store.evaluate_shadow_burnin(
            ShadowBurnInPolicy(min_consecutive_clean_sessions=10)
        )
        assert failed.passed is False
        assert failed.consecutive_clean_sessions == 0
        assert bad_day in failed.failing_session_dates


def test_session_runner_end_to_end_and_persistent_kill_switch(tmp_path: Path) -> None:
    db_path = tmp_path / "bot2_runner.sqlite3"
    registry = SharedOrderOwnershipRegistry(tmp_path / "shared_orders.sqlite3")
    transport = _RecordingDiscordTransport()
    notifier = IntradayDiscordNotifier(
        webhook_url="https://discord.com/api/webhooks/12345/fake-token",
        transport=transport,
    )

    with IntradayStateStore(db_path) as store:
        feed = LiveMinuteFeedCoordinator(LiveFeedConfig(symbols=("SPY",)))
        feed.mark_warmup_complete()
        sig_engine = LiveSignalEngine(spec=_orb_spec(), feed=feed)
        exec_coord = IntradayExecutionCoordinator(
            account_fingerprint="acct-test-fp",
            risk_engine=IntradayRiskEngine(),
            order_registry=registry,
            mode=ExecutionMode.READ_ONLY_SHADOW,
        )
        runner = IntradaySessionRunner(
            feed=feed,
            signal_engine=sig_engine,
            execution=exec_coord,
            state_store=store,
            alert_sink=notifier,
        )

        d1 = date(2025, 2, 7)
        o1 = datetime(2025, 2, 7, 14, 30, tzinfo=UTC)
        c1 = datetime(2025, 2, 7, 21, 0, tzinfo=UTC)
        prior_frames = [
            (
                o1 + timedelta(minutes=m),
                {"SPY": _bar("SPY", o1 + timedelta(minutes=m), "490.00", vol=1000)},
            )
            for m in range(20)
        ]
        sig_engine.bootstrap_prior_sessions([(d1, o1, c1, prior_frames)])

        s_day = date(2025, 2, 10)
        o_utc = datetime(2025, 2, 10, 14, 30, tzinfo=UTC)
        c_utc = datetime(2025, 2, 10, 21, 0, tzinfo=UTC)
        runner.start_session(
            s_day, now_utc=o_utc, opens_at_utc=o_utc, closes_at_utc=c_utc
        )

        # Feed 10-min OR with +2% gap & 2.5x RVOL, then breakout + 10 hold bars.
        total_bars = 25
        for idx in range(total_bars):
            ts = o_utc + timedelta(minutes=idx)
            px = (
                "500.00"
                if idx < 10
                else format(Decimal("501.00") + Decimal("0.10") * Decimal(idx - 10))
            )
            runner.process_minute(
                timestamp_utc=ts,
                bars_by_symbol={"SPY": _bar("SPY", ts, px, vol=2500)},
                quotes_by_symbol={"SPY": _quote("SPY", px, ts)},
                account=_account(),
                now_utc=ts,
            )

        summary = runner.close_session(
            now_utc=c_utc, parity_drift_bps=Decimal("1.0"), notes="burn-in day 1"
        )
        assert summary.clean_session is True
        assert summary.eod_flat_verified is True
        assert summary.bars_processed == total_bars
        assert summary.entries_executed == 1
        assert summary.exits_executed == 1
        assert store.count_signal_audits(session_date=s_day) == total_bars
        trades = store.list_trades(session_date=s_day)
        assert len(trades) == 1
        assert trades[0].status == "CLOSED"
        assert trades[0].shadow_only is True
        assert len(transport.calls) >= 3
        for _, payload in transport.calls:
            assert str(payload["content"]).startswith(BOT2_DISCORD_PREFIX)

        # Latch kill switch and confirm it persists across runner restart.
        runner.trigger_kill_switch(
            reason="OPERATOR_TEST_HALT",
            reference_prices={"SPY": Decimal("502.00")},
            now_utc=c_utc + timedelta(minutes=1),
        )
        latched, reason = store.get_kill_switch_latched()
        assert latched is True
        assert reason == "OPERATOR_TEST_HALT"

        exec_coord_2 = IntradayExecutionCoordinator(
            account_fingerprint="acct-test-fp",
            risk_engine=IntradayRiskEngine(),
            order_registry=registry,
            mode=ExecutionMode.READ_ONLY_SHADOW,
        )
        runner_restarted = IntradaySessionRunner(
            feed=LiveMinuteFeedCoordinator(LiveFeedConfig(symbols=("SPY",))),
            signal_engine=LiveSignalEngine(
                spec=_orb_spec(),
                feed=LiveMinuteFeedCoordinator(LiveFeedConfig(symbols=("SPY",))),
            ),
            execution=exec_coord_2,
            state_store=store,
        )
        assert exec_coord_2.kill_switch_active is True
        assert runner_restarted.execution_mode is ExecutionMode.READ_ONLY_SHADOW


def test_discord_notifier_rejects_invalid_url_and_redacts_errors() -> None:
    transport = _RecordingDiscordTransport()
    bad_notifier = IntradayDiscordNotifier(
        webhook_url="http://evil.example.com/hook",
        transport=transport,
    )
    assert (
        bad_notifier.emit(event_type="TEST", severity="INFO", summary="should not send")
        is False
    )
    assert len(transport.calls) == 0
    assert bad_notifier.history[0].reason == "INVALID_OR_MISSING_WEBHOOK_URL"

    secret_url = "https://discord.com/api/webhooks/99999/SUPER_SECRET_TOKEN"
    err_notifier = IntradayDiscordNotifier(
        webhook_url=secret_url,
        transport=_RecordingDiscordTransport(should_raise=True),
    )
    assert (
        err_notifier.emit(
            event_type="ERROR_TEST", severity="CRITICAL", summary="test redaction"
        )
        is False
    )
    rec = err_notifier.history[0]
    assert rec.reason == "DELIVERY_EXCEPTION_REDACTED"
    assert "SUPER_SECRET_TOKEN" not in rec.reason
    assert "SUPER_SECRET_TOKEN" not in rec.headline
    assert rec.headline.startswith(BOT2_DISCORD_PREFIX)


def test_eod_countdown_single_instance_lock_and_offscreen_window(
    tmp_path: Path,
) -> None:
    # 1. Early-close NYSE EOD countdown transitions (13:00 ET = 18:00 UTC).
    close_utc = datetime(2025, 11, 28, 18, 0, tzinfo=UTC)
    assert (
        compute_eod_countdown(
            now_utc=close_utc - timedelta(minutes=45), closes_at_utc=close_utc
        ).phase
        is EodPhase.PRE_CUTOFF
    )
    assert (
        compute_eod_countdown(
            now_utc=close_utc - timedelta(minutes=25), closes_at_utc=close_utc
        ).phase
        is EodPhase.ENTRY_CUTOFF
    )
    assert (
        compute_eod_countdown(
            now_utc=close_utc - timedelta(minutes=12), closes_at_utc=close_utc
        ).phase
        is EodPhase.EOD_EXIT_WINDOW
    )
    assert (
        compute_eod_countdown(
            now_utc=close_utc - timedelta(minutes=5), closes_at_utc=close_utc
        ).phase
        is EodPhase.EOD_EMERGENCY_FLATTEN
    )
    assert (
        compute_eod_countdown(
            now_utc=close_utc + timedelta(minutes=1), closes_at_utc=close_utc
        ).phase
        is EodPhase.SESSION_CLOSED
    )

    # 2. Isolated single-instance lock.
    lock_path = tmp_path / "intraday_bot.lock"
    lock1 = SingleInstanceLock(lock_path)
    lock2 = SingleInstanceLock(lock_path)
    assert lock1.acquire() is True
    assert lock2.acquire() is False
    lock1.release()
    assert lock2.acquire() is True
    lock2.release()

    # 3. Effect-free --check CLI.
    assert desktop_main(["--check", "--data-root", str(tmp_path)]) == 0

    # 4. Offscreen PySide6 desktop window rendering & kill-switch callback.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    kill_called: list[bool] = []
    pos = ManagedIntradayPosition(
        intent_id="intent-1",
        symbol="SPY",
        entry_timestamp_utc=close_utc - timedelta(minutes=60),
        entry_price=Decimal("500.00"),
        quantity=Decimal("0.5000"),
        stop_price=Decimal("495.00"),
        target_price=Decimal("510.00"),
        trail_distance=None,
        highest_high=Decimal("501.00"),
        max_hold_minutes=60,
    )
    snapshot = Bot2DashboardSnapshot(
        execution_mode=ExecutionMode.READ_ONLY_SHADOW,
        feed_health=FeedHealthState.HEALTHY,
        kill_switch_active=False,
        kill_switch_reason="",
        active_spec_id="bot2-p56-test-orb",
        session_date_iso="2025-11-28",
        realized_session_pnl_usd=Decimal("12.50"),
        daily_loss_limit_usd=Decimal("20.00"),
        sleeve_budget_usd=Decimal("1000.00"),
        open_positions=(pos,),
        eod_countdown=compute_eod_countdown(
            now_utc=close_utc - timedelta(minutes=45), closes_at_utc=close_utc
        ),
        burnin_verdict=None,
        recent_alert_headlines=(f"{BOT2_DISCORD_PREFIX} [INFO] SESSION_START",),
    )
    win = create_intraday_bot_window(
        initial_snapshot=snapshot,
        on_kill_switch=lambda: kill_called.append(True),
    )
    assert "READ_ONLY_SHADOW" in win.mode_banner.text()  # type: ignore[attr-defined]
    assert win.positions_table.rowCount() == 1  # type: ignore[attr-defined]
    assert win.positions_table.item(0, 0).text() == "SPY"  # type: ignore[attr-defined]
    win.kill_switch_button.click()  # type: ignore[attr-defined]
    assert kill_called == [True]
    assert "KILL SWITCH LATCHED" in win.mode_banner.text()  # type: ignore[attr-defined]
    win.close()  # type: ignore[attr-defined]
