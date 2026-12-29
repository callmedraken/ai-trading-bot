"""Bot 2 standalone PySide6 desktop application (``IntradayBot.exe`` target).

Architecture 147 desktop runtime & isolation invariants:
- Separate process, tray icon, single-instance lock, and SQLite state root
  (``F:\\AI\\intraday_bot_data``) — never touches Bot 1
  (``src/trading_bot/portfolio_manager/``).
- Always boots in disarmed ``ExecutionMode.READ_ONLY_SHADOW`` by default.
- Displays live EOD countdown (``T-30m`` cutoff / ``T-15m`` exit / ``T-10m``
  emergency flatten), position blotter, burn-in progress, and Bot 2 Kill Switch
  + Emergency Flatten All button.
- Effect-free import and ``--check`` / ``--help`` CLI inspection.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

from trading_bot.domain._validation import normalize_utc
from trading_bot.intraday_bot.execution_engine import (
    EodSchedulePolicy,
    ExecutionMode,
    ManagedIntradayPosition,
)
from trading_bot.intraday_bot.market_feed import FeedHealthState
from trading_bot.intraday_bot.path_a_strategy import (
    PATH_A_STRATEGY_ID,
    PathAOpenPosition,
)
from trading_bot.intraday_bot.state_store import (
    DEFAULT_BOT2_DATA_ROOT,
    PathAClosedPosition,
    PathADailyRunRecord,
    PathAEquityPoint,
    PathASlippageSummary,
    ShadowBurnInVerdict,
)

DEFAULT_LOCK_FILENAME: Final[str] = "intraday_bot.lock"
APP_DISPLAY_NAME: Final[str] = "Bot 2 — Intraday Trading Bot"
LIVE_ARM_INTERLOCK_PHRASE: Final[str] = "ARM BOT2 PATH A LIVE ROBINHOOD ORDERS"
_ET: Final[ZoneInfo] = ZoneInfo("America/New_York")


class EodPhase(StrEnum):
    """Current intraday session phase relative to NYSE closing windows."""

    PRE_CUTOFF = "PRE_CUTOFF"
    ENTRY_CUTOFF = "ENTRY_CUTOFF"
    EOD_EXIT_WINDOW = "EOD_EXIT_WINDOW"
    EOD_EMERGENCY_FLATTEN = "EOD_EMERGENCY_FLATTEN"
    SESSION_CLOSED = "SESSION_CLOSED"


@dataclass(frozen=True, slots=True)
class EodCountdownSnapshot:
    """Deterministic EOD countdown metrics for the Bot 2 desktop status bar."""

    phase: EodPhase
    seconds_to_entry_cutoff: int
    seconds_to_eod_exit: int
    seconds_to_eod_emergency: int
    seconds_to_market_close: int
    display_text: str


@dataclass(frozen=True, slots=True)
class Bot2DashboardSnapshot:
    """Immutable view-model rendered by ``IntradayBotWindow``."""

    execution_mode: ExecutionMode
    feed_health: FeedHealthState
    kill_switch_active: bool
    kill_switch_reason: str
    active_spec_id: str
    session_date_iso: str
    realized_session_pnl_usd: Decimal
    daily_loss_limit_usd: Decimal
    sleeve_budget_usd: Decimal
    open_positions: tuple[ManagedIntradayPosition, ...]
    eod_countdown: EodCountdownSnapshot | None
    burnin_verdict: ShadowBurnInVerdict | None
    recent_alert_headlines: tuple[str, ...] = ()


def _format_hms(total_seconds: int) -> str:
    clamped = max(0, total_seconds)
    hours, rem = divmod(clamped, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def compute_eod_countdown(
    *,
    now_utc: datetime,
    closes_at_utc: datetime,
    eod_policy: EodSchedulePolicy | None = None,
) -> EodCountdownSnapshot:
    """Compute exact remaining seconds and phase for T-30m / T-15m / T-10m."""
    pol = eod_policy or EodSchedulePolicy()
    now_norm = normalize_utc(now_utc, "now_utc")
    close_norm = normalize_utc(closes_at_utc, "closes_at_utc")

    cutoff_ts = close_norm - timedelta(minutes=pol.entry_cutoff_minutes_before_close)
    exit_ts = close_norm - timedelta(minutes=pol.eod_exit_minutes_before_close)
    emerg_ts = close_norm - timedelta(minutes=pol.eod_emergency_minutes_before_close)

    sec_cutoff = int((cutoff_ts - now_norm).total_seconds())
    sec_exit = int((exit_ts - now_norm).total_seconds())
    sec_emerg = int((emerg_ts - now_norm).total_seconds())
    sec_close = int((close_norm - now_norm).total_seconds())

    if sec_close <= 0:
        phase = EodPhase.SESSION_CLOSED
        display = "SESSION CLOSED"
    elif sec_emerg <= 0:
        phase = EodPhase.EOD_EMERGENCY_FLATTEN
        display = f"EOD EMERGENCY FLATTEN | Close in {_format_hms(sec_close)}"
    elif sec_exit <= 0:
        phase = EodPhase.EOD_EXIT_WINDOW
        display = (
            f"EOD EXIT WINDOW | Emergency in {_format_hms(sec_emerg)} | "
            f"Close in {_format_hms(sec_close)}"
        )
    elif sec_cutoff <= 0:
        phase = EodPhase.ENTRY_CUTOFF
        display = (
            f"NO NEW ENTRIES | EOD Exit in {_format_hms(sec_exit)} | "
            f"Close in {_format_hms(sec_close)}"
        )
    else:
        phase = EodPhase.PRE_CUTOFF
        display = (
            f"Entry Cutoff (T-30m) in {_format_hms(sec_cutoff)} | "
            f"EOD Exit (T-15m) in {_format_hms(sec_exit)} | "
            f"Close in {_format_hms(sec_close)}"
        )

    return EodCountdownSnapshot(
        phase=phase,
        seconds_to_entry_cutoff=max(0, sec_cutoff),
        seconds_to_eod_exit=max(0, sec_exit),
        seconds_to_eod_emergency=max(0, sec_emerg),
        seconds_to_market_close=max(0, sec_close),
        display_text=display,
    )


class SingleInstanceLock:
    """Isolated single-instance file lock for ``IntradayBot.exe``."""

    def __init__(self, lock_path: Path | None = None) -> None:
        self._lock_path = (
            lock_path
            if lock_path is not None
            else DEFAULT_BOT2_DATA_ROOT / DEFAULT_LOCK_FILENAME
        )
        self._fd: int | None = None

    @property
    def lock_path(self) -> Path:
        return self._lock_path

    @property
    def is_acquired(self) -> bool:
        return self._fd is not None

    def acquire(self) -> bool:
        """Acquire an exclusive OS file lock; return False if already running."""
        if self._fd is not None:
            return True
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self._lock_path), os.O_CREAT | os.O_RDWR)
        try:
            if sys.platform == "win32":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False

        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        self._fd = fd
        return True

    def release(self) -> None:
        """Release the OS file lock cleanly."""
        if self._fd is None:
            return
        fd = self._fd
        self._fd = None
        try:
            if sys.platform == "win32":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            os.close(fd)


def create_intraday_bot_window(
    *,
    initial_snapshot: Bot2DashboardSnapshot | None = None,
    on_kill_switch: Callable[[], None] | None = None,
) -> object:
    """Instantiate the standalone PySide6 ``IntradayBotWindow``."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QHBoxLayout,
        QHeaderView,
        QLabel,
        QListWidget,
        QMainWindow,
        QMenu,
        QPushButton,
        QStyle,
        QSystemTrayIcon,
        QTableWidget,
        QTableWidgetItem,
        QVBoxLayout,
        QWidget,
    )

    class IntradayBotWindow(QMainWindow):
        """Standalone desktop operator console for Bot 2 (Intraday Trading Bot)."""

        def __init__(self) -> None:
            super().__init__()
            self._on_kill_switch = on_kill_switch
            self._kill_switch_latched = False
            self.setWindowTitle(APP_DISPLAY_NAME)
            self.resize(920, 620)

            central = QWidget(self)
            root = QVBoxLayout(central)
            root.setSpacing(10)

            self.mode_banner = QLabel("MODE: READ_ONLY_SHADOW (DISARMED)", self)
            self.mode_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.mode_banner.setStyleSheet(
                "background-color: #1e3a8a; color: white; font-weight: bold; "
                "padding: 8px; border-radius: 4px;"
            )
            root.addWidget(self.mode_banner)

            status_row = QHBoxLayout()
            self.health_label = QLabel("Feed: WARMING_UP", self)
            self.eod_label = QLabel("EOD Countdown: --", self)
            self.burnin_label = QLabel("Burn-In: 0/10 clean", self)
            status_row.addWidget(self.health_label)
            status_row.addWidget(self.eod_label, stretch=1)
            status_row.addWidget(self.burnin_label)
            root.addLayout(status_row)

            pnl_row = QHBoxLayout()
            self.spec_label = QLabel("Strategy: --", self)
            self.pnl_label = QLabel("Session PnL: $0.00", self)
            self.sleeve_label = QLabel("Sleeve: $1,000.00 | Loss Cap: -$20.00", self)
            pnl_row.addWidget(self.spec_label)
            pnl_row.addWidget(self.pnl_label)
            pnl_row.addWidget(self.sleeve_label)
            root.addLayout(pnl_row)

            self.positions_table = QTableWidget(0, 6, self)
            self.positions_table.setHorizontalHeaderLabels(
                ["Symbol", "Qty", "Entry", "Stop", "Target", "Max Hold (m)"]
            )
            self.positions_table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.Stretch
            )
            root.addWidget(self.positions_table, stretch=2)

            self.alerts_list = QListWidget(self)
            root.addWidget(self.alerts_list, stretch=1)

            controls_row = QHBoxLayout()
            self.kill_switch_button = QPushButton(
                "BOT 2 KILL SWITCH && EMERGENCY FLATTEN ALL", self
            )
            self.kill_switch_button.setStyleSheet(
                "background-color: #b91c1c; color: white; font-weight: bold; "
                "padding: 10px;"
            )
            self.kill_switch_button.clicked.connect(self._handle_kill_switch_click)
            controls_row.addWidget(self.kill_switch_button)
            root.addLayout(controls_row)

            self.setCentralWidget(central)

            self.tray_icon: QSystemTrayIcon | None = None
            if QSystemTrayIcon.isSystemTrayAvailable():
                tray = QSystemTrayIcon(self)
                tray.setIcon(
                    self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
                )
                tray.setToolTip(APP_DISPLAY_NAME)
                menu = QMenu(self)
                menu.addAction("Show Bot 2 Console", self.showNormal)
                menu.addAction(
                    "Latch Bot 2 Kill Switch", self._handle_kill_switch_click
                )
                menu.addSeparator()
                menu.addAction("Quit Bot 2", self.close)
                tray.setContextMenu(menu)
                self.tray_icon = tray

            if initial_snapshot is not None:
                self.refresh_snapshot(initial_snapshot)

        def _handle_kill_switch_click(self) -> None:
            self._kill_switch_latched = True
            self.mode_banner.setText("KILL SWITCH LATCHED — BOT 2 HALTED & FLATTENING")
            self.mode_banner.setStyleSheet(
                "background-color: #991b1b; color: white; font-weight: bold; "
                "padding: 8px; border-radius: 4px;"
            )
            if self._on_kill_switch is not None:
                self._on_kill_switch()

        def refresh_snapshot(self, snapshot: Bot2DashboardSnapshot) -> None:
            self._kill_switch_latched = snapshot.kill_switch_active
            if snapshot.kill_switch_active:
                reason = snapshot.kill_switch_reason or "OPERATOR_LATCHED"
                self.mode_banner.setText(f"KILL SWITCH LATCHED ({reason})")
                self.mode_banner.setStyleSheet(
                    "background-color: #991b1b; color: white; font-weight: bold; "
                    "padding: 8px; border-radius: 4px;"
                )
            elif snapshot.execution_mode is ExecutionMode.LIVE_ARMED:
                self.mode_banner.setText("MODE: LIVE_ARMED (REAL BROKER ORDERS)")
                self.mode_banner.setStyleSheet(
                    "background-color: #b45309; color: white; font-weight: bold; "
                    "padding: 8px; border-radius: 4px;"
                )
            else:
                self.mode_banner.setText(
                    "MODE: READ_ONLY_SHADOW (DISARMED — NO LIVE ORDERS)"
                )
                self.mode_banner.setStyleSheet(
                    "background-color: #1e3a8a; color: white; font-weight: bold; "
                    "padding: 8px; border-radius: 4px;"
                )

            self.health_label.setText(f"Feed: {snapshot.feed_health.value}")
            if snapshot.eod_countdown is not None:
                self.eod_label.setText(f"EOD: {snapshot.eod_countdown.display_text}")
            else:
                self.eod_label.setText("EOD: No active session")

            if snapshot.burnin_verdict is not None:
                v = snapshot.burnin_verdict
                status_tag = "PASS" if v.passed else "IN PROGRESS"
                self.burnin_label.setText(
                    f"Burn-In: {v.consecutive_clean_sessions}/{v.required_sessions} "
                    f"({status_tag})"
                )
            else:
                self.burnin_label.setText("Burn-In: --")

            self.spec_label.setText(
                f"Strategy: {snapshot.active_spec_id} ({snapshot.session_date_iso})"
            )
            self.pnl_label.setText(
                f"Session PnL: ${snapshot.realized_session_pnl_usd:.2f}"
            )
            self.sleeve_label.setText(
                f"Sleeve: ${snapshot.sleeve_budget_usd:.2f} | "
                f"Loss Cap: -${snapshot.daily_loss_limit_usd:.2f}"
            )

            self.positions_table.setRowCount(len(snapshot.open_positions))
            for row_idx, pos in enumerate(snapshot.open_positions):
                target_str = (
                    f"{pos.target_price:.2f}" if pos.target_price is not None else "--"
                )
                cells = (
                    pos.symbol,
                    format(pos.quantity, "f"),
                    f"{pos.entry_price:.2f}",
                    f"{pos.stop_price:.2f}",
                    target_str,
                    str(pos.max_hold_minutes),
                )
                for col_idx, text in enumerate(cells):
                    self.positions_table.setItem(
                        row_idx, col_idx, QTableWidgetItem(text)
                    )

            self.alerts_list.clear()
            for headline in snapshot.recent_alert_headlines:
                self.alerts_list.addItem(headline)

    return IntradayBotWindow()


