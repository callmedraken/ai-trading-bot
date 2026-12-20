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
    ShadowBurnInVerdict,
)

DEFAULT_LOCK_FILENAME: Final[str] = "intraday_bot.lock"
APP_DISPLAY_NAME: Final[str] = "Bot 2 — Intraday Trading Bot"
LIVE_ARM_INTERLOCK_PHRASE: Final[str] = "ARM BOT2 PATH A LIVE ROBINHOOD ORDERS"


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
    recent_alert_headlines: tuple[str, ...] = ()


def compute_path_a_countdown(
    *,
    now_utc: datetime,
    decision_at_utc: datetime,
) -> str:
    """Return human-readable countdown text to the daily 15:50 ET Path A window."""
    now_norm = normalize_utc(now_utc, "now_utc")
    dec_norm = normalize_utc(decision_at_utc, "decision_at_utc")
    remaining = int((dec_norm - now_norm).total_seconds())
    if remaining <= 0:
        return "15:50 ET Decision Window: READY / COMPLETED"
    return f"Next 15:50 ET Decision in {_format_hms(remaining)}"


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
            QLineEdit, QDoubleSpinBox, QComboBox {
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
        QLineEdit, QDoubleSpinBox, QComboBox {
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
) -> object:
    """Instantiate the polished PySide6 Path A (`E1c_All24`) Bot 2 window."""
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import (
        QAbstractItemView,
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
        QPushButton,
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
        save_bot2_preferences,
    )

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
            self._tick_count = 0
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
                "15:50 ET SCHEDULE", "Next 15:50 ET Decision: --"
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
            self.start_stop_button = QPushButton("Start 15:50 ET Loop", dash_tab)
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

            action_row.addWidget(self.start_stop_button, stretch=2)
            action_row.addWidget(self.refresh_button, stretch=2)
            action_row.addWidget(self.clear_kill_button, stretch=1)
            dash_layout.addLayout(action_row)

            tables_row = QHBoxLayout()
            tables_row.setSpacing(10)

            left_col = QVBoxLayout()
            pos_hdr = QLabel("BOT 2 OPEN LOTS (ISOLATED LEDGER)", dash_tab)
            pos_hdr.setObjectName("SectionHeader")
            left_col.addWidget(pos_hdr)
            self.positions_table = QTableWidget(0, 5, dash_tab)
            self.positions_table.setHorizontalHeaderLabels(
                ["Symbol", "Bot 2 Shares", "Entry Price", "Entry Date", "Days Held"]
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
            watch_hdr = QLabel("24-ETF WATCHLIST (LOWEST IBS | BUY <= 0.20)", dash_tab)
            watch_hdr.setObjectName("SectionHeader")
            right_col.addWidget(watch_hdr)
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

            # --- Tab 2: Settings ---
            settings_tab = QWidget(self.tabs)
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
            cap_group = QGroupBox("Capital & Allocation (Path A)", settings_tab)
            cap_form = QFormLayout(cap_group)
            cap_form.setSpacing(8)

            self.allocation_spin = QDoubleSpinBox(cap_group)
            self.allocation_spin.setRange(1.0, 100.0)
            self.allocation_spin.setDecimals(1)
            self.allocation_spin.setSuffix(" %")
            self.allocation_spin.setValue(50.0)

            self.hard_cap_input = QLineEdit(cap_group)
            self.hard_cap_input.setPlaceholderText("Optional USD cap (blank = none)")

            self.shadow_equity_spin = QDoubleSpinBox(cap_group)
            self.shadow_equity_spin.setRange(100.0, 10_000_000.0)
            self.shadow_equity_spin.setDecimals(2)
            self.shadow_equity_spin.setPrefix("$ ")
            self.shadow_equity_spin.setValue(10000.0)

            self.save_settings_button = QPushButton(
                "Save & Apply Capital Settings", cap_group
            )
            self.save_settings_button.setStyleSheet(
                "background-color: #15803d; color: white; border: none; "
                "font-weight: bold; padding: 8px 14px; border-radius: 6px;"
            )
            self.save_settings_button.clicked.connect(self._handle_save_settings)
            self.settings_feedback_label = QLabel("", cap_group)

            cap_form.addRow("Account Allocation %:", self.allocation_spin)
            cap_form.addRow("Hard Capital Cap (USD):", self.hard_cap_input)
            cap_form.addRow("Shadow Fallback Equity:", self.shadow_equity_spin)
            cap_form.addRow("", self.save_settings_button)
            cap_form.addRow("", self.settings_feedback_label)
            settings_layout.addWidget(cap_group)

            # Group 3: Appearance & Connections
            conn_group = QGroupBox("Appearance & Robinhood MCP", settings_tab)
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
            self.test_rh_button = QPushButton(
                "Test Robinhood Read-Only Connection", conn_group
            )
            self.test_rh_button.clicked.connect(self._handle_test_robinhood)
            rh_row.addWidget(self.rh_status_label, stretch=1)
            rh_row.addWidget(self.test_rh_button)

            self.isolation_note = QLabel(
                "Bot 2 runs in an isolated process & SQLite ledger. "
                "Bot 1 (Portfolio Manager) is never modified.",
                conn_group,
            )
            conn_form.addRow("Theme:", self.theme_combo)
            conn_form.addRow("Robinhood:", rh_row)
            conn_form.addRow("Isolation:", self.isolation_note)
            settings_layout.addWidget(conn_group)
            settings_layout.addStretch(1)

            self.tabs.addTab(settings_tab, "Settings")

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

            self._sync_settings_from_controller()
            self._refresh_discord_status()

            self._timer = QTimer(self)
            self._timer.setInterval(1000)
            self._timer.timeout.connect(self._on_tick)

            if initial_snapshot is not None:
                self.apply_snapshot(initial_snapshot)
            elif self._controller is not None:
                snap = self._controller.build_snapshot(datetime.now(UTC))  # type: ignore[attr-defined]
                self.apply_snapshot(snap)
                self._timer.start()

        def _data_root(self) -> Path:
            if self._controller is not None and hasattr(self._controller, "data_root"):
                return Path(self._controller.data_root)  # type: ignore[attr-defined]
            return DEFAULT_BOT2_DATA_ROOT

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
                )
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
            self.rh_status_label.setText("Testing Robinhood MCP...")
            ctrl = self._controller

            def _probe() -> None:
                self._pending_rh_status = ctrl.test_robinhood_connection()  # type: ignore[attr-defined]

            threading.Thread(target=_probe, daemon=True).start()

        def _sync_loop_button(self) -> None:
            running = bool(
                self._controller is not None and self._controller.loop_running  # type: ignore[attr-defined]
            )
            if running:
                self.start_stop_button.setText("Stop 15:50 ET Loop")
                self.start_stop_button.setStyleSheet(
                    "background-color: #b45309; color: white; border: none; "
                    "font-weight: bold; padding: 9px 16px; border-radius: 6px;"
                )
            else:
                self.start_stop_button.setText("Start 15:50 ET Loop")
                self.start_stop_button.setStyleSheet(
                    "background-color: #15803d; color: white; border: none; "
                    "font-weight: bold; padding: 9px 16px; border-radius: 6px;"
                )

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

            if self._controller is None:
                return
            now = datetime.now(UTC)
            self._tick_count += 1
            if not self._busy:
                self.apply_snapshot(self._controller.build_snapshot(now))  # type: ignore[attr-defined]
                if self._controller.loop_running and self._tick_count % 15 == 0:  # type: ignore[attr-defined]
                    ctrl = self._controller

                    def _maybe_run() -> PathADashboardSnapshot:
                        ctrl.maybe_run_scheduled_cycle(datetime.now(UTC))  # type: ignore[attr-defined]
                        return ctrl.build_snapshot(datetime.now(UTC))  # type: ignore[attr-defined]

                    self._run_in_background(_maybe_run)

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

            self.positions_table.setRowCount(len(snapshot.open_positions))
            for row_idx, pos in enumerate(snapshot.open_positions):
                shares_text = (
                    str(int(pos.shares))
                    if pos.shares == pos.shares.to_integral_value()
                    else format(pos.shares.normalize(), "f")
                )
                cells = (
                    pos.symbol,
                    shares_text,
                    f"${pos.entry_price:.2f}",
                    pos.entry_session_date.isoformat(),
                    str(pos.trading_days_held),
                )
                for col_idx, text in enumerate(cells):
                    self.positions_table.setItem(
                        row_idx, col_idx, QTableWidgetItem(text)
                    )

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
            )
            discord_configured = read_bot2_discord_webhook() is not None
            notifier = create_bot2_discord_notifier_from_credential_store()

            broker_adapter = None
            equity_fetcher = None
            quote_fetcher = None
            account_fp = "0" * 64
            rh_label = "OFF"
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
                robinhood_status_label=rh_label,
                discord_enabled=discord_configured,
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
