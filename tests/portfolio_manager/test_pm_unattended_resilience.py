"""Regression tests for PM-UNATTENDED-4 resilience, Discord alerts & diagnostics."""

from __future__ import annotations

import json
import zipfile
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from trading_bot.portfolio_manager.autonomous_runtime import EquityCurveStore
from trading_bot.portfolio_manager.diagnostics_bundle import (
    export_redacted_diagnostic_bundle,
    redact_diagnostic_text,
    verify_latest_backup_restore,
)
from trading_bot.portfolio_manager.discord_alerts import (
    AlertCategory,
    AlertEvent,
    AlertSeverity,
    DiscordAlertError,
    DiscordAlertNotifier,
    DiscordWebhookSecretStore,
    redact_discord_webhook_url,
    sanitize_alert_text,
    validate_discord_webhook_url,
)
from trading_bot.portfolio_manager.gui_autonomous_live_loop import (
    ContinuousLiveConfig,
    ContinuousLiveController,
    ContinuousLiveState,
    LiveSessionLedgerStore,
)
from trading_bot.portfolio_manager.gui_autonomous_loop import (
    run_post_session_maintenance,
)
from trading_bot.portfolio_manager.gui_preferences import (
    PortfolioManagerPreferences,
    resolve_data_dirs,
    save_preferences,
)
from trading_bot.portfolio_manager.live_graduation_policy import LiveGraduationPolicy
from trading_bot.portfolio_manager.supervised_execution import SupervisedExecutionStore
from trading_bot.portfolio_manager.windows_resilience import (
    ES_CONTINUOUS,
    ES_SYSTEM_REQUIRED,
    WindowsSleepGuard,
    armed_marker_path,
    clear_armed_marker,
    consume_unclean_shutdown_notice,
    is_market_sleep_guard_window,
    write_armed_marker,
)

_FP = "a" * 64
_VALID_WEBHOOK = (
    "https://discord.com/api/webhooks/123456789012345678/"
    "abcdefghijklmnopqrstuvwxyz0123456789_TESTTOKEN"
)


class _InMemorySecretBackend:
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def read_secret(self, target: str) -> str | None:
        return self._data.get(target)

    def write_secret(self, target: str, value: str) -> None:
        self._data[target] = value

    def delete_secret(self, target: str) -> bool:
        return self._data.pop(target, None) is not None


def test_windows_sleep_guard_window_and_acquire_release() -> None:
    # Tuesday 2026-12-15 is a regular NYSE trading day (EST = UTC-5)
    assert not is_market_sleep_guard_window(datetime(2026, 12, 15, 13, 54, tzinfo=UTC))
    assert is_market_sleep_guard_window(datetime(2026, 12, 15, 13, 55, tzinfo=UTC))
    assert is_market_sleep_guard_window(datetime(2026, 12, 15, 15, 0, tzinfo=UTC))
    assert is_market_sleep_guard_window(datetime(2026, 12, 15, 21, 10, tzinfo=UTC))
    assert not is_market_sleep_guard_window(datetime(2026, 12, 15, 21, 11, tzinfo=UTC))
    # Saturday 2026-12-12 -> False even at midday ET
    assert not is_market_sleep_guard_window(datetime(2026, 12, 12, 15, 0, tzinfo=UTC))

    calls: list[int] = []
    guard = WindowsSleepGuard(set_state_fn=lambda flags: calls.append(flags) or True)
    with guard:
        assert not guard.active
        # Armed during market hours -> acquires
        assert guard.sync_for_armed_time(
            datetime(2026, 12, 15, 15, 0, tzinfo=UTC), armed=True
        )
        assert guard.active
        assert calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED]
        # Second call during market hours is idempotent
        assert guard.sync_for_armed_time(
            datetime(2026, 12, 15, 16, 0, tzinfo=UTC), armed=True
        )
        assert calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED]
        # Off-hours -> releases
        assert guard.sync_for_armed_time(
            datetime(2026, 12, 15, 22, 0, tzinfo=UTC), armed=True
        )
        assert not guard.active
        assert calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]
        # Re-acquire and verify context-manager exit releases automatically
        guard.acquire()
        assert guard.active
    assert not guard.active
    assert calls[-1] == ES_CONTINUOUS


def test_armed_session_marker_post_reboot_disarmed_notice(tmp_path: Path) -> None:
    assert consume_unclean_shutdown_notice(tmp_path) is None

    marker = write_armed_marker(
        tmp_path,
        armed_at_utc=datetime(2026, 12, 15, 14, 0, tzinfo=UTC),
        strategy="strategy_k",
        account_fingerprint=_FP,
    )
    assert marker.exists()

    # Simulate reboot / unexpected shutdown: marker was not cleared
    notice = consume_unclean_shutdown_notice(tmp_path)
    assert notice is not None
    assert notice.detected is True
    assert notice.strategy == "strategy_k"
    assert notice.account_fingerprint_prefix == _FP[:12]
    assert "disarmed in Read-Only Shadow" in notice.message
    assert not marker.exists()
    # Second boot sees clean state
    assert consume_unclean_shutdown_notice(tmp_path) is None

    # Corrupt marker still cleans up and surfaces disarmed notice
    marker_path = armed_marker_path(tmp_path)
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    marker_path.write_text("{corrupt-json", encoding="utf-8")
    corrupt_notice = consume_unclean_shutdown_notice(tmp_path)
    assert corrupt_notice is not None and corrupt_notice.detected is True
    assert not marker_path.exists()
    assert clear_armed_marker(tmp_path) is False


