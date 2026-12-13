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
