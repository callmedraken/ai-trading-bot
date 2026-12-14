"""Unit and headless Qt tests for supervised GUI controls and standalone launcher."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from trading_bot.portfolio_manager.application import build_synthetic_service
from trading_bot.portfolio_manager.build_standalone import (
    DEFAULT_STANDALONE_OUTPUT_DIR,
    build_pyinstaller_command,
    write_quick_start_readme,
)
from trading_bot.portfolio_manager.gui_preferences import (
    PortfolioManagerPreferences,
    save_preferences,
)
from trading_bot.portfolio_manager.gui_supervised_controls import (
    GuiSupervisedControlError,
    SupervisedPilotGuiConfig,
    compute_prime_live_confirmation,
    engage_pilot_kill_switch,
    execute_pilot_prime_live,
)
from trading_bot.portfolio_manager.launcher import build_launcher_argv

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_supervised_pilot_gui_config_enforces_hard_ceilings() -> None:
    cfg = SupervisedPilotGuiConfig()
    assert cfg.strategy == "low_turn_dual_trend"
    assert cfg.max_order_notional == Decimal("50.00")
    assert cfg.max_session_notional == Decimal("100.00")
    assert cfg.max_orders_per_session == 2

    with pytest.raises(GuiSupervisedControlError, match="MAX_ORDER_NOTIONAL"):
        SupervisedPilotGuiConfig(max_order_notional=Decimal("250.01"))
    with pytest.raises(GuiSupervisedControlError, match="MAX_SESSION_NOTIONAL"):
        SupervisedPilotGuiConfig(max_session_notional=Decimal("500.01"))
    with pytest.raises(GuiSupervisedControlError, match="ORDER_CAP_EXCEEDS"):
        SupervisedPilotGuiConfig(
            max_order_notional=Decimal("120.00"),
            max_session_notional=Decimal("100.00"),
        )
    with pytest.raises(GuiSupervisedControlError, match="MAX_ORDERS_PER_SESSION"):
        SupervisedPilotGuiConfig(max_orders_per_session=5)


def test_compute_prime_live_confirmation_and_phrase_mismatch_fail_closed(
    tmp_path: Path,
) -> None:
    cfg = SupervisedPilotGuiConfig(
        strategy="low_turn_dual_trend",
        max_order_notional=Decimal("50.00"),
        max_session_notional=Decimal("100.00"),
    )
    # Sunday night -> next session is Monday 2026-12-14
    sunday_utc = datetime(2026, 12, 13, 20, 0, tzinfo=UTC)
    target_date, phrase = compute_prime_live_confirmation(cfg, now_utc=sunday_utc)
    assert target_date == date(2026, 12, 14)
    assert phrase == (
        "PRIME LIVE PILOT low_turn_dual_trend "
        "MAX_ORDER=$50.00 MAX_SESSION=$100.00 SESSION=2026-12-14"
    )

    with pytest.raises(GuiSupervisedControlError, match="CONFIRMATION_PHRASE_MISMATCH"):
        execute_pilot_prime_live(
            tmp_path,
            cfg,
            confirmed_phrase="WRONG PHRASE",
            clock=lambda: sunday_utc,
        )


def test_engage_pilot_kill_switch_persists_with_zero_orders(tmp_path: Path) -> None:
    result = engage_pilot_kill_switch(
        tmp_path,
        reason="Test emergency halt",
        now_utc=datetime(2026, 12, 13, 20, 0, tzinfo=UTC),
    )
    assert result["kill_switch_engaged"] is True
    assert result["orders_placed"] == 0


def test_launcher_build_argv_defaults_to_read_only_shadow_and_persisted_theme(
    tmp_path: Path,
) -> None:
    argv_default = build_launcher_argv(data_root=tmp_path)
    assert argv_default == [
        "--mode",
        "shadow",
        "--data-root",
        str(tmp_path),
        "--theme",
        "dark",
    ]
    save_preferences(PortfolioManagerPreferences(theme="light"), tmp_path)
    argv_light = build_launcher_argv(data_root=tmp_path)
    assert argv_light[-2:] == ["--theme", "light"]
    argv_override = build_launcher_argv(data_root=tmp_path, theme_override="dark")
    assert argv_override[-2:] == ["--theme", "dark"]


def test_build_standalone_command_and_readme(tmp_path: Path) -> None:
    assert DEFAULT_STANDALONE_OUTPUT_DIR == Path(r"F:\AI\PortfolioManager")
    cmd = build_pyinstaller_command(
        python_exe=tmp_path / "python.exe",
        src_root=tmp_path / "src",
        launcher_script=tmp_path / "src" / "launcher.py",
        icon_path=tmp_path / "PortfolioManager.ico",
        dist_temp=tmp_path / "dist",
        work_temp=tmp_path / "build",
        spec_temp=tmp_path,
    )
    assert "--onedir" in cmd
    assert "--windowed" in cmd
    assert "--collect-data" in cmd
    assert "trading_bot" in cmd
    assert "PortfolioManager" in cmd
    readme = write_quick_start_readme(tmp_path, Path(r"F:\AI\PortfolioManagerData"))
    text = readme.read_text(encoding="utf-8")
    assert "PortfolioManager.exe" in text
    assert r"F:\AI\PortfolioManagerData" in text


def test_operational_window_supervised_controls_modal_kill_switch_and_cancel(
    tmp_path: Path,
) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication

    from trading_bot.portfolio_manager.operational_window import (
        PortfolioManagerWindow,
    )

    app = QApplication.instance() or QApplication([])
    service = build_synthetic_service(state_root=tmp_path / "svc")
    kill_calls: list[str] = []
    prime_calls: list[tuple[SupervisedPilotGuiConfig, str]] = []
    cancel_calls: list[str] = []

    sunday_utc = datetime(2026, 12, 13, 20, 0, tzinfo=UTC)
    expected_phrase = (
        "PRIME LIVE PILOT low_turn_dual_trend "
        "MAX_ORDER=$50.00 MAX_SESSION=$100.00 SESSION=2026-12-14"
    )
    reply_box = {"text": "WRONG", "ok": True}
    cancel_box = {"ok": False}

    window = PortfolioManagerWindow(
        service,
        theme="dark",
        data_root=tmp_path,
        standby_clock=lambda: sunday_utc,
        pilot_kill_switch_fn=lambda reason: (
            kill_calls.append(reason) or {"kill_switch_engaged": True}
        ),
        pilot_prime_live_fn=lambda cfg, phrase: (
            prime_calls.append((cfg, phrase))
            or {"orders_placed": 0, "halt_reason": "HALT_KILL_SWITCH"}
        ),
        pilot_cancel_orders_fn=lambda: (
            cancel_calls.append("cancel") or {"cancelled_count": 0}
        ),
        confirm_phrase_fn=lambda _title, _prompt: (
            reply_box["text"],
            reply_box["ok"],
        ),
        confirm_cancel_fn=lambda: cancel_box["ok"],
    )
    try:
        assert window._header_kill_switch_button is not None
        assert window._pilot_prime_live_button is not None
        assert window._pilot_cancel_orders_button is not None

        # 1. Wrong phrase aborts prime-live with zero calls
        window._pilot_prime_live_button.click()
        assert len(prime_calls) == 0
        assert "aborted" in window._pilot_status_label.text().lower()

        # 2. Exact phrase arms prime-live background call
        reply_box["text"] = expected_phrase
        window._pilot_prime_live_button.click()
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()
        assert len(prime_calls) == 1
        assert prime_calls[0][1] == expected_phrase
        assert "HALT_KILL_SWITCH" in window._pilot_status_label.text()

        # 3. Cancel orders denied -> zero broker calls
        window._pilot_cancel_orders_button.click()
        assert len(cancel_calls) == 0

        # 4. Cancel orders confirmed -> invokes cancel hook
        cancel_box["ok"] = True
        window._pilot_cancel_orders_button.click()
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()
        assert len(cancel_calls) == 1
        assert "0 cancelled" in window._pilot_status_label.text()

        # 5. Header emergency kill switch persists durable halt
        window._header_kill_switch_button.click()
        assert len(kill_calls) == 1
        assert "EMERGENCY KILL SWITCH ENGAGED" in window._standby_status_label.text()
    finally:
        window.close()
        app.processEvents()
        service.stop()


def test_execute_pilot_prime_live_calls_real_run_supervised_pilot_without_kwarg_error(
    tmp_path: Path,
) -> None:
    """Regression: execute_pilot_prime_live must pass allow_fractional_shares."""
    cfg = SupervisedPilotGuiConfig(
        strategy="strategy_k",
        max_order_notional=Decimal("50.00"),
        max_session_notional=Decimal("100.00"),
        max_orders_per_session=2,
        whole_shares_only=False,
        poll_interval_seconds=1.0,
    )
    sunday_utc = datetime(2026, 12, 13, 20, 0, tzinfo=UTC)
    _target, phrase = compute_prime_live_confirmation(cfg, now_utc=sunday_utc)

    class _FakeTransport:
        pass

    # Engage kill switch during first standby sleep so real run_supervised_pilot
    # exercises full argument validation, phrase check, and standby loop cleanly.
    def _engage_on_sleep(_seconds: float) -> None:
        engage_pilot_kill_switch(
            tmp_path,
            reason="Stop standby in test",
            now_utc=sunday_utc,
        )

    result = execute_pilot_prime_live(
        tmp_path,
        cfg,
        confirmed_phrase=phrase,
        transport=_FakeTransport(),
        clock=lambda: sunday_utc,
        sleep_fn=_engage_on_sleep,
    )
    assert result["action"] == "prime-live"
    assert result["status"] == "HALT_KILL_SWITCH"
    assert result["orders_placed"] == 0


def test_resolve_account_number_from_runs_dir_verifies_sha256_fingerprint(
    tmp_path: Path,
) -> None:
    import hashlib
    import json

    from trading_bot.portfolio_manager.gui_supervised_controls import (
        _resolve_account_number_from_runs_dir,
    )
    from trading_bot.portfolio_manager.supervised_pilot_cli import (
        SupervisedPilotCliError,
    )

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    acct = "TEST-ACCT-998877"
    fp = hashlib.sha256(acct.encode("utf-8")).hexdigest()

    # Empty runs_dir fails closed
    with pytest.raises(SupervisedPilotCliError, match="ACCOUNT_NUMBER_RESOLVER"):
        _resolve_account_number_from_runs_dir(runs_dir, fp)

    # Matching observation.json resolves cleanly
    obs_dir = runs_dir / "shadow-refresh-1"
    obs_dir.mkdir()
    (obs_dir / "observation.json").write_text(
        json.dumps({"account_payload": {"account_number": acct}}),
        encoding="utf-8",
    )
    assert _resolve_account_number_from_runs_dir(runs_dir, fp) == acct

    # Mismatched fingerprint fails closed
    wrong_fp = hashlib.sha256(b"OTHER-ACCT").hexdigest()
    with pytest.raises(SupervisedPilotCliError, match="ACCOUNT_NUMBER_RESOLVER"):
        _resolve_account_number_from_runs_dir(runs_dir, wrong_fp)


def test_default_refresh_inputs_runs_in_process_for_strategy_k(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import trading_bot.portfolio_manager.live_shadow_capture as lsc
    import trading_bot.portfolio_manager.operational_market_inputs as omi
    from trading_bot.portfolio_manager.pm_shadow_strategy import STRATEGY_K_UNIVERSE
    from trading_bot.portfolio_manager.supervised_pilot_cli import (
        _default_refresh_inputs,
    )

    captured_alpaca: dict[str, object] = {}
    captured_rh: dict[str, object] = {}

    def _fake_acquire(**kwargs: object) -> dict[str, object]:
        captured_alpaca.update(kwargs)
        out = Path(str(kwargs["output_dir"]))
        out.mkdir(parents=True, exist_ok=True)
        return {"ok": True}

    def _fake_build_transport(**kwargs: object) -> object:
        return SimpleNamespace(**kwargs)

    def _fake_capture(**kwargs: object) -> SimpleNamespace:
        captured_rh.update(kwargs)
        Path(str(kwargs["output_file"])).write_text("{}", encoding="utf-8")
        return SimpleNamespace(orders_placed=0)

    monkeypatch.setattr(
        omi, "acquire_operational_dual_basis_market_inputs", _fake_acquire
    )
    monkeypatch.setattr(lsc, "_build_default_windows_transport", _fake_build_transport)
    monkeypatch.setattr(lsc, "capture_live_shadow_observation_json", _fake_capture)

    pkt, obs = _default_refresh_inputs(
        now_utc=datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
        work_dir=tmp_path,
        strategy="strategy_k",
        redirect_uri="http://127.0.0.1:8765/robinhood/callback",
        timeout_seconds=30.0,
    )
    assert pkt.is_dir()
    assert obs.is_file()
    assert captured_alpaca["universe"] == STRATEGY_K_UNIVERSE
    assert captured_rh["symbols"] == STRATEGY_K_UNIVERSE


def test_read_and_reset_pilot_kill_switch_roundtrip(tmp_path: Path) -> None:
    from trading_bot.portfolio_manager.gui_supervised_controls import (
        read_pilot_kill_switch_state,
        reset_pilot_kill_switch,
    )

    assert read_pilot_kill_switch_state(tmp_path).engaged is False
    engage_pilot_kill_switch(
        tmp_path,
        reason="Accidental click",
        now_utc=datetime(2026, 12, 14, 9, 0, tzinfo=UTC),
    )
    engaged = read_pilot_kill_switch_state(tmp_path)
    assert engaged.engaged is True
    assert engaged.reason == "Accidental click"

    cleared = reset_pilot_kill_switch(
        tmp_path,
        actor="owner",
        now_utc=datetime(2026, 12, 14, 9, 5, tzinfo=UTC),
    )
    assert cleared.engaged is False
    assert read_pilot_kill_switch_state(tmp_path).engaged is False


def test_operational_window_shows_durable_kill_switch_and_blocks_prime_until_reset(
    tmp_path: Path,
) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from trading_bot.portfolio_manager.operational_window import (
        PortfolioManagerWindow,
    )

    app = QApplication.instance() or QApplication([])
    engage_pilot_kill_switch(
        tmp_path,
        reason="Pre-existing halt",
        now_utc=datetime(2026, 12, 14, 9, 0, tzinfo=UTC),
    )
    service = build_synthetic_service(state_root=tmp_path / "svc")
    window = PortfolioManagerWindow(service, theme="dark", data_root=tmp_path)
    try:
        assert "KILL SWITCH ENGAGED" in window._kill_switch_status.text()
        assert window._reset_kill_switch_button.isEnabled() is True
        window._pilot_prime_live_button.click()
        assert "Reset kill switch" in window._pilot_status_label.text()
    finally:
        window.close()
        app.processEvents()
        service.stop()


def test_qmessagebox_int_yes_works_for_reset_prime_and_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: PySide6 QMessageBox.question can return plain int 16384."""
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication, QMessageBox

    from trading_bot.portfolio_manager.operational_window import (
        PortfolioManagerWindow,
    )

    app = QApplication.instance() or QApplication([])
    engage_pilot_kill_switch(
        tmp_path,
        reason="Pre-test halt",
        now_utc=datetime(2026, 12, 14, 9, 0, tzinfo=UTC),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_a, **_kw: int(QMessageBox.StandardButton.Yes)),
    )

    prime_calls: list[str] = []
    cancel_calls: list[int] = []
    service = build_synthetic_service(state_root=tmp_path / "svc")
    window = PortfolioManagerWindow(
        service,
        theme="dark",
        data_root=tmp_path,
        standby_clock=lambda: datetime(2026, 12, 13, 20, 0, tzinfo=UTC),
        pilot_prime_live_fn=lambda _cfg, phrase: (
            prime_calls.append(phrase) or {"ok": True, "orders_placed": 0}
        ),
        pilot_cancel_orders_fn=lambda: (
            cancel_calls.append(1) or {"ok": True, "cancelled_count": 0}
        ),
    )
    try:
        # 1. Reset kill switch accepts int(Yes)
        window._reset_kill_switch_button.click()
        app.processEvents()
        assert "READY (standby)" in window._kill_switch_status.text()

        # 2. Prime live modal accepts int(Yes)
        window._pilot_prime_live_button.click()
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()
        assert len(prime_calls) == 1

        # 3. Cancel open orders modal accepts int(Yes)
        window._pilot_cancel_orders_button.click()
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()
        assert len(cancel_calls) == 1
        # Standby banner must be cleared after pilot-prime-live completes.
        assert window._standby_status_label.text() == ""
    finally:
        window.close()
        app.processEvents()
        service.stop()