def test_discord_webhook_validation_secret_store_and_redaction() -> None:
    assert validate_discord_webhook_url(f"  {_VALID_WEBHOOK}  ") == _VALID_WEBHOOK
    v10 = (
        "https://discordapp.com/api/v10/webhooks/123456789012345678/"
        "abcdefghijklmnopqrstuvwxyz0123456789_TESTTOKEN"
    )
    assert validate_discord_webhook_url(v10) == v10

    for bad in (
        "http://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz012345",
        "https://evil.example.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz012345",
        f"{_VALID_WEBHOOK}?wait=true",
        "https://discord.com/api/webhooks/notdigits/short",
        "",
    ):
        with pytest.raises(DiscordAlertError):
            validate_discord_webhook_url(bad)

    redacted = redact_discord_webhook_url(f"Posting to {_VALID_WEBHOOK} failed")
    assert "TESTTOKEN" not in redacted
    assert "<redacted>" in redacted

    scrubbed = sanitize_alert_text(
        f"url={_VALID_WEBHOOK} Bearer secret_jwt_token_12345 "
        '"account_number": "5RH1234567"'
    )
    assert "TESTTOKEN" not in scrubbed
    assert "secret_jwt_token_12345" not in scrubbed
    assert "5RH1234567" not in scrubbed

    backend = _InMemorySecretBackend()
    store = DiscordWebhookSecretStore(backend=backend)
    assert not store.is_configured()
    store.save_webhook_url(_VALID_WEBHOOK)
    assert store.is_configured()
    assert store.read_webhook_url() == _VALID_WEBHOOK
    assert store.delete_webhook_url() is True
    assert not store.is_configured()


def test_discord_alert_notifier_delivery_and_fail_soft() -> None:
    backend = _InMemorySecretBackend()
    store = DiscordWebhookSecretStore(backend=backend)
    sent_payloads: list[tuple[str, dict[str, object]]] = []

    def _fake_post(url: str, body: bytes, timeout: float) -> int:
        sent_payloads.append((url, json.loads(body.decode("utf-8"))))
        return 204

    notifier = DiscordAlertNotifier(secret_store=store, http_post_fn=_fake_post)
    # Unconfigured -> skipped cleanly
    res_skip = notifier.send_test_alert()
    assert res_skip.sent is False and res_skip.skipped is True

    store.save_webhook_url(_VALID_WEBHOOK)
    res_ok = notifier.send_alert(
        AlertEvent(
            category=AlertCategory.SESSION_SUMMARY,
            severity=AlertSeverity.INFO,
            title="Daily Summary",
            message=f"Completed cleanly (do not leak {_VALID_WEBHOOK}).",
        )
    )
    assert res_ok.sent is True and res_ok.status_code == 204
    assert len(sent_payloads) == 1
    assert "TESTTOKEN" not in str(sent_payloads[0][1]["content"])

    # Network error must not raise
    def _failing_post(url: str, body: bytes, timeout: float) -> int:
        raise TimeoutError("timed out")

    failing_notifier = DiscordAlertNotifier(
        secret_store=store, http_post_fn=_failing_post
    )
    res_fail = failing_notifier.send_test_alert()
    assert res_fail.sent is False and res_fail.skipped is False
    assert res_fail.error is not None and "TimeoutError" in res_fail.error

    # Defense-in-depth under pytest: default store never reads host Windows
    # Credential Manager, and default HTTP transport never fires live Discord
    # webhook POSTs.
    default_store = DiscordWebhookSecretStore()
    assert default_store.is_configured() is False
    assert default_store.read_webhook_url() is None
    default_notifier = DiscordAlertNotifier(secret_store=store)
    res_blocked = default_notifier.send_test_alert()
    assert res_blocked.sent is False
    assert res_blocked.error is not None
    assert "DiscordAlertError" in res_blocked.error


