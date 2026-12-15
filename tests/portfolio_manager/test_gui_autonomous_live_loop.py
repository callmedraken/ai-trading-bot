"""Regression tests for PM-UNATTENDED-3 continuous live supervisor & graduation."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from trading_bot.portfolio_manager.gui_autonomous_live_loop import (
    ContinuousLiveConfig,
    ContinuousLiveController,
    ContinuousLiveState,
    LiveSessionLedgerStore,
)
from trading_bot.portfolio_manager.gui_supervised_controls import (
    SupervisedPilotGuiConfig,
    compute_prime_live_confirmation,
)
from trading_bot.portfolio_manager.live_graduation_policy import (
    DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS,
    LiveGraduationPolicy,
    LivePolicyTier,
)
from trading_bot.portfolio_manager.supervised_execution import SupervisedExecutionStore

_FP = hashlib.sha256(b"RH-CONTINUOUS-LIVE-TEST-001").hexdigest()


class _SeqClock:
    def __init__(self, times: list[datetime]) -> None:
        self._times = list(times)
        self._idx = 0

    def __call__(self) -> datetime:
        if self._idx < len(self._times):
            val = self._times[self._idx]
            self._idx += 1
            return val
        return self._times[-1]


def test_continuous_live_default_config_uses_weekly_7_day_arming() -> None:
    cfg = ContinuousLiveConfig()
    assert DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS == 7
    assert cfg.graduation_policy.arming_validity_days == 7
    assert cfg.pre_open_check_minutes == 30


def test_continuous_live_multi_session_and_durable_deduplication(
    tmp_path: Path,
) -> None:
    """Runs across two NYSE sessions, backs up SQLite, and deduplicates on restart."""
    day1 = date(2026, 4, 13)
    day2 = date(2026, 4, 14)
    t_arm = datetime(2026, 4, 13, 12, 0, tzinfo=UTC)
    t_d1_open = datetime(2026, 4, 13, 13, 36, tzinfo=UTC)
    t_d1_post = datetime(2026, 4, 13, 13, 40, tzinfo=UTC)
    t_d2_open = datetime(2026, 4, 14, 13, 36, tzinfo=UTC)
    t_d2_post = datetime(2026, 4, 14, 13, 40, tzinfo=UTC)

    executed_sessions: list[date] = []

    def _exec(session: date, _now: datetime) -> dict[str, object]:
        executed_sessions.append(session)
        return {
            "ok": True,
            "status": "COMPLETED",
            "orders_placed": 1,
            "reconciliation_clean": True,
            "kill_switch_engaged": False,
            "observed_equity": "105.00" if session == day2 else "100.00",
            "observed_cash": "50.00",
        }

    clock = _SeqClock([t_d1_open, t_d1_post, t_d2_open, t_d2_post])
    controller = ContinuousLiveController(
        data_root=tmp_path,
        account_fingerprint=_FP,
        armed_at_utc=t_arm,
        config=ContinuousLiveConfig(poll_interval_seconds=0.01),
        execute_session_fn=_exec,
        clock=clock,
        max_sessions=2,
    )
    final_snap = controller.run_forever()
    assert final_snap.state is ContinuousLiveState.WAITING_FOR_OPEN
    assert final_snap.armed is True
    assert final_snap.sessions_completed == 2
    assert final_snap.total_orders_placed == 2
    assert final_snap.last_completed_session == day2
    assert final_snap.last_backup_file_count is not None
    assert final_snap.last_backup_file_count >= 1
    assert executed_sessions == [day1, day2]

    # Verify durable SQLite ledger deduplicates day2 after restart.
    ledger = LiveSessionLedgerStore(tmp_path / "state", _FP)
    assert ledger.has_completed_session(day1) is True
    assert ledger.has_completed_session(day2) is True

    restarted_calls: list[date] = []
    controller2 = ContinuousLiveController(
        data_root=tmp_path,
        account_fingerprint=_FP,
        armed_at_utc=t_arm,
        config=ContinuousLiveConfig(poll_interval_seconds=0.01),
        execute_session_fn=lambda s, _n: (
            restarted_calls.append(s) or {"ok": True, "orders_placed": 1}
        ),
        clock=lambda: t_d2_post + timedelta(minutes=5),
        on_update=lambda snap: (
            controller2.request_stop()
            if snap.state is ContinuousLiveState.WAITING_FOR_OPEN
            else None
        ),
    )
    snap2 = controller2.run_forever()
    assert snap2.state is ContinuousLiveState.STOPPED
    assert restarted_calls == []


def test_continuous_live_disarms_cleanly_on_weekly_arming_expiry(
    tmp_path: Path,
) -> None:
    """Expired 7-day arming disarms cleanly without engaging kill switch."""
    t_arm = datetime(2026, 4, 13, 12, 0, tzinfo=UTC)
    t_expired = t_arm + timedelta(days=7, seconds=1)
    called = False

    def _exec(_session: date, _now: datetime) -> dict[str, object]:
        nonlocal called
        called = True
        return {"ok": True, "orders_placed": 1}

    controller = ContinuousLiveController(
        data_root=tmp_path,
        account_fingerprint=_FP,
        armed_at_utc=t_arm,
        config=ContinuousLiveConfig(poll_interval_seconds=0.01),
        execute_session_fn=_exec,
        clock=lambda: t_expired,
    )
    snap = controller.run_forever()
    assert snap.state is ContinuousLiveState.DISARMED_ARMING_EXPIRED
    assert snap.armed is False
    assert called is False
    assert (
        SupervisedExecutionStore(tmp_path / "state", _FP).kill_switch_state().engaged
        is False
    )


def test_continuous_live_pre_open_health_check_and_fatal_oauth_halt(
    tmp_path: Path,
) -> None:
    """Pre-open health check runs ~30m before open and halts immediately on 401."""
    t_arm = datetime(2026, 4, 13, 12, 0, tzinfo=UTC)
    open_utc = datetime(2026, 4, 13, 13, 35, tzinfo=UTC)
    t_pre = open_utc - timedelta(minutes=25)
    probe_calls = 0

    def _failing_oauth(_now: datetime) -> dict[str, object]:
        nonlocal probe_calls
        probe_calls += 1
        raise RuntimeError("Robinhood OAuth HTTP 401 UNAUTHORIZED")

    controller = ContinuousLiveController(
        data_root=tmp_path,
        account_fingerprint=_FP,
        armed_at_utc=t_arm,
        config=ContinuousLiveConfig(
            poll_interval_seconds=0.01,
            retry_backoff_seconds=(0.01, 0.01, 0.01),
        ),
        execute_session_fn=lambda _s, _n: {"ok": True, "orders_placed": 0},
        pre_open_check_fn=_failing_oauth,
        clock=lambda: t_pre,
    )
    snap = controller.run_forever()
    assert snap.state is ContinuousLiveState.HALTED_ERROR
    assert snap.armed is False
    assert snap.pre_open_health_ok is False
    assert probe_calls == 1  # Zero retries on fatal OAuth error


def test_continuous_live_retries_preflight_transient_but_never_retries_dispatch(
    tmp_path: Path,
) -> None:
    """Transient preflight retries boundedly; post-dispatch never retries."""
    t_arm = datetime(2026, 4, 13, 12, 0, tzinfo=UTC)
    t_open = datetime(2026, 4, 13, 13, 36, tzinfo=UTC)
    preflight_attempts = 0
    dispatch_attempts = 0

    def _preflight(_s: date, _n: datetime) -> dict[str, object]:
        nonlocal preflight_attempts
        preflight_attempts += 1
        if preflight_attempts < 3:
            raise TimeoutError("transient network hiccup")
        return {"ok": True}

    def _dispatch_boom(_s: date, _n: datetime) -> dict[str, object]:
        nonlocal dispatch_attempts
        dispatch_attempts += 1
        raise RuntimeError("network drop during dispatch")

    controller = ContinuousLiveController(
        data_root=tmp_path,
        account_fingerprint=_FP,
        armed_at_utc=t_arm,
        config=ContinuousLiveConfig(
            poll_interval_seconds=0.01,
            retry_backoff_seconds=(0.01, 0.01, 0.01),
        ),
        preflight_fn=_preflight,
        execute_session_fn=_dispatch_boom,
        clock=lambda: t_open,
    )
    snap = controller.run_forever()
    assert preflight_attempts == 3
    assert dispatch_attempts == 1  # NEVER retried post-dispatch!
    assert snap.state is ContinuousLiveState.HALTED_ERROR
    assert snap.armed is False


def test_continuous_live_post_session_drawdown_breaker_engages_kill_switch(
    tmp_path: Path,
) -> None:
    """Equity drop >= drawdown_circuit_breaker_pct trips kill switch and halts loop."""
    day1 = date(2026, 4, 13)
    t_arm = datetime(2026, 4, 13, 12, 0, tzinfo=UTC)
    clock = _SeqClock(
        [
            datetime(2026, 4, 13, 13, 36, tzinfo=UTC),
            datetime(2026, 4, 13, 13, 40, tzinfo=UTC),
            datetime(2026, 4, 14, 13, 36, tzinfo=UTC),
            datetime(2026, 4, 14, 13, 40, tzinfo=UTC),
        ]
    )

    def _exec(session: date, _now: datetime) -> dict[str, object]:
        return {
            "ok": True,
            "status": "COMPLETED",
            "orders_placed": 0,
            "reconciliation_clean": True,
            "kill_switch_engaged": False,
            # 12% drawdown on day2 (>= 10% default circuit breaker)
            "observed_equity": "1000.00" if session == day1 else "880.00",
            "observed_cash": "500.00",
        }

    controller = ContinuousLiveController(
        data_root=tmp_path,
        account_fingerprint=_FP,
        armed_at_utc=t_arm,
        config=ContinuousLiveConfig(poll_interval_seconds=0.01),
        execute_session_fn=_exec,
        clock=clock,
    )
    snap = controller.run_forever()
    assert snap.state is ContinuousLiveState.HALTED_DRAWDOWN_BREAKER
    assert snap.armed is False
    ks = SupervisedExecutionStore(tmp_path / "state", _FP).kill_switch_state()
    assert ks.engaged is True
    assert "DRAWDOWN_CIRCUIT_BREAKER_TRIPPED" in (ks.reason or "")


def test_scaled_portfolio_graduation_policy_allows_scaled_gui_caps() -> None:
    """SCALED_PORTFOLIO policy lifts micro-pilot $250/4-order ceiling cleanly."""
    scaled = LiveGraduationPolicy(
        tier=LivePolicyTier.SCALED_PORTFOLIO,
        max_order_notional_usd=Decimal("1000.00"),
        max_session_notional_usd=Decimal("3000.00"),
        max_orders_per_session=6,
        arming_validity_days=7,
    )
    cfg = SupervisedPilotGuiConfig(
        strategy="strategy_k",
        max_order_notional=Decimal("1000.00"),
        max_session_notional=Decimal("3000.00"),
        max_orders_per_session=6,
        graduation_policy=scaled,
    )
    target_date, phrase = compute_prime_live_confirmation(
        cfg, now_utc=datetime(2026, 4, 13, 14, 0, tzinfo=UTC)
    )
    assert target_date == date(2026, 4, 13)
    assert "MAX_ORDER=$1000.00" in phrase
    assert "MAX_SESSION=$3000.00" in phrase


def test_run_supervised_pilot_enforces_drawdown_circuit_breaker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_supervised_pilot engages kill switch with 0 orders on drawdown breach."""
    from tests.portfolio_manager import test_supervised_pilot_cli as cli_tests

    from trading_bot.portfolio_manager import supervised_pilot_cli as pilot

    cli_tests._patch_packet_admission(monkeypatch)
    obs_file = cli_tests._write_shadow_observation_json(
        tmp_path / "obs.json", cash="85.00"
    )
    transport = cli_tests.FakeBrokerTransport()
    policy = LiveGraduationPolicy(drawdown_circuit_breaker_pct=Decimal("10.0"))

    result = pilot.run_supervised_pilot(
        action="execute-live",
        state_root=tmp_path / "state",
        packet_dir=tmp_path / "packet",
        observation_file=obs_file,
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        now_utc=cli_tests._IN_WINDOW_UTC,
        transport=transport,
        graduation_policy=policy,
        high_water_mark_equity=Decimal("100.00"),
    )
    assert result["ok"] is False
    assert result["status"] == "HALT_DRAWDOWN_CIRCUIT_BREAKER"
    assert result["kill_switch_engaged"] is True
    assert result["orders_placed"] == 0
    assert transport.place_calls == []