def test_gui_auto_refresh_uses_live_clock_not_frozen_pre_capture_timestamp(
    tmp_path: Path,
) -> None:
    """refresh_live_shadow_inputs must not freeze shadow_clock behind capture time."""
    from trading_bot.portfolio_manager.gui_auto_refresh import (
        refresh_live_shadow_inputs,
    )
    from trading_bot.portfolio_manager.gui_preferences import (
        PortfolioManagerPreferences,
    )

    captured_shadow_clocks: list[object] = []

    class _FakeService:
        pass

    def _fake_builder(_args, *, shadow_clock=None):  # noqa: ANN001, ANN202
        captured_shadow_clocks.append(shadow_clock)
        return _FakeService()

    t_before = datetime(2026, 12, 14, 14, 35, 0, tzinfo=UTC)
    t_after = datetime(2026, 12, 14, 14, 35, 22, tzinfo=UTC)
    ticks = iter([t_before, t_after])

    res = refresh_live_shadow_inputs(
        data_root=tmp_path,
        preferences=PortfolioManagerPreferences(),
        clock=lambda: next(ticks),
        acquire_fn=lambda **_kw: {"valuation_session": "2026-12-11"},
        admit_fn=lambda **_kw: {"valuation_session": "2026-12-11"},
        capture_fn=lambda **_kw: {
            "account_fingerprint": "a" * 64,
            "quotes_count": 4,
            "orders_placed": 0,
        },
        service_builder=_fake_builder,
    )
    assert res.refreshed_at_utc == t_after
    assert len(captured_shadow_clocks) == 1
    assert captured_shadow_clocks[0] is not None

    # When clock=None (real desktop app), shadow_clock passed to builder must be None
    # so the service reads live wall-clock UTC instead of a stale pre-capture value.
    captured_shadow_clocks.clear()
    refresh_live_shadow_inputs(
        data_root=tmp_path,
        preferences=PortfolioManagerPreferences(),
        clock=None,
        acquire_fn=lambda **_kw: {"valuation_session": "2026-12-11"},
        admit_fn=lambda **_kw: {"valuation_session": "2026-12-11"},
        capture_fn=lambda **_kw: {
            "account_fingerprint": "a" * 64,
            "quotes_count": 4,
            "orders_placed": 0,
        },
        service_builder=_fake_builder,
    )
    assert captured_shadow_clocks == [None]


def test_prime_live_clears_standby_banner_on_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Halted pilot-prime-live must clear the top standby banner."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication, QMessageBox

    from trading_bot.portfolio_manager.operational_window import PortfolioManagerWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_a, **_kw: QMessageBox.StandardButton.Yes),
    )

    def _failing_prime(_cfg, _phrase):  # noqa: ANN001, ANN202
        raise RuntimeError("OBSERVATION_LOAD_FAILED:OBSERVATION_FROM_FUTURE")

    service = build_synthetic_service(state_root=tmp_path / "svc")
    window = PortfolioManagerWindow(
        service,
        theme="dark",
        data_root=tmp_path,
        standby_clock=lambda: datetime(2026, 12, 13, 20, 0, tzinfo=UTC),
        pilot_prime_live_fn=_failing_prime,
    )
    try:
        window._pilot_prime_live_button.click()
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()
        assert "OBSERVATION_FROM_FUTURE" in window._pilot_status_label.text()
        assert window._standby_status_label.text() == ""
    finally:
        window.close()
        app.processEvents()
        service.stop()