def test_backup_restore_verification_and_redacted_diagnostic_bundle(
    tmp_path: Path,
) -> None:
    dirs = resolve_data_dirs(tmp_path)
    dirs.ensure_exists()

    # Empty backups -> clear failure result
    empty_check = verify_latest_backup_restore(tmp_path)
    assert empty_check.ok is False and empty_check.error == "NO_BACKUPS_FOUND"

    # Populate state DBs and run real post-session maintenance backup
    exec_store = SupervisedExecutionStore(dirs.state_dir, _FP)
    assert exec_store.kill_switch_state().engaged is False
    ledger = LiveSessionLedgerStore(dirs.state_dir, _FP)
    ledger.record_completed_session(
        session_date=date(2026, 12, 15),
        completed_at_utc=datetime(2026, 12, 15, 20, 5, tzinfo=UTC),
        strategy="strategy_k",
        orders_placed=1,
        outcome="COMPLETED",
        reconciliation_clean=True,
    )
    eq_store = EquityCurveStore(dirs.state_dir, _FP)
    eq_store.record_snapshot(
        observed_at_utc=datetime(2026, 12, 15, 20, 0, tzinfo=UTC),
        session_date=date(2026, 12, 15),
        portfolio_equity=Decimal("100.00"),
        cash=Decimal("100.00"),
    )
    run_post_session_maintenance(
        tmp_path,
        account_fingerprint=_FP,
        now_utc=datetime(2026, 12, 15, 21, 5, tzinfo=UTC),
    )

    ok_check = verify_latest_backup_restore(tmp_path)
    assert ok_check.ok is True
    assert len(ok_check.files_verified) >= 2
    assert all(
        f.integrity_ok and not f.missing_expected_tables
        for f in ok_check.files_verified
    )

    # Save preferences & a log containing sensitive patterns to prove redaction
    save_preferences(PortfolioManagerPreferences(), tmp_path)
    (dirs.logs_dir / "operations.log").write_text(
        f"2026-12-15 INFO webhook={_VALID_WEBHOOK} "
        'Bearer eyJ_SUPER_SECRET_TOKEN "account_number": "5RH9876543" '
        f"owner@example.com fingerprint={_FP}\n",
        encoding="utf-8",
    )

    bundle = export_redacted_diagnostic_bundle(
        tmp_path, now_utc=datetime(2026, 12, 15, 21, 10, tzinfo=UTC)
    )
    assert bundle.bundle_path.exists()
    assert bundle.backup_check.ok is True
    assert "bundle_summary.json" in bundle.included_entries
    assert "logs/operations.log" in bundle.included_entries

    with zipfile.ZipFile(bundle.bundle_path, "r") as zf:
        log_content = zf.read("logs/operations.log").decode("utf-8")
        assert "TESTTOKEN" not in log_content
        assert "eyJ_SUPER_SECRET_TOKEN" not in log_content
        assert "5RH9876543" not in log_content
        assert "owner@example.com" not in log_content
        assert _FP in log_content  # 64-hex fingerprint preserved

    # Corrupt latest backup -> verify_latest_backup_restore detects failure
    latest_backup = sorted(dirs.backups_dir.iterdir(), reverse=True)[0]
    (latest_backup / "equity-curve.sqlite3").write_bytes(b"not-a-valid-sqlite-db")
    bad_check = verify_latest_backup_restore(tmp_path)
    assert bad_check.ok is False

    assert "<redacted-email>" in redact_diagnostic_text("contact user@domain.org")


def test_continuous_live_controller_wires_sleep_guard_marker_and_alerts(
    tmp_path: Path,
) -> None:
    backend = _InMemorySecretBackend()
    store = DiscordWebhookSecretStore(backend=backend)
    store.save_webhook_url(_VALID_WEBHOOK)
    alerts: list[str] = []
    notifier = DiscordAlertNotifier(
        secret_store=store,
        http_post_fn=lambda _u, body, _t: (
            alerts.append(str(json.loads(body.decode("utf-8"))["content"])) or 204
        ),
    )
    guard_calls: list[int] = []
    guard = WindowsSleepGuard(
        set_state_fn=lambda flags: guard_calls.append(flags) or True
    )

    open_now = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)  # 10:00 AM ET Tuesday
    armed_at = open_now - timedelta(hours=1)
    marker_seen_during_run: list[bool] = []

    def _exec_session(session_date: date, now_utc: datetime) -> dict[str, object]:
        marker_seen_during_run.append(armed_marker_path(tmp_path).exists())
        return {
            "status": "COMPLETED",
            "orders_placed": 1,
            "reconciliation_clean": True,
            "observed_equity": "101.50",
            "observed_cash": "51.50",
        }

    controller = ContinuousLiveController(
        data_root=tmp_path,
        account_fingerprint=_FP,
        armed_at_utc=armed_at,
        config=ContinuousLiveConfig(
            strategy="strategy_k",
            graduation_policy=LiveGraduationPolicy(arming_validity_days=7),
            poll_interval_seconds=0.05,
        ),
        execute_session_fn=_exec_session,
        clock=lambda: open_now,
        max_sessions=1,
        sleep_guard=guard,
        alert_notifier=notifier,
    )

    final_snap = controller.run_forever()
    assert final_snap.state == ContinuousLiveState.WAITING_FOR_OPEN
    assert final_snap.sessions_completed == 1
    assert marker_seen_during_run == [True]
    # Marker cleared cleanly on exit & sleep guard released
    assert not armed_marker_path(tmp_path).exists()
    assert not guard.active
    assert guard_calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]
    assert len(alerts) == 1
    assert "SESSION_SUMMARY" in alerts[0]


def test_record_shadow_equity_point_falls_back_to_observation_file(
    tmp_path: Path,
) -> None:
    """Equity point persists even if service.snapshot().observation is still None."""
    from types import SimpleNamespace

    from trading_bot.portfolio_manager.gui_autonomous_loop import (
        record_shadow_equity_point,
    )

    obs_file = tmp_path / "obs.json"
    obs_file.write_text(
        json.dumps(
            {
                "account_fingerprint": _FP,
                "portfolio_payload": {
                    "data": {"equity": "100.00", "cash": "100.00"},
                },
                "quotes": {"SPY": {"last_trade_price": "605.50"}},
            }
        ),
        encoding="utf-8",
    )
    fake_service = SimpleNamespace(snapshot=lambda: SimpleNamespace(observation=None))
    fake_result = SimpleNamespace(
        account_fingerprint=_FP,
        service=fake_service,
        observation_file=obs_file,
        valuation_session="2026-12-15",
        refreshed_at_utc=datetime(2026, 12, 15, 14, 36, tzinfo=UTC),
    )
    points = record_shadow_equity_point(tmp_path, fake_result)  # type: ignore[arg-type]
    assert len(points) == 1
    assert points[0].portfolio_equity == Decimal("100.00")
    assert points[0].cash == Decimal("100.00")
    assert points[0].benchmark_symbol == "SPY"


