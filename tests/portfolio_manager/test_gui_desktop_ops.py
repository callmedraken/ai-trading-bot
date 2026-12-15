"""Tests for Phase 3 single-instance lock, rotating logger, startup helper, and UI."""

from __future__ import annotations

import os
from argparse import Namespace
from decimal import Decimal
from pathlib import Path

import pytest

from trading_bot.portfolio_manager.gui_desktop_ops import (
    DesktopOperationalLogger,
    SingleInstanceLock,
    SingleInstanceLockError,
    install_startup_shortcut,
    is_startup_shortcut_installed,
    read_recent_log_lines,
    redact_operational_text,
    remove_startup_shortcut,
)
from trading_bot.portfolio_manager.gui_preferences import PortfolioManagerPreferences
from trading_bot.portfolio_manager.launcher import main as launcher_main


def test_single_instance_lock_blocks_duplicate_and_releases_cleanly(
    tmp_path: Path,
) -> None:
    lock1 = SingleInstanceLock(tmp_path)
    lock2 = SingleInstanceLock(tmp_path)
    lock1.acquire()
    try:
        assert lock1.acquired is True
        with pytest.raises(
            SingleInstanceLockError, match="PORTFOLIO_MANAGER_ALREADY_RUNNING"
        ):
            lock2.acquire()
    finally:
        lock1.release()

    assert lock1.acquired is False
    with lock2:
        assert lock2.acquired is True


def test_launcher_exits_cleanly_when_lock_already_held(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with SingleInstanceLock(tmp_path):
        rc = launcher_main(["--data-root", str(tmp_path)])
    assert rc == 3
    err = capsys.readouterr().err
    assert "already running" in err.lower()


def test_operational_logger_redacts_secrets_and_reads_tail(tmp_path: Path) -> None:
    sample = (
        "Bearer eyJhbGciOi.secret.sig access_token=tok123 "
        "api_key=PK123456 account_number=5RH998877"
    )
    redacted = redact_operational_text(sample)
    assert "eyJhbGciOi" not in redacted
    assert "tok123" not in redacted
    assert "PK123456" not in redacted
    assert "5RH998877" not in redacted
    assert "[REDACTED]" in redacted

    logger = DesktopOperationalLogger(tmp_path, max_bytes=4096, backup_count=2)
    try:
        logger.log("AUTH_CHECK", "Bearer secret-abc-123 verified")
        logger.log("SESSION", "Shadow refresh complete (0 orders)")
    finally:
        logger.close()

    lines = read_recent_log_lines(tmp_path, max_lines=10)
    assert len(lines) == 2
    assert "secret-abc-123" not in lines[0]
    assert "[AUTH_CHECK]" in lines[0]
    assert "[SESSION]" in lines[1]


def test_startup_shortcut_install_and_remove(tmp_path: Path) -> None:
    startup_dir = tmp_path / "Startup"
    exe_path = tmp_path / "PortfolioManager.exe"
    assert is_startup_shortcut_installed(startup_dir) is False

    created = install_startup_shortcut(
        exe_path, data_root=tmp_path / "Data", startup_dir=startup_dir
    )
    assert created.is_file()
    assert is_startup_shortcut_installed(startup_dir) is True
    text = created.read_text(encoding="utf-8")
    assert "PortfolioManager.exe" in text
    assert "--data-root" in text
    assert "execute-live" not in text

    assert remove_startup_shortcut(startup_dir) is True
    assert is_startup_shortcut_installed(startup_dir) is False


def test_diagnostics_page_renders_recent_logs_and_closes_logger(
    tmp_path: Path,
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton

    from trading_bot.portfolio_manager.application import build_application_service
    from trading_bot.portfolio_manager.operational_window import PortfolioManagerWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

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
    window = PortfolioManagerWindow(
        service,
        data_root=tmp_path,
        preferences=PortfolioManagerPreferences(),
    )
    try:
        viewer = window.findChild(QPlainTextEdit, "pmRecentLogsViewer")
        folder_btn = window.findChild(QPushButton, "pmOpenDataFolder")
        assert viewer is not None
        assert folder_btn is not None
        assert folder_btn.isEnabled() is True
        assert "APP_START" in viewer.toPlainText()
        assert "P" in viewer.toPlainText()
    finally:
        window.close()
        app.processEvents()
    assert window._ops_logger is None