@dataclass(frozen=True, slots=True)
class PathADashboardSnapshot:
    """Immutable view-model for Bot 2 Path A (`E1c_All24`, 15:50 ET) dashboard."""

    execution_mode: ExecutionMode
    kill_switch_active: bool
    kill_switch_reason: str
    session_date_iso: str
    account_equity_usd: Decimal
    allocated_budget_usd: Decimal
    allocation_pct: Decimal
    max_positions: int
    countdown_text: str
    open_positions: tuple[PathAOpenPosition, ...]
    watchlist_ibs: tuple[tuple[str, Decimal], ...] = ()
    current_prices: tuple[tuple[str, Decimal], ...] = ()
    recent_alert_headlines: tuple[str, ...] = ()
    equity_curve: tuple[PathAEquityPoint, ...] = ()
    closed_positions: tuple[PathAClosedPosition, ...] = ()
    daily_runs: tuple[PathADailyRunRecord, ...] = ()
    slippage_summary: PathASlippageSummary | None = None


def compute_path_a_countdown(
    *,
    now_utc: datetime,
    decision_at_utc: datetime,
    decision_label: str = "15:50 ET",
) -> str:
    """Return human-readable countdown text to the daily Path A decision window."""
    now_norm = normalize_utc(now_utc, "now_utc")
    dec_norm = normalize_utc(decision_at_utc, "decision_at_utc")
    remaining = int((dec_norm - now_norm).total_seconds())
    if remaining <= 0:
        return f"{decision_label} Decision Window: READY / COMPLETED"
    return f"Next {decision_label} Decision in {_format_hms(remaining)}"


def build_path_a_stylesheet(theme: str = "dark") -> str:
    """Return a clean modern QSS theme stylesheet for Bot 2 Path A."""
    if theme == "light":
        return """
            QMainWindow, QWidget {
                background-color: #f8fafc;
                color: #0f172a;
                font-family: "Segoe UI", Arial, sans-serif;
                font-size: 13px;
            }
            QFrame#KpiCard, QGroupBox {
                background-color: #ffffff;
                border: 1px solid #cbd5e1;
                border-radius: 8px;
            }
            QGroupBox {
                font-weight: bold;
                padding-top: 18px;
                margin-top: 6px;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 6px;
                color: #334155;
            }
            QLabel#KpiTitle {
                color: #64748b;
                font-size: 11px;
                font-weight: bold;
            }
            QLabel#KpiValue {
                color: #0f172a;
                font-size: 14px;
                font-weight: bold;
            }
            QLabel#SectionHeader {
                color: #334155;
                font-size: 12px;
                font-weight: bold;
            }
            QTabWidget::pane {
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                background-color: #f8fafc;
                top: -1px;
            }
            QTabBar::tab {
                background-color: #e2e8f0;
                color: #334155;
                padding: 8px 20px;
                margin-right: 4px;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                font-weight: bold;
            }
            QTabBar::tab:selected {
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-bottom: none;
            }
            QTableWidget, QListWidget {
                background-color: #ffffff;
                alternate-background-color: #f1f5f9;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                gridline-color: #e2e8f0;
            }
            QHeaderView::section {
                background-color: #f1f5f9;
                color: #334155;
                font-weight: bold;
                padding: 6px;
                border: none;
                border-bottom: 1px solid #cbd5e1;
            }
            QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                padding: 6px 8px;
            }
            QPushButton {
                background-color: #e2e8f0;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                padding: 8px 14px;
                font-weight: bold;
            }
            QPushButton:hover { background-color: #cbd5e1; }
            QPushButton:disabled { color: #94a3b8; background-color: #f1f5f9; }
        """
    return """
        QMainWindow, QWidget {
            background-color: #0f172a;
            color: #e2e8f0;
            font-family: "Segoe UI", Arial, sans-serif;
            font-size: 13px;
        }
        QFrame#KpiCard, QGroupBox {
            background-color: #1e293b;
            border: 1px solid #334155;
            border-radius: 8px;
        }
        QGroupBox {
            font-weight: bold;
            padding-top: 18px;
            margin-top: 6px;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            left: 12px;
            padding: 0 6px;
            color: #94a3b8;
        }
        QLabel#KpiTitle {
            color: #94a3b8;
            font-size: 11px;
            font-weight: bold;
        }
        QLabel#KpiValue {
            color: #f8fafc;
            font-size: 14px;
            font-weight: bold;
        }
        QLabel#SectionHeader {
            color: #94a3b8;
            font-size: 12px;
            font-weight: bold;
        }
        QTabWidget::pane {
            border: 1px solid #334155;
            border-radius: 8px;
            background-color: #0f172a;
            top: -1px;
        }
        QTabBar::tab {
            background-color: #1e293b;
            color: #94a3b8;
            padding: 8px 20px;
            margin-right: 4px;
            border-top-left-radius: 6px;
            border-top-right-radius: 6px;
            font-weight: bold;
        }
        QTabBar::tab:selected {
            background-color: #334155;
            color: #f8fafc;
        }
        QTableWidget, QListWidget {
            background-color: #1e293b;
            alternate-background-color: #172033;
            color: #e2e8f0;
            border: 1px solid #334155;
            border-radius: 6px;
            gridline-color: #293548;
        }
        QHeaderView::section {
            background-color: #0f172a;
            color: #94a3b8;
            font-weight: bold;
            padding: 6px;
            border: none;
            border-bottom: 1px solid #334155;
        }
        QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
            background-color: #0f172a;
            color: #f8fafc;
            border: 1px solid #475569;
            border-radius: 6px;
            padding: 6px 8px;
        }
        QPushButton {
            background-color: #334155;
            color: #f8fafc;
            border: 1px solid #475569;
            border-radius: 6px;
            padding: 8px 14px;
            font-weight: bold;
        }
        QPushButton:hover { background-color: #475569; }
        QPushButton:disabled { color: #64748b; background-color: #1e293b; }
    """