def test_no_hover_wheel_filter_and_strategy_recommended_orders() -> None:
    """Unfocused QComboBox/QSpinBox/QDoubleSpinBox ignore hover wheel events."""
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication, QComboBox, QDoubleSpinBox, QSpinBox

    from trading_bot.portfolio_manager.operational_window import (
        _RECOMMENDED_ORDERS_BY_STRATEGY,
        _NoHoverWheelFilter,
    )

    assert _RECOMMENDED_ORDERS_BY_STRATEGY["strategy_k"] == 4
    assert _RECOMMENDED_ORDERS_BY_STRATEGY["balanced_top3"] == 3
    assert _RECOMMENDED_ORDERS_BY_STRATEGY["low_turn_dual_trend"] == 2

    app = QApplication.instance() or QApplication([])
    _ = app
    wheel_filter = _NoHoverWheelFilter()

    for widget in (QComboBox(), QSpinBox(), QDoubleSpinBox()):
        widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        widget.installEventFilter(wheel_filter)
        wheel_event = QWheelEvent(
            QPointF(5.0, 5.0),
            QPointF(5.0, 5.0),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        wheel_event.accept()
        assert wheel_filter.eventFilter(widget, wheel_event) is True
        assert wheel_event.isAccepted() is False


def test_diagnostics_pacific_timestamp_and_log_formatting() -> None:
    """Diagnostics timestamps and log lines render cleanly in Pacific Time."""
    from trading_bot.portfolio_manager.operational_window import (
        _format_log_line_pacific,
        _format_pacific_timestamp,
    )

    dt = datetime(2026, 12, 16, 14, 35, 0, tzinfo=UTC)
    formatted = _format_pacific_timestamp(dt)
    assert "2026-12-16 06:35 AM" in formatted
    assert "PST" in formatted

    raw = (
        "2026-12-15T14:35:16Z [WARNING] [PRIME_LIVE_HALT] "
        "ORDER_COUNT_EXCEEDS_SESSION_CAP"
    )
    log_line = _format_log_line_pacific(raw)
    assert "2026-12-15 06:35:16 AM PST" in log_line
    assert "|  WARNING  |" in log_line
    assert "PRIME_LIVE_HALT" in log_line
    assert "ORDER_COUNT_EXCEEDS_SESSION_CAP" in log_line
    assert _format_log_line_pacific("plain note") == "plain note"


def test_strategy_k_display_weight_eliminates_repeating_decimal_tail() -> None:
    """_display_weight formats repeating Decimal fractions cleanly."""
    from trading_bot.portfolio_manager.pm_shadow_strategy import _display_weight

    assert (
        _display_weight(
            Decimal("0.1499999999999999999999999999999999999999999999999999")
        )
        == "0.15"
    )
    assert _display_weight(Decimal("0.450000")) == "0.45"
    assert _display_weight(Decimal("1") / Decimal("3")) == "0.3333"


def test_armed_live_gui_chrome_disarm_and_scaled_cap_ceilings(
    tmp_path: Path,
) -> None:
    """Armed standby updates header/Risk chrome and graduation unlocks scaled caps."""
    from argparse import Namespace

    from PySide6.QtWidgets import QApplication

    from trading_bot.portfolio_manager.application import build_application_service
    from trading_bot.portfolio_manager.live_graduation_policy import (
        SCALED_HARD_MAX_ORDER_NOTIONAL,
        SCALED_HARD_MAX_ORDERS_PER_SESSION,
        SCALED_HARD_MAX_SESSION_NOTIONAL,
        LiveGraduationPolicy,
        LivePolicyTier,
    )
    from trading_bot.portfolio_manager.operational_window import (
        PortfolioManagerWindow,
    )

    app = QApplication.instance() or QApplication([])
    _ = app
    args = Namespace(
        demo="pm1",
        mode="shadow",
        state_root=tmp_path / "svc-state",
        research_interval=0.0,
        theme="light",
        market_inputs_dir=None,
        shadow_observation_json=None,
        shadow_strategy="strategy_k",
        withdrawal_reserve_pct=Decimal("10"),
        universe="SPY,QQQ,SHY,IEF",
        open_buffer_minutes=5,
        close_buffer_minutes=5,
        whole_shares_only=False,
        pivot_evidence_json=None,
    )
    service = build_application_service(args)
    win = PortfolioManagerWindow(service, data_root=tmp_path / "pm-data")
    try:
        # Initially disarmed
        assert win._armed_live_display() is None
        assert win._pilot_disarm_standby_button.isEnabled() is False
        assert "7-day check-in" in win._continuous_live_button.text()
        assert win._continuous_live_button.isEnabled() is True

        # Simulate active live standby
        win._busy.add("pilot-prime-live")
        win._prime_live_armed_session = "2026-12-16"
        win._prime_live_armed_summary = (
            "strategy_k · caps $50/order, $100/session, max 4 orders"
        )
        win._refresh()
        assert "SUPERVISED LIVE — ARMED (STANDBY)" in (
            win._authorization_indicator.text()
        )
        assert "SUPERVISED LIVE STANDBY — ARMED for 2026-12-16" in win._safety.text()
        assert "authorized yes" in win._execution_authorization.text()
        assert win._mode_select.currentText() == "Qualified supervised execution"
        assert win._pilot_disarm_standby_button.isEnabled() is True
        assert win._continuous_live_button.isEnabled() is False

        # Clean disarm clears armed state without engaging kill switch
        win._trigger_pilot_disarm_standby()
        win._busy.discard("pilot-prime-live")
        win._refresh()
        assert win._armed_live_display() is None
        assert win._mode_select.currentText() == "Read-only / shadow"
        assert win._pilot_disarm_standby_button.isEnabled() is False
        assert win._continuous_live_button.isEnabled() is True

        # Graduation policy unlocks scaled ceilings
        scaled = LiveGraduationPolicy(
            tier=LivePolicyTier.SCALED_PORTFOLIO,
            max_order_notional_usd=Decimal("5000.00"),
            max_session_notional_usd=Decimal("10000.00"),
            max_orders_per_session=8,
            arming_validity_days=7,
        )
        win._apply_graduation_cap_ceilings(scaled)
        assert win._pilot_max_order.maximum() == float(SCALED_HARD_MAX_ORDER_NOTIONAL)
        assert win._pilot_max_session.maximum() == float(
            SCALED_HARD_MAX_SESSION_NOTIONAL
        )
        assert win._pilot_max_orders.maximum() == SCALED_HARD_MAX_ORDERS_PER_SESSION
    finally:
        win.close()
        service.stop()


def test_prime_live_standby_exits_cleanly_when_cancel_event_set(
    tmp_path: Path,
) -> None:
    """run_supervised_pilot prime-live exits cleanly on Event.wait() cancellation."""
    from threading import Event

    from trading_bot.portfolio_manager.supervised_pilot_cli import (
        run_supervised_pilot,
    )

    cancel_event = Event()
    cancel_event.set()
    after_hours_utc = datetime(2026, 12, 15, 23, 50, 0, tzinfo=UTC)
    result = run_supervised_pilot(
        action="prime-live",
        state_root=tmp_path / "state",
        strategy="strategy_k",
        max_order_notional=Decimal("50.00"),
        max_session_notional=Decimal("100.00"),
        max_orders_per_session=4,
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        transport=object(),  # type: ignore[arg-type]
        confirm_prime_fn=lambda req, _ctx: req,
        clock=lambda: after_hours_utc,
        sleep_fn=cancel_event.wait,
    )
    assert result["status"] == "STANDBY_DISARMED_BY_OPERATOR"
    assert result["halt_reason"] == "STANDBY_DISARMED_BY_OPERATOR"
    assert result["orders_placed"] == 0
    assert result["kill_switch_engaged"] is False


def test_multi_account_observation_resolves_bound_secondary_account(
    tmp_path: Path,
) -> None:
    """Resolver scans all accounts in data.accounts, not only accounts[0]."""
    import hashlib
    import json

    from trading_bot.portfolio_manager.gui_supervised_controls import (
        _resolve_account_number_from_runs_dir,
    )
    from trading_bot.portfolio_manager.supervised_pilot_cli import (
        SupervisedPilotCliError,
        extract_verified_account_number_from_observation,
    )

    primary_acct = "PRIMARY-UNBOUND-0001"
    pm_acct = "PM-BOUND-SECONDARY-0002"
    pm_fp = hashlib.sha256(pm_acct.encode("utf-8")).hexdigest()
    unmatched_fp = hashlib.sha256(b"NO-SUCH-ACCOUNT").hexdigest()

    obs_payload = {
        "account_fingerprint": pm_fp,
        "account_payload": {
            "data": {
                "accounts": [
                    {
                        "account_number": primary_acct,
                        "is_default": True,
                        "brokerage_account_type": "individual",
                    },
                    {
                        "account_number": pm_acct,
                        "is_default": False,
                        "brokerage_account_type": "individual",
                    },
                ]
            }
        },
    }

    runs_dir = tmp_path / "runs"
    shadow_dir = runs_dir / "shadow-refresh-abc"
    shadow_dir.mkdir(parents=True)
    shadow_obs = shadow_dir / "rh-shadow-observation.json"
    shadow_obs.write_text(json.dumps(obs_payload), encoding="utf-8")

    assert (
        extract_verified_account_number_from_observation(shadow_obs, pm_fp) == pm_acct
    )
    assert (
        extract_verified_account_number_from_observation(shadow_obs, unmatched_fp)
        is None
    )
    assert _resolve_account_number_from_runs_dir(runs_dir, pm_fp) == pm_acct

    with pytest.raises(
        SupervisedPilotCliError, match="ACCOUNT_NUMBER_RESOLVER_UNAVAILABLE"
    ):
        _resolve_account_number_from_runs_dir(runs_dir, unmatched_fp)


def test_live_positions_observation_contract_and_reconciliation(
    tmp_path: Path,
) -> None:
    """allow_live_positions=True admits benign Robinhood live conditions."""
    from datetime import timedelta

    from trading_bot.domain import Symbol
    from trading_bot.portfolio_manager.live_shadow_capture import (
        q6_accepted_account_scope_attestation,
    )
    from trading_bot.portfolio_manager.models import (
        AccountBinding,
        ObservationCondition,
        ObservationCoverage,
        ObservationProvenance,
        OrderCoverage,
        OrderObservation,
        OrderOwnership,
        PortfolioObservation,
        PositionObservation,
        PositionType,
    )
    from trading_bot.portfolio_manager.shadow_preview import (
        ShadowPreviewError,
        adopt_shadow_observation,
    )
    from trading_bot.portfolio_manager.supervised_execution import (
        SupervisedExecutionCoordinator,
        SupervisedExecutionPolicy,
        SupervisedExecutionStore,
        SupervisedOrderIntent,
    )

    att = q6_accepted_account_scope_attestation()
    binding = AccountBinding(att.account_fingerprint)
    now = datetime(2026, 12, 16, 19, 35, 0, tzinfo=UTC)

    obs = PortfolioObservation(
        account_fingerprint=att.account_fingerprint,
        observed_account_fingerprint=att.account_fingerprint,
        observed_at=now,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
        cash=Decimal("4.32"),
        broker_reported_equity=Decimal("54.31"),
        broker_reported_position_value=Decimal("49.99"),
        buying_power=Decimal("4.32"),
        unleveraged_buying_power=Decimal("4.32"),
        positions=(
            PositionObservation(
                symbol=Symbol("SHY"),
                quantity=Decimal("0.613562"),
                available_to_sell=Decimal("0.613562"),
                average_cost=Decimal("81.48"),
                position_type=PositionType.LONG,
                supported=None,
                current_price=Decimal("81.475"),
                price_observed_at=now - timedelta(seconds=1),
            ),
        ),
        orders=(
            OrderObservation(
                order_id="rh-ord-1",
                symbol=Symbol("SHY"),
                side="BUY",
                quantity=Decimal("0.613562"),
                filled_quantity=Decimal("0.613562"),
                state="filled",
                ownership=OrderOwnership.UNKNOWN,
                created_at=now - timedelta(minutes=1),
            ),
        ),
        coverage=ObservationCoverage(
            account_bound=True,
            portfolio_complete=True,
            positions_complete=True,
            quotes_complete=True,
            pagination_complete=True,
            order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
        ),
        conditions=(
            ObservationCondition.ORDER_SCOPE_INCOMPLETE,
            ObservationCondition.ASSET_TYPE_UNKNOWN,
            ObservationCondition.UNKNOWN_ORDER_OWNER,
            ObservationCondition.BROKER_EQUITY_DIFFERS_FROM_LOCAL,
            ObservationCondition.STALE_PRICE,
        ),
    )

    # Default strict mode preserves historical Q6 cash-only contract.
    with pytest.raises(ShadowPreviewError, match="UNATTESTED_OBSERVATION_CONDITIONS"):
        adopt_shadow_observation(obs, binding, attestation=att, as_of=now)

    # Opt-in live positions mode admits the benign Robinhood live conditions.
    adopted = adopt_shadow_observation(
        obs, binding, attestation=att, as_of=now, allow_live_positions=True
    )
    assert adopted.allow_live_positions is True

    # Material (>1% / >$1) equity mismatch still fails closed.
    bad_equity_obs = PortfolioObservation(
        account_fingerprint=att.account_fingerprint,
        observed_account_fingerprint=att.account_fingerprint,
        observed_at=now,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
        cash=Decimal("4.32"),
        broker_reported_equity=Decimal("65.00"),
        broker_reported_position_value=Decimal("60.68"),
        buying_power=Decimal("4.32"),
        unleveraged_buying_power=Decimal("4.32"),
        positions=obs.positions,
        orders=obs.orders,
        coverage=obs.coverage,
        conditions=obs.conditions,
    )
    with pytest.raises(ShadowPreviewError, match="OBSERVATION_VALUATION_INVALID"):
        adopt_shadow_observation(
            bad_equity_obs,
            binding,
            attestation=att,
            as_of=now,
            allow_live_positions=True,
        )

    # Reconciliation recognizes known bot orders even without broker owner tag.
    store = SupervisedExecutionStore(tmp_path / "state", att.account_fingerprint)
    intent = SupervisedOrderIntent(
        intent_id="00000000-0000-5000-8000-000000000001",
        leg_id="leg-1",
        account_fingerprint=att.account_fingerprint,
        symbol=Symbol("SHY"),
        side="BUY",
        quantity=None,
        limit_price=None,
        preview_digest="a" * 64,
        observation_snapshot_id=obs.snapshot_id,
        time_in_force="gfd",
        market_hours="regular_hours",
        order_type="market",
        dollar_amount=Decimal("49.99"),
    )
    store.reserve_intent(intent, at=now - timedelta(minutes=1))
    store.mark_submitted(
        intent.intent_id,
        intent.leg_id,
        provider_order_id="rh-ord-1",
        at=now,
    )

    class _NoopTransport:
        def review_equity_order(self, **_kwargs: object) -> dict[str, object]:
            return {}

        def place_equity_order(self, **_kwargs: object) -> dict[str, object]:
            return {}

        def cancel_equity_order(self, **_kwargs: object) -> dict[str, object]:
            return {}

    coordinator = SupervisedExecutionCoordinator(
        store=store,
        account_binding=binding,
        policy=SupervisedExecutionPolicy(
            max_order_notional_usd=Decimal("50.00"),
            approved_symbols=frozenset({Symbol("SHY")}),
            max_equity_drift_usd=Decimal("1.00"),
        ),
        transport=_NoopTransport(),
    )
    report = coordinator.reconcile_broker_state(obs, as_of=now)
    assert report.clean is True
    assert report.blockers == ()


def test_start_continuous_live_button_arms_real_controller_and_disarms(
    tmp_path: Path,
) -> None:
    """Start continuous live button constructs real controller and disarms cleanly."""
    pytest.importorskip("PySide6")
    from datetime import date

    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication

    from trading_bot.portfolio_manager.application import build_application_service
    from trading_bot.portfolio_manager.operational_window import (
        PortfolioManagerWindow,
    )

    app = QApplication.instance() or QApplication([])
    from argparse import Namespace

    args = Namespace(
        demo="pm1",
        mode="shadow",
        state_root=tmp_path / "svc",
        research_interval=0.0,
        theme="light",
        market_inputs_dir=None,
        shadow_observation_json=None,
        shadow_strategy="strategy_k",
        withdrawal_reserve_pct=Decimal("0"),
        universe=None,
        open_buffer_minutes=5,
        close_buffer_minutes=5,
        whole_shares_only=False,
        pivot_evidence_json=None,
    )
    service = build_application_service(args)
    session_calls: list[tuple[str, str]] = []
    after_hours = datetime(2026, 12, 16, 22, 0, 0, tzinfo=UTC)
    window = PortfolioManagerWindow(
        service,
        data_root=tmp_path / "data",
        standby_clock=lambda: after_hours,
        confirm_cancel_fn=lambda: True,
        pilot_prime_live_fn=lambda cfg, phrase: (
            session_calls.append((cfg.strategy, phrase))
            or {"ok": True, "orders_placed": 0}
        ),
    )
    try:
        assert window._continuous_live_button.text() == (
            "Start continuous live (7-day check-in)"
        )
        window._continuous_live_button.click()
        app.processEvents()
        assert window._continuous_live_controller is not None
        assert window._continuous_live_button.text() == "Disarm continuous live"
        assert "CONTINUOUS LIVE" in window._execution_authorization.text()
        assert window._mode_select.currentText() == "Qualified supervised execution"

        # Verify _execute_one_session matches ContinuousLiveController signature.
        res = window._continuous_live_controller._execute_session_fn(
            date(2026, 12, 17),
            datetime(2026, 12, 17, 14, 35, 0, tzinfo=UTC),
        )
        assert res["ok"] is True
        assert len(session_calls) == 1
        assert "SESSION=2026-12-17" in session_calls[0][1]

        # Disarm cleanly.
        window._continuous_live_button.click()
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()
        assert window._continuous_live_controller is None
        assert window._continuous_live_button.text() == (
            "Start continuous live (7-day check-in)"
        )
    finally:
        window.close()
        app.processEvents()


def test_spy_benchmark_extraction_cash_flow_comparison_and_backfill(
    tmp_path: Path,
) -> None:
    """SPY tracker parses Robinhood quotes, handles deposits, and backfills."""
    from trading_bot.portfolio_manager.autonomous_runtime import EquityCurveStore
    from trading_bot.portfolio_manager.gui_preferences import resolve_data_dirs
    from trading_bot.portfolio_manager.spy_benchmark_tracker import (
        backfill_spy_benchmarks_from_runs,
        compute_spy_benchmark_comparison,
        extract_spy_benchmark_price,
    )

    obs_file = tmp_path / "runs" / "shadow-refresh-1" / "rh-shadow-observation.json"
    obs_file.parent.mkdir(parents=True, exist_ok=True)
    obs_file.write_text(
        json.dumps(
            {
                "observed_at": "2026-12-16T22:00:31+00:00",
                "market_quote_payloads": [
                    {
                        "data": {
                            "results": [
                                {
                                    "close": {"symbol": "SPY", "price": "697.43"},
                                    "quote": {
                                        "symbol": "SPY",
                                        "last_trade_price": "697.44",
                                    },
                                }
                            ]
                        }
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert extract_spy_benchmark_price(obs_file) == Decimal("697.44")

    fp = "a" * 64
    dirs = resolve_data_dirs(tmp_path)
    dirs.ensure_exists()
    store = EquityCurveStore(dirs.state_dir, fp)
    # Row 1 missing SPY (simulating pre-v1.1 persisted row)
    store.record_snapshot(
        observed_at_utc=datetime(2026, 12, 16, 22, 0, 31, tzinfo=UTC),
        session_date=date(2026, 12, 16),
        portfolio_equity=Decimal("100.00"),
        cash=Decimal("4.32"),
    )
    updated = backfill_spy_benchmarks_from_runs(tmp_path, fp)
    assert updated == 1

    # Row 2 normal market day (+3% PM vs +1% SPY)
    store.record_snapshot(
        observed_at_utc=datetime(2026, 12, 17, 22, 0, 0, tzinfo=UTC),
        session_date=date(2026, 12, 17),
        portfolio_equity=Decimal("103.00"),
        cash=Decimal("4.32"),
        benchmark_symbol="SPY",
        benchmark_close=Decimal("704.4144"),
    )
    # Row 3 external deposit of +$900 cash (total contributed = $1,000)
    store.record_snapshot(
        observed_at_utc=datetime(2026, 12, 18, 22, 0, 0, tzinfo=UTC),
        session_date=date(2026, 12, 18),
        portfolio_equity=Decimal("1003.00"),
        cash=Decimal("904.32"),
        benchmark_symbol="SPY",
        benchmark_close=Decimal("704.4144"),
    )

    summary = compute_spy_benchmark_comparison(store.list_points())
    assert summary is not None
    assert summary.sessions_compared == 3
    assert summary.total_net_contributed == Decimal("1000.00")
    assert summary.points[2].detected_cash_flow == Decimal("900.00")
    assert abs(summary.latest.spy_hold_value - Decimal("1001.00")) < Decimal("0.05")
    assert abs(summary.latest.dollar_edge_vs_spy - Decimal("2.00")) < Decimal("0.05")
    assert "Portfolio Manager: $1,003.00" in summary.summary_text
    assert "If SPY Buy & Hold:" in summary.summary_text
    assert "Edge vs SPY:" in summary.summary_text


def test_continuous_live_logs_to_diagnostics_records_spy_and_weekly_research(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ContinuousLiveController logs outcomes, saves SPY close, runs weekly research."""
    from trading_bot.portfolio_manager.autonomous_runtime import EquityCurveStore
    from trading_bot.portfolio_manager.gui_autonomous_live_loop import (
        ContinuousLiveConfig,
        ContinuousLiveController,
    )
    from trading_bot.portfolio_manager.gui_desktop_ops import read_recent_log_lines
    from trading_bot.portfolio_manager.gui_preferences import resolve_data_dirs
    from trading_bot.portfolio_manager.research_daemon import (
        LATEST_PIVOT_EVIDENCE_FILENAME,
    )
    from trading_bot.portfolio_manager.trading_window import (
        TradingWindowAssessment,
        TradingWindowEvaluator,
    )

    fp = "b" * 64
    pkt_dir = tmp_path / "pkt"
    pkt_dir.mkdir(parents=True, exist_ok=True)
    research_calls: list[Path] = []

    class _FakeAssessment:
        headline = "strategy_k remains leader"
        pivot_advisory = False

    class _FakeResearchResult:
        assessment = _FakeAssessment()

    def _fake_research(data_root: Path, *, packet_dir: Path, active_strategy: str):
        research_calls.append(packet_dir)
        ev = resolve_data_dirs(data_root).state_dir / LATEST_PIVOT_EVIDENCE_FILENAME
        ev.write_text("{}", encoding="utf-8")
        return _FakeResearchResult()

    monkeypatch.setattr(
        "trading_bot.portfolio_manager.gui_autonomous_live_loop.run_after_hours_research",
        _fake_research,
    )

    t_thu = datetime(2026, 12, 17, 14, 35, 0, tzinfo=UTC)  # Thursday
    t_fri = datetime(2026, 12, 18, 14, 35, 0, tzinfo=UTC)  # Friday
    clock_vals = iter([t_thu, t_thu, t_thu, t_fri, t_fri, t_fri])
    last_t = [t_thu]

    def _clock() -> datetime:
        try:
            last_t[0] = next(clock_vals)
        except StopIteration:
            pass
        return last_t[0]

    evaluator = TradingWindowEvaluator()

    def _assess(now: datetime) -> TradingWindowAssessment:
        return evaluator.evaluate(now)

    controller = ContinuousLiveController(
        data_root=tmp_path,
        account_fingerprint=fp,
        armed_at_utc=datetime(2026, 12, 16, 20, 0, 0, tzinfo=UTC),
        config=ContinuousLiveConfig(
            strategy="strategy_k",
            poll_interval_seconds=0.01,
            research_cadence="weekly",
            research_weekday=4,
        ),
        execute_session_fn=lambda sess, _now: {
            "ok": True,
            "orders_placed": 0,
            "reconciliation_clean": True,
            "observed_equity": "101.50" if sess == date(2026, 12, 17) else "103.00",
            "observed_cash": "4.32",
            "benchmark_symbol": "SPY",
            "benchmark_close": "700.00" if sess == date(2026, 12, 17) else "705.00",
            "packet_dir": str(pkt_dir),
        },
        window_assessor=_assess,
        clock=_clock,
        max_sessions=2,
    )
    snap = controller.run_forever()
    assert snap.sessions_completed == 2

    # Both Thursday (no baseline yet) and Friday (configured weekday) triggered research
    assert len(research_calls) == 2

    # Equity curve persisted SPY benchmark closes
    dirs = resolve_data_dirs(tmp_path)
    pts = EquityCurveStore(dirs.state_dir, fp).list_points()
    assert len(pts) == 2
    assert pts[0].benchmark_symbol == "SPY"
    assert pts[0].benchmark_close == Decimal("700.00")
    assert pts[1].benchmark_close == Decimal("705.00")

    # Diagnostics operational log recorded both session completions and weekly research
    lines = read_recent_log_lines(tmp_path, max_lines=50)
    assert any("CONTINUOUS_LIVE_SESSION_DONE" in line for line in lines)
    assert any("WEEKLY_RESEARCH_DONE" in line for line in lines)