def create_path_a_window(
    *,
    initial_snapshot: PathADashboardSnapshot | None = None,
    on_kill_switch: Callable[[], None] | None = None,
    controller: object | None = None,
    theme: str = "dark",
    discord_backend: object | None = None,
    discord_transport: object | None = None,
    confirm_arm_live_fn: Callable[[str], bool] | None = None,
) -> object:
    """Instantiate the polished PySide6 Path A (`E1c_All24`) Bot 2 window."""
    from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QTimer, QUrl
    from PySide6.QtGui import (
        QCloseEvent,
        QColor,
        QDesktopServices,
        QFont,
        QIcon,
        QPainter,
        QPen,
        QPixmap,
    )
    from PySide6.QtWidgets import (
        QAbstractItemView,
        QApplication,
        QCheckBox,
        QComboBox,
        QDoubleSpinBox,
        QFormLayout,
        QFrame,
        QGroupBox,
        QHBoxLayout,
        QHeaderView,
        QLabel,
        QLineEdit,
        QListWidget,
        QMainWindow,
        QMenu,
        QMessageBox,
        QPushButton,
        QScrollArea,
        QSpinBox,
        QSystemTrayIcon,
        QTableWidget,
        QTableWidgetItem,
        QTabWidget,
        QVBoxLayout,
        QWidget,
    )

    from trading_bot.intraday_bot.discord_alerts import (
        create_bot2_discord_notifier_from_credential_store,
        delete_bot2_discord_webhook,
        read_bot2_discord_webhook,
        write_bot2_discord_webhook,
    )
    from trading_bot.intraday_bot.gui_preferences import (
        Bot2Preferences,
        install_bot2_startup_shortcut,
        is_bot2_startup_installed,
        remove_bot2_startup_shortcut,
        save_bot2_preferences,
    )

    class _NoHoverWheelFilter(QObject):
        """Prevent unfocused dropdowns/spinboxes from mutating on scroll wheel."""

        def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
            if event.type() == QEvent.Type.Wheel and isinstance(
                obj, (QComboBox, QSpinBox, QDoubleSpinBox)
            ):
                if not obj.hasFocus():
                    event.ignore()
                    return True
            return super().eventFilter(obj, event)

    class PathAPerformanceChart(QWidget):
        """Dual-line QPainter chart comparing Bot 2 Path A vs. SPY Buy & Hold."""

        def __init__(self, parent: QWidget | None = None) -> None:
            super().__init__(parent)
            self.setMinimumHeight(260)
            self._points: tuple[PathAEquityPoint, ...] = ()
            self._theme = "dark"

        def set_theme(self, theme_name: str) -> None:
            self._theme = theme_name
            self.update()

        def set_points(self, points: tuple[PathAEquityPoint, ...]) -> None:
            self._points = points
            self.update()

        def paintEvent(self, event: object) -> None:  # noqa: N802
            del event
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = self.rect()
            is_dark = self._theme != "light"
            bg = QColor("#1e293b" if is_dark else "#ffffff")
            border = QColor("#334155" if is_dark else "#cbd5e1")
            grid_col = QColor("#334155" if is_dark else "#e2e8f0")
            text_col = QColor("#94a3b8" if is_dark else "#475569")
            bot_col = QColor("#10b981")
            spy_col = QColor("#38bdf8" if is_dark else "#2563eb")

            painter.fillRect(rect, bg)
            painter.setPen(QPen(border, 1))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))

            if len(self._points) < 2:
                painter.setPen(text_col)
                msg = (
                    "Waiting for 2+ daily sessions to plot "
                    "Bot 2 Path A vs. SPY Buy & Hold."
                )
                if len(self._points) == 1:
                    pt = self._points[0]
                    msg = (
                        f"Session 1 recorded ({pt.session_date.isoformat()} | "
                        f"Bot 2 ${pt.bot2_equity_usd:,.2f}). "
                        "Chart will appear after Session 2."
                    )
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, msg)
                painter.end()
                return

            base_bot = float(self._points[0].bot2_equity_usd)
            if base_bot <= 0:
                painter.end()
                return
            bot_rets = [
                ((float(p.bot2_equity_usd) / base_bot) - 1.0) * 100.0
                for p in self._points
            ]
            spy_first = next(
                (float(p.spy_price) for p in self._points if p.spy_price is not None),
                None,
            )
            spy_rets: list[float | None] = []
            for p in self._points:
                if spy_first and spy_first > 0 and p.spy_price is not None:
                    spy_rets.append(((float(p.spy_price) / spy_first) - 1.0) * 100.0)
                else:
                    spy_rets.append(None)

            all_vals = list(bot_rets) + [v for v in spy_rets if v is not None]
            lo = min(min(all_vals), 0.0)
            hi = max(max(all_vals), 0.0)
            span = max(hi - lo, 1.0)
            lo -= span * 0.12
            hi += span * 0.12
            span = hi - lo

            left, right, top, bottom = 58, 20, 34, 30
            plot_w = max(10, rect.width() - left - right)
            plot_h = max(10, rect.height() - top - bottom)

            # Legend
            painter.setPen(QPen(bot_col, 2.5))
            painter.drawLine(left, 16, left + 18, 16)
            painter.setPen(text_col)
            painter.drawText(left + 24, 20, "Bot 2 Path A (%)")
            painter.setPen(QPen(spy_col, 2.0))
            painter.drawLine(left + 150, 16, left + 168, 16)
            painter.setPen(text_col)
            painter.drawText(left + 174, 20, "SPY Buy & Hold (%)")

            # Horizontal grid & Y labels
            for step in range(5):
                frac = step / 4.0
                y = top + plot_h * (1.0 - frac)
                val = lo + span * frac
                painter.setPen(QPen(grid_col, 1))
                painter.drawLine(int(left), int(y), int(left + plot_w), int(y))
                painter.setPen(text_col)
                painter.drawText(4, int(y + 4), f"{val:+.1f}%")

            n = len(self._points)

            def _to_xy(idx: int, pct: float) -> QPointF:
                x = left + (plot_w * idx / max(1, n - 1))
                y = top + plot_h * (1.0 - (pct - lo) / span)
                return QPointF(x, y)

            # SPY line
            painter.setPen(QPen(spy_col, 2.0))
            prev_spy: QPointF | None = None
            for i, val in enumerate(spy_rets):
                if val is None:
                    prev_spy = None
                    continue
                cur_pt = _to_xy(i, val)
                if prev_spy is not None:
                    painter.drawLine(prev_spy, cur_pt)
                prev_spy = cur_pt

            # Bot 2 line
            painter.setPen(QPen(bot_col, 2.5))
            prev_bot: QPointF | None = None
            for i, val in enumerate(bot_rets):
                cur_pt = _to_xy(i, val)
                if prev_bot is not None:
                    painter.drawLine(prev_bot, cur_pt)
                prev_bot = cur_pt

            # X-axis start/end dates
            painter.setPen(text_col)
            painter.drawText(
                left, rect.height() - 8, self._points[0].session_date.isoformat()
            )
            end_lbl = self._points[-1].session_date.isoformat()
            painter.drawText(left + plot_w - 72, rect.height() - 8, end_lbl)
            painter.end()

    def _build_bot2_icon() -> QIcon:
        """Render a crisp B2 badge icon for the taskbar & Windows system tray."""
        pix = QPixmap(64, 64)
        pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#0f766e"))
        painter.setPen(QPen(QColor("#34d399"), 3))
        painter.drawRoundedRect(3, 3, 58, 58, 12, 12)
        font = QFont("Segoe UI", 26, QFont.Weight.Bold)
        painter.setFont(font)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "B2")
        painter.end()
        return QIcon(pix)

    class PathABot2Window(QMainWindow):
        """Standalone desktop console for Bot 2 Path A (`E1c_All24` on Robinhood)."""

        def __init__(self) -> None:
            super().__init__()
            self._on_kill_switch = on_kill_switch
            self._controller = controller
            self._discord_backend = discord_backend
            self._discord_transport = discord_transport
            self._theme = theme if theme in ("dark", "light") else "dark"
            self._kill_switch_latched = False
            self._busy = False
            self._pending_snapshot: PathADashboardSnapshot | None = None
            self._pending_error: str | None = None
            self._pending_rh_status: tuple[bool, str] | None = None
            self._pending_tray_toast: tuple[str, str, bool] | None = None
            self._tick_count = 0
            self._last_auto_refresh_utc: datetime | None = None
            self._force_quit = False
            self._minimized_to_tray_notified = False
            self.tray_icon: QSystemTrayIcon | None = None
            self._tray_loop_action: object | None = None
            self._app_icon = _build_bot2_icon()
            self.setWindowIcon(self._app_icon)
            self.setWindowTitle(f"{APP_DISPLAY_NAME} — Path A ({PATH_A_STRATEGY_ID})")
            self.resize(1060, 760)
            self.setStyleSheet(build_path_a_stylesheet(self._theme))

            central = QWidget(self)
            root = QVBoxLayout(central)
            root.setContentsMargins(14, 14, 14, 14)
            root.setSpacing(10)

            self.mode_banner = QLabel(
                "MODE: READ_ONLY_SHADOW (DISARMED — ROBINHOOD PATH A)", self
            )
            self.mode_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.mode_banner.setStyleSheet(
                "background-color: #1d4ed8; color: white; font-weight: bold; "
                "font-size: 13px; padding: 10px; border-radius: 8px;"
            )
            root.addWidget(self.mode_banner)

            # KPI Summary Cards
            kpi_row = QHBoxLayout()
            kpi_row.setSpacing(10)

            def _make_card(title: str, initial_val: str) -> tuple[QFrame, QLabel]:
                card = QFrame(self)
                card.setObjectName("KpiCard")
                box = QVBoxLayout(card)
                box.setContentsMargins(12, 8, 12, 8)
                box.setSpacing(2)
                lbl_t = QLabel(title, card)
                lbl_t.setObjectName("KpiTitle")
                lbl_v = QLabel(initial_val, card)
                lbl_v.setObjectName("KpiValue")
                box.addWidget(lbl_t)
                box.addWidget(lbl_v)
                return card, lbl_v

            budget_card, self.budget_label = _make_card(
                "ALLOCATED BUDGET", "Budget: $0.00 (50% of Equity)"
            )
            slots_card, self.slots_label = _make_card("OPEN SLOTS", "Slots: 0/4")
            countdown_card, self.countdown_label = _make_card(
                "DAILY SCHEDULE", "Next Decision: --"
            )
            conn_card, self.connections_label = _make_card(
                "CONNECTIONS", "RH: OFF | Discord: OFF"
            )
            kpi_row.addWidget(budget_card, stretch=3)
            kpi_row.addWidget(slots_card, stretch=1)
            kpi_row.addWidget(countdown_card, stretch=3)
            kpi_row.addWidget(conn_card, stretch=2)
            root.addLayout(kpi_row)

            # Main Tabbed Workspace: Dashboard + Settings
            self.tabs = QTabWidget(self)
            root.addWidget(self.tabs, stretch=1)

            # --- Tab 1: Dashboard ---
            dash_tab = QWidget(self.tabs)
            dash_layout = QVBoxLayout(dash_tab)
            dash_layout.setContentsMargins(12, 12, 12, 12)
            dash_layout.setSpacing(10)

            action_row = QHBoxLayout()
            action_row.setSpacing(8)
            self.start_stop_button = QPushButton("Start Daily Loop", dash_tab)
            self.start_stop_button.setStyleSheet(
                "background-color: #15803d; color: white; border: none; "
                "font-weight: bold; padding: 9px 16px; border-radius: 6px;"
            )
            self.start_stop_button.clicked.connect(self._handle_start_stop_click)

            self.refresh_button = QPushButton("Refresh Watchlist Now", dash_tab)
            self.refresh_button.clicked.connect(self._handle_refresh_click)

            self.clear_kill_button = QPushButton("Clear Kill Switch", dash_tab)
            self.clear_kill_button.setEnabled(False)
            self.clear_kill_button.clicked.connect(self._handle_clear_kill_click)

            self.arm_live_button = QPushButton("Arm Live Trading", dash_tab)
            self.arm_live_button.setEnabled(
                bool(
                    self._controller is not None
                    and getattr(self._controller, "can_arm_live", False)
                )
            )
            self.arm_live_button.setStyleSheet(
                "background-color: #0f766e; color: white; border: none; "
                "font-weight: bold; padding: 9px 14px; border-radius: 6px;"
            )
            self.arm_live_button.clicked.connect(self._handle_arm_live_click)

            action_row.addWidget(self.start_stop_button, stretch=2)
            action_row.addWidget(self.refresh_button, stretch=2)
            action_row.addWidget(self.arm_live_button, stretch=2)
            action_row.addWidget(self.clear_kill_button, stretch=1)
            dash_layout.addLayout(action_row)

            tables_row = QHBoxLayout()
            tables_row.setSpacing(10)

            left_col = QVBoxLayout()
            pos_hdr = QLabel("BOT 2 OPEN LOTS (ISOLATED LEDGER)", dash_tab)
            pos_hdr.setObjectName("SectionHeader")
            left_col.addWidget(pos_hdr)
            self.positions_table = QTableWidget(0, 6, dash_tab)
            self.positions_table.setHorizontalHeaderLabels(
                [
                    "Symbol",
                    "Bot 2 Shares",
                    "Entry Price",
                    "Current Price",
                    "Entry Date",
                    "Days Held",
                ]
            )
            self.positions_table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.Stretch
            )
            self.positions_table.verticalHeader().setVisible(False)
            self.positions_table.setAlternatingRowColors(True)
            self.positions_table.setEditTriggers(
                QAbstractItemView.EditTrigger.NoEditTriggers
            )
            left_col.addWidget(self.positions_table)

            right_col = QVBoxLayout()
            self.watchlist_header_label = QLabel(
                "24-ETF WATCHLIST (LOWEST IBS | BUY <= 0.20)", dash_tab
            )
            self.watchlist_header_label.setObjectName("SectionHeader")
            right_col.addWidget(self.watchlist_header_label)
            self.watchlist_table = QTableWidget(0, 3, dash_tab)
            self.watchlist_table.setHorizontalHeaderLabels(["ETF", "IBS", "Signal"])
            self.watchlist_table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.Stretch
            )
            self.watchlist_table.verticalHeader().setVisible(False)
            self.watchlist_table.setAlternatingRowColors(True)
            self.watchlist_table.setEditTriggers(
                QAbstractItemView.EditTrigger.NoEditTriggers
            )
            right_col.addWidget(self.watchlist_table)

            tables_row.addLayout(left_col, stretch=3)
            tables_row.addLayout(right_col, stretch=2)
            dash_layout.addLayout(tables_row, stretch=3)

            log_hdr = QLabel("ACTIVITY & ALERTS LOG", dash_tab)
            log_hdr.setObjectName("SectionHeader")
            dash_layout.addWidget(log_hdr)
            self.alerts_list = QListWidget(dash_tab)
            dash_layout.addWidget(self.alerts_list, stretch=1)

            self.tabs.addTab(dash_tab, "Dashboard")

            # --- Tab 2: Performance (Bot 2 vs. SPY Buy & Hold) ---
            perf_tab = QWidget(self.tabs)
            perf_layout = QVBoxLayout(perf_tab)
            perf_layout.setContentsMargins(12, 12, 12, 12)
            perf_layout.setSpacing(10)

            perf_kpi_row = QHBoxLayout()
            perf_kpi_row.setSpacing(10)
            c_bot, self.perf_bot_ret_label = _make_card("BOT 2 RETURN", "--")
            c_spy, self.perf_spy_ret_label = _make_card("SPY BUY & HOLD", "--")
            c_alpha, self.perf_alpha_label = _make_card("ALPHA (BOT 2 - SPY)", "--")
            c_stats, self.perf_stats_label = _make_card(
                "REALIZED PNL | WIN RATE", "$0.00 | --"
            )
            c_slip, self.perf_slippage_label = _make_card(
                "EXECUTION SLIPPAGE", "-- (0 fills)"
            )
            perf_kpi_row.addWidget(c_bot, stretch=1)
            perf_kpi_row.addWidget(c_spy, stretch=1)
            perf_kpi_row.addWidget(c_alpha, stretch=1)
            perf_kpi_row.addWidget(c_stats, stretch=2)
            perf_kpi_row.addWidget(c_slip, stretch=2)
            perf_layout.addLayout(perf_kpi_row)

            chart_hdr = QLabel(
                "CUMULATIVE PERFORMANCE — BOT 2 PATH A VS. SPY BUY & HOLD", perf_tab
            )
            chart_hdr.setObjectName("SectionHeader")
            perf_layout.addWidget(chart_hdr)
            self.performance_chart = PathAPerformanceChart(perf_tab)
            self.performance_chart.set_theme(self._theme)
            perf_layout.addWidget(self.performance_chart, stretch=1)

            self.tabs.addTab(perf_tab, "Performance")

            # --- Tab 3: History (Closed Trades & Daily Cycles) ---
            hist_tab = QWidget(self.tabs)
            hist_layout = QVBoxLayout(hist_tab)
            hist_layout.setContentsMargins(12, 12, 12, 12)
            hist_layout.setSpacing(10)

            closed_hdr = QLabel("CLOSED BOT 2 TRADES", hist_tab)
            closed_hdr.setObjectName("SectionHeader")
            hist_layout.addWidget(closed_hdr)
            self.closed_trades_table = QTableWidget(0, 9, hist_tab)
            self.closed_trades_table.setHorizontalHeaderLabels(
                [
                    "Symbol",
                    "Shares",
                    "Entry Date",
                    "Entry $",
                    "Exit Date",
                    "Exit $",
                    "Days",
                    "Reason",
                    "Realized PnL",
                ]
            )
            self.closed_trades_table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.Stretch
            )
            self.closed_trades_table.verticalHeader().setVisible(False)
            self.closed_trades_table.setAlternatingRowColors(True)
            self.closed_trades_table.setEditTriggers(
                QAbstractItemView.EditTrigger.NoEditTriggers
            )
            hist_layout.addWidget(self.closed_trades_table, stretch=1)

            runs_hdr = QLabel("DAILY CYCLE HISTORY", hist_tab)
            runs_hdr.setObjectName("SectionHeader")
            hist_layout.addWidget(runs_hdr)
            self.daily_runs_table = QTableWidget(0, 9, hist_tab)
            self.daily_runs_table.setHorizontalHeaderLabels(
                [
                    "Session Date",
                    "Executed (ET)",
                    "Mode",
                    "Exits",
                    "Entries",
                    "Day PnL",
                    "Bot 2 Equity",
                    "SPY Price",
                    "Notes",
                ]
            )
            self.daily_runs_table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.Stretch
            )
            self.daily_runs_table.verticalHeader().setVisible(False)
            self.daily_runs_table.setAlternatingRowColors(True)
            self.daily_runs_table.setEditTriggers(
                QAbstractItemView.EditTrigger.NoEditTriggers
            )
            hist_layout.addWidget(self.daily_runs_table, stretch=1)

            self.tabs.addTab(hist_tab, "History")

            # --- Tab 4: Settings (Scrollable, hover-wheel protected like Bot 1) ---
            settings_scroll = QScrollArea(self.tabs)
            settings_scroll.setWidgetResizable(True)
            settings_scroll.setFrameShape(QFrame.Shape.NoFrame)
            settings_tab = QWidget(settings_scroll)
            settings_layout = QVBoxLayout(settings_tab)
            settings_layout.setContentsMargins(16, 16, 16, 16)
            settings_layout.setSpacing(14)

            # Group 1: Discord Alerts
            discord_group = QGroupBox(
                "Discord Alerts ([BOT 2 INTRADAY] — Windows Credential Manager)",
                settings_tab,
            )
            discord_box = QVBoxLayout(discord_group)
            discord_box.setSpacing(8)
            self.discord_status_label = QLabel("Status: Checking...", discord_group)
            discord_box.addWidget(self.discord_status_label)

            self.discord_webhook_input = QLineEdit(discord_group)
            self.discord_webhook_input.setEchoMode(QLineEdit.EchoMode.Password)
            self.discord_webhook_input.setPlaceholderText(
                "Paste https://discord.com/api/webhooks/... "
                "(stored in Windows Credential Manager)"
            )
            discord_box.addWidget(self.discord_webhook_input)

            disc_btns = QHBoxLayout()
            self.save_discord_button = QPushButton("Save Webhook", discord_group)
            self.save_discord_button.setStyleSheet(
                "background-color: #2563eb; color: white; border: none; "
                "font-weight: bold; padding: 8px 14px; border-radius: 6px;"
            )
            self.save_discord_button.clicked.connect(self._handle_save_discord)

            self.test_discord_button = QPushButton("Send Test Alert", discord_group)
            self.test_discord_button.clicked.connect(self._handle_test_discord)

            self.clear_discord_button = QPushButton("Clear Webhook", discord_group)
            self.clear_discord_button.clicked.connect(self._handle_clear_discord)

            disc_btns.addWidget(self.save_discord_button)
            disc_btns.addWidget(self.test_discord_button)
            disc_btns.addWidget(self.clear_discord_button)
            discord_box.addLayout(disc_btns)
            settings_layout.addWidget(discord_group)

            # Group 2: Capital & Allocation
            cap_group = QGroupBox("Capital && Allocation (Path A)", settings_tab)
            cap_form = QFormLayout(cap_group)
            cap_form.setSpacing(8)

            self.allocation_spin = QDoubleSpinBox(cap_group)
            self.allocation_spin.setRange(1.0, 100.0)
            self.allocation_spin.setDecimals(1)
            self.allocation_spin.setSuffix(" %")
            self.allocation_spin.setValue(50.0)

            self.hard_cap_input = QLineEdit(cap_group)
            self.hard_cap_input.setPlaceholderText("Optional USD cap (blank = none)")

            self.whole_shares_checkbox = QCheckBox(
                "Whole shares only (disable fractional shares)", cap_group
            )
            self.whole_shares_checkbox.setChecked(False)

            self.refresh_interval_spin = QSpinBox(cap_group)
            self.refresh_interval_spin.setRange(0, 3600)
            self.refresh_interval_spin.setSingleStep(30)
            self.refresh_interval_spin.setSuffix(" s")
            self.refresh_interval_spin.setSpecialValueText(
                "0 s (Manual / Scheduled Only)"
            )
            self.refresh_interval_spin.setToolTip(
                "Auto-refreshes 24-ETF watchlist, account equity, and open-lot "
                "current prices every N seconds (0 = manual only)."
            )
            self.refresh_interval_spin.setValue(0)

            self.shadow_equity_spin = QDoubleSpinBox(cap_group)
            self.shadow_equity_spin.setRange(100.0, 10_000_000.0)
            self.shadow_equity_spin.setDecimals(2)
            self.shadow_equity_spin.setPrefix("$ ")
            self.shadow_equity_spin.setValue(10000.0)

            self.save_settings_button = QPushButton(
                "Save && Apply Capital Settings", cap_group
            )
            self.save_settings_button.setStyleSheet(
                "background-color: #15803d; color: white; border: none; "
                "font-weight: bold; padding: 8px 14px; border-radius: 6px;"
            )
            self.save_settings_button.clicked.connect(self._handle_save_settings)
            self.settings_feedback_label = QLabel("", cap_group)

            cap_form.addRow("Account Allocation %:", self.allocation_spin)
            cap_form.addRow("Hard Capital Cap (USD):", self.hard_cap_input)
            cap_form.addRow("Order Sizing:", self.whole_shares_checkbox)
            cap_form.addRow("Watchlist Auto-Refresh (s):", self.refresh_interval_spin)
            cap_form.addRow(
                "Shadow Fallback Equity (Offline Only):", self.shadow_equity_spin
            )
            cap_form.addRow("", self.save_settings_button)
            cap_form.addRow("", self.settings_feedback_label)
            settings_layout.addWidget(cap_group)

            # Group 3: Appearance & Connections
            conn_group = QGroupBox("Appearance && Robinhood MCP", settings_tab)
            conn_form = QFormLayout(conn_group)
            conn_form.setSpacing(8)

            self.theme_combo = QComboBox(conn_group)
            self.theme_combo.addItems(["Dark", "Light"])
            self.theme_combo.setCurrentText(
                "Dark" if self._theme == "dark" else "Light"
            )
            self.theme_combo.currentTextChanged.connect(self._handle_theme_change)

            rh_row = QHBoxLayout()
            self.rh_status_label = QLabel("Robinhood MCP: --", conn_group)
            self.test_rh_button = QPushButton("Test Robinhood Read-Only", conn_group)
            self.test_rh_button.clicked.connect(self._handle_test_robinhood)
            self.reconnect_rh_button = QPushButton(
                "Reconnect Robinhood OAuth", conn_group
            )
            self.reconnect_rh_button.clicked.connect(self._handle_reconnect_robinhood)
            rh_row.addWidget(self.rh_status_label, stretch=1)
            rh_row.addWidget(self.test_rh_button)
            rh_row.addWidget(self.reconnect_rh_button)

            self.isolation_note = QLabel(
                "Bot 2 runs in an isolated process & SQLite ledger. "
                "Bot 1 (Portfolio Manager) is never modified.",
                conn_group,
            )
            conn_form.addRow("Theme:", self.theme_combo)
            conn_form.addRow("Robinhood:", rh_row)
            conn_form.addRow("Isolation:", self.isolation_note)
            settings_layout.addWidget(conn_group)

            # Group 4: Windows Startup & Data Folder (matching Bot 1)
            sys_group = QGroupBox("Windows Startup && Data Folder", settings_tab)
            sys_box = QVBoxLayout(sys_group)
            sys_box.setSpacing(8)
            self.startup_checkbox = QCheckBox(
                "Launch at Windows login (Read-Only / Shadow — never auto-arms)",
                sys_group,
            )
            try:
                startup_on = is_bot2_startup_installed()
            except Exception:
                startup_on = False
            self.startup_checkbox.setChecked(startup_on)
            self.startup_checkbox.toggled.connect(self._handle_startup_toggle)
            self.startup_status_label = QLabel(
                "Status: Enabled (starts safely disarmed at login)."
                if startup_on
                else "Status: Disabled.",
                sys_group,
            )
            sys_btn_row = QHBoxLayout()
            self.open_data_folder_button = QPushButton(
                "Open Bot 2 Data Folder", sys_group
            )
            self.open_data_folder_button.clicked.connect(self._handle_open_data_folder)
            sys_btn_row.addWidget(self.open_data_folder_button)
            sys_btn_row.addStretch(1)
            sys_box.addWidget(self.startup_checkbox)
            sys_box.addWidget(self.startup_status_label)
            sys_box.addLayout(sys_btn_row)
            settings_layout.addWidget(sys_group)

            settings_layout.addStretch(1)
            settings_scroll.setWidget(settings_tab)
            self.tabs.addTab(settings_scroll, "Settings")

            # Persistent Kill Switch Footer
            self.kill_switch_button = QPushButton(
                "BOT 2 KILL SWITCH && FLATTEN BOT 2 LOTS ONLY", self
            )
            self.kill_switch_button.setStyleSheet(
                "background-color: #b91c1c; color: white; border: none; "
                "font-weight: bold; font-size: 13px; padding: 11px; border-radius: 8px;"
            )
            self.kill_switch_button.clicked.connect(self._handle_kill_switch_click)
            root.addWidget(self.kill_switch_button)

            self.setCentralWidget(central)

            self._no_hover_wheel_filter = _NoHoverWheelFilter(self)
            self._disable_hover_wheel()

            self._sync_settings_from_controller()
            self._refresh_discord_status()
            self._init_system_tray()

            self._timer = QTimer(self)
            self._timer.setInterval(1000)
            self._timer.timeout.connect(self._on_tick)

            if initial_snapshot is not None:
                self.apply_snapshot(initial_snapshot)
            elif self._controller is not None:
                snap = self._controller.build_snapshot(datetime.now(UTC))  # type: ignore[attr-defined]
                self.apply_snapshot(snap)
                self._timer.start()

        def _init_system_tray(self) -> None:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                return
            tray = QSystemTrayIcon(self._app_icon, self)
            tray.setToolTip("Bot 2 — Path A (READ_ONLY_SHADOW)")
            menu = QMenu(self)
            open_act = menu.addAction("Open Bot 2 Dashboard")
            open_act.triggered.connect(self._restore_from_tray)
            loop_act = menu.addAction("Start Daily Loop")
            loop_act.triggered.connect(self._handle_start_stop_click)
            self._tray_loop_action = loop_act
            refresh_act = menu.addAction("Refresh Watchlist Now")
            refresh_act.triggered.connect(self._handle_refresh_click)
            menu.addSeparator()
            exit_act = menu.addAction("Exit Bot 2")
            exit_act.triggered.connect(self._exit_from_tray)
            tray.setContextMenu(menu)
            tray.activated.connect(self._handle_tray_activated)
            tray.show()
            self.tray_icon = tray

        def _handle_tray_activated(self, reason: object) -> None:
            if reason in (
                QSystemTrayIcon.ActivationReason.Trigger,
                QSystemTrayIcon.ActivationReason.DoubleClick,
            ):
                self._restore_from_tray()

        def _restore_from_tray(self) -> None:
            self.showNormal()
            self.raise_()
            self.activateWindow()

        def _exit_from_tray(self) -> None:
            self._force_quit = True
            if self.tray_icon is not None:
                self.tray_icon.hide()
            self.close()
            app = QApplication.instance()
            if app is not None:
                app.quit()

        def _notify_tray(
            self, title: str, message: str, *, critical: bool = False
        ) -> None:
            if self.tray_icon is None or not self.tray_icon.isVisible():
                return
            icon = (
                QSystemTrayIcon.MessageIcon.Critical
                if critical
                else QSystemTrayIcon.MessageIcon.Information
            )
            self.tray_icon.showMessage(title, message, icon, 5000)

        def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
            loop_on = bool(
                self._controller is not None
                and getattr(self._controller, "loop_running", False)
            )
            if (
                not self._force_quit
                and loop_on
                and self.tray_icon is not None
                and self.tray_icon.isVisible()
            ):
                event.ignore()
                self.hide()
                if not self._minimized_to_tray_notified:
                    self._minimized_to_tray_notified = True
                    self._notify_tray(
                        "Bot 2 Running in Tray",
                        "Daily loop is active in the background. Double-click the "
                        "B2 tray icon to reopen, or right-click to Exit Bot 2.",
                    )
                return
            if self.tray_icon is not None:
                self.tray_icon.hide()
            super().closeEvent(event)

        def _data_root(self) -> Path:
            if self._controller is not None and hasattr(self._controller, "data_root"):
                return Path(self._controller.data_root)  # type: ignore[attr-defined]
            return DEFAULT_BOT2_DATA_ROOT

        def _disable_hover_wheel(self) -> None:
            """Disable hover-only wheel mutation on all dropdowns & spinboxes."""
            for widget_cls in (QComboBox, QSpinBox, QDoubleSpinBox):
                for widget in self.findChildren(widget_cls):
                    widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                    widget.installEventFilter(self._no_hover_wheel_filter)

        def _sync_settings_from_controller(self) -> None:
            if self._controller is None:
                return
            cfg = getattr(self._controller, "config", None)
            if cfg is not None:
                self.allocation_spin.setValue(
                    float(cfg.account_allocation_fraction * Decimal("100"))
                )
                if cfg.hard_capital_cap_usd is not None:
                    self.hard_cap_input.setText(f"{cfg.hard_capital_cap_usd:.2f}")
                self.whole_shares_checkbox.setChecked(not cfg.allow_fractional_shares)
            refresh_s = getattr(self._controller, "watchlist_refresh_seconds", 0)
            self.refresh_interval_spin.setValue(int(refresh_s))
            shadow_eq = getattr(self._controller, "shadow_equity", None)
            if shadow_eq is not None:
                self.shadow_equity_spin.setValue(float(shadow_eq))
            rh_lbl = getattr(self._controller, "robinhood_status_label", "OFF")
            self.rh_status_label.setText(f"Mode: {rh_lbl}")
            self._update_connections_card()

        def _update_connections_card(self) -> None:
            rh_lbl = (
                getattr(self._controller, "robinhood_status_label", "OFF")
                if self._controller is not None
                else "OFF"
            )
            disc_on = (
                bool(getattr(self._controller, "discord_enabled", False))
                if self._controller is not None
                else (
                    read_bot2_discord_webhook(backend=self._discord_backend) is not None
                )  # type: ignore[arg-type]
            )
            self.connections_label.setText(
                f"RH: {rh_lbl} | Discord: {'ON' if disc_on else 'OFF'}"
            )

        def _refresh_discord_status(self) -> None:
            try:
                configured = (
                    read_bot2_discord_webhook(backend=self._discord_backend) is not None  # type: ignore[arg-type]
                )
            except Exception:
                configured = False
            if configured:
                self.discord_status_label.setText(
                    "Status: Configured in Windows Credential Manager"
                )
                self.discord_status_label.setStyleSheet(
                    "color: #10b981; font-weight: bold;"
                )
            else:
                self.discord_status_label.setText("Status: Not configured")
                self.discord_status_label.setStyleSheet(
                    "color: #f59e0b; font-weight: bold;"
                )
            self._update_connections_card()

        def _handle_save_discord(self) -> None:
            raw = self.discord_webhook_input.text().strip()
            try:
                write_bot2_discord_webhook(raw, backend=self._discord_backend)  # type: ignore[arg-type]
            except Exception as exc:
                self.discord_status_label.setText(f"Save failed: {exc}")
                self.discord_status_label.setStyleSheet(
                    "color: #ef4444; font-weight: bold;"
                )
                return
            self.discord_webhook_input.clear()
            notifier = create_bot2_discord_notifier_from_credential_store(
                backend=self._discord_backend,  # type: ignore[arg-type]
                transport=self._discord_transport,  # type: ignore[arg-type]
            )
            if self._controller is not None and hasattr(
                self._controller, "reload_discord_notifier"
            ):
                self._controller.reload_discord_notifier(notifier, enabled=True)  # type: ignore[attr-defined]
            self._refresh_discord_status()

        def _handle_test_discord(self) -> None:
            notifier = create_bot2_discord_notifier_from_credential_store(
                backend=self._discord_backend,  # type: ignore[arg-type]
                transport=self._discord_transport,  # type: ignore[arg-type]
            )
            ok = notifier.emit(
                event_type="TEST_ALERT",
                severity="INFO",
                summary="Bot 2 Path A desktop Settings test alert succeeded.",
                details={"source": "desktop_settings"},
            )
            if ok:
                self.discord_status_label.setText(
                    "Test alert delivered ([BOT 2 INTRADAY])!"
                )
                self.discord_status_label.setStyleSheet(
                    "color: #10b981; font-weight: bold;"
                )
            else:
                self.discord_status_label.setText(
                    "Test alert failed (check webhook URL / network)."
                )
                self.discord_status_label.setStyleSheet(
                    "color: #ef4444; font-weight: bold;"
                )

        def _handle_clear_discord(self) -> None:
            try:
                delete_bot2_discord_webhook(backend=self._discord_backend)  # type: ignore[arg-type]
            except Exception as exc:
                self.discord_status_label.setText(f"Clear failed: {exc}")
                return
            if self._controller is not None and hasattr(
                self._controller, "reload_discord_notifier"
            ):
                self._controller.reload_discord_notifier(None, enabled=False)  # type: ignore[attr-defined]
            self._refresh_discord_status()

        def _handle_save_settings(self) -> None:
            alloc = Decimal(f"{self.allocation_spin.value():.1f}")
            shadow_eq = Decimal(f"{self.shadow_equity_spin.value():.2f}")
            allow_frac = not self.whole_shares_checkbox.isChecked()
            refresh_s = int(self.refresh_interval_spin.value())
            cap_text = self.hard_cap_input.text().strip()
            hard_cap: Decimal | None = None
            if cap_text:
                try:
                    hard_cap = Decimal(cap_text)
                except Exception:
                    self.settings_feedback_label.setText("Invalid hard cap number.")
                    self.settings_feedback_label.setStyleSheet("color: #ef4444;")
                    return
            try:
                prefs = Bot2Preferences(
                    theme=self._theme,
                    allocation_pct=alloc,
                    hard_cap_usd=hard_cap,
                    shadow_equity_usd=shadow_eq,
                    allow_fractional_shares=allow_frac,
                    watchlist_refresh_seconds=refresh_s,
                )
                save_bot2_preferences(prefs, self._data_root())
            except Exception as exc:
                self.settings_feedback_label.setText(f"Error: {exc}")
                self.settings_feedback_label.setStyleSheet("color: #ef4444;")
                return
            if self._controller is not None and hasattr(
                self._controller, "update_capital_settings"
            ):
                self._controller.update_capital_settings(  # type: ignore[attr-defined]
                    allocation_pct=alloc,
                    hard_cap_usd=hard_cap,
                    shadow_equity_usd=shadow_eq,
                    allow_fractional_shares=allow_frac,
                    watchlist_refresh_seconds=refresh_s,
                )
                self._last_auto_refresh_utc = None
                self.apply_snapshot(
                    self._controller.build_snapshot(datetime.now(UTC))  # type: ignore[attr-defined]
                )
            self.settings_feedback_label.setText("Saved & applied.")
            self.settings_feedback_label.setStyleSheet(
                "color: #10b981; font-weight: bold;"
            )

        def _handle_theme_change(self, label: str) -> None:
            new_theme = "dark" if label.lower() == "dark" else "light"
            if new_theme == self._theme:
                return
            self._theme = new_theme
            self.setStyleSheet(build_path_a_stylesheet(self._theme))
            self.performance_chart.set_theme(self._theme)
            try:
                alloc = Decimal(f"{self.allocation_spin.value():.1f}")
                shadow_eq = Decimal(f"{self.shadow_equity_spin.value():.2f}")
                cap_text = self.hard_cap_input.text().strip()
                hard_cap = Decimal(cap_text) if cap_text else None
                save_bot2_preferences(
                    Bot2Preferences(
                        theme=self._theme,
                        allocation_pct=alloc,
                        hard_cap_usd=hard_cap,
                        shadow_equity_usd=shadow_eq,
                        allow_fractional_shares=not (
                            self.whole_shares_checkbox.isChecked()
                        ),
                        watchlist_refresh_seconds=int(
                            self.refresh_interval_spin.value()
                        ),
                    ),
                    self._data_root(),
                )
            except Exception:
                pass

        def _handle_test_robinhood(self) -> None:
            if self._controller is None or not hasattr(
                self._controller, "test_robinhood_connection"
            ):
                self.rh_status_label.setText("No controller attached")
                return
            self.test_rh_button.setEnabled(False)
            self.reconnect_rh_button.setEnabled(False)
            self.rh_status_label.setText("Testing Robinhood MCP...")
            ctrl = self._controller

            def _probe() -> None:
                self._pending_rh_status = ctrl.test_robinhood_connection()  # type: ignore[attr-defined]

            threading.Thread(target=_probe, daemon=True).start()

        def _handle_reconnect_robinhood(self) -> None:
            if self._controller is None or not hasattr(
                self._controller, "reconnect_robinhood_oauth"
            ):
                self.rh_status_label.setText("No controller attached")
                return
            self.test_rh_button.setEnabled(False)
            self.reconnect_rh_button.setEnabled(False)
            self.rh_status_label.setText("Reconnecting Robinhood OAuth...")
            ctrl = self._controller

            def _reconnect() -> None:
                self._pending_rh_status = ctrl.reconnect_robinhood_oauth()  # type: ignore[attr-defined]

            threading.Thread(target=_reconnect, daemon=True).start()

        def _handle_startup_toggle(self, checked: bool) -> None:
            try:
                if checked:
                    install_bot2_startup_shortcut(data_root=self._data_root())
                    self.startup_status_label.setText(
                        "Status: Enabled (starts safely disarmed at login)."
                    )
                else:
                    remove_bot2_startup_shortcut()
                    self.startup_status_label.setText("Status: Disabled.")
            except Exception as exc:
                self.startup_status_label.setText(f"Startup update failed: {exc}")

        def _handle_open_data_folder(self) -> None:
            data_dir = self._data_root()
            data_dir.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(data_dir)))

        def _sync_loop_button(self) -> None:
            running = bool(
                self._controller is not None and self._controller.loop_running  # type: ignore[attr-defined]
            )
            if running:
                self.start_stop_button.setText("Stop Daily Loop")
                self.start_stop_button.setStyleSheet(
                    "background-color: #b45309; color: white; border: none; "
                    "font-weight: bold; padding: 9px 16px; border-radius: 6px;"
                )
                if self._tray_loop_action is not None:
                    self._tray_loop_action.setText("Stop Daily Loop")  # type: ignore[attr-defined]
            else:
                self.start_stop_button.setText("Start Daily Loop")
                self.start_stop_button.setStyleSheet(
                    "background-color: #15803d; color: white; border: none; "
                    "font-weight: bold; padding: 9px 16px; border-radius: 6px;"
                )
                if self._tray_loop_action is not None:
                    self._tray_loop_action.setText("Start Daily Loop")  # type: ignore[attr-defined]

        def _run_in_background(
            self, work: Callable[[], PathADashboardSnapshot]
        ) -> None:
            if self._busy:
                return
            self._busy = True
            self.refresh_button.setEnabled(False)

            def _worker() -> None:
                try:
                    self._pending_snapshot = work()
                except Exception as exc:  # noqa: BLE001
                    self._pending_error = f"Worker error: {exc}"
                finally:
                    self._busy = False

            threading.Thread(target=_worker, daemon=True).start()

        def _sync_arm_button(self) -> None:
            if self._controller is None:
                self.arm_live_button.setEnabled(False)
                return
            is_live = (
                getattr(self._controller, "execution_mode", None)
                is ExecutionMode.LIVE_ARMED
            )
            if is_live:
                self.arm_live_button.setEnabled(True)
                self.arm_live_button.setText("Disarm to Shadow")
                self.arm_live_button.setStyleSheet(
                    "background-color: #1d4ed8; color: white; border: none; "
                    "font-weight: bold; padding: 9px 14px; border-radius: 6px;"
                )
            else:
                self.arm_live_button.setEnabled(
                    bool(getattr(self._controller, "can_arm_live", False))
                )
                self.arm_live_button.setText("Arm Live Trading")
                self.arm_live_button.setStyleSheet(
                    "background-color: #0f766e; color: white; border: none; "
                    "font-weight: bold; padding: 9px 14px; border-radius: 6px;"
                )

        def _handle_arm_live_click(self) -> None:
            if self._controller is None:
                return
            is_live = (
                getattr(self._controller, "execution_mode", None)
                is ExecutionMode.LIVE_ARMED
            )
            if is_live:
                self._controller.disarm_to_shadow_mode()  # type: ignore[attr-defined]
                self._sync_arm_button()
                self.apply_snapshot(
                    self._controller.build_snapshot(datetime.now(UTC))  # type: ignore[attr-defined]
                )
                self._notify_tray(
                    "Bot 2 Disarmed",
                    "Returned to READ_ONLY_SHADOW mode (zero live orders).",
                )
                return

            cfg = getattr(self._controller, "config", None)
            cap_str = (
                f"${cfg.hard_capital_cap_usd:,.2f}"
                if cfg is not None and cfg.hard_capital_cap_usd is not None
                else "No hard cap (sleeve %)"
            )
            max_pos = cfg.max_positions if cfg is not None else 4
            frac_text = (
                "Enabled (>= $1.00)"
                if cfg is None or cfg.allow_fractional_shares
                else "Whole shares only"
            )
            summary = (
                f"Arm Bot 2 Path A for LIVE Robinhood orders?\n\n"
                f"  • Strategy: Path A (24-ETF IBS <= 0.20, max {max_pos} slots)\n"
                f"  • Budget: {self.budget_label.text()}\n"
                f"  • Hard USD Cap: {cap_str}\n"
                f"  • Fractional Shares: {frac_text}\n"
                f"  • Margin Borrowing: $0 (long-only cash sleeve, "
                f"shared Bot 1 reconciliation)\n\n"
                f"Bot 2 starts with an isolated live ledger (0/{max_pos} slots). "
                f"Click Disarm to Shadow or Kill Switch at any time to stop."
            )
            if confirm_arm_live_fn is not None:
                confirmed = bool(confirm_arm_live_fn(summary))
            else:
                reply = QMessageBox.question(
                    self,
                    "Confirm Bot 2 Live Arming",
                    summary,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                confirmed = reply == QMessageBox.StandardButton.Yes
            if not confirmed:
                return
            ok, msg = self._controller.arm_live_mode(  # type: ignore[attr-defined]
                confirmation_phrase=LIVE_ARM_INTERLOCK_PHRASE,
                expected_phrase=LIVE_ARM_INTERLOCK_PHRASE,
            )
            self._sync_arm_button()
            self.apply_snapshot(
                self._controller.build_snapshot(datetime.now(UTC))  # type: ignore[attr-defined]
            )
            if ok:
                self._last_auto_refresh_utc = None
                self._notify_tray("Bot 2 LIVE ARMED", msg)
            else:
                QMessageBox.warning(self, "Live Arming Blocked", msg)

        def _handle_start_stop_click(self) -> None:
            if self._controller is None:
                return
            if self._controller.loop_running:  # type: ignore[attr-defined]
                self._controller.stop_loop()  # type: ignore[attr-defined]
            else:
                self._controller.start_loop()  # type: ignore[attr-defined]
            self._sync_loop_button()
            self.apply_snapshot(self._controller.build_snapshot(datetime.now(UTC)))  # type: ignore[attr-defined]

        def _handle_refresh_click(self) -> None:
            if self._controller is None:
                return
            ctrl = self._controller
            self._last_auto_refresh_utc = datetime.now(UTC)
            self._run_in_background(lambda: ctrl.refresh_watchlist(datetime.now(UTC)))  # type: ignore[attr-defined]

        def _handle_clear_kill_click(self) -> None:
            if self._controller is None:
                return
            self._controller.clear_kill_switch(datetime.now(UTC))  # type: ignore[attr-defined]
            self._kill_switch_latched = False
            self.apply_snapshot(self._controller.build_snapshot(datetime.now(UTC)))  # type: ignore[attr-defined]

        def _handle_kill_switch_click(self) -> None:
            self._kill_switch_latched = True
            if self._controller is not None:
                self._controller.trigger_kill_switch(datetime.now(UTC))  # type: ignore[attr-defined]
                self._sync_loop_button()
                self.apply_snapshot(self._controller.build_snapshot(datetime.now(UTC)))  # type: ignore[attr-defined]
            else:
                self.mode_banner.setText(
                    "BOT 2 KILL SWITCH LATCHED — FLATTENED BOT 2 LOTS"
                )
                self.mode_banner.setStyleSheet(
                    "background-color: #991b1b; color: white; font-weight: bold; "
                    "font-size: 13px; padding: 10px; border-radius: 8px;"
                )
            if self._on_kill_switch is not None:
                self._on_kill_switch()

        def _on_tick(self) -> None:
            if self._pending_rh_status is not None:
                ok, msg = self._pending_rh_status
                self._pending_rh_status = None
                self.test_rh_button.setEnabled(True)
                self.reconnect_rh_button.setEnabled(True)
                self.rh_status_label.setText(msg)
                self.rh_status_label.setStyleSheet(
                    "color: #10b981; font-weight: bold;"
                    if ok
                    else "color: #f59e0b; font-weight: bold;"
                )

            if self._pending_snapshot is not None:
                snap = self._pending_snapshot
                self._pending_snapshot = None
                self.refresh_button.setEnabled(True)
                self.apply_snapshot(snap)
            elif self._pending_error is not None:
                err = self._pending_error
                self._pending_error = None
                self.refresh_button.setEnabled(True)
                if self._controller is not None and hasattr(
                    self._controller, "record_error"
                ):
                    self._controller.record_error(err)  # type: ignore[attr-defined]
                else:
                    self.alerts_list.insertItem(0, err)
                self._notify_tray("Bot 2 Worker Error", err, critical=True)

            if self._pending_tray_toast is not None:
                title, msg, crit = self._pending_tray_toast
                self._pending_tray_toast = None
                self._notify_tray(title, msg, critical=crit)

            if self._controller is None:
                return
            now = datetime.now(UTC)
            self._tick_count += 1
            if not self._busy:
                self.apply_snapshot(self._controller.build_snapshot(now))  # type: ignore[attr-defined]
                refresh_s = int(
                    getattr(self._controller, "watchlist_refresh_seconds", 0)
                )
                elapsed_s = (
                    None
                    if self._last_auto_refresh_utc is None
                    else (now - self._last_auto_refresh_utc).total_seconds()
                )
                auto_refresh_due = refresh_s > 0 and (
                    elapsed_s is None or elapsed_s >= refresh_s
                )
                next_in_s = (
                    0
                    if refresh_s <= 0 or elapsed_s is None
                    else max(0, int(refresh_s - elapsed_s))
                )
                self._update_watchlist_header(refresh_s=refresh_s, next_in_s=next_in_s)
                if auto_refresh_due:
                    ctrl = self._controller
                    self._last_auto_refresh_utc = now
                    self._run_in_background(
                        lambda: ctrl.refresh_watchlist(datetime.now(UTC))  # type: ignore[attr-defined]
                    )
                elif self._controller.loop_running and self._tick_count % 15 == 0:  # type: ignore[attr-defined]
                    ctrl = self._controller

                    def _maybe_run() -> PathADashboardSnapshot:
                        if hasattr(ctrl, "maybe_run_pre_decision_health_check"):
                            ctrl.maybe_run_pre_decision_health_check(datetime.now(UTC))  # type: ignore[attr-defined]
                        rep = ctrl.maybe_run_scheduled_cycle(datetime.now(UTC))  # type: ignore[attr-defined]
                        if rep is not None:
                            self._pending_tray_toast = (
                                f"Bot 2 Cycle {rep.status}",
                                f"{rep.session_date.isoformat()}: "
                                f"exits={rep.exits_executed}, "
                                f"entries={rep.entries_executed}",
                                rep.status != "COMPLETED",
                            )
                        return ctrl.build_snapshot(datetime.now(UTC))  # type: ignore[attr-defined]

                    self._run_in_background(_maybe_run)

        def _update_watchlist_header(
            self, *, refresh_s: int, next_in_s: int | None = None
        ) -> None:
            if refresh_s <= 0:
                self.watchlist_header_label.setText(
                    "24-ETF WATCHLIST (LOWEST IBS | BUY <= 0.20)"
                )
                return
            if next_in_s is not None and next_in_s > 0:
                mins, secs = divmod(int(next_in_s), 60)
                self.watchlist_header_label.setText(
                    f"24-ETF WATCHLIST (BUY <= 0.20 | "
                    f"AUTO {refresh_s}s — NEXT {mins:02d}:{secs:02d})"
                )
            else:
                self.watchlist_header_label.setText(
                    f"24-ETF WATCHLIST (BUY <= 0.20 | AUTO {refresh_s}s)"
                )

        def apply_snapshot(self, snapshot: PathADashboardSnapshot) -> None:
            self.clear_kill_button.setEnabled(snapshot.kill_switch_active)
            if snapshot.kill_switch_active:
                self._kill_switch_latched = True
                self.mode_banner.setText(
                    f"KILL SWITCH LATCHED: {snapshot.kill_switch_reason}"
                )
                self.mode_banner.setStyleSheet(
                    "background-color: #991b1b; color: white; font-weight: bold; "
                    "font-size: 13px; padding: 10px; border-radius: 8px;"
                )
            elif snapshot.execution_mode is ExecutionMode.LIVE_ARMED:
                self.mode_banner.setText("MODE: LIVE_ARMED (ROBINHOOD PATH A)")
                self.mode_banner.setStyleSheet(
                    "background-color: #166534; color: white; font-weight: bold; "
                    "font-size: 13px; padding: 10px; border-radius: 8px;"
                )
            else:
                self.mode_banner.setText(
                    "MODE: READ_ONLY_SHADOW (DISARMED — ROBINHOOD PATH A)"
                )
                self.mode_banner.setStyleSheet(
                    "background-color: #1d4ed8; color: white; font-weight: bold; "
                    "font-size: 13px; padding: 10px; border-radius: 8px;"
                )

            self.budget_label.setText(
                f"${snapshot.allocated_budget_usd:,.2f} "
                f"({snapshot.allocation_pct:.0f}% of "
                f"${snapshot.account_equity_usd:,.2f})"
            )
            self.slots_label.setText(
                f"Slots: {len(snapshot.open_positions)}/{snapshot.max_positions}"
            )
            self.countdown_label.setText(snapshot.countdown_text)
            self._update_connections_card()
            self._sync_arm_button()
            if self._controller is not None:
                refresh_s = int(
                    getattr(self._controller, "watchlist_refresh_seconds", 0)
                )
                next_in_s: int | None = None
                if refresh_s > 0 and self._last_auto_refresh_utc is not None:
                    elapsed = (
                        datetime.now(UTC) - self._last_auto_refresh_utc
                    ).total_seconds()
                    next_in_s = max(0, int(refresh_s - elapsed))
                self._update_watchlist_header(refresh_s=refresh_s, next_in_s=next_in_s)
            if self.tray_icon is not None:
                loop_tag = (
                    "RUNNING"
                    if (
                        self._controller is not None
                        and getattr(self._controller, "loop_running", False)
                    )
                    else "STOPPED"
                )
                self.tray_icon.setToolTip(
                    f"Bot 2 — Path A ({snapshot.execution_mode.value}) | "
                    f"{loop_tag} | Slots: {len(snapshot.open_positions)}/"
                    f"{snapshot.max_positions}"
                )

            price_by_symbol = dict(snapshot.current_prices)
            self.positions_table.setRowCount(len(snapshot.open_positions))
            for row_idx, pos in enumerate(snapshot.open_positions):
                shares_text = (
                    str(int(pos.shares))
                    if pos.shares == pos.shares.to_integral_value()
                    else format(pos.shares.normalize(), "f")
                )
                cur_px = price_by_symbol.get(pos.symbol)
                cur_px_text = f"${cur_px:.2f}" if cur_px is not None else "--"
                cells = (
                    pos.symbol,
                    shares_text,
                    f"${pos.entry_price:.2f}",
                    cur_px_text,
                    pos.entry_session_date.isoformat(),
                    str(pos.trading_days_held),
                )
                for col_idx, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    if col_idx == 3 and cur_px is not None:
                        if cur_px > pos.entry_price:
                            item.setForeground(QColor("#10b981"))
                        elif cur_px < pos.entry_price:
                            item.setForeground(QColor("#ef4444"))
                    self.positions_table.setItem(row_idx, col_idx, item)

            top_watch = snapshot.watchlist_ibs[:24]
            self.watchlist_table.setRowCount(len(top_watch))
            for row_idx, (sym, ibs_val) in enumerate(top_watch):
                qualifies = ibs_val <= Decimal("0.20")
                sig_text = "BUY <= 0.20" if qualifies else "WATCH"
                sym_item = QTableWidgetItem(sym)
                ibs_item = QTableWidgetItem(f"{ibs_val:.3f}")
                sig_item = QTableWidgetItem(sig_text)
                if qualifies:
                    sig_item.setForeground(QColor("#10b981"))
                    ibs_item.setForeground(QColor("#10b981"))
                self.watchlist_table.setItem(row_idx, 0, sym_item)
                self.watchlist_table.setItem(row_idx, 1, ibs_item)
                self.watchlist_table.setItem(row_idx, 2, sig_item)

            self.alerts_list.clear()
            for headline in snapshot.recent_alert_headlines:
                self.alerts_list.addItem(headline)

            # Performance tab (Bot 2 vs. SPY Buy & Hold)
            curve = snapshot.equity_curve
            self.performance_chart.set_points(curve)
            bot_ret_txt = "--"
            spy_ret_txt = "--"
            alpha_txt = "--"
            if len(curve) >= 2 and curve[0].bot2_equity_usd > Decimal("0"):
                bot_ret = (
                    (curve[-1].bot2_equity_usd / curve[0].bot2_equity_usd)
                    - Decimal("1")
                ) * Decimal("100")
                bot_ret_txt = f"{bot_ret:+.2f}%"
                spy_pts = [p.spy_price for p in curve if p.spy_price is not None]
                if len(spy_pts) >= 2 and spy_pts[0] > Decimal("0"):
                    spy_ret = ((spy_pts[-1] / spy_pts[0]) - Decimal("1")) * Decimal(
                        "100"
                    )
                    spy_ret_txt = f"{spy_ret:+.2f}%"
                    alpha_txt = f"{(bot_ret - spy_ret):+.2f}%"
            elif len(curve) == 1:
                bot_ret_txt = "0.00% (Day 1)"
                spy_ret_txt = (
                    f"${curve[0].spy_price:.2f} (Day 1)"
                    if curve[0].spy_price is not None
                    else "--"
                )
            closed = snapshot.closed_positions
            cum_pnl = sum((c.realized_pnl_usd for c in closed), Decimal("0"))
            wins = sum(1 for c in closed if c.realized_pnl_usd > Decimal("0"))
            win_txt = (
                f"{(wins / len(closed) * 100.0):.0f}% ({wins}/{len(closed)})"
                if closed
                else "--"
            )
            self.perf_bot_ret_label.setText(bot_ret_txt)
            self.perf_spy_ret_label.setText(spy_ret_txt)
            self.perf_alpha_label.setText(alpha_txt)
            self.perf_stats_label.setText(f"${cum_pnl:+.2f} | Win: {win_txt}")
            slip = snapshot.slippage_summary
            if (
                slip is not None
                and slip.fill_count > 0
                and slip.avg_slippage_bps is not None
            ):
                avg_bps = slip.avg_slippage_bps
                self.perf_slippage_label.setText(
                    f"{avg_bps:+.1f} bps avg | ${slip.total_slippage_usd:+.2f} "
                    f"({slip.fill_count} fills)"
                )
                if avg_bps <= Decimal("2.5"):
                    self.perf_slippage_label.setStyleSheet(
                        "color: #10b981; font-size: 14px; font-weight: bold;"
                    )
                elif avg_bps <= Decimal("5.0"):
                    self.perf_slippage_label.setStyleSheet(
                        "color: #f59e0b; font-size: 14px; font-weight: bold;"
                    )
                else:
                    self.perf_slippage_label.setStyleSheet(
                        "color: #ef4444; font-size: 14px; font-weight: bold;"
                    )
            else:
                self.perf_slippage_label.setText("-- (0 fills)")
                self.perf_slippage_label.setStyleSheet("")

            # History tab — Closed Trades
            self.closed_trades_table.setRowCount(len(closed))
            for row_idx, tr in enumerate(closed):
                sh_txt = (
                    str(int(tr.shares))
                    if tr.shares == tr.shares.to_integral_value()
                    else format(tr.shares.normalize(), "f")
                )
                cells = (
                    tr.symbol,
                    sh_txt,
                    tr.entry_session_date.isoformat(),
                    f"${tr.entry_price:.2f}",
                    tr.exit_session_date.isoformat(),
                    f"${tr.exit_price:.2f}",
                    str(tr.trading_days_held),
                    tr.exit_reason,
                    f"${tr.realized_pnl_usd:+.2f}",
                )
                for col_idx, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    if col_idx == 8:
                        item.setForeground(
                            QColor(
                                "#10b981"
                                if tr.realized_pnl_usd >= Decimal("0")
                                else "#ef4444"
                            )
                        )
                    self.closed_trades_table.setItem(row_idx, col_idx, item)

            # History tab — Daily Cycles
            eq_by_date = {p.session_date: p for p in curve}
            runs = snapshot.daily_runs
            self.daily_runs_table.setRowCount(len(runs))
            for row_idx, run in enumerate(runs):
                eq_pt = eq_by_date.get(run.session_date)
                eq_txt = f"${eq_pt.bot2_equity_usd:,.2f}" if eq_pt is not None else "--"
                spy_txt = (
                    f"${eq_pt.spy_price:.2f}"
                    if eq_pt is not None and eq_pt.spy_price is not None
                    else "--"
                )
                exec_et = run.executed_at_utc.astimezone(_ET).strftime(
                    "%Y-%m-%d %H:%M:%S ET"
                )
                run_cells = (
                    run.session_date.isoformat(),
                    exec_et,
                    run.execution_mode.value,
                    str(run.exits_executed),
                    str(run.entries_executed),
                    f"${run.realized_pnl_usd:+.2f}",
                    eq_txt,
                    spy_txt,
                    run.notes or "--",
                )
                for col_idx, text in enumerate(run_cells):
                    cell_item = QTableWidgetItem(text)
                    if col_idx == 8:
                        cell_item.setToolTip(text)
                    self.daily_runs_table.setItem(row_idx, col_idx, cell_item)

    return PathABot2Window()


def build_cli_parser() -> argparse.ArgumentParser:
    """Effect-free CLI parser for the standalone Bot 2 desktop launcher."""
    parser = argparse.ArgumentParser(
        prog="intraday-bot2-desktop",
        description=(
            "Standalone Bot 2 (Intraday Trading Bot) desktop console. "
            "Always defaults to disarmed READ_ONLY_SHADOW mode."
        ),
    )
    parser.add_argument(
        "--data-root",
        type=Path,
        default=DEFAULT_BOT2_DATA_ROOT,
        help="Isolated Bot 2 data root directory (default: F:\\AI\\intraday_bot_data).",
    )
    parser.add_argument(
        "--strategy",
        choices=("path_a", "legacy_intraday"),
        default="path_a",
        help="Bot 2 strategy console mode (default: path_a).",
    )
    parser.add_argument(
        "--shadow-equity",
        type=Decimal,
        default=Decimal("10000.00"),
        help="Simulated account equity USD for READ_ONLY_SHADOW (default: 10000).",
    )
    parser.add_argument(
        "--allocation-pct",
        type=Decimal,
        default=Decimal("50"),
        help="Percentage of account equity allocated to Bot 2 Path A (default: 50).",
    )
    parser.add_argument(
        "--hard-cap-usd",
        type=Decimal,
        default=None,
        help="Optional hard USD capital cap for Bot 2 Path A.",
    )
    parser.add_argument(
        "--use-robinhood",
        action="store_true",
        default=False,
        help=(
            "Connect to Robinhood MCP via Windows Credential Manager OAuth. "
            "Strictly read-only in READ_ONLY_SHADOW (real equity + live quotes)."
        ),
    )
    parser.add_argument(
        "--robinhood-account",
        type=str,
        default=None,
        help="Optional explicit Robinhood account number (auto-resolved if omitted).",
    )
    parser.add_argument(
        "--arm-live",
        action="store_true",
        default=False,
        help=(
            "Request LIVE_ARMED Robinhood order execution. Fails closed unless "
            "--use-robinhood and exact --confirm-live-orders interlock are provided."
        ),
    )
    parser.add_argument(
        "--confirm-live-orders",
        type=str,
        default="",
        help=(
            "Required exact operator confirmation phrase to arm live orders: "
            f'"{LIVE_ARM_INTERLOCK_PHRASE}".'
        ),
    )
    parser.add_argument(
        "--configure-discord-webhook",
        action="store_true",
        default=False,
        help=(
            "Securely store Bot 2's Discord webhook URL in Windows Credential Manager."
        ),
    )
    parser.add_argument(
        "--clear-discord-webhook",
        action="store_true",
        default=False,
        help="Remove Bot 2's Discord webhook URL from Windows Credential Manager.",
    )
    parser.add_argument(
        "--test-discord",
        action="store_true",
        default=False,
        help="Send a [BOT 2 INTRADAY] test alert using the stored Discord webhook.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate configuration and exit without opening the GUI window.",
    )
    return parser


def resolve_execution_mode_from_args(args: argparse.Namespace) -> ExecutionMode:
    """Fail-closed execution mode resolver enforcing explicit live interlock."""
    if not getattr(args, "arm_live", False):
        return ExecutionMode.READ_ONLY_SHADOW
    if not getattr(args, "use_robinhood", False):
        raise ValueError("LIVE_ARMED_REQUIRES_USE_ROBINHOOD")
    if getattr(args, "confirm_live_orders", "") != LIVE_ARM_INTERLOCK_PHRASE:
        raise ValueError("LIVE_ARMED_INTERLOCK_PHRASE_MISMATCH")
    return ExecutionMode.LIVE_ARMED


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``IntradayBot.exe`` (defaults to disarmed shadow mode)."""
    args = build_cli_parser().parse_args(argv)

    if args.configure_discord_webhook:
        import getpass

        from trading_bot.intraday_bot.discord_alerts import write_bot2_discord_webhook

        raw_url = getpass.getpass("Enter Bot 2 Discord webhook URL (hidden): ")
        try:
            write_bot2_discord_webhook(raw_url)
        except Exception as exc:
            print(f"Failed to store Discord webhook: {exc}", file=sys.stderr)
            return 2
        print("Bot 2 Discord webhook stored securely in Windows Credential Manager.")
        return 0

    if args.clear_discord_webhook:
        from trading_bot.intraday_bot.discord_alerts import delete_bot2_discord_webhook

        removed = delete_bot2_discord_webhook()
        print(
            "Bot 2 Discord webhook removed."
            if removed
            else "No Bot 2 Discord webhook was stored."
        )
        return 0

    if args.test_discord:
        from trading_bot.intraday_bot.discord_alerts import (
            create_bot2_discord_notifier_from_credential_store,
        )

        notifier = create_bot2_discord_notifier_from_credential_store()
        ok = notifier.emit(
            event_type="TEST_ALERT",
            severity="INFO",
            summary="Bot 2 Path A Discord webhook verification succeeded.",
            details={"strategy": args.strategy},
        )
        print("TEST_DISCORD=DELIVERED" if ok else "TEST_DISCORD=FAILED")
        return 0 if ok else 1

    try:
        mode = resolve_execution_mode_from_args(args)
    except ValueError as exc:
        print(f"BLOCKED {exc}", file=sys.stderr)
        return 2

    if args.check:
        rh_tag = (
            "LIVE"
            if mode is ExecutionMode.LIVE_ARMED
            else ("READ_ONLY" if args.use_robinhood else "OFF")
        )
        print(
            f"{APP_DISPLAY_NAME} | strategy={args.strategy} | "
            f"mode={mode.value} | robinhood={rh_tag} | "
            f"data_root={args.data_root}"
        )
        return 0

    lock = SingleInstanceLock(args.data_root / DEFAULT_LOCK_FILENAME)
    if not lock.acquire():
        print("Bot 2 is already running (single-instance lock held).", file=sys.stderr)
        return 2

    controller = None
    try:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication(sys.argv)
        if args.strategy == "path_a":
            from trading_bot.intraday_bot.discord_alerts import (
                create_bot2_discord_notifier_from_credential_store,
                read_bot2_discord_webhook,
            )
            from trading_bot.intraday_bot.gui_preferences import (
                Bot2Preferences,
                load_bot2_preferences,
            )
            from trading_bot.intraday_bot.path_a_controller import (
                PathADesktopController,
            )
            from trading_bot.intraday_bot.path_a_strategy import PathAConfig
            from trading_bot.intraday_bot.robinhood_path_a_adapter import (
                build_windows_robinhood_path_a_adapter,
            )

            try:
                prefs = load_bot2_preferences(args.data_root)
            except Exception:
                prefs = Bot2Preferences()
            alloc_pct = (
                args.allocation_pct
                if args.allocation_pct != Decimal("50")
                else prefs.allocation_pct
            )
            hard_cap = (
                args.hard_cap_usd
                if args.hard_cap_usd is not None
                else prefs.hard_cap_usd
            )
            shadow_eq = (
                args.shadow_equity
                if args.shadow_equity != Decimal("10000.00")
                else prefs.shadow_equity_usd
            )
            cfg = PathAConfig(
                account_allocation_fraction=alloc_pct / Decimal("100"),
                hard_capital_cap_usd=hard_cap,
                allow_fractional_shares=prefs.allow_fractional_shares,
            )
            discord_configured = read_bot2_discord_webhook() is not None
            notifier = create_bot2_discord_notifier_from_credential_store()

            broker_adapter = None
            equity_fetcher = None
            quote_fetcher = None
            account_fp = "0" * 64
            rh_label = "OFF"
            live_factory = None
            if args.use_robinhood:
                live_orders = mode is ExecutionMode.LIVE_ARMED
                rh_adapter = build_windows_robinhood_path_a_adapter(
                    live_orders_enabled=live_orders,
                    account_number=args.robinhood_account,
                )
                equity_fetcher = rh_adapter.fetch_account_equity_usd
                quote_fetcher = lambda syms, ts: rh_adapter.fetch_live_quotes(  # noqa: E731
                    syms, observed_at_utc=ts
                )
                live_factory = lambda: build_windows_robinhood_path_a_adapter(  # noqa: E731
                    live_orders_enabled=True,
                    account_number=args.robinhood_account,
                )
                if live_orders:
                    account_fp = rh_adapter.account_fingerprint
                    broker_adapter = rh_adapter
                    rh_label = "LIVE_ARMED"
                else:
                    rh_label = "READ_ONLY"

            controller = PathADesktopController(
                data_root=args.data_root,
                config=cfg,
                mode=mode,
                shadow_account_equity_usd=shadow_eq,
                account_fingerprint=account_fp,
                broker_adapter=broker_adapter,
                equity_fetcher=equity_fetcher,
                quote_fetcher=quote_fetcher,
                alert_sink=notifier if discord_configured else None,
                live_adapter_factory=live_factory,
                robinhood_status_label=rh_label,
                discord_enabled=discord_configured,
            )
            controller.update_capital_settings(
                allocation_pct=alloc_pct,
                hard_cap_usd=hard_cap,
                shadow_equity_usd=shadow_eq,
                allow_fractional_shares=prefs.allow_fractional_shares,
                watchlist_refresh_seconds=prefs.watchlist_refresh_seconds,
            )
            window = create_path_a_window(
                controller=controller,
                theme=prefs.theme,
            )
        else:
            window = create_intraday_bot_window()
        window.show()  # type: ignore[attr-defined]
        return int(app.exec())
    finally:
        if controller is not None:
            controller.close()
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
