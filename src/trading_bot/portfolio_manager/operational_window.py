"""Accessible, seven-page native Portfolio Manager operations console."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Event
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PySide6.QtCore import (
    QEvent,
    QItemSelectionModel,
    QObject,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDesktopServices,
    QFontMetrics,
    QKeySequence,
    QShortcut,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from trading_bot.portfolio_manager.application_service import (
    Arch149PreviewDisplay,
    HistoryEntry,
    OutcomePresentation,
    PortfolioManagerApplicationService,
    PortfolioManagerSnapshot,
    ServiceLifecycle,
)
from trading_bot.portfolio_manager.bot_isolation import (
    INTRADAY_BOT2_DEFAULT_DATA_ROOT,
    SHARED_ORDER_REGISTRY_ROOT,
    BotId,
    BotIsolationError,
    SharedOrderOwnershipRegistry,
    resolve_peer_bot_reserve,
)
from trading_bot.portfolio_manager.diagnostics_bundle import (
    export_redacted_diagnostic_bundle,
    verify_latest_backup_restore,
)
from trading_bot.portfolio_manager.discord_alerts import (
    AlertCategory,
    AlertEvent,
    AlertSeverity,
    DiscordAlertError,
    DiscordAlertNotifier,
    DiscordWebhookSecretStore,
)
from trading_bot.portfolio_manager.gui_auto_refresh import (
    AutoRefreshResult,
    PrimeReviewController,
    StandbyPrimeSnapshot,
    StandbyPrimeState,
    reconnect_robinhood_read_only,
    refresh_live_shadow_inputs,
)
from trading_bot.portfolio_manager.gui_autonomous_live_loop import (
    ContinuousLiveConfig,
    ContinuousLiveController,
    ContinuousLiveSnapshot,
    ContinuousLiveState,
)
from trading_bot.portfolio_manager.gui_autonomous_loop import (
    ContinuousLoopSnapshot,
    ContinuousShadowController,
    load_persisted_equity_curve,
    record_shadow_equity_point,
    run_post_session_maintenance,
)
from trading_bot.portfolio_manager.gui_desktop_ops import (
    DesktopOperationalLogger,
    install_startup_shortcut,
    is_startup_shortcut_installed,
    read_recent_log_lines,
    remove_startup_shortcut,
)
from trading_bot.portfolio_manager.gui_preferences import (
    GuiPreferencesError,
    PortfolioManagerPreferences,
    parse_universe_text,
    resolve_data_dirs,
    save_preferences,
)
from trading_bot.portfolio_manager.gui_supervised_controls import (
    PILOT_HARD_MAX_ORDER_NOTIONAL,
    PILOT_HARD_MAX_ORDERS_PER_SESSION,
    PILOT_HARD_MAX_SESSION_NOTIONAL,
    GuiSupervisedControlError,
    SupervisedPilotGuiConfig,
    cancel_pilot_open_orders,
    compute_prime_live_confirmation,
    engage_pilot_kill_switch,
    execute_pilot_prime_live,
    read_pilot_kill_switch_state,
    reset_pilot_kill_switch,
)
from trading_bot.portfolio_manager.live_graduation_policy import (
    DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS,
    SCALED_HARD_MAX_ORDER_NOTIONAL,
    SCALED_HARD_MAX_ORDERS_PER_SESSION,
    SCALED_HARD_MAX_SESSION_NOTIONAL,
    LiveGraduationPolicy,
    LiveGraduationPolicyError,
    LivePolicyTier,
    evaluate_drawdown_circuit_breaker,
    load_graduation_policy,
    save_graduation_policy,
)
from trading_bot.portfolio_manager.live_order_lifecycle import (
    load_supervised_execution_history,
)
from trading_bot.portfolio_manager.models import (
    ObservationProvenance,
    OrderCoverage,
    OrderObservation,
    OrderOwnership,
    PortfolioObservation,
)
from trading_bot.portfolio_manager.operational_composition import (
    CompositionStatus,
    OperatingMode,
    ResearchLineageDisplay,
)
from trading_bot.portfolio_manager.operational_presentation import (
    AllocationChart,
    EvidenceLineChart,
)
from trading_bot.portfolio_manager.planning import PreviewSide
from trading_bot.portfolio_manager.research_daemon import (
    AfterHoursResearchResult,
    load_latest_pivot_assessment,
    run_after_hours_research,
)
from trading_bot.portfolio_manager.spy_benchmark_tracker import (
    backfill_spy_benchmarks_from_runs,
    compute_spy_benchmark_comparison,
)
from trading_bot.portfolio_manager.strategy_pivot import (
    PivotAssessment,
    format_fixed_decimal,
)
from trading_bot.portfolio_manager.trading_window import TradingWindowEvaluator
from trading_bot.portfolio_manager.windows_resilience import WindowsSleepGuard

_RECOMMENDED_ORDERS_BY_STRATEGY: dict[str, int] = {
    "strategy_k": 4,
    "balanced_top3": 3,
    "low_turn_dual_trend": 2,
    "a149": 2,
}
_SCALED_RECOMMENDED_ORDERS_BY_STRATEGY: dict[str, int] = {
    "strategy_k": 8,
    "balanced_top3": 6,
    "low_turn_dual_trend": 2,
    "a149": 2,
}
_STRATEGY_DROPDOWN_LABELS: dict[str, str] = {
    "strategy_k": "Strategy K (Dual-Sleeve)",
    "low_turn_dual_trend": "Low-Turn Dual Trend",
    "balanced_top3": "Balanced Top-3",
    "a149": "A149 Diagnostic (Legacy)",
}

_LOG_LINE_UTC_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)\s+"
    r"\[(?P<level>[A-Z]+)\]\s+\[(?P<event>[^\]]+)\]\s*(?P<msg>.*)$"
)


def _pacific_tz() -> tzinfo:
    """Return America/Los_Angeles (PST/PDT) with a safe fixed PST fallback."""
    try:
        return ZoneInfo("America/Los_Angeles")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=-8), "PST")


def _format_pacific_timestamp(dt: datetime, *, include_seconds: bool = False) -> str:
    """Format a datetime in Pacific Time (PST/PDT) for Diagnostics display."""
    aware = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
    local_dt = aware.astimezone(_pacific_tz())
    tz_abbr = local_dt.tzname() or "PST"
    if include_seconds:
        return f"{local_dt:%Y-%m-%d %I:%M:%S %p} {tz_abbr}"
    return f"{local_dt:%Y-%m-%d %I:%M %p} {tz_abbr}"


def _format_log_line_pacific(line: str) -> str:
    """Format a UTC operational log line into clean, scannable Pacific Time."""
    match = _LOG_LINE_UTC_RE.match(line.strip())
    if not match:
        return line
    raw_ts = match.group("ts")
    try:
        parsed = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
    except ValueError:
        return line
    pst_ts = _format_pacific_timestamp(parsed, include_seconds=True)
    level = match.group("level").ljust(7)
    event = match.group("event").ljust(18)
    msg = match.group("msg")
    return f"{pst_ts}  |  {level}  |  {event}  |  {msg}"


class _NoHoverWheelFilter(QObject):
    """Prevent unfocused dropdowns/spinboxes from mutating on page scroll wheel."""

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Wheel and isinstance(
            obj, (QComboBox, QSpinBox, QDoubleSpinBox)
        ):
            if not obj.hasFocus():
                event.ignore()
                return True
        return super().eventFilter(obj, event)


class _ContainScrollWheelFilter(QObject):
    """Keep scroll-wheel events inside a scrollable QPlainTextEdit at boundaries."""

    def __init__(self, viewer: QPlainTextEdit) -> None:
        super().__init__(viewer)
        self._viewer = viewer

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Wheel and isinstance(event, QWheelEvent):
            v_bar = self._viewer.verticalScrollBar()
            if v_bar.maximum() > v_bar.minimum():
                delta_y = event.angleDelta().y() or event.pixelDelta().y()
                at_top = delta_y > 0 and v_bar.value() <= v_bar.minimum()
                at_bottom = delta_y < 0 and v_bar.value() >= v_bar.maximum()
                if at_top or at_bottom:
                    event.accept()
                    return True
        return super().eventFilter(obj, event)


class _BackgroundSignals(QObject):
    finished = Signal(object, object, object)


class _BackgroundCall(QRunnable):
    def __init__(self, function, label: str, *, passive: bool = False) -> None:  # noqa: ANN001
        super().__init__()
        self.setAutoDelete(False)
        self.function = function
        self.label = label
        self.passive = passive
        self.signals = _BackgroundSignals()

    def run(self) -> None:
        try:
            self.signals.finished.emit(self, self.function(), None)
        except Exception as error:
            self.signals.finished.emit(self, None, error)


class _StableTableWidget(QTableWidget):
    """QTableWidget with bounded height, wheel forwarding, and diff-based updates."""

    def __init__(
        self,
        headers: tuple[str, ...],
        parent: QWidget,
        *,
        max_height: int = 360,
    ) -> None:
        super().__init__(parent)
        self._max_height = max_height
        self._cached_rows: tuple[tuple[str, ...], ...] | None = None
        self._columns_initialized = False
        self._sizing_columns = False
        self._updating_height = False
        self._user_resized_columns: set[int] = set()

        self.setColumnCount(len(headers))
        self.setHorizontalHeaderLabels(headers)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.setSortingEnabled(False)
        self.setAlternatingRowColors(True)
        self.setWordWrap(True)
        self.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.verticalHeader().setVisible(False)
        header = self.horizontalHeader()
        header.setStretchLastSection(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.sectionResized.connect(self._on_section_resized)
        self.size_columns(force=True)
        self._columns_initialized = False
        self.update_height()

    def _on_section_resized(
        self, logical_index: int, old_size: int, new_size: int
    ) -> None:
        if not self._sizing_columns and old_size != new_size:
            self._user_resized_columns.add(logical_index)
            if self.rowCount() > 0:
                self.resizeRowsToContents()
                self.update_height()

    def _parent_scroll_area(self) -> QScrollArea | None:
        widget = self.parentWidget()
        while widget is not None:
            if isinstance(widget, QScrollArea):
                return widget
            widget = widget.parentWidget()
        return None

    def _needs_horizontal_scrollbar(self) -> bool:
        if self.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff:
            return False
        if self.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOn:
            return True
        h_bar = self.horizontalScrollBar()
        if h_bar.isVisible() or h_bar.maximum() > 0:
            return True
        total_col_width = sum(
            self.columnWidth(column) for column in range(self.columnCount())
        )
        available_width = self.viewport().width()
        if available_width <= 0:
            available_width = max(0, self.width() - self.frameWidth() * 2)
        return available_width > 0 and total_col_width > available_width

    def size_columns(self, *, force: bool = False) -> None:
        if self._columns_initialized and not force:
            return
        self._sizing_columns = True
        try:
            header = self.horizontalHeader()
            metrics = QFontMetrics(header.font())
            saved_widths = {
                column: self.columnWidth(column)
                for column in self._user_resized_columns
                if column < self.columnCount()
            }
            self.resizeColumnsToContents()
            last_column = self.columnCount() - 1
            available_width = self.viewport().width()
            if available_width <= 0:
                available_width = max(0, self.width() - self.frameWidth() * 2)
            preceding_width = 0
            for column in range(self.columnCount()):
                if column in saved_widths:
                    self.setColumnWidth(column, saved_widths[column])
                    if column < last_column:
                        preceding_width += saved_widths[column]
                    continue
                header_item = self.horizontalHeaderItem(column)
                header_text = "" if header_item is None else header_item.text()
                header_width = metrics.horizontalAdvance(header_text) + 28
                content_width = self.columnWidth(column) + 12
                width = max(header_width, content_width)
                if column < last_column:
                    width = min(width, 320)
                    preceding_width += width
                else:
                    if available_width > 0:
                        remaining = available_width - preceding_width
                        max_last = max(header_width, min(max(remaining, 280), 560))
                    else:
                        max_last = max(header_width, 420)
                    width = min(width, max_last)
                self.setColumnWidth(column, width)
            if self.rowCount() > 0:
                self._columns_initialized = True
        finally:
            self._sizing_columns = False

    def update_height(self) -> None:
        if self._updating_height:
            return
        self._updating_height = True
        try:
            header = self.horizontalHeader()
            header_height = max(32, header.height(), header.sizeHint().height())
            rows_height = sum(
                max(24, self.rowHeight(row)) for row in range(self.rowCount())
            )
            frame_height = self.frameWidth() * 2
            h_bar = self.horizontalScrollBar()
            h_scroll_height = (
                max(h_bar.sizeHint().height(), h_bar.height(), 14) + 2
                if self._needs_horizontal_scrollbar()
                else 0
            )
            natural_height = max(
                64, header_height + rows_height + frame_height + h_scroll_height + 4
            )
            if natural_height > self._max_height:
                target_policy = Qt.ScrollBarPolicy.ScrollBarAsNeeded
                target_height = self._max_height
            else:
                target_policy = Qt.ScrollBarPolicy.ScrollBarAlwaysOff
                target_height = natural_height
            if self.verticalScrollBarPolicy() != target_policy:
                self.setVerticalScrollBarPolicy(target_policy)
            if (
                self.minimumHeight() != target_height
                or self.maximumHeight() != target_height
            ):
                self.setFixedHeight(target_height)
        finally:
            self._updating_height = False

    def set_rows(
        self,
        rows: list[tuple[str, ...]],
        *,
        empty_label: QLabel | None = None,
    ) -> None:
        normalized = tuple(tuple(str(value) for value in row) for row in rows)
        has_rows = bool(normalized)
        if normalized == self._cached_rows:
            if empty_label is not None:
                _set_visible(self, has_rows)
                _set_visible(empty_label, not has_rows)
            return

        v_bar = self.verticalScrollBar()
        h_bar = self.horizontalScrollBar()
        v_val = v_bar.value()
        h_val = h_bar.value()
        parent_scroll = self._parent_scroll_area()
        parent_v = (
            parent_scroll.verticalScrollBar().value()
            if parent_scroll is not None
            else None
        )
        selection_model = self.selectionModel()
        selected_rows = (
            sorted({idx.row() for idx in selection_model.selectedRows()})
            if selection_model is not None
            else []
        )
        current_row = self.currentRow()
        current_col = self.currentColumn()
        had_focus = self.hasFocus()

        if self.rowCount() != len(normalized):
            self.setRowCount(len(normalized))
        for row_index, values in enumerate(normalized):
            for column_index, text in enumerate(values):
                item = self.item(row_index, column_index)
                if item is None:
                    item = QTableWidgetItem(text)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    item.setToolTip(text)
                    self.setItem(row_index, column_index, item)
                else:
                    if item.text() != text:
                        item.setText(text)
                    if item.toolTip() != text:
                        item.setToolTip(text)
        self._cached_rows = normalized

        if empty_label is not None:
            _set_visible(self, has_rows)
            _set_visible(empty_label, not has_rows)

        if has_rows:
            if not self._columns_initialized:
                self.size_columns()
            self.resizeRowsToContents()
            self.update_height()

        if (
            has_rows
            and 0 <= current_row < len(normalized)
            and 0 <= current_col < self.columnCount()
        ):
            self.setCurrentCell(
                current_row,
                current_col,
                QItemSelectionModel.SelectionFlag.NoUpdate,
            )
        if has_rows and selected_rows and selection_model is not None:
            selection_model.clearSelection()
            for row_index in selected_rows:
                if 0 <= row_index < len(normalized):
                    selection_model.select(
                        self.model().index(row_index, 0),
                        QItemSelectionModel.SelectionFlag.Select
                        | QItemSelectionModel.SelectionFlag.Rows,
                    )
        v_bar.setValue(min(v_val, v_bar.maximum()))
        h_bar.setValue(min(h_val, h_bar.maximum()))
        if parent_scroll is not None and parent_v is not None:
            pv_bar = parent_scroll.verticalScrollBar()
            pv_bar.setValue(min(parent_v, pv_bar.maximum()))
        if had_focus and self.isVisible():
            self.setFocus()

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        if self.rowCount() > 0:
            self.resizeRowsToContents()
            self.update_height()

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        delta_y = event.angleDelta().y() or event.pixelDelta().y()
        delta_x = event.angleDelta().x() or event.pixelDelta().x()
        if delta_y == 0 and delta_x != 0:
            h_bar = self.horizontalScrollBar()
            if h_bar.maximum() > h_bar.minimum():
                super().wheelEvent(event)
                return
            parent_scroll = self._parent_scroll_area()
            if parent_scroll is not None:
                parent_scroll.wheelEvent(event)
                return
            event.ignore()
            return

        v_bar = self.verticalScrollBar()
        can_vscroll = (
            self.verticalScrollBarPolicy() != Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            and v_bar.maximum() > v_bar.minimum()
        )
        if can_vscroll:
            at_top = delta_y > 0 and v_bar.value() <= v_bar.minimum()
            at_bottom = delta_y < 0 and v_bar.value() >= v_bar.maximum()
            if at_top or at_bottom:
                event.accept()
                return
            super().wheelEvent(event)
            event.accept()
            return

        parent_scroll = self._parent_scroll_area()
        if parent_scroll is not None:
            parent_scroll.wheelEvent(event)
            return
        event.ignore()


class PortfolioManagerWindow(QMainWindow):
    """Seven-page desktop with persistent lifecycle and safety controls."""

    _PAGES = (
        ("Overview", "pmNavOverview"),
        ("Holdings", "pmNavHoldings"),
        ("AI Research", "pmNavAIResearch"),
        ("Activity", "pmNavActivity"),
        ("Risk & Safety", "pmNavRiskSafety"),
        ("Settings", "pmNavSettings"),
        ("Diagnostics", "pmNavDiagnostics"),
    )
    _MODE_OPTIONS = (
        (OperatingMode.RESEARCH, "Research"),
        (OperatingMode.SYNTHETIC_SIMULATION, "Synthetic simulation"),
        (OperatingMode.READ_ONLY_SHADOW, "Read-only / shadow"),
        (
            OperatingMode.QUALIFIED_SUPERVISED_EXECUTION,
            "Qualified supervised execution",
        ),
    )

    def __init__(
        self,
        service: PortfolioManagerApplicationService,
        *,
        refresh_ms: int = 250,
        demo_mode: str = "pm1",
        theme: str = "light",
        data_root: str | Path | None = None,
        preferences: PortfolioManagerPreferences | None = None,
        auto_refresh_fn: (
            Callable[[PortfolioManagerPreferences], AutoRefreshResult] | None
        ) = None,
        oauth_reconnect_fn: (
            Callable[[PortfolioManagerPreferences], dict[str, object]] | None
        ) = None,
        standby_clock: Callable[[], datetime] | None = None,
        pilot_kill_switch_fn: Callable[[str], dict[str, object]] | None = None,
        pilot_cancel_orders_fn: Callable[[], dict[str, object]] | None = None,
        pilot_prime_live_fn: (
            Callable[[SupervisedPilotGuiConfig, str], dict[str, object]] | None
        ) = None,
        confirm_phrase_fn: Callable[[str, str], tuple[str, bool]] | None = None,
        confirm_cancel_fn: Callable[[], bool] | None = None,
        continuous_live_factory: Callable[..., ContinuousLiveController] | None = None,
    ) -> None:
        super().__init__()
        if not isinstance(service, PortfolioManagerApplicationService):
            raise TypeError("PortfolioManagerApplicationService required")
        if type(refresh_ms) is not int or refresh_ms < 50:
            raise ValueError("refresh_ms must be at least 50 milliseconds")
        if demo_mode not in {"pm1", "a149", "simulation"}:
            raise ValueError("demo_mode must be 'pm1', 'a149', or 'simulation'")
        if theme not in {"light", "dark"}:
            raise ValueError("theme must be 'light' or 'dark'")
        self._service = service
        self._demo_mode = demo_mode
        self._theme = theme
        self._data_root = None if data_root is None else Path(data_root)
        self._preferences = (
            preferences
            if preferences is not None
            else PortfolioManagerPreferences(theme=theme)
        )
        self._auto_refresh_fn = auto_refresh_fn
        self._oauth_reconnect_fn = oauth_reconnect_fn
        self._standby_clock = standby_clock
        self._pilot_kill_switch_fn = pilot_kill_switch_fn
        self._pilot_cancel_orders_fn = pilot_cancel_orders_fn
        self._pilot_prime_live_fn = pilot_prime_live_fn
        self._confirm_phrase_fn = confirm_phrase_fn
        self._confirm_cancel_fn = confirm_cancel_fn
        self._continuous_live_factory = continuous_live_factory
        self._auto_refresh_enabled = (
            self._data_root is not None or self._auto_refresh_fn is not None
        )
        self._standby_controller: PrimeReviewController | None = None
        self._standby_snapshot: StandbyPrimeSnapshot | None = None
        self._prime_live_cancel_event = Event()
        self._prime_live_armed_session: str | None = None
        self._prime_live_armed_summary: str | None = None
        self._continuous_controller: ContinuousShadowController | None = None
        self._continuous_snapshot: ContinuousLoopSnapshot | None = None
        self._continuous_live_controller: ContinuousLiveController | None = None
        self._continuous_live_snapshot: ContinuousLiveSnapshot | None = None
        self._last_applied_continuous_refresh: AutoRefreshResult | None = None
        self._ops_logger: DesktopOperationalLogger | None = (
            DesktopOperationalLogger(self._data_root)
            if self._data_root is not None
            else None
        )
        self._tray_icon: QSystemTrayIcon | None = None
        self._notified_pivot_assessment_id: str | None = None
        self._spy_backfilled_accounts: set[str] = set()
        self._live_refresh_status = ""
        self._oauth_reconnect_status = ""
        self._closing = False
        self._busy: set[str] = set()
        self._passive_busy: set[str] = set()
        self._background_calls: set[_BackgroundCall] = set()
        self._synthetic_preview = None
        self._synthetic_authorization = None
        self._simulation_records = ()
        self._owner_action_message = ""
        self._last_render_state: object | None = None
        self._last_allocation_key: object | None = None
        self._last_performance_key: object | None = None
        self._page_layouts: list[QVBoxLayout] = []
        self._page_scrolls: list[QScrollArea] = []
        self.setWindowTitle("Portfolio Manager")
        self.resize(1440, 920)
        self.setMinimumSize(900, 640)

        root = QWidget(self)
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        self._sidebar = QFrame(root)
        self._sidebar.setObjectName("pmSidebar")
        self._sidebar.setFixedWidth(210)
        sidebar_layout = QVBoxLayout(self._sidebar)
        sidebar_layout.setContentsMargins(18, 20, 12, 16)
        sidebar_layout.setSpacing(8)
        self._brand = QLabel("PORTFOLIO\nMANAGER", self._sidebar)
        self._brand.setObjectName("pmBrand")
        self._brand.setAccessibleName("Portfolio Manager")
        sidebar_layout.addWidget(self._brand)
        sidebar_layout.addSpacing(12)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons: list[QPushButton] = []
        for index, (label, object_name) in enumerate(self._PAGES):
            button = QPushButton(label, self._sidebar)
            button.setObjectName(object_name)
            button.setCheckable(True)
            button.setAccessibleName(f"{label} page")
            button.setToolTip(f"Open {label} (Ctrl+{index + 1})")
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.clicked.connect(
                lambda _checked=False, page=index: self._show_page(page)
            )
            self._nav_group.addButton(button, index)
            self._nav_buttons.append(button)
            sidebar_layout.addWidget(button)
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self)
            shortcut.activated.connect(lambda page=index: self._show_page(page))
        sidebar_layout.addStretch(1)
        self._theme_toggle = QPushButton(self._sidebar)
        self._theme_toggle.setObjectName("pmThemeToggle")
        self._theme_toggle.setAccessibleName("Toggle light and dark theme")
        self._theme_toggle.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._theme_toggle.clicked.connect(self._toggle_theme)
        sidebar_layout.addWidget(self._theme_toggle)

        content = QWidget(root)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(24, 20, 24, 22)
        content_layout.setSpacing(14)
        title_row = QHBoxLayout()
        self._page_title = QLabel("Overview", content)
        self._page_title.setObjectName("pmPageTitle")
        title_row.addWidget(self._page_title, 1)
        title_row.addWidget(QLabel("Mode", content))
        self._mode_select = QComboBox(content)
        self._mode_select.setObjectName("pmModeSelect")
        self._mode_select.setAccessibleName("Operating mode")
        self._mode_select.setToolTip(
            "Select a composition. Gated modes cannot start workers."
        )
        for mode, label in self._MODE_OPTIONS:
            self._mode_select.addItem(label, mode)
        self._mode_select.currentIndexChanged.connect(self._change_mode)
        title_row.addWidget(self._mode_select)
        content_layout.addLayout(title_row)

        self._status_frame = QFrame(content)
        self._status_frame.setObjectName("pmStatusPanel")
        status_layout = QVBoxLayout(self._status_frame)
        status_layout.setContentsMargins(12, 8, 12, 8)
        status_layout.setSpacing(6)
        top_status_row = QHBoxLayout()
        top_status_row.setSpacing(12)
        indicators = QGridLayout()
        indicators.setHorizontalSpacing(14)
        indicators.setVerticalSpacing(3)
        self._lifecycle = QLabel(self._status_frame)
        self._lifecycle.setObjectName("portfolioManagerLifecycle")
        self._lifecycle.setAccessibleName("Worker lifecycle")
        self._lifecycle.setMinimumWidth(148)
        self._account = QLabel(self._status_frame)
        self._account.setObjectName("portfolioManagerAccount")
        self._account.setAccessibleName("Account source and binding")
        self._risk_indicator = QLabel("Risk: awaiting data", self._status_frame)
        self._risk_indicator.setObjectName("pmRiskStatus")
        self._risk_indicator.setAccessibleName("Risk status")
        self._authorization_indicator = QLabel(
            "Execution: DISARMED", self._status_frame
        )
        self._authorization_indicator.setObjectName("pmAuthorizationStatus")
        self._authorization_indicator.setAccessibleName(
            "Execution authorization status"
        )
        for label in (
            self._lifecycle,
            self._account,
            self._risk_indicator,
            self._authorization_indicator,
        ):
            label.setWordWrap(True)
        indicators.setColumnStretch(1, 1)
        indicators.addWidget(self._lifecycle, 0, 0)
        indicators.addWidget(self._account, 0, 1)
        indicators.addWidget(self._risk_indicator, 1, 0)
        indicators.addWidget(self._authorization_indicator, 1, 1)
        top_status_row.addLayout(indicators, 1)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        self._start = QPushButton("Start monitoring and research", self._status_frame)
        self._start.setObjectName("pmStart")
        self._start.setAccessibleName("Start monitoring and research")
        self._start.setToolTip("Start local workers for the selected mode.")
        self._start.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._stop = QPushButton("Stop workers", self._status_frame)
        self._stop.setObjectName("pmStop")
        self._stop.setAccessibleName("Stop local workers")
        self._stop.setToolTip("Close new admissions and stop local workers.")
        self._stop.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._refresh_button = QPushButton("Refresh", self._status_frame)
        self._refresh_button.setObjectName("pmRefresh")
        self._refresh_button.setAccessibleName("Request an immediate observation")
        self._start.clicked.connect(self._start_workers)
        self._stop.clicked.connect(self._stop_workers)
        self._refresh_button.clicked.connect(self._refresh_now)
        actions.addWidget(self._start)
        actions.addWidget(self._stop)
        actions.addWidget(self._refresh_button)
        self._auto_refresh_button: QPushButton | None = None
        self._prime_dry_run_button: QPushButton | None = None
        self._continuous_shadow_button: QPushButton | None = None
        if self._auto_refresh_enabled:
            self._auto_refresh_button = QPushButton(
                "Refresh live data", self._status_frame
            )
            self._auto_refresh_button.setObjectName("pmAutoRefreshLive")
            self._auto_refresh_button.setAccessibleName(
                "Refresh live Alpaca and Robinhood shadow data"
            )
            self._auto_refresh_button.setToolTip(
                "Download settled Alpaca bars and strictly read-only Robinhood "
                "balances/quotes (zero orders)."
            )
            self._auto_refresh_button.clicked.connect(self._trigger_auto_refresh)
            actions.addWidget(self._auto_refresh_button)

            self._prime_dry_run_button = QPushButton(
                "Prime dry-run", self._status_frame
            )
            self._prime_dry_run_button.setObjectName("pmPrimeDryRun")
            self._prime_dry_run_button.setAccessibleName(
                "Prime off-hours read-only dry-run for next NYSE open"
            )
            self._prime_dry_run_button.setToolTip(
                "Wait in standby until NYSE open, then refresh live read-only "
                "shadow data (zero orders)."
            )
            self._prime_dry_run_button.clicked.connect(self._toggle_prime_dry_run)
            actions.addWidget(self._prime_dry_run_button)

            self._continuous_shadow_button = QPushButton(
                "Start continuous shadow", self._status_frame
            )
            self._continuous_shadow_button.setObjectName("pmContinuousShadow")
            self._continuous_shadow_button.setAccessibleName(
                "Start or stop continuous multi-session shadow supervisor"
            )
            self._continuous_shadow_button.setToolTip(
                "Run unattended across NYSE sessions: refreshes at each open, "
                "records equity curve, and backs up state after close (0 orders)."
            )
            self._continuous_shadow_button.clicked.connect(
                self._toggle_continuous_shadow
            )
            actions.addWidget(self._continuous_shadow_button)

            self._header_kill_switch_button = QPushButton(
                "Kill switch", self._status_frame
            )
            self._header_kill_switch_button.setObjectName("pmHeaderKillSwitch")
            self._header_kill_switch_button.setAccessibleName(
                "Emergency engage durable kill switch"
            )
            self._header_kill_switch_button.setToolTip(
                "Immediately persist durable kill switch and halt all standby "
                "or live execution (zero broker calls)."
            )
            self._header_kill_switch_button.setStyleSheet(
                "QPushButton { background: #B91C1C; color: #FFFFFF; "
                "border: 1px solid #991B1B; font-weight: 700; }"
                "QPushButton:hover { background: #DC2626; }"
            )
            self._header_kill_switch_button.clicked.connect(
                self._trigger_emergency_kill_switch
            )
            actions.addWidget(self._header_kill_switch_button)
        else:
            self._header_kill_switch_button = None
        top_status_row.addLayout(actions)
        status_layout.addLayout(top_status_row)
        self._safety = QLabel(self._status_frame)
        self._safety.setObjectName("portfolioManagerSafetyBanner")
        self._safety.setWordWrap(True)
        self._safety.setTextFormat(Qt.TextFormat.PlainText)
        self._safety.setAccessibleName("Safety and effect boundary")
        status_layout.addWidget(self._safety)
        self._standby_status_label = QLabel(self._status_frame)
        self._standby_status_label.setObjectName("pmStandbyStatus")
        self._standby_status_label.setWordWrap(True)
        self._standby_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self._standby_status_label.setVisible(False)
        status_layout.addWidget(self._standby_status_label)
        content_layout.addWidget(self._status_frame)

        self._stack = QStackedWidget(content)
        self._stack.setObjectName("pmPageStack")
        self._pages: list[QWidget] = []
        for _title, page_id in (
            ("Overview", "pmPageOverview"),
            ("Holdings", "pmPageHoldings"),
            ("AI Research", "pmPageAIResearch"),
            ("Activity", "pmPageActivity"),
            ("Risk & Safety", "pmPageRiskSafety"),
            ("Settings", "pmPageSettings"),
            ("Diagnostics", "pmPageDiagnostics"),
        ):
            self._pages.append(self._create_page(page_id))
        content_layout.addWidget(self._stack, 1)
        root_layout.addWidget(self._sidebar)
        root_layout.addWidget(content, 1)
        self.setCentralWidget(root)

        self._build_overview_page()
        self._build_holdings_page()
        self._build_research_page()
        self._build_activity_page()
        self._build_risk_page()
        self._build_settings_page()
        self._build_diagnostics_page()
        self._no_hover_wheel_filter = _NoHoverWheelFilter(self)
        self._disable_hover_wheel()
        self._nav_buttons[0].setChecked(True)
        self._update_theme_labels()
        self._apply_theme()
        self._timer = QTimer(self)
        self._timer.setInterval(refresh_ms)
        self._timer.timeout.connect(self._refresh)
        self._min_live_poll_seconds: float = 30.0
        self._live_poll_timer = QTimer(self)
        self._live_poll_timer.timeout.connect(self._on_live_poll_tick)
        self._sync_live_poll_timer(
            float(self._research_interval.value())
            if hasattr(self, "_research_interval")
            else self._preferences.research_interval_seconds
        )
        self._init_system_tray()
        if self._data_root is not None:
            from trading_bot.portfolio_manager.windows_resilience import (
                consume_unclean_shutdown_notice,
            )

            reboot_notice = consume_unclean_shutdown_notice(self._data_root)
            if reboot_notice is not None and reboot_notice.detected:
                self._set_standby_status(reboot_notice.message)
                if self._ops_logger is not None:
                    self._ops_logger.log(
                        "UNEXPECTED_SHUTDOWN_DISARMED",
                        reboot_notice.message,
                    )
        if self._ops_logger is not None:
            mode_val = self._service.snapshot().operating_mode.value
            self._ops_logger.log(
                "APP_START",
                f"Portfolio Manager window opened (mode={mode_val}).",
            )
        self._refresh()
        self._timer.start()
        if (
            demo_mode == "simulation"
            or service.snapshot().operating_mode is OperatingMode.SYNTHETIC_SIMULATION
        ):
            self._load_simulation_status_async()

    def _create_page(self, object_name: str) -> QWidget:
        scroll = QScrollArea(self)
        scroll.setObjectName(object_name)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget(scroll)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 2, 8, 18)
        layout.setSpacing(14)
        scroll.setWidget(page)
        self._page_layouts.append(layout)
        self._page_scrolls.append(scroll)
        self._stack.addWidget(scroll)
        return scroll

    def _page_layout(self, index: int) -> QVBoxLayout:
        return self._page_layouts[index]

    def _card(self, title: str, parent: QWidget) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame(parent)
        frame.setObjectName("pmCard")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(8)
        heading = QLabel(title, frame)
        heading.setObjectName("pmCardTitle")
        layout.addWidget(heading)
        return frame, layout

    def _label(self, object_name: str, parent: QWidget) -> QLabel:
        label = QLabel(parent)
        label.setObjectName(object_name)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        return label

    def _build_overview_page(self) -> None:
        layout = self._page_layout(0)
        intro = self._label("pmOverviewIntro", self._pages[0])
        intro.setText(
            "Observed holdings, admitted evidence, and the current safety state."
        )
        layout.addWidget(intro)
        grid = QGridLayout()
        grid.setSpacing(12)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        portfolio, portfolio_layout = self._card("Portfolio value", self._pages[0])
        self._portfolio_summary = self._label("portfolioManagerTotals", portfolio)
        portfolio_layout.addWidget(self._portfolio_summary)
        self._portfolio_value_provenance = self._label(
            "pmPortfolioValueSource", portfolio
        )
        portfolio_layout.addWidget(self._portfolio_value_provenance)
        portfolio_layout.addStretch(1)
        portfolio.setMinimumHeight(108)
        grid.addWidget(portfolio, 0, 0)
        allocation, allocation_layout = self._card("Current allocation", self._pages[0])
        self._allocation_summary = self._label("portfolioManagerAllocation", allocation)
        self._allocation_chart = AllocationChart(allocation)
        allocation_layout.addWidget(self._allocation_summary)
        allocation_layout.addWidget(self._allocation_chart)
        grid.addWidget(allocation, 0, 1)
        decision, decision_layout = self._card("Latest decision", self._pages[0])
        self._overview_decision = self._label("pmOverviewLatestDecision", decision)
        decision_layout.addWidget(self._overview_decision)
        grid.addWidget(decision, 1, 0, 1, 2)
        performance, performance_layout = self._card(
            "Portfolio and benchmark performance", self._pages[0]
        )
        self._performance_summary = self._label(
            "portfolioManagerPerformance", performance
        )
        self._performance_chart = EvidenceLineChart(performance)
        performance_layout.addWidget(self._performance_summary)
        performance_layout.addWidget(self._performance_chart)
        grid.addWidget(performance, 2, 0, 1, 2)
        layout.addLayout(grid)
        self._overview_progress = self._label(
            "pmOverviewResearchProgress", self._pages[0]
        )
        layout.addWidget(self._overview_progress)
        layout.addStretch(1)

    def _empty_label(self, object_name: str, text: str, parent: QWidget) -> QLabel:
        label = self._label(object_name, parent)
        label.setProperty("pmEmptyState", True)
        label.setText(text)
        return label

    def _build_holdings_page(self) -> None:
        layout = self._page_layout(1)
        card, card_layout = self._card("Observed positions", self._pages[1])
        self._holdings = _table(
            (
                "Symbol",
                "Quantity",
                "Available to sell",
                "Average cost",
                "Price",
                "Market value",
                "Weight",
                "Unrealized P&L",
            ),
            card,
        )
        self._holdings.setObjectName("portfolioManagerHoldings")
        self._holdings.setAccessibleName("Observed holdings table")
        self._holdings_empty = self._empty_label(
            "pmHoldingsEmpty",
            "No observed positions yet. Start monitoring to observe holdings.",
            card,
        )
        card_layout.addWidget(self._holdings)
        card_layout.addWidget(self._holdings_empty)
        layout.addWidget(card)
        self._holdings_provenance = self._label("pmHoldingsProvenance", self._pages[1])
        layout.addWidget(self._holdings_provenance)
        layout.addStretch(1)

    def _build_research_page(self) -> None:
        layout = self._page_layout(2)
        research_card, research_layout = self._card(
            "Research and signal provenance", self._pages[2]
        )
        self._research_summary = self._label(
            "portfolioManagerResearchView", research_card
        )
        self._progress = self._label("portfolioManagerResearchProgress", research_card)
        self._lineage_summary = self._label("pmResearchLineage", research_card)
        self._strategy_pivot_advisory = self._label(
            "pmStrategyPivotAdvisory", research_card
        )
        self._research_lineage_table = _table(
            ("Evidence field", "Observed value"), research_card
        )
        self._research_lineage_table.setObjectName("pmResearchLineageTable")
        self._research_lineage_empty = self._empty_label(
            "pmResearchLineageEmpty",
            "No research lineage fields available yet.",
            research_card,
        )
        research_layout.addWidget(self._research_summary)
        research_layout.addWidget(self._progress)
        research_layout.addWidget(self._lineage_summary)
        research_layout.addWidget(self._strategy_pivot_advisory)
        self._run_research_now_button: QPushButton | None = None
        if self._auto_refresh_enabled and self._data_root is not None:
            self._run_research_now_button = QPushButton(
                "Run research evaluation", research_card
            )
            self._run_research_now_button.setObjectName("pmRunResearchNow")
            self._run_research_now_button.setToolTip(
                "Evaluate active vs. challenger strategies offline using "
                "admitted Alpaca bars (advisory only, zero orders)."
            )
            self._run_research_now_button.clicked.connect(
                self._trigger_after_hours_research
            )
            research_layout.addWidget(self._run_research_now_button)
        research_layout.addWidget(self._research_lineage_table)
        research_layout.addWidget(self._research_lineage_empty)
        layout.addWidget(research_card)
        self._recommendations_heading = QLabel("Decisions and reasons", self._pages[2])
        self._recommendations_heading.setObjectName(
            "portfolioManagerRecommendationsHeading"
        )
        self._recommendations = _table(
            (
                "Symbol",
                "Scope",
                "Action",
                "Target quantity",
                "Risk",
                "Evidence",
                "Rationale / diagnostics",
            ),
            self._pages[2],
        )
        self._recommendations.setObjectName("portfolioManagerRecommendations")
        self._recommendations_empty = self._empty_label(
            "pmRecommendationsEmpty",
            "No decisions evaluated yet. Start monitoring and research "
            "to generate decisions.",
            self._pages[2],
        )
        layout.addWidget(self._recommendations_heading)
        layout.addWidget(self._recommendations)
        layout.addWidget(self._recommendations_empty)
        self._arch149_heading = QLabel(
            "A149 ranked signals and hypothetical legs — diagnostic only",
            self._pages[2],
        )
        self._arch149_heading.setObjectName("portfolioManagerArch149Heading")
        self._arch149_summary = self._label(
            "portfolioManagerArch149Summary", self._pages[2]
        )
        self._arch149_details = self._label(
            "portfolioManagerArch149Details", self._pages[2]
        )
        self._arch149_details.setMinimumHeight(90)
        self._arch149_table = _table(
            (
                "Row",
                "Rank / ETF",
                "Score / Side",
                "Quantity / OPEN",
                "Status / explanation",
            ),
            self._pages[2],
        )
        self._arch149_table.setObjectName("portfolioManagerArch149Diagnostics")
        layout.addWidget(self._arch149_heading)
        layout.addWidget(self._arch149_summary)
        layout.addWidget(self._arch149_details)
        layout.addWidget(self._arch149_table)
        self._previews_heading = QLabel(
            "Plan preview — no brokerage dispatch", self._pages[2]
        )
        self._previews_heading.setObjectName("portfolioManagerPlanPreviewHeading")
        self._previews = _table(
            (
                "Symbol",
                "Side",
                "Quantity",
                "Reference price",
                "Plan status",
                "Reasons",
            ),
            self._pages[2],
        )
        self._previews.setObjectName("portfolioManagerPlanPreview")
        self._previews_empty = self._empty_label(
            "pmPreviewsEmpty",
            "No order plan preview legs for the current evaluation.",
            self._pages[2],
        )
        layout.addWidget(self._previews_heading)
        layout.addWidget(self._previews)
        layout.addWidget(self._previews_empty)
        layout.addStretch(1)

    def _build_activity_page(self) -> None:
        layout = self._page_layout(3)

        self._simulation_card, simulation_layout = self._card(
            "Execution review & synthetic simulation", self._pages[3]
        )
        self._simulation_card.setObjectName("pmSyntheticSimulationCard")
        self._execution_boundary_banner = self._label(
            "pmExecutionBoundaryBanner", self._simulation_card
        )
        self._execution_boundary_banner.setText(
            "FAKE SIMULATION ONLY — NOT A BROKERAGE OR LIVE ORDER. "
            "Explicit owner approval authorizes one local fake-only simulation."
        )
        simulation_layout.addWidget(self._execution_boundary_banner)

        state_row = QHBoxLayout()
        state_row.setSpacing(10)
        self._execution_state_badge = QLabel("No preview", self._simulation_card)
        self._execution_state_badge.setObjectName("pmExecutionStateBadge")
        self._execution_state_badge.setAccessibleName("Simulation execution state")
        self._execution_state_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._execution_state_badge.setFixedWidth(164)
        self._execution_state_badge.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        state_row.addWidget(self._execution_state_badge)
        self._simulation_action_message = self._label(
            "pmSimulationActionMessage", self._simulation_card
        )
        state_row.addWidget(self._simulation_action_message, 1)
        simulation_layout.addLayout(state_row)

        self._execution_review_panel = QFrame(self._simulation_card)
        self._execution_review_panel.setObjectName("pmExecutionReviewPanel")
        review_grid = QGridLayout(self._execution_review_panel)
        review_grid.setContentsMargins(12, 10, 12, 10)
        review_grid.setHorizontalSpacing(16)
        review_grid.setVerticalSpacing(6)
        review_specs = (
            ("_review_order", "pmReviewOrder", "Order"),
            ("_review_quantity", "pmReviewQuantity", "Quantity"),
            ("_review_price", "pmReviewPrice", "Reference price"),
            ("_review_order_value", "pmReviewOrderValue", "Estimated order value"),
            (
                "_review_current_allocation",
                "pmReviewCurrentAllocation",
                "Current allocation",
            ),
            (
                "_review_proposed_allocation",
                "pmReviewProposedAllocation",
                "Proposed allocation",
            ),
            (
                "_review_risk_disposition",
                "pmReviewRiskDisposition",
                "Risk disposition",
            ),
            ("_review_risk_reasons", "pmReviewRiskReasons", "Risk / blocking reasons"),
            ("_review_provenance", "pmReviewProvenance", "Synthetic provenance"),
            (
                "_review_preview_countdown",
                "pmReviewPreviewCountdown",
                "Preview validity",
            ),
            ("_review_auth_state", "pmReviewAuthState", "Authorization state"),
            (
                "_review_auth_countdown",
                "pmReviewAuthCountdown",
                "Authorization validity",
            ),
        )
        for index, (attr_name, object_name, caption) in enumerate(review_specs):
            row_idx = index // 2
            col_base = (index % 2) * 2
            caption_label = QLabel(caption, self._execution_review_panel)
            caption_label.setProperty("pmFieldCaption", True)
            value_label = self._label(object_name, self._execution_review_panel)
            value_label.setText("—")
            setattr(self, attr_name, value_label)
            review_grid.addWidget(caption_label, row_idx, col_base)
            review_grid.addWidget(value_label, row_idx, col_base + 1)
        review_grid.setColumnStretch(1, 1)
        review_grid.setColumnStretch(3, 1)
        review_grid.setColumnMinimumWidth(1, 150)
        review_grid.setColumnMinimumWidth(3, 150)
        self._review_preview_countdown.setMinimumWidth(120)
        self._review_auth_countdown.setMinimumWidth(120)
        simulation_layout.addWidget(self._execution_review_panel)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self._preview_simulation = QPushButton(
            "Build fresh preview", self._simulation_card
        )
        self._preview_simulation.setObjectName("pmPreviewSimulation")
        self._preview_simulation.setAccessibleName(
            "Build a fresh synthetic simulation preview"
        )
        self._authorize_simulation = QPushButton(
            "Authorize this preview", self._simulation_card
        )
        self._authorize_simulation.setObjectName("pmAuthorizeSimulation")
        self._authorize_simulation.setAccessibleName(
            "Authorize this exact synthetic preview"
        )
        self._dispatch_simulation = QPushButton(
            "Run fake simulation", self._simulation_card
        )
        self._dispatch_simulation.setObjectName("pmDispatchSimulation")
        self._dispatch_simulation.setAccessibleName(
            "Dispatch the authorized fake simulation"
        )
        for button in (
            self._preview_simulation,
            self._authorize_simulation,
            self._dispatch_simulation,
        ):
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            action_row.addWidget(button)
        action_row.addStretch(1)
        self._simulation_export = QPushButton(
            "Export synthetic status", self._simulation_card
        )
        self._simulation_export.setObjectName("portfolioManagerSimulationExportButton")
        self._simulation_export.clicked.connect(self._choose_simulation_status_export)
        action_row.addWidget(self._simulation_export)
        self._preview_simulation.clicked.connect(self._preview_synthetic_simulation)
        self._authorize_simulation.clicked.connect(self._authorize_synthetic_simulation)
        self._dispatch_simulation.clicked.connect(self._dispatch_synthetic_simulation)
        simulation_layout.addLayout(action_row)

        self._simulation_status_summary = self._label(
            "portfolioManagerSimulationStatus", self._simulation_card
        )
        self._simulation_status_table = _table(
            (
                "Symbol",
                "Side",
                "Status",
                "Recovery",
                "Filled / requested",
                "Terminal",
                "Account changed at",
                "Reconciliation",
            ),
            self._simulation_card,
        )
        self._simulation_status_table.setObjectName("portfolioManagerSimulationHistory")
        self._simulation_status_empty = self._empty_label(
            "pmSimulationHistoryEmpty",
            "No retained synthetic simulation intents yet.",
            self._simulation_card,
        )
        self._simulation_export_status = self._label(
            "portfolioManagerSimulationExport", self._simulation_card
        )
        simulation_layout.addWidget(self._simulation_status_summary)
        simulation_layout.addWidget(self._simulation_status_table)
        simulation_layout.addWidget(self._simulation_status_empty)
        simulation_layout.addWidget(self._simulation_export_status)
        layout.addWidget(self._simulation_card)
        self._simulation_card.hide()

        history_card, history_layout = self._card(
            "Decision and research history", self._pages[3]
        )
        self._history = _table(
            (
                "Time (PST)",
                "Strategy",
                "Status",
                "Target / Signal",
                "Universe",
                "Summary",
            ),
            history_card,
        )
        self._history.setObjectName("portfolioManagerHistory")
        self._history_empty = self._empty_label(
            "pmHistoryEmpty",
            "No decision history recorded yet. Start monitoring and research "
            "to record evaluations.",
            history_card,
        )
        history_layout.addWidget(self._history)
        history_layout.addWidget(self._history_empty)
        layout.addWidget(history_card)

        order_card, order_layout = self._card("Observed orders", self._pages[3])
        self._orders_heading = QLabel(
            "Visibility is limited to the observation's declared order scope.",
            order_card,
        )
        self._orders_heading.setObjectName("portfolioManagerObservedOrdersHeading")
        self._observed_orders = _table(
            (
                "Time (PST)",
                "Symbol",
                "Side",
                "Status",
                "Quantity",
                "Filled",
                "Owner",
                "Est. Notional",
            ),
            order_card,
        )
        self._observed_orders.setObjectName("portfolioManagerObservedOrders")
        self._observed_orders_empty = self._empty_label(
            "pmObservedOrdersEmpty",
            "No observed orders in the current scope.",
            order_card,
        )
        order_layout.addWidget(self._orders_heading)
        order_layout.addWidget(self._observed_orders)
        order_layout.addWidget(self._observed_orders_empty)
        layout.addWidget(order_card)

        supervised_card, supervised_layout = self._card(
            "Supervised live bot orders", self._pages[3]
        )
        supervised_card.setObjectName("pmSupervisedOrdersCard")
        self._supervised_orders_summary = self._label(
            "pmSupervisedOrdersSummary", supervised_card
        )
        self._supervised_orders = _table(
            (
                "Time (PST)",
                "Symbol",
                "Side",
                "Type",
                "Qty / Filled",
                "Notional",
                "Status",
                "Details",
            ),
            supervised_card,
        )
        self._supervised_orders.setObjectName("pmSupervisedOrdersTable")
        self._supervised_orders_empty = self._empty_label(
            "pmSupervisedOrdersEmpty",
            "No supervised live bot orders recorded for this account.",
            supervised_card,
        )
        supervised_layout.addWidget(self._supervised_orders_summary)
        supervised_layout.addWidget(self._supervised_orders)
        supervised_layout.addWidget(self._supervised_orders_empty)
        layout.addWidget(supervised_card)
        layout.addStretch(1)

    def _build_risk_page(self) -> None:
        layout = self._page_layout(4)
        risk_card, risk_layout = self._card("Risk controls", self._pages[4])
        self._risk_summary = self._label("portfolioManagerRiskSummary", risk_card)
        self._execution_authorization = self._label(
            "pmExecutionAuthorization", risk_card
        )
        risk_layout.addWidget(self._risk_summary)
        risk_layout.addWidget(self._execution_authorization)
        kill_switch_row = QHBoxLayout()
        kill_switch_row.setSpacing(10)
        self._kill_switch_status = self._label("pmKillSwitchStatus", risk_card)
        self._kill_switch_status.setAccessibleName("Supervised kill switch status")
        self._kill_switch_button = QPushButton("Engage kill switch", risk_card)
        self._kill_switch_button.setObjectName("pmKillSwitchButton")
        self._kill_switch_button.setAccessibleName(
            "Engage durable supervised execution kill switch"
        )
        self._kill_switch_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._kill_switch_button.clicked.connect(self._engage_kill_switch)
        self._reset_kill_switch_button = QPushButton("Reset kill switch", risk_card)
        self._reset_kill_switch_button.setObjectName("pmResetKillSwitchButton")
        self._reset_kill_switch_button.setAccessibleName(
            "Reset durable supervised execution kill switch"
        )
        self._reset_kill_switch_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._reset_kill_switch_button.clicked.connect(self._reset_kill_switch)
        self._reset_kill_switch_button.setEnabled(False)
        kill_switch_row.addWidget(self._kill_switch_status, 1)
        kill_switch_row.addWidget(self._kill_switch_button)
        kill_switch_row.addWidget(self._reset_kill_switch_button)
        risk_layout.addLayout(kill_switch_row)
        layout.addWidget(risk_card)
        if self._auto_refresh_enabled:
            pilot_card, pilot_layout = self._card(
                "Live execution controls", self._pages[4]
            )
            pilot_card.setObjectName("pmPilotCard")
            pilot_note = QLabel(
                "Real-money execution remains fail-closed. Arming live execution "
                "requires explicit hard caps, NYSE trading-window validation, "
                "clear kill switch, and confirmation before arming.",
                pilot_card,
            )
            pilot_note.setWordWrap(True)
            pilot_layout.addWidget(pilot_note)
            pilot_grid = QGridLayout()
            pilot_grid.setHorizontalSpacing(10)
            pilot_grid.setVerticalSpacing(6)

            pilot_grid.addWidget(QLabel("Live strategy", pilot_card), 0, 0)
            self._pilot_strategy = QComboBox(pilot_card)
            self._pilot_strategy.setObjectName("pmPilotStrategy")
            for strat in ("low_turn_dual_trend", "strategy_k", "balanced_top3"):
                self._pilot_strategy.addItem(
                    _STRATEGY_DROPDOWN_LABELS.get(strat, strat), strat
                )
            pidx = self._pilot_strategy.findData(self._preferences.shadow_strategy)
            if pidx >= 0:
                self._pilot_strategy.setCurrentIndex(pidx)
            pilot_grid.addWidget(self._pilot_strategy, 0, 1)

            self._pilot_order_cap_label = QLabel(
                f"Per-order cap (max ${PILOT_HARD_MAX_ORDER_NOTIONAL:.0f})",
                pilot_card,
            )
            pilot_grid.addWidget(self._pilot_order_cap_label, 1, 0)
            self._pilot_max_order = QDoubleSpinBox(pilot_card)
            self._pilot_max_order.setObjectName("pmPilotMaxOrder")
            self._pilot_max_order.setRange(1.0, float(PILOT_HARD_MAX_ORDER_NOTIONAL))
            self._pilot_max_order.setDecimals(2)
            self._pilot_max_order.setPrefix("$")
            self._pilot_max_order.setValue(50.0)
            pilot_grid.addWidget(self._pilot_max_order, 1, 1)

            self._pilot_session_cap_label = QLabel(
                f"Per-session cap (max ${PILOT_HARD_MAX_SESSION_NOTIONAL:.0f})",
                pilot_card,
            )
            pilot_grid.addWidget(self._pilot_session_cap_label, 2, 0)
            self._pilot_max_session = QDoubleSpinBox(pilot_card)
            self._pilot_max_session.setObjectName("pmPilotMaxSession")
            self._pilot_max_session.setRange(
                1.0, float(PILOT_HARD_MAX_SESSION_NOTIONAL)
            )
            self._pilot_max_session.setDecimals(2)
            self._pilot_max_session.setPrefix("$")
            self._pilot_max_session.setValue(100.0)
            pilot_grid.addWidget(self._pilot_max_session, 2, 1)

            self._pilot_max_orders_label = QLabel(
                f"Max orders/session (max {PILOT_HARD_MAX_ORDERS_PER_SESSION})",
                pilot_card,
            )
            pilot_grid.addWidget(self._pilot_max_orders_label, 3, 0)
            self._pilot_max_orders = QSpinBox(pilot_card)
            self._pilot_max_orders.setObjectName("pmPilotMaxOrders")
            self._pilot_max_orders.setRange(1, PILOT_HARD_MAX_ORDERS_PER_SESSION)
            initial_pilot_strat = str(
                self._pilot_strategy.currentData() or "strategy_k"
            )
            self._pilot_max_orders.setValue(
                min(
                    PILOT_HARD_MAX_ORDERS_PER_SESSION,
                    _RECOMMENDED_ORDERS_BY_STRATEGY.get(initial_pilot_strat, 2),
                )
            )
            self._pilot_strategy.currentIndexChanged.connect(
                self._on_pilot_strategy_changed
            )
            pilot_grid.addWidget(self._pilot_max_orders, 3, 1)

            pilot_layout.addLayout(pilot_grid)
            pilot_btn_row = QHBoxLayout()
            pilot_btn_row.setSpacing(8)
            self._pilot_prime_live_button = QPushButton(
                "Prime live (next open)", pilot_card
            )
            self._pilot_prime_live_button.setObjectName("pmPilotPrimeLive")
            self._pilot_prime_live_button.clicked.connect(
                self._trigger_pilot_prime_live
            )
            pilot_btn_row.addWidget(self._pilot_prime_live_button)

            self._pilot_disarm_standby_button = QPushButton(
                "Disarm standby", pilot_card
            )
            self._pilot_disarm_standby_button.setObjectName("pmPilotDisarmStandby")
            self._pilot_disarm_standby_button.setEnabled(False)
            self._pilot_disarm_standby_button.clicked.connect(
                self._trigger_pilot_disarm_standby
            )
            pilot_btn_row.addWidget(self._pilot_disarm_standby_button)

            days = DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS
            self._continuous_live_button = QPushButton(
                f"Start continuous live ({days}-day check-in)",
                pilot_card,
            )
            self._continuous_live_button.setObjectName("pmStartContinuousLive")
            self._continuous_live_button.clicked.connect(self._toggle_continuous_live)
            pilot_btn_row.addWidget(self._continuous_live_button)

            self._pilot_cancel_orders_button = QPushButton(
                "Cancel open bot orders", pilot_card
            )
            self._pilot_cancel_orders_button.setObjectName("pmPilotCancelOrders")
            self._pilot_cancel_orders_button.clicked.connect(
                self._trigger_pilot_cancel_orders
            )
            pilot_btn_row.addWidget(self._pilot_cancel_orders_button)

            self._pilot_save_caps_button = QPushButton("Save caps", pilot_card)
            self._pilot_save_caps_button.setObjectName("pmPilotSaveCaps")
            self._pilot_save_caps_button.setToolTip(
                "Save per-order cap, per-session cap, max orders, and "
                "graduation policy to disk."
            )
            self._pilot_save_caps_button.setEnabled(self._data_root is not None)
            self._pilot_save_caps_button.clicked.connect(
                self._save_graduation_policy_clicked
            )
            pilot_btn_row.addWidget(self._pilot_save_caps_button)
            pilot_btn_row.addStretch(1)
            pilot_layout.addLayout(pilot_btn_row)

            self._pilot_status_label = self._label("pmPilotStatus", pilot_card)
            self._pilot_status_label.setText(
                "Live execution disarmed (0 orders placed)."
            )
            pilot_layout.addWidget(self._pilot_status_label)
            self._continuous_live_status_label = self._label(
                "pmContinuousLiveStatus", pilot_card
            )
            self._continuous_live_status_label.setText(
                f"Continuous live supervisor disarmed ({days}-day re-confirmation)."
            )
            pilot_layout.addWidget(self._continuous_live_status_label)
            self._risk_peer_reserve_label = self._label(
                "pmRiskPeerBotReserve", pilot_card
            )
            self._risk_peer_reserve_label.setText(
                self._format_peer_bot_reserve_summary(Decimal("0"))
            )
            pilot_layout.addWidget(self._risk_peer_reserve_label)
            layout.addWidget(pilot_card)
        if self._auto_refresh_enabled and self._data_root is not None:
            try:
                grad_policy = load_graduation_policy(self._data_root)
            except LiveGraduationPolicyError:
                grad_policy = LiveGraduationPolicy()
            grad_card, grad_layout = self._card(
                "Live graduation policy & circuit breaker", self._pages[4]
            )
            grad_card.setObjectName("pmGraduationPolicyCard")
            grad_grid = QGridLayout()
            grad_grid.setHorizontalSpacing(12)
            grad_grid.setVerticalSpacing(6)

            grad_grid.addWidget(QLabel("Risk tier", grad_card), 0, 0)
            self._grad_tier_combo = QComboBox(grad_card)
            self._grad_tier_combo.setObjectName("pmGradTierCombo")
            self._grad_tier_combo.addItem(
                "Micro-Pilot ($50/$100 default, $250/$500 max)",
                LivePolicyTier.MICRO_PILOT.value,
            )
            self._grad_tier_combo.addItem(
                "Scaled Portfolio (% of equity + dollar ceiling)",
                LivePolicyTier.SCALED_PORTFOLIO.value,
            )
            tier_idx = self._grad_tier_combo.findData(grad_policy.tier.value)
            if tier_idx >= 0:
                self._grad_tier_combo.setCurrentIndex(tier_idx)
            grad_grid.addWidget(self._grad_tier_combo, 0, 1)

            grad_grid.addWidget(QLabel("Drawdown breaker (%)", grad_card), 1, 0)
            self._grad_breaker_spin = QDoubleSpinBox(grad_card)
            self._grad_breaker_spin.setObjectName("pmGradBreakerSpin")
            self._grad_breaker_spin.setRange(1.0, 30.0)
            self._grad_breaker_spin.setDecimals(1)
            self._grad_breaker_spin.setSingleStep(1.0)
            self._grad_breaker_spin.setValue(
                float(grad_policy.drawdown_circuit_breaker_pct)
            )
            grad_grid.addWidget(self._grad_breaker_spin, 1, 1)

            grad_grid.addWidget(QLabel("Arming validity (days)", grad_card), 2, 0)
            self._grad_arming_days_spin = QSpinBox(grad_card)
            self._grad_arming_days_spin.setObjectName("pmGradArmingDaysSpin")
            self._grad_arming_days_spin.setRange(1, 30)
            self._grad_arming_days_spin.setValue(grad_policy.arming_validity_days)
            grad_grid.addWidget(self._grad_arming_days_spin, 2, 1)

            grad_grid.addWidget(QLabel("Max order (% equity)", grad_card), 3, 0)
            self._grad_order_pct_spin = QDoubleSpinBox(grad_card)
            self._grad_order_pct_spin.setObjectName("pmGradOrderPctSpin")
            self._grad_order_pct_spin.setRange(1.0, 50.0)
            self._grad_order_pct_spin.setDecimals(1)
            self._grad_order_pct_spin.setValue(float(grad_policy.max_order_equity_pct))
            grad_grid.addWidget(self._grad_order_pct_spin, 3, 1)

            grad_grid.addWidget(
                QLabel("Max daily turnover (% equity)", grad_card), 4, 0
            )
            self._grad_turnover_pct_spin = QDoubleSpinBox(grad_card)
            self._grad_turnover_pct_spin.setObjectName("pmGradTurnoverPctSpin")
            self._grad_turnover_pct_spin.setRange(1.0, 100.0)
            self._grad_turnover_pct_spin.setDecimals(1)
            self._grad_turnover_pct_spin.setValue(
                float(grad_policy.max_daily_turnover_pct)
            )
            grad_grid.addWidget(self._grad_turnover_pct_spin, 4, 1)

            self._grad_tier_combo.currentIndexChanged.connect(
                self._on_grad_tier_combo_changed
            )

            grad_layout.addLayout(grad_grid)
            self._save_grad_policy_button = QPushButton(
                "Save graduation policy", grad_card
            )
            self._save_grad_policy_button.setObjectName("pmSaveGraduationPolicy")
            self._save_grad_policy_button.clicked.connect(
                self._save_graduation_policy_clicked
            )
            grad_layout.addWidget(self._save_grad_policy_button)
            self._grad_policy_status = self._label("pmGradPolicyStatus", grad_card)
            self._grad_policy_status.setText(
                f"Active policy: {grad_policy.tier.value} · caps "
                f"${grad_policy.max_order_notional_usd:,.2f}/order, "
                f"${grad_policy.max_session_notional_usd:,.2f}/session, "
                f"max {grad_policy.max_orders_per_session} orders · breaker "
                f"{grad_policy.drawdown_circuit_breaker_pct}% · arming "
                f"{grad_policy.arming_validity_days}d."
            )
            grad_layout.addWidget(self._grad_policy_status)
            self._grad_breaker_live_status = self._label(
                "pmGradBreakerLiveStatus", grad_card
            )
            self._grad_breaker_live_status.setText(
                "Drawdown monitor: awaiting live equity observation."
            )
            grad_layout.addWidget(self._grad_breaker_live_status)
            layout.addWidget(grad_card)
            self._apply_graduation_cap_ceilings(grad_policy, restore_values=True)

        qualification_card, qualification_layout = self._card(
            "Operating composition and qualification", self._pages[4]
        )
        self._qualification_table = _table(
            ("Operating composition", "Status", "Boundary and current reasons"),
            qualification_card,
        )
        self._qualification_table.setObjectName("pmQualificationTable")
        self._dependencies_summary = self._label(
            "portfolioManagerDependencies", qualification_card
        )
        qualification_layout.addWidget(self._qualification_table)
        qualification_layout.addWidget(self._dependencies_summary)
        layout.addWidget(qualification_card)
        reconciliation_card, reconciliation_layout = self._card(
            "Reconciliation", self._pages[4]
        )
        self._reconciliation_summary = self._label(
            "portfolioManagerReconciliation", reconciliation_card
        )
        reconciliation_layout.addWidget(self._reconciliation_summary)
        layout.addWidget(reconciliation_card)

        layout.addStretch(1)

    def _build_settings_page(self) -> None:
        layout = self._page_layout(5)
        mode_card, mode_layout = self._card("Operating mode", self._pages[5])
        self._mode_summary = self._label("portfolioManagerMode", mode_card)
        mode_help = self._label("pmModeSettingsHelp", mode_card)
        mode_help.setText(
            "Changing mode requires stopped workers. The app always boots "
            "safely disarmed in Read-Only Shadow; arm supervised live "
            "execution from Risk & Safety."
        )
        mode_layout.addWidget(self._mode_summary)
        mode_layout.addWidget(mode_help)
        layout.addWidget(mode_card)
        cadence_card, cadence_layout = self._card(
            "Local UI poll interval (live auto-refresh)", self._pages[5]
        )
        cadence_help = QLabel(
            "0 = manual only. Values > 0 automatically refresh read-only "
            "Robinhood balances, positions, and quotes on this cadence "
            "(min 30 s, 0 orders). Weekly AI strategy research runs "
            "automatically after market close.",
            cadence_card,
        )
        cadence_help.setWordWrap(True)
        self._research_interval = QDoubleSpinBox(cadence_card)
        self._research_interval.setObjectName("portfolioManagerResearchInterval")
        self._research_interval.setRange(0.0, 3600.0)
        self._research_interval.setDecimals(2)
        self._research_interval.setSingleStep(1.0)
        self._research_interval.setSuffix(" s")
        initial_interval = (
            self._service.research_interval
            if self._service.research_interval > 0.0
            else self._preferences.research_interval_seconds
        )
        if initial_interval != self._service.research_interval:
            self._service.set_research_interval(initial_interval)
        self._research_interval.setValue(initial_interval)
        self._research_interval.setAccessibleName(
            "Process-local research cadence in seconds"
        )
        self._research_interval.valueChanged.connect(self._set_research_interval)
        self._live_poll_status = QLabel("", cadence_card)
        self._live_poll_status.setObjectName("pmLivePollStatus")
        self._live_poll_status.setWordWrap(True)
        cadence_layout.addWidget(cadence_help)
        cadence_layout.addWidget(self._research_interval)
        cadence_layout.addWidget(self._live_poll_status)
        layout.addWidget(cadence_card)
        theme_card, theme_layout = self._card(
            "Appearance and accessibility", self._pages[5]
        )
        self._settings_theme_button = QPushButton("Toggle theme", theme_card)
        self._settings_theme_button.setObjectName("pmSettingsThemeToggle")
        self._settings_theme_button.clicked.connect(self._toggle_theme)
        theme_layout.addWidget(self._settings_theme_button)
        layout.addWidget(theme_card)
        if self._auto_refresh_enabled:
            pref_card, pref_layout = self._card(
                "Strategy and live-refresh defaults", self._pages[5]
            )
            pref_grid = QGridLayout()
            pref_grid.setHorizontalSpacing(10)
            pref_grid.setVerticalSpacing(6)
            pref_grid.addWidget(QLabel("Default strategy", pref_card), 0, 0)
            self._pref_strategy = QComboBox(pref_card)
            self._pref_strategy.setObjectName("pmPrefStrategy")
            for strat in (
                "low_turn_dual_trend",
                "strategy_k",
                "balanced_top3",
                "a149",
            ):
                self._pref_strategy.addItem(
                    _STRATEGY_DROPDOWN_LABELS.get(strat, strat), strat
                )
            strat_idx = self._pref_strategy.findData(self._preferences.shadow_strategy)
            if strat_idx >= 0:
                self._pref_strategy.setCurrentIndex(strat_idx)
            pref_grid.addWidget(self._pref_strategy, 0, 1)

            pref_grid.addWidget(QLabel("ETF universe", pref_card), 1, 0)
            self._pref_universe = QLineEdit(self._preferences.universe_csv, pref_card)
            self._pref_universe.setObjectName("pmPrefUniverse")
            pref_grid.addWidget(self._pref_universe, 1, 1)

            pref_grid.addWidget(QLabel("Withdrawal reserve (%)", pref_card), 2, 0)
            self._pref_reserve = QDoubleSpinBox(pref_card)
            self._pref_reserve.setObjectName("pmPrefReservePct")
            self._pref_reserve.setRange(0.0, 50.0)
            self._pref_reserve.setDecimals(1)
            self._pref_reserve.setSingleStep(1.0)
            self._pref_reserve.setSuffix(" %")
            self._pref_reserve.setValue(float(self._preferences.withdrawal_reserve_pct))
            pref_grid.addWidget(self._pref_reserve, 2, 1)

            pref_grid.addWidget(QLabel("NYSE open buffer (min)", pref_card), 3, 0)
            self._pref_open_buffer = QSpinBox(pref_card)
            self._pref_open_buffer.setObjectName("pmPrefOpenBuffer")
            self._pref_open_buffer.setRange(0, 179)
            self._pref_open_buffer.setValue(self._preferences.open_buffer_minutes)
            pref_grid.addWidget(self._pref_open_buffer, 3, 1)

            pref_grid.addWidget(QLabel("NYSE close buffer (min)", pref_card), 4, 0)
            self._pref_close_buffer = QSpinBox(pref_card)
            self._pref_close_buffer.setObjectName("pmPrefCloseBuffer")
            self._pref_close_buffer.setRange(0, 179)
            self._pref_close_buffer.setValue(self._preferences.close_buffer_minutes)
            pref_grid.addWidget(self._pref_close_buffer, 4, 1)

            self._pref_whole_shares = QCheckBox(
                "Whole shares only (disable fractional shares)", pref_card
            )
            self._pref_whole_shares.setObjectName("pmPrefWholeSharesOnly")
            self._pref_whole_shares.setChecked(self._preferences.whole_shares_only)
            pref_grid.addWidget(self._pref_whole_shares, 5, 0, 1, 2)

            pref_grid.addWidget(QLabel("Bot 2 coexistence reserve", pref_card), 6, 0)
            self._pref_peer_mode = QComboBox(pref_card)
            self._pref_peer_mode.setObjectName("pmPrefPeerBotReserveMode")
            self._pref_peer_mode.addItem(
                "Auto-sync from Bot 2 (bot2_preferences.json)", "auto_bot2"
            )
            self._pref_peer_mode.addItem("Manual Bot 2 reserve", "manual")
            self._pref_peer_mode.addItem("Off (single-bot full account)", "off")
            peer_mode_idx = self._pref_peer_mode.findData(
                self._preferences.peer_bot_reserve_mode
            )
            if peer_mode_idx >= 0:
                self._pref_peer_mode.setCurrentIndex(peer_mode_idx)
            pref_grid.addWidget(self._pref_peer_mode, 6, 1)

            pref_grid.addWidget(QLabel("Manual Bot 2 reserve (%)", pref_card), 7, 0)
            self._pref_peer_pct = QDoubleSpinBox(pref_card)
            self._pref_peer_pct.setObjectName("pmPrefPeerBotReservePct")
            self._pref_peer_pct.setRange(0.0, 90.0)
            self._pref_peer_pct.setDecimals(1)
            self._pref_peer_pct.setSingleStep(5.0)
            self._pref_peer_pct.setSuffix(" %")
            self._pref_peer_pct.setValue(float(self._preferences.peer_bot_reserve_pct))
            pref_grid.addWidget(self._pref_peer_pct, 7, 1)

            pref_grid.addWidget(QLabel("Manual Bot 2 cap ($0 = none)", pref_card), 8, 0)
            self._pref_peer_cap = QDoubleSpinBox(pref_card)
            self._pref_peer_cap.setObjectName("pmPrefPeerBotReserveCapUsd")
            self._pref_peer_cap.setRange(0.0, 1_000_000.0)
            self._pref_peer_cap.setDecimals(2)
            self._pref_peer_cap.setSingleStep(100.0)
            self._pref_peer_cap.setPrefix("$")
            self._pref_peer_cap.setValue(
                float(self._preferences.peer_bot_reserve_cap_usd)
                if self._preferences.peer_bot_reserve_cap_usd is not None
                else 0.0
            )
            pref_grid.addWidget(self._pref_peer_cap, 8, 1)

            self._pref_peer_mode.currentIndexChanged.connect(
                self._sync_peer_reserve_controls
            )
            self._pref_peer_pct.valueChanged.connect(
                lambda _v: self._update_peer_reserve_labels()
            )
            self._pref_peer_cap.valueChanged.connect(
                lambda _v: self._update_peer_reserve_labels()
            )

            pref_layout.addLayout(pref_grid)
            self._pref_peer_summary = self._label("pmPeerBotReserveSummary", pref_card)
            pref_layout.addWidget(self._pref_peer_summary)
            self._sync_peer_reserve_controls()
            self._save_preferences_button = QPushButton("Save preferences", pref_card)
            self._save_preferences_button.setObjectName("pmSavePreferences")
            self._save_preferences_button.clicked.connect(
                self._save_preferences_clicked
            )
            pref_layout.addWidget(self._save_preferences_button)
            self._preferences_status = self._label("pmPreferencesStatus", pref_card)
            pref_layout.addWidget(self._preferences_status)
            layout.addWidget(pref_card)
        if self._data_root is not None:
            discord_card, discord_layout = self._card(
                "Discord alerts (optional)", self._pages[5]
            )
            discord_card.setObjectName("pmDiscordAlertCard")
            discord_help = self._label("pmDiscordAlertsHelp", discord_card)
            discord_help.setText(
                "Optional off-desk alerts for daily summaries, pre-open OAuth "
                "warnings, weekly arming expiry, and critical halts. Stored "
                "exclusively in Windows Credential Manager (never in config files)."
            )
            discord_layout.addWidget(discord_help)
            self._discord_webhook_input = QLineEdit(discord_card)
            self._discord_webhook_input.setObjectName("pmDiscordWebhookInput")
            self._discord_webhook_input.setEchoMode(QLineEdit.EchoMode.Password)
            self._discord_webhook_input.setPlaceholderText(
                "https://discord.com/api/webhooks/..."
            )
            discord_layout.addWidget(self._discord_webhook_input)
            discord_buttons = QHBoxLayout()
            discord_buttons.setSpacing(8)
            self._save_discord_webhook_button = QPushButton(
                "Save webhook", discord_card
            )
            self._save_discord_webhook_button.setObjectName("pmSaveDiscordWebhook")
            self._save_discord_webhook_button.clicked.connect(
                self._save_discord_webhook_clicked
            )
            discord_buttons.addWidget(self._save_discord_webhook_button)
            self._test_discord_webhook_button = QPushButton("Test alert", discord_card)
            self._test_discord_webhook_button.setObjectName("pmTestDiscordWebhook")
            self._test_discord_webhook_button.clicked.connect(
                self._test_discord_webhook_clicked
            )
            discord_buttons.addWidget(self._test_discord_webhook_button)
            self._remove_discord_webhook_button = QPushButton(
                "Remove webhook", discord_card
            )
            self._remove_discord_webhook_button.setObjectName("pmRemoveDiscordWebhook")
            self._remove_discord_webhook_button.clicked.connect(
                self._remove_discord_webhook_clicked
            )
            discord_buttons.addWidget(self._remove_discord_webhook_button)
            discord_buttons.addStretch(1)
            discord_layout.addLayout(discord_buttons)
            self._discord_status_label = self._label(
                "pmDiscordAlertStatus", discord_card
            )
            self._discord_secret_store = DiscordWebhookSecretStore()
            self._discord_status_label.setText(
                "Status: Configured in Windows Credential Manager."
                if self._discord_secret_store.is_configured()
                else "Status: Not configured."
            )
            discord_layout.addWidget(self._discord_status_label)
            layout.addWidget(discord_card)

            startup_card, startup_layout = self._card(
                "Windows startup (optional)", self._pages[5]
            )
            startup_card.setObjectName("pmStartupCard")
            startup_help = self._label("pmStartupHelp", startup_card)
            startup_help.setText(
                "Optionally launch Portfolio Manager automatically when you sign "
                "into Windows. Always boots safely disarmed in Read-Only / Shadow "
                "mode (never auto-arms live execution)."
            )
            startup_layout.addWidget(startup_help)
            self._startup_toggle_checkbox = QCheckBox(
                "Launch at Windows login (Read-Only / Shadow)", startup_card
            )
            self._startup_toggle_checkbox.setObjectName("pmStartupToggle")
            try:
                startup_installed = is_startup_shortcut_installed()
            except Exception:  # noqa: BLE001
                startup_installed = False
            self._startup_toggle_checkbox.setChecked(startup_installed)
            self._startup_toggle_checkbox.toggled.connect(
                self._on_windows_startup_toggled
            )
            startup_layout.addWidget(self._startup_toggle_checkbox)
            self._startup_status_label = self._label("pmStartupStatus", startup_card)
            self._startup_status_label.setText(
                "Status: Enabled (starts safely disarmed at login)."
                if startup_installed
                else "Status: Disabled."
            )
            startup_layout.addWidget(self._startup_status_label)
            layout.addWidget(startup_card)
        layout.addStretch(1)

    def _build_diagnostics_page(self) -> None:
        layout = self._page_layout(6)
        layout.setSpacing(14)

        worker_card, worker_layout = self._card("Worker health", self._pages[6])
        worker_layout.setSpacing(8)
        self._worker_health = self._label("portfolioManagerWorkerHealth", worker_card)
        worker_layout.addWidget(self._worker_health)
        layout.addWidget(worker_card)

        sources_card, sources_layout = self._card(
            "Data and dependency diagnostics", self._pages[6]
        )
        sources_layout.setSpacing(10)
        self._diagnostics_summary = self._label("pmDiagnosticsSummary", sources_card)
        sources_layout.addWidget(self._diagnostics_summary)
        self._oauth_expiry_label = self._label("pmOAuthExpiryStatus", sources_card)
        sources_layout.addWidget(self._oauth_expiry_label)
        self._trading_window_label = self._label("pmTradingWindowStatus", sources_card)
        sources_layout.addWidget(self._trading_window_label)
        self._reconnect_robinhood_button: QPushButton | None = None
        self._oauth_reconnect_label: QLabel | None = None
        if self._auto_refresh_enabled or self._oauth_reconnect_fn is not None:
            reconnect_row = QHBoxLayout()
            reconnect_row.setSpacing(10)
            self._reconnect_robinhood_button = QPushButton(
                "Reconnect Robinhood OAuth", sources_card
            )
            self._reconnect_robinhood_button.setObjectName("pmReconnectRobinhood")
            self._reconnect_robinhood_button.clicked.connect(
                self._trigger_oauth_reconnect
            )
            reconnect_row.addWidget(self._reconnect_robinhood_button)
            self._oauth_reconnect_label = self._label(
                "pmOAuthReconnectStatus", sources_card
            )
            reconnect_row.addWidget(self._oauth_reconnect_label, 1)
            sources_layout.addLayout(reconnect_row)
        layout.addWidget(sources_card)

        logs_card, logs_layout = self._card(
            "Operational logs & data folder (Pacific Time)", self._pages[6]
        )
        logs_card.setObjectName("pmLogsCard")
        logs_layout.setSpacing(10)
        logs_actions = QHBoxLayout()
        logs_actions.setSpacing(10)
        self._open_data_folder_button = QPushButton("Open Data Folder", logs_card)
        self._open_data_folder_button.setObjectName("pmOpenDataFolder")
        self._open_data_folder_button.setEnabled(self._data_root is not None)
        self._open_data_folder_button.clicked.connect(self._open_data_folder)
        logs_actions.addWidget(self._open_data_folder_button)
        self._verify_backup_button = QPushButton("Verify Latest Backup", logs_card)
        self._verify_backup_button.setObjectName("pmVerifyLatestBackup")
        self._verify_backup_button.setEnabled(self._data_root is not None)
        self._verify_backup_button.clicked.connect(self._verify_latest_backup_clicked)
        logs_actions.addWidget(self._verify_backup_button)
        self._export_diagnostics_button = QPushButton(
            "Export Redacted Diagnostics", logs_card
        )
        self._export_diagnostics_button.setObjectName("pmExportDiagnosticsBundle")
        self._export_diagnostics_button.setEnabled(self._data_root is not None)
        self._export_diagnostics_button.clicked.connect(
            self._export_diagnostics_bundle_clicked
        )
        logs_actions.addWidget(self._export_diagnostics_button)
        logs_actions.addStretch(1)
        logs_layout.addLayout(logs_actions)
        self._diagnostics_action_status = self._label(
            "pmDiagnosticsActionStatus", logs_card
        )
        logs_layout.addWidget(self._diagnostics_action_status)
        self._recent_logs_viewer = QPlainTextEdit(logs_card)
        self._recent_logs_viewer.setObjectName("pmRecentLogsViewer")
        self._recent_logs_viewer.setReadOnly(True)
        self._recent_logs_viewer.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._recent_logs_viewer.setMaximumBlockCount(200)
        self._recent_logs_viewer.setMinimumHeight(220)
        self._recent_logs_viewer.setPlaceholderText(
            "No operational log entries recorded yet."
        )
        self._logs_wheel_filter = _ContainScrollWheelFilter(self._recent_logs_viewer)
        self._recent_logs_viewer.viewport().installEventFilter(self._logs_wheel_filter)
        logs_layout.addWidget(self._recent_logs_viewer)
        layout.addWidget(logs_card)
        layout.addStretch(1)

    def _init_system_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(self)
        tray.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon))
        tray.setToolTip("Portfolio Manager (Read-Only Shadow)")
        menu = QMenu(self)
        show_action = QAction("Show Window", self)
        show_action.triggered.connect(self._restore_from_tray)
        menu.addAction(show_action)
        kill_action = QAction("Engage Kill Switch", self)
        kill_action.triggered.connect(self._trigger_emergency_kill_switch)
        menu.addAction(kill_action)
        menu.addSeparator()
        quit_action = QAction("Quit Safely", self)
        quit_action.triggered.connect(self.close)
        menu.addAction(quit_action)
        tray.setContextMenu(menu)
        tray.show()
        self._tray_icon = tray

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _send_discord_alert_async(
        self,
        *,
        category: AlertCategory,
        severity: AlertSeverity,
        title: str,
        message: str,
    ) -> None:
        if self._pilot_prime_live_fn is not None and not hasattr(
            self, "_discord_secret_store"
        ):
            return
        from threading import Thread

        store = getattr(self, "_discord_secret_store", DiscordWebhookSecretStore())
        notifier = DiscordAlertNotifier(secret_store=store)
        event = AlertEvent(
            category=category,
            severity=severity,
            title=title,
            message=message,
        )

        def _deliver() -> None:
            notifier.send_alert(event)

        Thread(target=_deliver, name="pm-discord-alert", daemon=True).start()

    def _notify_tray(self, title: str, message: str, *, critical: bool = False) -> None:
        if self._ops_logger is not None:
            self._ops_logger.log(
                "ALERT" if critical else "NOTIFY",
                f"{title}: {message}",
                level="WARNING" if critical else "INFO",
            )
        if self._tray_icon is not None and self._tray_icon.isVisible():
            icon = (
                QSystemTrayIcon.MessageIcon.Critical
                if critical
                else QSystemTrayIcon.MessageIcon.Information
            )
            self._tray_icon.showMessage(title, message, icon, 6000)

    def _open_data_folder(self) -> None:
        if self._data_root is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._data_root)))

    def _disable_hover_wheel(self) -> None:
        """Disable hover-only wheel mutation on all dropdowns and spinboxes."""
        for widget_cls in (QComboBox, QSpinBox, QDoubleSpinBox):
            for widget in self.findChildren(widget_cls):
                widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                widget.installEventFilter(self._no_hover_wheel_filter)

    def _on_pilot_strategy_changed(self) -> None:
        if not hasattr(self, "_pilot_strategy") or not hasattr(
            self, "_pilot_max_orders"
        ):
            return
        strat = str(self._pilot_strategy.currentData() or "")
        ceiling = self._pilot_max_orders.maximum()
        is_scaled = ceiling > PILOT_HARD_MAX_ORDERS_PER_SESSION
        rec_map = (
            _SCALED_RECOMMENDED_ORDERS_BY_STRATEGY
            if is_scaled
            else _RECOMMENDED_ORDERS_BY_STRATEGY
        )
        recommended = rec_map.get(strat)
        if recommended is not None:
            self._pilot_max_orders.setValue(min(ceiling, recommended))

    def _on_grad_tier_combo_changed(self) -> None:
        if not hasattr(self, "_grad_tier_combo") or not hasattr(
            self, "_pilot_max_order"
        ):
            return
        try:
            selected_tier = LivePolicyTier(str(self._grad_tier_combo.currentData()))
        except ValueError:
            return
        preview_policy = (
            LiveGraduationPolicy(
                tier=LivePolicyTier.SCALED_PORTFOLIO,
                max_order_notional_usd=Decimal("5000.00"),
                max_session_notional_usd=Decimal("10000.00"),
                max_orders_per_session=8,
                arming_validity_days=int(self._grad_arming_days_spin.value()),
            )
            if selected_tier is LivePolicyTier.SCALED_PORTFOLIO
            else LiveGraduationPolicy(
                tier=LivePolicyTier.MICRO_PILOT,
                max_order_notional_usd=Decimal("50.00"),
                max_session_notional_usd=Decimal("100.00"),
                max_orders_per_session=4,
                arming_validity_days=int(self._grad_arming_days_spin.value()),
            )
        )
        self._apply_graduation_cap_ceilings(preview_policy, restore_values=False)

    def _on_windows_startup_toggled(self, checked: bool) -> None:
        if self._data_root is None:
            return
        try:
            if checked:
                exe_path = (
                    Path(sys.executable)
                    if getattr(sys, "frozen", False)
                    else Path(r"F:\AI\PortfolioManager\PortfolioManager.exe")
                )
                install_startup_shortcut(exe_path, data_root=self._data_root)
                self._startup_status_label.setText(
                    "Status: Enabled (starts safely disarmed at login)."
                )
            else:
                remove_startup_shortcut()
                self._startup_status_label.setText("Status: Disabled.")
        except Exception as exc:  # noqa: BLE001
            self._startup_status_label.setText(f"Startup update failed: {exc}")
            self._startup_toggle_checkbox.blockSignals(True)
            self._startup_toggle_checkbox.setChecked(not checked)
            self._startup_toggle_checkbox.blockSignals(False)

    def _save_discord_webhook_clicked(self) -> None:
        raw = self._discord_webhook_input.text().strip()
        try:
            self._discord_secret_store.save_webhook_url(raw)
        except DiscordAlertError as exc:
            self._discord_status_label.setText(f"Invalid webhook: {exc}")
            return
        self._discord_webhook_input.clear()
        self._discord_status_label.setText(
            "Status: Saved in Windows Credential Manager (never stored in config)."
        )

    def _test_discord_webhook_clicked(self) -> None:
        notifier = DiscordAlertNotifier(secret_store=self._discord_secret_store)
        result = notifier.send_test_alert()
        if result.sent:
            self._discord_status_label.setText(
                f"Test alert delivered (HTTP {result.status_code})."
            )
        elif result.skipped:
            self._discord_status_label.setText(
                "Test alert skipped: no Discord webhook configured."
            )
        else:
            self._discord_status_label.setText(
                f"Test alert failed: {result.error or 'unknown error'}"
            )

    def _remove_discord_webhook_clicked(self) -> None:
        try:
            removed = self._discord_secret_store.delete_webhook_url()
        except DiscordAlertError as exc:
            self._discord_status_label.setText(f"Remove failed: {exc}")
            return
        self._discord_webhook_input.clear()
        self._discord_status_label.setText(
            "Status: Webhook removed from Windows Credential Manager."
            if removed
            else "Status: Not configured."
        )

    def _verify_latest_backup_clicked(self) -> None:
        if self._data_root is None:
            return
        result = verify_latest_backup_restore(self._data_root)
        detail = f" ({result.error})" if result.error else ""
        self._diagnostics_action_status.setText(f"{result.message}{detail}")

    def _export_diagnostics_bundle_clicked(self) -> None:
        if self._data_root is None:
            return
        try:
            result = export_redacted_diagnostic_bundle(self._data_root)
        except Exception as exc:  # noqa: BLE001
            self._diagnostics_action_status.setText(f"Diagnostic export failed: {exc}")
            return
        self._diagnostics_action_status.setText(
            f"Exported redacted diagnostics: {result.bundle_path.name} "
            f"({len(result.included_entries)} file(s), {result.size_bytes} bytes)."
        )

    def _apply_graduation_cap_ceilings(
        self,
        policy: LiveGraduationPolicy,
        *,
        restore_values: bool = False,
    ) -> None:
        if not hasattr(self, "_pilot_max_order"):
            return
        if policy.tier is LivePolicyTier.SCALED_PORTFOLIO:
            order_max = float(SCALED_HARD_MAX_ORDER_NOTIONAL)
            session_max = float(SCALED_HARD_MAX_SESSION_NOTIONAL)
            orders_max = SCALED_HARD_MAX_ORDERS_PER_SESSION
            self._pilot_order_cap_label.setText(
                f"Per-order cap (Scaled max ${SCALED_HARD_MAX_ORDER_NOTIONAL:,.0f})"
            )
            self._pilot_session_cap_label.setText(
                f"Per-session cap (Scaled max ${SCALED_HARD_MAX_SESSION_NOTIONAL:,.0f})"
            )
            self._pilot_max_orders_label.setText(
                f"Max orders/session (Scaled max {orders_max})"
            )
        else:
            order_max = float(PILOT_HARD_MAX_ORDER_NOTIONAL)
            session_max = float(PILOT_HARD_MAX_SESSION_NOTIONAL)
            orders_max = PILOT_HARD_MAX_ORDERS_PER_SESSION
            self._pilot_order_cap_label.setText(
                f"Per-order cap (max ${PILOT_HARD_MAX_ORDER_NOTIONAL:.0f})"
            )
            self._pilot_session_cap_label.setText(
                f"Per-session cap (max ${PILOT_HARD_MAX_SESSION_NOTIONAL:.0f})"
            )
            self._pilot_max_orders_label.setText(
                f"Max orders/session (max {orders_max})"
            )
        self._pilot_max_order.setRange(1.0, order_max)
        self._pilot_max_session.setRange(1.0, session_max)
        self._pilot_max_orders.setRange(1, orders_max)
        if restore_values:
            self._pilot_max_order.setValue(
                min(order_max, float(policy.max_order_notional_usd))
            )
            self._pilot_max_session.setValue(
                min(session_max, float(policy.max_session_notional_usd))
            )
            self._pilot_max_orders.setValue(
                min(orders_max, int(policy.max_orders_per_session))
            )
        if hasattr(self, "_continuous_live_button") and (
            self._continuous_live_controller is None
        ):
            self._continuous_live_button.setText(
                f"Start continuous live ({policy.arming_validity_days}-day check-in)"
            )
        if hasattr(self, "_continuous_live_status_label") and (
            self._continuous_live_controller is None
            and self._continuous_live_snapshot is None
        ):
            self._continuous_live_status_label.setText(
                f"Continuous live supervisor disarmed "
                f"({policy.arming_validity_days}-day re-confirmation)."
            )

    def _save_graduation_policy_clicked(self) -> None:
        if self._data_root is None:
            return
        try:
            tier = LivePolicyTier(str(self._grad_tier_combo.currentData()))
            max_order_bound = (
                PILOT_HARD_MAX_ORDER_NOTIONAL
                if tier is LivePolicyTier.MICRO_PILOT
                else SCALED_HARD_MAX_ORDER_NOTIONAL
            )
            max_session_bound = (
                PILOT_HARD_MAX_SESSION_NOTIONAL
                if tier is LivePolicyTier.MICRO_PILOT
                else SCALED_HARD_MAX_SESSION_NOTIONAL
            )
            max_orders_bound = (
                PILOT_HARD_MAX_ORDERS_PER_SESSION
                if tier is LivePolicyTier.MICRO_PILOT
                else SCALED_HARD_MAX_ORDERS_PER_SESSION
            )
            order_cap = min(
                Decimal(f"{self._pilot_max_order.value():.2f}"),
                max_order_bound,
            )
            session_cap = min(
                Decimal(f"{self._pilot_max_session.value():.2f}"),
                max_session_bound,
            )
            if order_cap > session_cap:
                session_cap = order_cap
            orders_cap = min(int(self._pilot_max_orders.value()), max_orders_bound)
            turnover_pct = (
                Decimal(f"{self._grad_turnover_pct_spin.value():.1f}")
                if hasattr(self, "_grad_turnover_pct_spin")
                else Decimal("50.0")
            )
            policy = LiveGraduationPolicy(
                tier=tier,
                max_order_notional_usd=order_cap,
                max_session_notional_usd=session_cap,
                max_orders_per_session=orders_cap,
                max_order_equity_pct=Decimal(
                    f"{self._grad_order_pct_spin.value():.1f}"
                ),
                max_daily_turnover_pct=turnover_pct,
                drawdown_circuit_breaker_pct=Decimal(
                    f"{self._grad_breaker_spin.value():.1f}"
                ),
                arming_validity_days=int(self._grad_arming_days_spin.value()),
            )
            save_graduation_policy(policy, self._data_root)
        except (LiveGraduationPolicyError, OSError) as exc:
            self._grad_policy_status.setText(f"Policy rejected: {exc}")
            return
        self._apply_graduation_cap_ceilings(policy, restore_values=True)
        if hasattr(self, "_pilot_status_label") and self._armed_live_display() is None:
            self._pilot_status_label.setText(
                f"Saved caps: ${policy.max_order_notional_usd:,.2f}/order, "
                f"${policy.max_session_notional_usd:,.2f}/session, "
                f"max {policy.max_orders_per_session} orders."
            )
        self._grad_policy_status.setText(
            f"Saved: {policy.tier.value} · caps "
            f"${policy.max_order_notional_usd:,.2f}/order, "
            f"${policy.max_session_notional_usd:,.2f}/session, "
            f"max {policy.max_orders_per_session} orders · breaker "
            f"{policy.drawdown_circuit_breaker_pct}% · arming "
            f"{policy.arming_validity_days}d (disarmed until primed)."
        )
        if self._ops_logger is not None:
            self._ops_logger.log(
                "POLICY_SAVED",
                f"Saved graduation policy tier={policy.tier.value} "
                f"order_cap=${policy.max_order_notional_usd:,.2f} "
                f"session_cap=${policy.max_session_notional_usd:,.2f} "
                f"max_orders={policy.max_orders_per_session} "
                f"breaker={policy.drawdown_circuit_breaker_pct}% "
                f"arming_days={policy.arming_validity_days}.",
            )

    def _trigger_after_hours_research(self) -> None:
        if self._data_root is None or "after-hours-research" in self._busy:
            return
        active_strategy = self._preferences.shadow_strategy
        self._set_standby_status(
            "Running offline deterministic strategy pivot evaluation (0 orders)..."
        )
        self._submit_background(
            "after-hours-research",
            lambda: run_after_hours_research(
                self._data_root,
                active_strategy=active_strategy,
            ),
        )

    def _show_page(self, index: int) -> None:
        self._stack.setCurrentIndex(index)
        self._page_title.setText(self._PAGES[index][0])
        self._nav_buttons[index].setChecked(True)

    def _update_theme_labels(self) -> None:
        label = (
            "Switch to dark theme"
            if self._theme == "light"
            else "Switch to light theme"
        )
        compact = self.width() < 1120
        self._theme_toggle.setText(
            ("Dark" if self._theme == "light" else "Light") if compact else label
        )
        if hasattr(self, "_settings_theme_button"):
            self._settings_theme_button.setText(label)

    def _toggle_theme(self) -> None:
        self._theme = "dark" if self._theme == "light" else "light"
        self._preferences = replace(self._preferences, theme=self._theme)
        if self._data_root is not None:
            try:
                save_preferences(self._preferences, self._data_root)
            except (OSError, GuiPreferencesError):
                pass
        self._update_theme_labels()
        self._apply_theme()

    def _apply_theme(self) -> None:
        if self._theme == "dark":
            background, surface, foreground = "#111820", "#1B2630", "#E7EDF2"
            muted, border, accent = "#A8B5C1", "#33424E", "#53B8C4"
            track, handle, handle_hover = "#16202A", "#465868", "#687D8F"
            selection_bg, selection_fg = "#214957", "#FFFFFF"
        else:
            background, surface, foreground = "#F4F7F8", "#FFFFFF", "#17232D"
            muted, border, accent = "#5D6B75", "#D9E1E5", "#167D8D"
            track, handle, handle_hover = "#E9EFF2", "#B5C3CC", "#8A9CA8"
            selection_bg, selection_fg = "#D8EEF2", "#102029"
        self.setStyleSheet(
            f"QMainWindow, QWidget {{ background: {background}; color: {foreground}; }}"
            f"QFrame#pmSidebar {{ background: {surface}; border-right: 1px solid "
            f"{border}; }}"
            f"QFrame#pmStatusPanel, QFrame#pmCard, QFrame#pmSyntheticSimulationCard, "
            f"QFrame#pmLogsCard, QFrame#pmGraduationPolicyCard, "
            f"QFrame#pmDiscordAlertCard, QFrame#pmPilotCard, "
            f"QFrame#pmSupervisedOrdersCard "
            f"{{ background: {surface}; border: 1px solid {border}; "
            f"border-radius: 12px; }}"
            f"QLabel#pmPageTitle {{ font-size: 24px; font-weight: 700; }}"
            f"QLabel#pmBrand {{ color: {accent}; font-size: 18px; font-weight: 800; "
            f"letter-spacing: 1px; }}"
            "QLabel { background: transparent; }"
            "QLabel#portfolioManagerTotals { font-size: 28px; font-weight: 700; }"
            f"QLabel#pmCardTitle {{ font-size: 15px; font-weight: 650; }}"
            f"QLabel#portfolioManagerSafetyBanner {{ color: {muted}; font-weight: "
            f"600; }}"
            "QLabel#portfolioManagerSafetyBanner[liveArmed='true'] "
            "{ color: #0F6E43; font-weight: 700; }"
            "QLabel#pmAuthorizationStatus[liveArmed='true'] "
            "{ color: #0F6E43; font-weight: 700; }"
            f"QPlainTextEdit#pmRecentLogsViewer {{ background: {background}; "
            f"color: {foreground}; border: 1px solid {border}; border-radius: 8px; "
            "padding: 10px 12px; font-family: 'Cascadia Mono', 'Consolas', "
            "'Courier New', monospace; font-size: 12px; }}"
            f"QPushButton {{ background: {surface}; border: 1px solid {border}; "
            f"border-radius: 8px; padding: 7px 11px; }}"
            f"QPushButton:hover, QComboBox:hover {{ border-color: {accent}; }}"
            f"QPushButton:focus, QComboBox:focus, QDoubleSpinBox:focus, "
            f"QTableWidget:focus {{ border: 2px solid {accent}; }}"
            f"QPushButton:checked {{ background: {accent}; color: #FFFFFF; "
            f"border-color: {accent}; }}"
            f"QPushButton:disabled {{ color: {muted}; }}"
            f"QComboBox, QDoubleSpinBox {{ background: {surface}; border: 1px solid "
            f"{border}; border-radius: 7px; padding: 6px; }}"
            f"QScrollArea {{ background: transparent; border: none; }}"
            f"QAbstractScrollArea::corner {{ background: {surface}; border: none; }}"
            f"QTableWidget {{ background: {surface}; alternate-background-color: "
            f"{background}; color: {foreground}; gridline-color: {border}; "
            f"border: 1px solid {border}; border-radius: 6px; "
            f"selection-background-color: {selection_bg}; "
            f"selection-color: {selection_fg}; }}"
            f"QTableCornerButton::section {{ background: {background}; border: 0; }}"
            f"QHeaderView::section {{ background: {background}; color: {muted}; "
            f"border: 0; border-bottom: 1px solid {border}; "
            f"padding: 7px 10px; font-weight: 600; }}"
            f"QFrame#pmExecutionReviewPanel {{ background: {background}; "
            f"border: 1px solid {border}; border-radius: 8px; }}"
            f"QLabel#pmExecutionBoundaryBanner {{ color: {accent}; font-weight: 700; }}"
            f"QLabel#pmExecutionStateBadge {{ background: {background}; "
            f"color: {accent}; border: 1px solid {accent}; border-radius: 6px; "
            f"padding: 3px 8px; font-weight: 700; }}"
            f"QLabel[pmFieldCaption='true'] {{ color: {muted}; font-weight: 600; }}"
            f"QLabel[pmEmptyState='true'] {{ color: {muted}; font-style: italic; "
            f"padding: 10px 4px; }}"
            f"QScrollBar:vertical {{ background: {track}; width: 12px; "
            f"margin: 0; border: none; border-radius: 6px; }}"
            f"QScrollBar::handle:vertical {{ background: {handle}; min-height: 28px; "
            f"margin: 2px; border: none; border-radius: 4px; }}"
            f"QScrollBar::handle:vertical:hover {{ background: {handle_hover}; }}"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical "
            "{ background: none; border: none; height: 0px; width: 0px; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical "
            "{ background: transparent; border: none; }"
            f"QScrollBar:horizontal {{ background: {track}; height: 12px; "
            f"margin: 0; border: none; border-radius: 6px; }}"
            f"QScrollBar::handle:horizontal {{ background: {handle}; min-width: 28px; "
            f"margin: 2px; border: none; border-radius: 4px; }}"
            f"QScrollBar::handle:horizontal:hover {{ background: {handle_hover}; }}"
            "QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal "
            "{ background: none; border: none; width: 0px; height: 0px; }"
            "QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal "
            "{ background: transparent; border: none; }"
        )

    def _change_mode(self, index: int) -> None:
        mode = self._mode_select.itemData(index)
        if not isinstance(mode, OperatingMode):
            return
        try:
            self._service.set_operating_mode(mode)
            self._owner_action_message = ""
        except (RuntimeError, ValueError):
            snapshot = self._service.snapshot()
            self._mode_select.blockSignals(True)
            self._mode_select.setCurrentIndex(
                self._mode_select.findData(snapshot.operating_mode)
            )
            self._mode_select.blockSignals(False)
            self._set_action_message("Stop workers before changing the operating mode.")
        self._refresh()

    def _start_workers(self) -> None:
        started = self._service.start()
        if not started:
            diagnostic = self._service.snapshot().diagnostic or "MODE_GATED"
            self._set_action_message(f"Start held: {diagnostic}")
        else:
            self._owner_action_message = ""
        self._refresh()
        if (
            self._service.snapshot().operating_mode
            is OperatingMode.SYNTHETIC_SIMULATION
        ):
            self._load_simulation_status_async()

    def _stop_workers(self) -> None:
        if self._standby_controller is not None:
            self._standby_controller.cancel()
        self._service.stop()
        self._synthetic_authorization = None
        self._owner_action_message = ""
        self._refresh()

    def replace_service(
        self,
        new_service: PortfolioManagerApplicationService,
        *,
        start_immediately: bool = False,
    ) -> None:
        """Stop the active service cleanly and swap in a freshly built service."""
        if not isinstance(new_service, PortfolioManagerApplicationService):
            raise TypeError("PortfolioManagerApplicationService required")
        self._service.stop()
        if hasattr(self, "_research_interval"):
            new_service.set_research_interval(float(self._research_interval.value()))
        self._service = new_service
        self._last_render_state = None
        self._last_allocation_key = None
        self._last_performance_key = None
        if start_immediately:
            self._service.start()
        self._refresh()

    def _format_peer_bot_reserve_summary(
        self,
        account_equity: Decimal,
        prefs: PortfolioManagerPreferences | None = None,
    ) -> str:
        active_prefs = self._preferences if prefs is None else prefs
        try:
            summary = resolve_peer_bot_reserve(
                account_equity=max(Decimal("0"), account_equity),
                mode=active_prefs.peer_bot_reserve_mode,
                manual_reserve_pct=active_prefs.peer_bot_reserve_pct,
                manual_reserve_cap_usd=active_prefs.peer_bot_reserve_cap_usd,
                withdrawal_reserve_pct=active_prefs.withdrawal_reserve_pct,
                bot2_data_root=INTRADAY_BOT2_DEFAULT_DATA_ROOT,
            )
            return summary.status_text
        except BotIsolationError as exc:
            return f"Coexistence reserve error (fail-closed): {exc}"

    def _sync_peer_reserve_controls(self) -> None:
        if not hasattr(self, "_pref_peer_mode"):
            return
        is_manual = str(self._pref_peer_mode.currentData()) == "manual"
        self._pref_peer_pct.setEnabled(is_manual)
        self._pref_peer_cap.setEnabled(is_manual)
        self._update_peer_reserve_labels()

    def _update_peer_reserve_labels(
        self, account_equity: Decimal | None = None
    ) -> None:
        equity = account_equity
        if equity is None:
            snap = self._service.snapshot()
            obs = snap.observation
            obs_eq = (
                obs.broker_reported_equity
                if obs is not None and obs.broker_reported_equity is not None
                else (obs.locally_computed_equity if obs is not None else None)
            )
            equity = (
                obs_eq
                if obs_eq is not None and obs_eq >= Decimal("0")
                else Decimal("0")
            )
        try:
            prefs = self._current_preferences_from_ui()
        except GuiPreferencesError:
            prefs = self._preferences
        text = self._format_peer_bot_reserve_summary(equity, prefs)
        if hasattr(self, "_pref_peer_summary"):
            self._pref_peer_summary.setText(text)
        if hasattr(self, "_risk_peer_reserve_label"):
            self._risk_peer_reserve_label.setText(text)

    def _current_preferences_from_ui(self) -> PortfolioManagerPreferences:
        if not hasattr(self, "_pref_strategy"):
            return self._preferences
        universe = parse_universe_text(self._pref_universe.text())
        peer_mode = (
            str(self._pref_peer_mode.currentData())
            if hasattr(self, "_pref_peer_mode")
            else self._preferences.peer_bot_reserve_mode
        )
        peer_pct = (
            Decimal(f"{self._pref_peer_pct.value():.1f}")
            if hasattr(self, "_pref_peer_pct")
            else self._preferences.peer_bot_reserve_pct
        )
        peer_cap_val = (
            self._pref_peer_cap.value()
            if hasattr(self, "_pref_peer_cap")
            else (
                float(self._preferences.peer_bot_reserve_cap_usd)
                if self._preferences.peer_bot_reserve_cap_usd is not None
                else 0.0
            )
        )
        peer_cap = Decimal(f"{peer_cap_val:.2f}") if peer_cap_val > 0.0 else None
        return PortfolioManagerPreferences(
            theme=self._theme,
            shadow_strategy=str(self._pref_strategy.currentData()),
            universe=universe,
            withdrawal_reserve_pct=Decimal(f"{self._pref_reserve.value():.1f}"),
            open_buffer_minutes=int(self._pref_open_buffer.value()),
            close_buffer_minutes=int(self._pref_close_buffer.value()),
            whole_shares_only=bool(self._pref_whole_shares.isChecked()),
            poll_interval_seconds=self._preferences.poll_interval_seconds,
            research_interval_seconds=(
                float(self._research_interval.value())
                if hasattr(self, "_research_interval")
                else self._preferences.research_interval_seconds
            ),
            peer_bot_reserve_mode=peer_mode,
            peer_bot_reserve_pct=peer_pct,
            peer_bot_reserve_cap_usd=peer_cap,
        )

    def _save_preferences_clicked(self) -> None:
        try:
            updated = self._current_preferences_from_ui()
            self._preferences = updated
            if self._data_root is not None:
                saved_path = save_preferences(updated, self._data_root)
                self._preferences_status.setText(f"Preferences saved: {saved_path}")
            else:
                self._preferences_status.setText(
                    "Preferences applied for this session."
                )
            self._update_peer_reserve_labels()
        except (GuiPreferencesError, OSError) as exc:
            self._preferences_status.setText(f"Preferences rejected: {exc}")

    def _run_live_shadow_refresh(
        self, prefs: PortfolioManagerPreferences
    ) -> AutoRefreshResult:
        if self._auto_refresh_fn is not None:
            return self._auto_refresh_fn(prefs)
        if self._data_root is None:
            raise RuntimeError("DATA_ROOT_NOT_CONFIGURED")
        return refresh_live_shadow_inputs(
            data_root=self._data_root,
            preferences=prefs,
        )

    def _set_standby_status(self, message: str) -> None:
        self._live_refresh_status = message
        self._standby_status_label.setText(message)
        self._standby_status_label.setVisible(bool(message))

    def _trigger_auto_refresh(self) -> None:
        if not self._auto_refresh_enabled or "live-shadow-refresh" in self._busy:
            return
        try:
            prefs = self._current_preferences_from_ui()
            self._preferences = prefs
        except GuiPreferencesError as exc:
            self._set_standby_status(f"Live refresh held: {exc}")
            return
        self._set_standby_status(
            "Refreshing settled Alpaca bars and read-only Robinhood "
            "quotes (0 orders)..."
        )
        self._submit_background(
            "live-shadow-refresh",
            lambda: self._run_live_shadow_refresh(prefs),
        )

    def _toggle_prime_dry_run(self) -> None:
        if not self._auto_refresh_enabled:
            return
        if self._standby_controller is not None:
            self._standby_controller.cancel()
            self._set_standby_status("Cancelling off-hours standby dry-run...")
            return
        if "prime-dry-run" in self._busy:
            return
        try:
            prefs = self._current_preferences_from_ui()
            self._preferences = prefs
        except GuiPreferencesError as exc:
            self._set_standby_status(f"Prime dry-run held: {exc}")
            return

        def _on_standby_update(snapshot: StandbyPrimeSnapshot) -> None:
            self._standby_snapshot = snapshot

        controller = PrimeReviewController(
            refresh_fn=lambda: self._run_live_shadow_refresh(prefs),
            open_buffer_minutes=prefs.open_buffer_minutes,
            close_buffer_minutes=prefs.close_buffer_minutes,
            poll_interval_seconds=prefs.poll_interval_seconds,
            clock=self._standby_clock,
            on_update=_on_standby_update,
        )
        self._standby_controller = controller
        if self._prime_dry_run_button is not None:
            self._prime_dry_run_button.setText("Cancel standby")
        self._set_standby_status(
            "Primed dry-run active: checking NYSE trading window (zero orders)..."
        )
        self._submit_background("prime-dry-run", controller.run_until_open)

    def _toggle_continuous_shadow(self) -> None:
        if not self._auto_refresh_enabled:
            return
        if self._continuous_controller is not None:
            self._continuous_controller.stop()
            self._set_standby_status("Stopping continuous shadow supervisor...")
            return
        if "continuous-shadow" in self._busy:
            return
        if self._data_root is None:
            self._set_standby_status(
                "Continuous shadow held: data root is not configured."
            )
            return
        try:
            prefs = self._current_preferences_from_ui()
            self._preferences = prefs
        except GuiPreferencesError as exc:
            self._set_standby_status(f"Continuous shadow held: {exc}")
            return

        if self._standby_controller is not None:
            self._standby_controller.cancel()

        def _on_continuous_update(snapshot: ContinuousLoopSnapshot) -> None:
            self._continuous_snapshot = snapshot

        controller = ContinuousShadowController(
            data_root=self._data_root,
            refresh_fn=lambda: self._run_live_shadow_refresh(prefs),
            open_buffer_minutes=prefs.open_buffer_minutes,
            close_buffer_minutes=prefs.close_buffer_minutes,
            poll_interval_seconds=prefs.poll_interval_seconds,
            clock=self._standby_clock,
            on_update=_on_continuous_update,
            active_strategy=prefs.shadow_strategy,
        )
        self._continuous_controller = controller
        self._last_applied_continuous_refresh = None
        if self._continuous_shadow_button is not None:
            self._continuous_shadow_button.setText("Stop continuous")
        self._set_standby_status(
            "Continuous shadow supervisor started: monitoring NYSE calendar "
            "(0 orders)..."
        )
        self._submit_background("continuous-shadow", controller.run_forever)

    def _trigger_oauth_reconnect(self) -> None:
        if "oauth-reconnect" in self._busy:
            return
        try:
            prefs = self._current_preferences_from_ui()
            self._preferences = prefs
        except GuiPreferencesError as exc:
            if self._oauth_reconnect_label is not None:
                self._oauth_reconnect_label.setText(f"Reconnect held: {exc}")
            return
        if self._oauth_reconnect_label is not None:
            self._oauth_reconnect_label.setText(
                "Connecting to Robinhood MCP (read-only, 0 orders)..."
            )

        def _do_reconnect() -> dict[str, object]:
            if self._oauth_reconnect_fn is not None:
                return self._oauth_reconnect_fn(prefs)
            if self._data_root is None:
                raise RuntimeError("DATA_ROOT_NOT_CONFIGURED")
            return reconnect_robinhood_read_only(
                data_root=self._data_root,
                symbols=prefs.universe,
            )

        self._submit_background("oauth-reconnect", _do_reconnect)

    def _build_pilot_gui_config(self) -> SupervisedPilotGuiConfig:
        prefs = self._current_preferences_from_ui()
        grad_policy: LiveGraduationPolicy | None = None
        if self._data_root is not None:
            try:
                grad_policy = load_graduation_policy(self._data_root)
            except LiveGraduationPolicyError:
                grad_policy = None
        return SupervisedPilotGuiConfig(
            strategy=str(self._pilot_strategy.currentData()),
            max_order_notional=Decimal(f"{self._pilot_max_order.value():.2f}"),
            max_session_notional=Decimal(f"{self._pilot_max_session.value():.2f}"),
            max_orders_per_session=int(self._pilot_max_orders.value()),
            whole_shares_only=prefs.whole_shares_only,
            open_buffer_minutes=prefs.open_buffer_minutes,
            close_buffer_minutes=prefs.close_buffer_minutes,
            poll_interval_seconds=prefs.poll_interval_seconds,
            graduation_policy=grad_policy,
            withdrawal_reserve_pct=prefs.withdrawal_reserve_pct,
            peer_bot_reserve_mode=prefs.peer_bot_reserve_mode,
            peer_bot_reserve_pct=prefs.peer_bot_reserve_pct,
            peer_bot_reserve_cap_usd=prefs.peer_bot_reserve_cap_usd,
        )

    def _trigger_emergency_kill_switch(self) -> None:
        self._prime_live_cancel_event.set()
        if self._standby_controller is not None:
            self._standby_controller.cancel()
        if self._continuous_controller is not None:
            self._continuous_controller.stop()
        if self._continuous_live_controller is not None:
            self._continuous_live_controller.request_stop()
        self._engage_kill_switch()
        reason = "Desktop operator emergency kill switch"
        try:
            if self._pilot_kill_switch_fn is not None:
                self._pilot_kill_switch_fn(reason)
            elif self._data_root is not None:
                engage_pilot_kill_switch(self._data_root, reason=reason)
        except Exception as exc:  # noqa: BLE001
            self._set_standby_status(f"Kill switch persistence error: {exc}")
            return
        self._set_standby_status(
            "EMERGENCY KILL SWITCH ENGAGED — durable halt persisted (0 orders)."
        )
        self._notify_tray(
            "Kill Switch Engaged",
            "Durable halt persisted; all standby and live execution stopped.",
            critical=True,
        )
        self._send_discord_alert_async(
            category=AlertCategory.CRITICAL_HALT,
            severity=AlertSeverity.CRITICAL,
            title="Kill Switch Engaged",
            message=("Durable halt persisted; all standby and live execution stopped."),
        )
        if hasattr(self, "_pilot_status_label"):
            self._pilot_status_label.setText(
                "Kill switch engaged: supervised live execution halted."
            )
        self._refresh()

    def _reset_kill_switch(self) -> None:
        if self._closing or self._data_root is None:
            return
        reply = QMessageBox.question(
            self,
            "Reset kill switch",
            "Clear the durable kill switch so supervised live priming can be "
            "armed again?\n\n(No orders will be placed by resetting.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            reset_pilot_kill_switch(self._data_root, actor="owner")
        except Exception as exc:  # noqa: BLE001
            self._set_standby_status(f"Kill switch reset blocked: {exc}")
            if hasattr(self, "_pilot_status_label"):
                self._pilot_status_label.setText(f"Kill switch reset blocked: {exc}")
            return
        if self._ops_logger is not None:
            self._ops_logger.log("KILL_SWITCH_RESET", "Durable kill switch cleared.")
        self._set_standby_status("Kill switch cleared — ready.")
        if hasattr(self, "_pilot_status_label"):
            self._pilot_status_label.setText(
                "Kill switch cleared. You may now arm Prime live (next open)."
            )
        self._refresh()

    def _trigger_pilot_prime_live(self) -> None:
        if not self._auto_refresh_enabled or "pilot-prime-live" in self._busy:
            return
        if self._data_root is not None and self._pilot_prime_live_fn is None:
            try:
                ks_state = read_pilot_kill_switch_state(self._data_root)
                if ks_state.engaged:
                    self._pilot_status_label.setText(
                        "Prime live blocked: Kill switch is engaged. "
                        "Click 'Reset kill switch' above to clear it first."
                    )
                    return
            except Exception:  # noqa: BLE001
                pass
        try:
            config = self._build_pilot_gui_config()
            now_utc = None if self._standby_clock is None else self._standby_clock()
            target_session, required_phrase = compute_prime_live_confirmation(
                config, now_utc=now_utc
            )
        except (GuiSupervisedControlError, GuiPreferencesError) as exc:
            self._pilot_status_label.setText(f"Prime live held: {exc}")
            return

        if self._confirm_phrase_fn is not None:
            prompt = (
                f"REAL-MONEY BOUNDED LIVE PRIMING for NYSE session "
                f"{target_session.isoformat()}.\n\n"
                f"Type this exact confirmation phrase to arm standby:\n"
                f"{required_phrase}"
            )
            typed, accepted = self._confirm_phrase_fn(
                "Confirm Supervised Live Priming", prompt
            )
            confirmed_phrase = typed.strip()
            if not accepted or confirmed_phrase != required_phrase:
                self._pilot_status_label.setText(
                    "Prime live aborted: confirmation not matched (0 orders)."
                )
                return
        else:
            recommended_orders = _RECOMMENDED_ORDERS_BY_STRATEGY.get(config.strategy, 2)
            cap_warning = (
                f"\n⚠ Warning: {config.strategy} targets up to {recommended_orders} "
                f"ETF(s), but Max orders/session is {config.max_orders_per_session}. "
                f"Raise Max orders/session to {recommended_orders} to avoid "
                f"ORDER_COUNT_EXCEEDS_SESSION_CAP.\n"
                if config.max_orders_per_session < recommended_orders
                else ""
            )
            summary = (
                f"Arm bounded live pilot for NYSE session "
                f"{target_session.isoformat()}?\n\n"
                f"  • Strategy: {config.strategy}\n"
                f"  • Max per order: ${config.max_order_notional:.2f}\n"
                f"  • Max per session: ${config.max_session_notional:.2f}\n"
                f"  • Max orders/session: {config.max_orders_per_session}\n"
                f"{cap_warning}\n"
                f"The bot will wait in standby until the NYSE trading window "
                f"opens (9:35 AM – 3:55 PM ET). You can click Kill switch at "
                f"any time to halt immediately."
            )
            reply = QMessageBox.question(
                self,
                "Confirm Supervised Live Priming",
                summary,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self._pilot_status_label.setText(
                    "Prime live aborted by operator (0 orders)."
                )
                return
            confirmed_phrase = required_phrase

        self._prime_live_cancel_event.clear()
        self._prime_live_armed_session = target_session.isoformat()
        self._prime_live_armed_summary = (
            f"{config.strategy} · caps ${config.max_order_notional:.0f}/order, "
            f"${config.max_session_notional:.0f}/session, "
            f"max {config.max_orders_per_session} orders"
        )
        self._pilot_status_label.setText(
            f"Primed live standby armed for {target_session.isoformat()} "
            "(waiting for NYSE open; kill switch active)..."
        )
        self._set_standby_status("")

        def _run_prime() -> dict[str, object]:
            if self._pilot_prime_live_fn is not None:
                return self._pilot_prime_live_fn(config, confirmed_phrase)
            if self._data_root is None:
                raise RuntimeError("DATA_ROOT_NOT_CONFIGURED")
            return execute_pilot_prime_live(
                self._data_root,
                config,
                confirmed_phrase=confirmed_phrase,
                clock=self._standby_clock,
                sleep_fn=self._prime_live_cancel_event.wait,
            )

        self._submit_background("pilot-prime-live", _run_prime)
        self._refresh()

    def _trigger_pilot_disarm_standby(self) -> None:
        if "pilot-prime-live" not in self._busy:
            return
        self._prime_live_cancel_event.set()
        self._prime_live_armed_session = None
        self._prime_live_armed_summary = None
        if hasattr(self, "_pilot_status_label"):
            self._pilot_status_label.setText(
                "Supervised live standby disarmed by operator (0 orders placed)."
            )
        self._set_standby_status("")
        if self._ops_logger is not None:
            self._ops_logger.log(
                "PRIME_LIVE_DISARMED",
                "Operator disarmed supervised live standby (kill switch untouched).",
            )
        self._refresh()

    def _toggle_continuous_live(self) -> None:
        if self._continuous_live_controller is not None:
            self._continuous_live_controller.request_stop()
            if hasattr(self, "_continuous_live_status_label"):
                self._continuous_live_status_label.setText(
                    "Disarming continuous live supervisor..."
                )
            if self._ops_logger is not None:
                self._ops_logger.log(
                    "CONTINUOUS_LIVE_DISARM",
                    "Operator requested clean disarm of continuous live supervisor.",
                )
            return
        if (
            not self._auto_refresh_enabled
            or self._data_root is None
            or "continuous-live" in self._busy
            or "pilot-prime-live" in self._busy
        ):
            return
        kill_state = read_pilot_kill_switch_state(self._data_root)
        if kill_state.engaged:
            if hasattr(self, "_continuous_live_status_label"):
                self._continuous_live_status_label.setText(
                    "Continuous live blocked: Kill switch is engaged. Reset first."
                )
            return
        try:
            policy = load_graduation_policy(self._data_root)
        except LiveGraduationPolicyError:
            policy = LiveGraduationPolicy(
                arming_validity_days=DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS
            )
        strategy = (
            str(self._pilot_strategy.currentData())
            if hasattr(self, "_pilot_strategy")
            else self._preferences.shadow_strategy
        )
        prefs = self._current_preferences_from_ui()
        order_cap = (
            Decimal(f"{self._pilot_max_order.value():.2f}")
            if hasattr(self, "_pilot_max_order")
            else policy.max_order_notional_usd
        )
        session_cap = (
            Decimal(f"{self._pilot_max_session.value():.2f}")
            if hasattr(self, "_pilot_max_session")
            else policy.max_session_notional_usd
        )
        max_orders = (
            int(self._pilot_max_orders.value())
            if hasattr(self, "_pilot_max_orders")
            else policy.max_orders_per_session
        )
        try:
            effective_policy = LiveGraduationPolicy(
                tier=policy.tier,
                max_order_notional_usd=order_cap,
                max_session_notional_usd=session_cap,
                max_orders_per_session=max_orders,
                max_order_equity_pct=policy.max_order_equity_pct,
                max_daily_turnover_pct=policy.max_daily_turnover_pct,
                drawdown_circuit_breaker_pct=policy.drawdown_circuit_breaker_pct,
                arming_validity_days=policy.arming_validity_days,
            )
            live_config = ContinuousLiveConfig(
                strategy=strategy,
                graduation_policy=effective_policy,
                whole_shares_only=prefs.whole_shares_only,
                open_buffer_minutes=prefs.open_buffer_minutes,
                close_buffer_minutes=prefs.close_buffer_minutes,
                poll_interval_seconds=prefs.poll_interval_seconds,
            )
        except Exception as exc:  # noqa: BLE001
            if hasattr(self, "_continuous_live_status_label"):
                self._continuous_live_status_label.setText(
                    f"Continuous live config rejected: {exc}"
                )
            return

        if self._confirm_cancel_fn is not None:
            confirmed = self._confirm_cancel_fn()
        else:
            summary = (
                f"Arm unattended Continuous Live supervisor for "
                f"{effective_policy.arming_validity_days} day(s)?\n\n"
                f"  • Strategy: {live_config.strategy}\n"
                f"  • Risk tier: {effective_policy.tier.value}\n"
                f"  • Caps: ${effective_policy.max_order_notional_usd:,.2f}/order, "
                f"${effective_policy.max_session_notional_usd:,.2f}/session, "
                f"max {effective_policy.max_orders_per_session} orders/session\n"
                f"  • Drawdown circuit breaker: "
                f"{effective_policy.drawdown_circuit_breaker_pct}%\n"
                f"  • Margin borrowing: $0 (strict unleveraged cash cap)\n\n"
                f"Auto-disarms cleanly after "
                f"{effective_policy.arming_validity_days} day(s) without tripping "
                f"the kill switch. Click Disarm continuous live or Kill switch "
                f"at any time to stop."
            )
            reply = QMessageBox.question(
                self,
                "Confirm Continuous Live Arming",
                summary,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            confirmed = reply == QMessageBox.StandardButton.Yes
        if not confirmed:
            if hasattr(self, "_continuous_live_status_label"):
                self._continuous_live_status_label.setText(
                    "Continuous live arming aborted by operator (0 orders)."
                )
            return

        from trading_bot.portfolio_manager.live_shadow_capture import (
            q6_accepted_account_scope_attestation,
        )

        account_fp = q6_accepted_account_scope_attestation().account_fingerprint
        now_utc = (
            self._standby_clock()
            if self._standby_clock is not None
            else datetime.now(UTC)
        )
        notifier = DiscordAlertNotifier(
            secret_store=getattr(
                self, "_discord_secret_store", DiscordWebhookSecretStore()
            )
        )

        def _on_live_update(snap: ContinuousLiveSnapshot) -> None:
            self._continuous_live_snapshot = snap

        def _execute_one_session(
            session_date,  # noqa: ANN001
            session_now_utc: datetime,
        ) -> dict[str, object]:
            active_prefs = self._preferences
            pilot_cfg = SupervisedPilotGuiConfig(
                strategy=live_config.strategy,
                max_order_notional=live_config.graduation_policy.max_order_notional_usd,
                max_session_notional=(
                    live_config.graduation_policy.max_session_notional_usd
                ),
                max_orders_per_session=(
                    live_config.graduation_policy.max_orders_per_session
                ),
                whole_shares_only=live_config.whole_shares_only,
                open_buffer_minutes=live_config.open_buffer_minutes,
                close_buffer_minutes=live_config.close_buffer_minutes,
                poll_interval_seconds=live_config.poll_interval_seconds,
                graduation_policy=live_config.graduation_policy,
                withdrawal_reserve_pct=active_prefs.withdrawal_reserve_pct,
                peer_bot_reserve_mode=active_prefs.peer_bot_reserve_mode,
                peer_bot_reserve_pct=active_prefs.peer_bot_reserve_pct,
                peer_bot_reserve_cap_usd=active_prefs.peer_bot_reserve_cap_usd,
            )
            _target_date, phrase = compute_prime_live_confirmation(
                pilot_cfg,
                now_utc=session_now_utc,
            )
            if self._pilot_prime_live_fn is not None:
                return self._pilot_prime_live_fn(pilot_cfg, phrase)
            assert self._data_root is not None
            return execute_pilot_prime_live(
                self._data_root,
                pilot_cfg,
                confirmed_phrase=phrase,
                clock=self._standby_clock,
            )

        def _pre_open_health_check(_probe_now_utc: datetime) -> dict[str, object]:
            assert self._data_root is not None
            ks = read_pilot_kill_switch_state(self._data_root)
            if ks.engaged:
                return {
                    "ok": False,
                    "kill_switch_engaged": True,
                    "error": f"KILL_SWITCH_ENGAGED:{ks.reason or 'engaged'}",
                }
            active_prefs = self._preferences
            refresh_res = self._run_live_shadow_refresh(active_prefs)
            return {
                "ok": True,
                "kill_switch_engaged": False,
                "quotes_count": refresh_res.quotes_count,
                "valuation_session": refresh_res.valuation_session,
            }

        if self._continuous_live_factory is not None:
            controller = self._continuous_live_factory(
                data_root=self._data_root,
                account_fingerprint=account_fp,
                armed_at_utc=now_utc,
                config=live_config,
                execute_session_fn=_execute_one_session,
                on_update=_on_live_update,
            )
        else:
            controller = ContinuousLiveController(
                data_root=self._data_root,
                account_fingerprint=account_fp,
                armed_at_utc=now_utc,
                config=live_config,
                execute_session_fn=_execute_one_session,
                pre_open_check_fn=_pre_open_health_check,
                clock=self._standby_clock,
                on_update=_on_live_update,
                sleep_guard=WindowsSleepGuard(),
                alert_notifier=notifier,
            )
        self._continuous_live_controller = controller
        self._continuous_live_snapshot = controller.snapshot
        if hasattr(self, "_continuous_live_button"):
            self._continuous_live_button.setText("Disarm continuous live")
        if hasattr(self, "_continuous_live_status_label"):
            self._continuous_live_status_label.setText(
                f"Continuous live armed ({live_config.strategy} · "
                f"{effective_policy.arming_validity_days}-day check-in)..."
            )
        if self._ops_logger is not None:
            self._ops_logger.log(
                "CONTINUOUS_LIVE_ARMED",
                f"Armed continuous live supervisor strategy={live_config.strategy} "
                f"tier={effective_policy.tier.value} "
                f"validity_days={effective_policy.arming_validity_days}.",
            )
        self._send_discord_alert_async(
            category=AlertCategory.SESSION_SUMMARY,
            severity=AlertSeverity.INFO,
            title="Continuous Live Armed",
            message=(
                f"Armed {live_config.strategy} ({effective_policy.tier.value}) for "
                f"{effective_policy.arming_validity_days} day(s). "
                f"Caps: ${effective_policy.max_order_notional_usd:,.2f}/order, "
                f"${effective_policy.max_session_notional_usd:,.2f}/session, "
                f"max {effective_policy.max_orders_per_session} orders/session."
            ),
        )
        self._submit_background("continuous-live", controller.run_forever)
        self._refresh()

    def _trigger_pilot_cancel_orders(self) -> None:
        if not self._auto_refresh_enabled or "pilot-cancel-orders" in self._busy:
            return
        if self._confirm_cancel_fn is not None:
            confirmed = self._confirm_cancel_fn()
        else:
            reply = QMessageBox.question(
                self,
                "Cancel open bot orders",
                "Cancel all open bot-placed orders on Robinhood?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            confirmed = reply == QMessageBox.StandardButton.Yes
        if not confirmed:
            self._pilot_status_label.setText("Cancel open bot orders aborted.")
            return

        self._pilot_status_label.setText("Cancelling open bot orders on Robinhood...")

        def _do_cancel() -> dict[str, object]:
            if self._pilot_cancel_orders_fn is not None:
                return self._pilot_cancel_orders_fn()
            if self._data_root is None:
                raise RuntimeError("DATA_ROOT_NOT_CONFIGURED")
            return cancel_pilot_open_orders(self._data_root)

        self._submit_background("pilot-cancel-orders", _do_cancel)

    def _refresh_now(self) -> None:
        self._service.refresh()
        self._refresh()

    def _sync_live_poll_timer(self, interval_seconds: float) -> None:
        if not hasattr(self, "_live_poll_timer"):
            return
        value = float(interval_seconds)
        if self._closing or not self._auto_refresh_enabled or value <= 0.0:
            self._live_poll_timer.stop()
            if hasattr(self, "_live_poll_status"):
                self._live_poll_status.setText(
                    "Live UI auto-refresh: off (manual Refresh live data only)."
                )
            return
        effective = max(self._min_live_poll_seconds, value)
        self._live_poll_timer.start(max(10, int(round(effective * 1000.0))))
        if hasattr(self, "_live_poll_status"):
            if effective > value:
                self._live_poll_status.setText(
                    f"Live UI auto-refresh: active every {effective:g} s "
                    f"(min {self._min_live_poll_seconds:g} s; read-only, 0 orders)."
                )
            else:
                self._live_poll_status.setText(
                    f"Live UI auto-refresh: active every {effective:g} s "
                    "(read-only, 0 orders)."
                )

    def _on_live_poll_tick(self) -> None:
        if self._closing or not self._auto_refresh_enabled:
            return
        if self._busy.intersection(
            {
                "live-shadow-refresh",
                "prime-live",
                "pilot-cancel-orders",
                "oauth-reconnect",
            }
        ):
            return
        snap = self._continuous_live_snapshot
        if snap is not None and snap.state in {
            ContinuousLiveState.PRE_OPEN_HEALTH_CHECK,
            ContinuousLiveState.RUNNING_LIVE_SESSION,
            ContinuousLiveState.POST_SESSION_MAINTENANCE,
        }:
            return
        self._trigger_auto_refresh()

    def _set_research_interval(self, value: float) -> None:
        self._service.set_research_interval(value)
        self._sync_live_poll_timer(value)
        try:
            updated = replace(self._preferences, research_interval_seconds=float(value))
            self._preferences = updated
            if self._data_root is not None:
                save_preferences(updated, self._data_root)
        except (GuiPreferencesError, OSError):
            pass

    def _capture_page_scroll_positions(self) -> tuple[int, ...]:
        return tuple(
            scroll.verticalScrollBar().value() for scroll in self._page_scrolls
        )

    def _restore_page_scroll_positions(self, positions: tuple[int, ...]) -> None:
        for scroll, value in zip(self._page_scrolls, positions, strict=True):
            bar = scroll.verticalScrollBar()
            target = min(value, bar.maximum())
            if bar.value() != target:
                bar.setValue(target)

    def _refresh(self) -> None:
        snapshot = self._service.snapshot()
        self._synthetic_preview = snapshot.synthetic_pilot_preview
        self._synthetic_authorization = snapshot.synthetic_pilot_authorization
        render_state = (
            snapshot,
            self._simulation_records,
            frozenset(self._busy),
            self._closing,
            self._prime_live_armed_session,
            self._continuous_live_snapshot,
        )
        if render_state != self._last_render_state:
            scroll_positions = self._capture_page_scroll_positions()
            self._render_status(snapshot)
            self._render_overview(snapshot)
            self._render_holdings(snapshot)
            self._render_research(snapshot)
            self._render_activity(snapshot)
            self._render_risk(snapshot)
            self._render_diagnostics(snapshot)
            self._last_render_state = render_state
            self._restore_page_scroll_positions(scroll_positions)
        self._render_simulation_actions(snapshot)
        if (
            self._standby_controller is not None
            and self._standby_snapshot is not None
            and self._standby_snapshot.message != self._live_refresh_status
        ):
            self._set_standby_status(self._standby_snapshot.message)
        if (
            self._continuous_controller is not None
            and self._continuous_snapshot is not None
        ):
            latest = self._continuous_snapshot.latest_refresh
            if (
                latest is not None
                and latest is not self._last_applied_continuous_refresh
            ):
                self._last_applied_continuous_refresh = latest
                self.replace_service(latest.service, start_immediately=True)
            if self._continuous_snapshot.message != self._live_refresh_status:
                self._set_standby_status(self._continuous_snapshot.message)
        if self._closing and self._service.shutdown_complete():
            self._timer.stop()
            self._live_poll_timer.stop()
            self.close()

    def _armed_live_display(self) -> tuple[str, str, str] | None:
        """Return (badge_status, safety_banner, risk_auth_line) when live is armed."""
        if (
            self._continuous_live_controller is not None
            or "continuous-live" in self._busy
        ):
            snap = self._continuous_live_snapshot
            exp_text = (
                _format_pacific_timestamp(snap.arming_expires_at_utc)
                if snap is not None and snap.arming_expires_at_utc is not None
                else "active check-in window"
            )
            sessions = snap.sessions_completed if snap is not None else 0
            detail = (
                snap.message
                if snap is not None and snap.message
                else "Continuous live supervisor armed."
            )
            return (
                "CONTINUOUS LIVE — ARMED",
                f"CONTINUOUS LIVE — ARMED · expires {exp_text} · "
                f"{sessions} session(s) completed · {detail}",
                f"Authorization CONTINUOUS LIVE — ARMED · authorized yes · "
                f"Multi-session live supervisor active (expires {exp_text}; "
                f"kill switch ready).",
            )
        if "pilot-prime-live" in self._busy:
            session_text = self._prime_live_armed_session or "next NYSE open"
            caps_text = (
                f" ({self._prime_live_armed_summary})"
                if self._prime_live_armed_summary
                else ""
            )
            return (
                "SUPERVISED LIVE — ARMED (STANDBY)",
                f"SUPERVISED LIVE STANDBY — ARMED for {session_text}{caps_text} · "
                f"Waiting for NYSE open · Kill switch ready.",
                f"Authorization SUPERVISED LIVE — ARMED (STANDBY) · authorized yes · "
                f"Armed for {session_text} NYSE open{caps_text} (kill switch ready).",
            )
        return None

    def _set_live_armed_style(self, widget: QWidget, armed: bool) -> None:
        target = "true" if armed else "false"
        if widget.property("liveArmed") != target:
            widget.setProperty("liveArmed", target)
            style = widget.style()
            if style is not None:
                style.unpolish(widget)
                style.polish(widget)

    def _render_status(self, snapshot: PortfolioManagerSnapshot) -> None:
        _set_label_text(self._lifecycle, f"Lifecycle  {snapshot.lifecycle.value}")
        provenance = (
            snapshot.observation.provenance.value
            if snapshot.observation is not None
            else "SYNTHETIC"
        )
        account_label = (
            f"account {snapshot.account_fingerprint[:12]}…"
            if snapshot.operating_mode is OperatingMode.READ_ONLY_SHADOW
            else "demo account"
        )
        _set_label_text(
            self._account,
            f"{provenance} · {account_label} · freshness {snapshot.freshness.status}",
        )
        hold = (
            " · unresolved simulation"
            if any(item.recovery_required for item in self._simulation_records)
            else ""
        )
        _set_label_text(
            self._risk_indicator,
            f"Risk  {snapshot.risk.blocked} blocked · {snapshot.risk.unavailable} "
            f"unavailable{hold}",
        )
        armed_display = self._armed_live_display()
        exec_status = (
            armed_display[0]
            if armed_display is not None
            else snapshot.execution_authorization.status
        )
        _set_label_text(
            self._authorization_indicator,
            f"Execution  {exec_status}",
        )
        self._set_live_armed_style(
            self._authorization_indicator, armed_display is not None
        )
        running = snapshot.lifecycle in {
            ServiceLifecycle.STARTING,
            ServiceLifecycle.RUNNING,
            ServiceLifecycle.STOPPING,
        }
        can_start = snapshot.operating_mode in {
            OperatingMode.RESEARCH,
            OperatingMode.SYNTHETIC_SIMULATION,
            OperatingMode.READ_ONLY_SHADOW,
        }
        if snapshot.operating_mode in {
            OperatingMode.SYNTHETIC_SIMULATION,
            OperatingMode.READ_ONLY_SHADOW,
        }:
            can_start = any(
                item.mode is snapshot.operating_mode
                and item.status is not CompositionStatus.GATED
                for item in snapshot.qualification
            )
        _set_enabled(self._start, can_start and not running and not self._closing)
        _set_enabled(self._stop, running and not self._closing)
        _set_enabled(self._refresh_button, running and not self._closing)
        _set_enabled(self._mode_select, not running and not self._closing)
        _set_enabled(self._research_interval, not self._closing)
        _set_label_text(
            self._safety,
            armed_display[1]
            if armed_display is not None
            else self._safety_text(snapshot),
        )
        self._set_live_armed_style(self._safety, armed_display is not None)
        if self._tray_icon is not None:
            self._tray_icon.setToolTip(
                "Portfolio Manager (Bot 1) — Continuous Live ARMED"
                if armed_display is not None
                else "Portfolio Manager (Bot 1) — Read-Only Shadow"
            )
        _set_label_text(
            self._mode_summary,
            f"Selected composition: "
            f"{snapshot.operating_mode.name.replace('_', ' ').title()}. "
            "Research fixtures are synthetic; shadow and supervised execution remain "
            "gated.",
        )
        display_mode = (
            OperatingMode.QUALIFIED_SUPERVISED_EXECUTION
            if armed_display is not None
            else snapshot.operating_mode
        )
        current = self._mode_select.findData(display_mode)
        if current >= 0 and self._mode_select.currentIndex() != current:
            self._mode_select.blockSignals(True)
            self._mode_select.setCurrentIndex(current)
            self._mode_select.blockSignals(False)
        show_sim = (
            snapshot.operating_mode is OperatingMode.SYNTHETIC_SIMULATION
            or self._demo_mode == "simulation"
        )
        _set_visible(self._simulation_card, show_sim)

    def _safety_text(self, snapshot: PortfolioManagerSnapshot) -> str:
        if snapshot.operating_mode is OperatingMode.READ_ONLY_SHADOW:
            if snapshot.execution_authorization.status == "READ-ONLY SHADOW — DISARMED":
                return (
                    "READ-ONLY SHADOW — DISARMED · attested read-only observation "
                    "and admitted dual-basis market inputs; live and paper order "
                    "dispatch remain disabled."
                )
            return (
                "READ-ONLY SHADOW — GATED · attested read-only observation and "
                "admitted dual-basis market inputs required; dispatch disabled."
            )
        if snapshot.operating_mode is OperatingMode.SYNTHETIC_SIMULATION:
            return (
                "SYNTHETIC / DISARMED · simulation actions require a fresh preview "
                "and separate approval; brokerage and live dispatch are absent."
            )
        if self._demo_mode == "a149":
            return (
                "SYNTHETIC / DISARMED · A149 evidence is a research diagnostic; "
                "provider access and order dispatch are unavailable."
            )
        if self._demo_mode == "simulation":
            return (
                "SYNTHETIC / DISARMED · legacy simulation is a separate fake-only "
                "diagnostic; a simulated result is not a broker order."
            )
        return (
            "SYNTHETIC / DISARMED · decision previews are informational; "
            "provider credentials, brokerage, and order dispatch are unavailable."
        )

    def _render_overview(self, snapshot: PortfolioManagerSnapshot) -> None:
        observation = snapshot.observation
        reobservation_required = observation is not None and any(
            item.account_changed_at is not None
            and observation.observed_at <= item.account_changed_at
            for item in self._simulation_records
        )
        if reobservation_required:
            self._portfolio_summary.setText("Fresh account observation required")
            self._portfolio_value_provenance.setText(
                "Activity retains the prior synthetic result."
            )
        elif observation is None:
            running = snapshot.lifecycle in {
                ServiceLifecycle.STARTING,
                ServiceLifecycle.RUNNING,
            }
            self._portfolio_summary.setText("Portfolio value unavailable")
            self._portfolio_value_provenance.setText(
                "Monitoring is running; awaiting the first observation."
                if running
                else (
                    "Click 'Refresh live data' to observe your Robinhood account."
                    if self._auto_refresh_enabled
                    else "Start monitoring to observe the fixture."
                )
            )
            self._holdings_provenance.setText("No portfolio observation is available.")
        else:
            equity = observation.broker_reported_equity
            self._portfolio_summary.setText(_money(equity))
            live_armed = self._armed_live_display() is not None
            if observation.provenance is ObservationProvenance.ROBINHOOD_READ_ONLY:
                equity_prefix = (
                    "Robinhood live observed equity at "
                    if live_armed
                    else "Read-only shadow observed equity at "
                )
            else:
                equity_prefix = "Synthetic observed equity at "
            self._portfolio_value_provenance.setText(
                f"{equity_prefix}{_format_timestamp(observation.observed_at)}"
            )
            observed_account = observation.observed_account_fingerprint
            account_status = (
                "matched"
                if observation.account_fingerprint == observed_account
                else "mismatch/unknown"
            )
            self._holdings_provenance.setText(
                f"Provenance: {observation.provenance.value} · "
                f"account binding {account_status} · "
                f"positions complete "
                f"{'yes' if observation.coverage.positions_complete else 'no'}"
            )
        allocation = (
            ()
            if reobservation_required
            else tuple((item.symbol, item.weight) for item in snapshot.allocation)
        )
        if (
            not allocation
            and not reobservation_required
            and observation is not None
            and not observation.positions
            and observation.coverage.positions_complete
            and observation.cash is not None
            and observation.cash > 0
            and observation.cash == observation.broker_reported_equity
        ):
            allocation = (("Cash", "1"),)
        _set_label_text(
            self._allocation_summary,
            "Observed allocation" if allocation else "Allocation unavailable",
        )
        if allocation != self._last_allocation_key:
            self._allocation_chart.set_allocations(allocation)
            self._last_allocation_key = allocation
        _set_visible(self._allocation_chart, self._allocation_chart.available)
        decisions = () if snapshot.latest is None else snapshot.latest.decisions
        if decisions:
            latest = next(
                (item for item in decisions if item.action != "HOLD"), decisions[0]
            )
            _set_label_text(
                self._overview_decision,
                f"{latest.action} {latest.symbol} ({latest.risk_status})\n"
                f"{latest.rationale}",
                tooltip=True,
            )
        else:
            _set_label_text(self._overview_decision, "Decision unavailable")
        samples = tuple(
            (
                entry.stored.recorded_at.strftime("%Y-%m-%d"),
                entry.performance.portfolio_return,
                entry.performance.benchmark_return,
            )
            for entry in snapshot.history
            if entry.performance is not None
        )
        persisted_points = ()
        spy_comparison = None
        if not samples and self._data_root is not None:
            acct_fp = snapshot.account_fingerprint
            if acct_fp and acct_fp not in self._spy_backfilled_accounts:
                self._spy_backfilled_accounts.add(acct_fp)
                try:
                    backfill_spy_benchmarks_from_runs(self._data_root, acct_fp)
                except Exception:  # noqa: BLE001
                    pass
            persisted_points = load_persisted_equity_curve(self._data_root, acct_fp)
            if persisted_points:
                spy_comparison = compute_spy_benchmark_comparison(persisted_points)
                if spy_comparison is not None:
                    samples = tuple(
                        (
                            pt.session_date.isoformat(),
                            f"{pt.portfolio_return_pct:+.2f}%",
                            f"{pt.spy_hold_return_pct:+.2f}%",
                        )
                        for pt in spy_comparison.points
                    )
                else:
                    samples = tuple(
                        (
                            pt.session_date.isoformat(),
                            f"{pt.portfolio_return_pct:+.2f}%"
                            if pt.portfolio_return_pct is not None
                            else "+0.00%",
                            f"{pt.benchmark_return_pct:+.2f}%"
                            if pt.benchmark_return_pct is not None
                            else "+0.00%",
                        )
                        for pt in persisted_points
                    )
        if samples != self._last_performance_key:
            self._performance_chart.set_samples(
                samples,
                unavailable_reason=(
                    "Performance chart unavailable · no admitted portfolio and "
                    "benchmark time series."
                ),
            )
            self._last_performance_key = samples
        _set_visible(self._performance_chart, self._performance_chart.available)
        if snapshot.performance is None:
            if spy_comparison is not None:
                self._performance_summary.setText(spy_comparison.summary_text)
            elif persisted_points:
                latest_pt = persisted_points[-1]
                port_ret = (
                    f"{latest_pt.portfolio_return_pct:+.2f}%"
                    if latest_pt.portfolio_return_pct is not None
                    else "+0.00%"
                )
                bench_text = (
                    f"{latest_pt.benchmark_symbol} "
                    f"{latest_pt.benchmark_return_pct:+.2f}%"
                    if latest_pt.benchmark_symbol is not None
                    and latest_pt.benchmark_return_pct is not None
                    else "benchmark unavailable"
                )
                self._performance_summary.setText(
                    f"Persisted live shadow · portfolio {port_ret} "
                    f"(${latest_pt.portfolio_equity:.2f}) · {bench_text} · "
                    f"{len(persisted_points)} session(s) recorded"
                )
            else:
                self._performance_summary.setText(
                    "Performance and benchmark values unavailable · no admitted series "
                    "was supplied."
                )
        else:
            performance = snapshot.performance
            self._performance_summary.setText(
                f"{performance.benchmark} · portfolio {performance.portfolio_return} · "
                f"benchmark {performance.benchmark_return} · "
                f"excess {performance.excess_return or 'unavailable'} · "
                f"period {performance.period or 'unavailable'}"
            )
        progress = snapshot.progress
        progress_text = (
            f"Research {progress.status.value} · {progress.message or 'Idle'} · "
            f"{progress.completed}/{progress.total} · observation "
            f"{snapshot.freshness.status}"
        )
        self._progress.setText(progress_text)
        self._overview_progress.setText(progress_text)

    def _render_holdings(self, snapshot: PortfolioManagerSnapshot) -> None:
        observation = snapshot.observation
        running = snapshot.lifecycle in {
            ServiceLifecycle.STARTING,
            ServiceLifecycle.RUNNING,
        }
        rows = []
        if observation is not None:
            total_equity = (
                observation.broker_reported_equity
                if observation.broker_reported_equity is not None
                and observation.broker_reported_equity > Decimal("0")
                else (
                    observation.locally_computed_equity
                    if observation.locally_computed_equity is not None
                    and observation.locally_computed_equity > Decimal("0")
                    else None
                )
            )
            for position in observation.positions:
                weight_text = "—"
                if total_equity is not None and position.market_value is not None:
                    weight_pct = (position.market_value / total_equity) * Decimal("100")
                    weight_text = f"{weight_pct:.1f}%"
                pnl_text = _money(position.unrealized_pnl)
                if (
                    position.unrealized_pnl is not None
                    and position.average_cost is not None
                    and position.average_cost > Decimal("0")
                    and position.quantity > Decimal("0")
                ):
                    cost_basis = position.average_cost * position.quantity
                    if cost_basis > Decimal("0"):
                        pnl_pct = (position.unrealized_pnl / cost_basis) * Decimal(
                            "100"
                        )
                        sign = "+" if pnl_pct >= Decimal("0") else ""
                        pnl_text = f"{pnl_text} ({sign}{pnl_pct:.1f}%)"
                rows.append(
                    (
                        str(position.symbol),
                        _format_quantity(position.quantity),
                        _format_quantity(position.available_to_sell),
                        _money(position.average_cost),
                        _money(position.current_price),
                        _money(position.market_value),
                        weight_text,
                        pnl_text,
                    )
                )
        if observation is None:
            empty_text = (
                "Holdings observation is unavailable while monitoring initializes. "
                "Wait for the next observation or click Refresh."
                if running
                else "Holdings observation is unavailable. Start monitoring to observe "
                "holdings."
            )
        elif not rows:
            if observation.coverage.positions_complete:
                if observation.cash is not None and observation.cash > 0:
                    empty_text = (
                        "Observed empty portfolio: 0 open positions "
                        f"(100% cash: {_money(observation.cash)})."
                    )
                else:
                    empty_text = "Observed empty portfolio: 0 open positions."
            else:
                empty_text = (
                    "Holdings observation is incomplete; zero listed positions do not "
                    "establish an empty portfolio."
                )
        else:
            empty_text = self._holdings_empty.text()
        _set_label_text(self._holdings_empty, empty_text)
        _set_rows(self._holdings, rows, empty_label=self._holdings_empty)

    def _render_research(self, snapshot: PortfolioManagerSnapshot) -> None:
        research = snapshot.research
        if research is None:
            self._research_summary.setText("Research facts unavailable.")
            lineage = None
        else:
            self._research_summary.setText(
                f"{research.provider_id} {research.provider_version} · "
                f"evidence "
                f"{'available' if research.evidence_available else 'unavailable'} · "
                f"symbols {', '.join(research.symbols) or 'none'} · "
                f"unavailable slots {len(research.unavailable)}"
            )
            lineage = research.lineage
        self._render_lineage(lineage)
        self._render_strategy_pivot(snapshot.strategy_pivot)
        latest = snapshot.latest
        decisions = () if latest is None else latest.decisions
        running = snapshot.lifecycle in {
            ServiceLifecycle.STARTING,
            ServiceLifecycle.RUNNING,
        }
        _set_label_text(
            self._recommendations_empty,
            (
                "Monitoring and research are running; waiting for the next decision "
                "evaluation."
                if running
                else "No decisions evaluated yet. Start monitoring and research "
                "to generate decisions."
            ),
        )
        decision_scope = (
            "read-only shadow"
            if snapshot.operating_mode is OperatingMode.READ_ONLY_SHADOW
            else "synthetic research"
        )
        decision_rows = [
            (
                item.symbol,
                decision_scope,
                item.action,
                "—"
                if item.target_quantity is None
                else _format_quantity(item.target_quantity),
                item.risk_status,
                "available" if item.evidence_available else "unavailable",
                "; ".join(
                    (
                        item.rationale,
                        *(_format_reason_code(r) for r in item.risk_reasons),
                        *(_format_reason_code(d) for d in item.provider_diagnostics),
                    )
                ),
            )
            for item in decisions
        ]
        _set_rows(
            self._recommendations,
            decision_rows,
            empty_label=self._recommendations_empty,
        )
        preview_rows = (
            []
            if latest is None
            else [
                (
                    item.symbol,
                    item.side,
                    _format_quantity(item.quantity),
                    _money(item.reference_price),
                    item.status,
                    _format_reason_codes(item.reasons) or "none",
                )
                for item in latest.preview_legs
            ]
        )
        _set_rows(self._previews, preview_rows, empty_label=self._previews_empty)
        a149 = None if latest is None else latest.arch149_preview
        self._render_arch149(a149, active=self._demo_mode == "a149" or a149 is not None)

    def _render_lineage(self, lineage: ResearchLineageDisplay | None) -> None:
        if lineage is None:
            self._lineage_summary.setText(
                "Lineage unavailable · no typed research-lineage record was supplied."
            )
            _set_rows(
                self._research_lineage_table,
                [],
                empty_label=self._research_lineage_empty,
            )
            return
        self._lineage_summary.setText(
            f"{lineage.source_kind} · candidate-only · order authority "
            f"{'present' if lineage.order_authority else 'false'} · "
            f"production {lineage.production_status}"
        )
        fields = (
            ("Research status", lineage.status),
            ("Evidence status", lineage.evidence_status),
            ("Strategy", lineage.strategy_id),
            ("Signal date", lineage.signal_date),
            ("Effective session", lineage.effective_session),
            ("Target symbol", lineage.target_symbol),
            ("Market session", lineage.market_input_session),
            ("Sizing policy", lineage.sizing_policy),
            ("Order authority", str(lineage.order_authority).lower()),
            ("Production status", lineage.production_status),
        )
        fields += tuple(
            (f"Research rank {index}", f"{symbol} · {_display_a149_score(score)}")
            for index, (symbol, score) in enumerate(lineage.ranked_scores, start=1)
        )
        _set_rows(
            self._research_lineage_table,
            list(fields),
            empty_label=self._research_lineage_empty,
        )

    def _render_strategy_pivot(self, assessment: PivotAssessment | None) -> None:
        if assessment is None and self._data_root is not None:
            assessment = load_latest_pivot_assessment(self._data_root)
        if assessment is None:
            _set_label_text(
                self._strategy_pivot_advisory,
                "Strategy pivot review: no candidate evidence supplied",
            )
            return
        if assessment.pivot_advisory and assessment.recommended_evaluation is not None:
            if assessment.assessment_id != self._notified_pivot_assessment_id:
                self._notified_pivot_assessment_id = assessment.assessment_id
                self._notify_tray(
                    "Strategy Pivot Candidate (Advisory)",
                    assessment.headline,
                    critical=False,
                )
            ev = assessment.recommended_evaluation
            sharpe_delta = format_fixed_decimal(ev.sharpe_delta, 2, signed=True)
            cagr_delta_pp = format_fixed_decimal(
                ev.cagr_delta * Decimal("100"), 2, signed=True
            )
            max_dd_delta_pp = format_fixed_decimal(
                ev.max_drawdown_delta * Decimal("100"), 2, signed=True
            )
            _set_label_text(
                self._strategy_pivot_advisory,
                f"{assessment.headline} · "
                f"Sharpe {sharpe_delta}, CAGR {cagr_delta_pp}pp, "
                f"MaxDD {max_dd_delta_pp}pp vs {assessment.active.strategy_id} "
                f"({assessment.active.evaluation_window}). "
                "Advisory only — the running strategy is unchanged; "
                "restart with the new --shadow-strategy after owner review.",
            )
            return
        _set_label_text(self._strategy_pivot_advisory, assessment.headline)

    def _render_activity(self, snapshot: PortfolioManagerSnapshot) -> None:
        running = snapshot.lifecycle in {
            ServiceLifecycle.STARTING,
            ServiceLifecycle.RUNNING,
        }
        _set_label_text(
            self._history_empty,
            (
                "Monitoring and research are running; no decision history has been "
                "recorded yet."
                if running
                else "No decision history recorded yet. Start monitoring and research "
                "to record evaluations."
            ),
        )
        self._render_history(snapshot.history)
        self._render_observed_orders(snapshot.observation)
        self._render_supervised_orders(snapshot.account_fingerprint)
        self._render_simulation_records(self._simulation_records)

    def _render_supervised_orders(self, account_fingerprint: str) -> None:
        intents = (
            load_supervised_execution_history(self._data_root, account_fingerprint)
            if self._data_root is not None
            else ()
        )
        if not intents and self._data_root is not None:
            from trading_bot.portfolio_manager.live_shadow_capture import (
                q6_accepted_account_scope_attestation,
            )

            live_fp = q6_accepted_account_scope_attestation().account_fingerprint
            if live_fp != account_fingerprint:
                intents = load_supervised_execution_history(self._data_root, live_fp)
        has_rows = bool(intents)
        if not has_rows:
            _set_label_text(
                self._supervised_orders_summary,
                "Audit trail for bounded supervised live orders (0 recorded).",
            )
            _set_rows(
                self._supervised_orders,
                [],
                empty_label=self._supervised_orders_empty,
            )
            return
        filled = sum(1 for item in intents if item.status == "FILLED")
        cancelled = sum(1 for item in intents if item.status == "CANCELLED")
        open_count = sum(
            1 for item in intents if item.status in {"SUBMITTED", "PARTIALLY_FILLED"}
        )
        _set_label_text(
            self._supervised_orders_summary,
            f"Recorded {len(intents)} supervised order(s) · filled {filled} · "
            f"open {open_count} · cancelled {cancelled}.",
        )
        ordered = tuple(reversed(intents))
        rows = [
            (
                _format_timestamp(item.updated_at),
                item.symbol.value,
                item.side.upper(),
                item.order_type.upper(),
                (
                    f"{item.filled_quantity}/{item.quantity}"
                    if item.quantity is not None
                    else f"fractional (${item.order_notional:,.2f})"
                ),
                f"${item.order_notional:,.2f}",
                item.status,
                item.reason or item.provider_order_id or "—",
            )
            for item in ordered
        ]
        _set_rows(
            self._supervised_orders,
            rows,
            empty_label=self._supervised_orders_empty,
        )

    def _update_drawdown_monitor_label(
        self,
        snapshot: PortfolioManagerSnapshot,
        current_equity: Decimal | None,
    ) -> None:
        if not hasattr(self, "_grad_breaker_live_status") or self._data_root is None:
            return
        if current_equity is None or current_equity <= Decimal("0"):
            _set_label_text(
                self._grad_breaker_live_status,
                "Drawdown monitor: awaiting live equity observation.",
            )
            return
        try:
            policy = load_graduation_policy(self._data_root)
            curve = load_persisted_equity_curve(
                self._data_root, snapshot.account_fingerprint
            )
            hwm = current_equity
            for pt in curve:
                if pt.equity > hwm:
                    hwm = pt.equity
            ev = evaluate_drawdown_circuit_breaker(
                current_equity=current_equity,
                high_water_mark_equity=hwm,
                policy=policy,
            )
            headroom = max(Decimal("0.00"), ev.threshold_pct - ev.drawdown_pct)
            state_tag = "TRIPPED" if ev.tripped else "OK"
            _set_label_text(
                self._grad_breaker_live_status,
                f"Drawdown monitor [{state_tag}]: HWM ${hwm:,.2f} · "
                f"Current ${current_equity:,.2f} · Drawdown {ev.drawdown_pct:.2f}% / "
                f"{ev.threshold_pct:.1f}% limit ({headroom:.2f}% headroom).",
            )
        except Exception:  # noqa: BLE001
            _set_label_text(
                self._grad_breaker_live_status,
                "Drawdown monitor: unavailable.",
            )

    def _render_risk(self, snapshot: PortfolioManagerSnapshot) -> None:
        obs = snapshot.observation
        obs_eq = (
            obs.broker_reported_equity
            if obs is not None and obs.broker_reported_equity is not None
            else (obs.locally_computed_equity if obs is not None else None)
        )
        if obs_eq is not None and obs_eq >= Decimal("0"):
            self._update_peer_reserve_labels(obs_eq)
        self._update_drawdown_monitor_label(snapshot, obs_eq)
        risk = snapshot.risk
        self._risk_summary.setText(
            f"Preview {risk.approved} · blocked {risk.blocked} · unavailable "
            f"{risk.unavailable} · "
            f"reasons {_format_reason_codes(risk.reasons) or 'none'}"
        )
        auth = snapshot.execution_authorization
        armed_display = self._armed_live_display()
        self._execution_authorization.setText(
            armed_display[2]
            if armed_display is not None
            else (
                f"Authorization {auth.status} · authorized "
                f"{'yes' if auth.authorized else 'no'} · {auth.reason}"
            )
        )
        if hasattr(self, "_pilot_disarm_standby_button"):
            _set_enabled(
                self._pilot_disarm_standby_button,
                "pilot-prime-live" in self._busy and not self._closing,
            )
        if hasattr(self, "_pilot_prime_live_button"):
            _set_enabled(
                self._pilot_prime_live_button,
                "pilot-prime-live" not in self._busy
                and "continuous-live" not in self._busy
                and not self._closing,
            )
        if hasattr(self, "_continuous_live_button"):
            _set_enabled(
                self._continuous_live_button,
                "pilot-prime-live" not in self._busy and not self._closing,
            )
        if hasattr(self, "_continuous_live_status_label") and (
            self._continuous_live_snapshot is not None
        ):
            cl_snap = self._continuous_live_snapshot
            exp_ts = (
                _format_pacific_timestamp(cl_snap.arming_expires_at_utc)
                if cl_snap.arming_expires_at_utc is not None
                else None
            )
            exp_note = f" · armed until {exp_ts}" if exp_ts is not None else ""
            self._continuous_live_status_label.setText(
                f"Continuous live [{cl_snap.state.value}]: {cl_snap.message}"
                f"{exp_note} · sessions {cl_snap.sessions_completed} · "
                f"orders {cl_snap.total_orders_placed}."
            )
        kill_state = self._service.kill_switch_state()
        pilot_kill_state = None
        if self._data_root is not None:
            try:
                pilot_kill_state = read_pilot_kill_switch_state(self._data_root)
            except Exception:  # noqa: BLE001
                pilot_kill_state = None
        if snapshot.kill_switch_engaged or (
            pilot_kill_state is not None and pilot_kill_state.engaged
        ):
            reason_text = (
                snapshot.kill_switch_reason
                if snapshot.kill_switch_engaged
                else (
                    pilot_kill_state.reason
                    if pilot_kill_state is not None
                    else "unspecified"
                )
            ) or "unspecified"
            _set_label_text(
                self._kill_switch_status,
                f"KILL SWITCH ENGAGED — ALL DISPATCH HALTED ({reason_text})",
                tooltip=True,
            )
            _set_enabled(self._kill_switch_button, False)
            _set_enabled(
                self._reset_kill_switch_button,
                not self._closing and pilot_kill_state is not None,
            )
        elif kill_state is not None or pilot_kill_state is not None:
            _set_label_text(
                self._kill_switch_status,
                "Kill switch: READY (standby)",
                tooltip=True,
            )
            _set_enabled(
                self._kill_switch_button,
                not self._closing and kill_state is not None,
            )
            _set_enabled(self._reset_kill_switch_button, False)
        else:
            _set_label_text(
                self._kill_switch_status,
                "Kill switch: not attached (disarmed mode)",
                tooltip=True,
            )
            _set_enabled(self._kill_switch_button, False)
            _set_enabled(self._reset_kill_switch_button, False)
        _set_rows(
            self._qualification_table,
            [
                (
                    item.label,
                    item.status.value,
                    item.summary
                    + (
                        " · Reasons: " + _format_reason_codes(item.reasons)
                        if item.reasons
                        else ""
                    ),
                )
                for item in snapshot.qualification
            ],
        )
        if not snapshot.unavailable:
            self._dependencies_summary.setText(
                "No additional pipeline unavailability reasons were supplied."
            )
        else:
            self._dependencies_summary.setText(
                "Unavailability: "
                + " · ".join(
                    f"{item.scope}: {_format_reason_code(item.code)} — {item.message}"
                    for item in snapshot.unavailable
                )
            )
        reconciliation = snapshot.reconciliation
        if reconciliation is None:
            self._reconciliation_summary.setText(
                "An unresolved simulation requires independent reconciliation."
                if any(item.recovery_required for item in self._simulation_records)
                else "No qualified broker reconciliation is connected."
            )
        else:
            rec_reason = (
                _format_reason_code(reconciliation.reason)
                if reconciliation.reason
                else "none"
            )
            self._reconciliation_summary.setText(
                f"{reconciliation.status} · filled "
                f"{reconciliation.cumulative_filled_quantity} · "
                f"facts {reconciliation.fact_count} · recovery required "
                f"{'yes' if reconciliation.recovery_required else 'no'} · "
                f"{rec_reason}"
            )

    def _render_diagnostics(self, snapshot: PortfolioManagerSnapshot) -> None:
        diagnostic_text = (
            _format_reason_code(snapshot.diagnostic) if snapshot.diagnostic else "none"
        )
        _set_label_text(
            self._worker_health,
            f"Monitoring: {snapshot.monitor_health.value}   |   "
            f"Research: {snapshot.research_health.value}   |   "
            f"Lifecycle: {snapshot.lifecycle.value}\n"
            f"Diagnostic: {diagnostic_text}",
            tooltip=True,
        )
        provenance = (
            snapshot.observation.provenance.value
            if snapshot.observation is not None
            else "unavailable"
        )
        _set_label_text(
            self._diagnostics_summary,
            f"Mode: {snapshot.operating_mode.value}   |   "
            f"Source: {provenance}   |   "
            f"Freshness: {snapshot.freshness.status}\n"
            f"Account binding: {snapshot.account_fingerprint[:12]}…   |   "
            f"State DB: {self._service.state_path.name}",
            tooltip=True,
        )
        oauth_text = (
            f"OAuth token ({snapshot.oauth_expiry_status}): "
            f"{snapshot.oauth_expiry_detail}"
            if snapshot.oauth_expiry_status is not None
            else (
                "OAuth token: Active (managed in Windows Credential Manager)"
                if provenance == "ROBINHOOD_READ_ONLY"
                else "OAuth token expiry: not configured (offline/synthetic mode)"
            )
        )
        _set_label_text(self._oauth_expiry_label, oauth_text, tooltip=True)
        trading_window = snapshot.trading_window
        tw_ref_year = (
            trading_window.session_date.year
            if trading_window is not None and trading_window.session_date is not None
            else (
                trading_window.next_window_open_utc.year
                if trading_window is not None
                and trading_window.next_window_open_utc is not None
                else None
            )
        )
        if self._auto_refresh_enabled and (
            trading_window is None or (tw_ref_year is not None and tw_ref_year < 2025)
        ):
            try:
                trading_window = TradingWindowEvaluator().evaluate(datetime.now(UTC))
            except Exception:  # noqa: BLE001
                pass
        if trading_window is None:
            window_text = (
                "NYSE trading window: unavailable (out-of-range synthetic clock)"
            )
        elif trading_window.is_within_trading_window:
            closes_text = (
                _format_pacific_timestamp(trading_window.window_close_utc)
                if trading_window.window_close_utc is not None
                else "unknown"
            )
            window_text = (
                f"NYSE trading window: OPEN "
                f"({trading_window.session_date}, closes {closes_text})"
            )
        else:
            next_open_text = (
                _format_pacific_timestamp(trading_window.next_window_open_utc)
                if trading_window.next_window_open_utc is not None
                else "unavailable"
            )
            window_text = (
                f"NYSE trading window: {trading_window.state.value} "
                f"— next open {next_open_text}"
            )
        _set_label_text(self._trading_window_label, window_text, tooltip=True)
        if self._data_root is not None and hasattr(self, "_recent_logs_viewer"):
            recent_lines = read_recent_log_lines(self._data_root, max_lines=60)
            formatted_lines = [_format_log_line_pacific(line) for line in recent_lines]
            joined = "\n\n".join(formatted_lines)
            if joined != self._recent_logs_viewer.toPlainText():
                self._recent_logs_viewer.setPlainText(joined)

    def _render_simulation_actions(self, snapshot: PortfolioManagerSnapshot) -> None:
        is_simulation = snapshot.operating_mode is OperatingMode.SYNTHETIC_SIMULATION
        running = snapshot.lifecycle is ServiceLifecycle.RUNNING
        busy = bool(self._busy)
        available = any(
            item.mode is OperatingMode.SYNTHETIC_SIMULATION
            and item.status is not CompositionStatus.GATED
            for item in snapshot.qualification
        )
        can_act = (
            is_simulation and running and available and not busy and not self._closing
        )
        preview = self._synthetic_preview
        authorization = self._synthetic_authorization
        state = snapshot.synthetic_pilot_state
        matching_result = (
            snapshot.synthetic_pilot_result
            if (
                preview is not None
                and snapshot.synthetic_pilot_result is not None
                and snapshot.synthetic_pilot_result.preview_id == preview.preview_id
            )
            else None
        )
        preview_consumed = state.preview_consumed
        preview_remaining, auth_remaining = (
            self._service.synthetic_pilot_remaining_validity()
        )
        preview_expired = state.preview_expired
        preview_valid_ready = state.preview_ready
        auth_expired = state.authorization_expired
        auth_valid = state.effective_authorized

        _set_enabled(self._preview_simulation, can_act)
        _set_enabled(
            self._authorize_simulation,
            can_act and preview_valid_ready and not auth_valid,
        )
        _set_enabled(self._dispatch_simulation, can_act and auth_valid)

        self._render_execution_review(
            snapshot=snapshot,
            preview=preview,
            authorization=authorization,
            matching_result=matching_result,
            preview_consumed=preview_consumed,
            preview_remaining=preview_remaining,
            auth_remaining=auth_remaining,
            preview_expired=preview_expired,
            auth_valid=auth_valid,
            auth_expired=auth_expired,
            is_simulation=is_simulation,
            running=running,
        )

        if self._busy:
            return
        if not is_simulation:
            if not self._owner_action_message.startswith(
                ("Start held:", "Stop workers before")
            ):
                _set_label_text(
                    self._simulation_action_message,
                    "Select --mode simulation at launch to use the separate explicit "
                    "fake-only pilot.",
                    tooltip=True,
                )
        elif not running:
            if not self._owner_action_message.startswith(
                ("Start held:", "Stop workers before", "Simulation ")
            ):
                _set_label_text(
                    self._simulation_action_message,
                    "Start the selected synthetic simulation to enable preview "
                    "actions.",
                    tooltip=True,
                )
        elif preview_consumed:
            message = self._owner_action_message or _dispatch_message(matching_result)
            _set_label_text(self._simulation_action_message, message, tooltip=True)
        elif preview is None:
            if not self._owner_action_message.startswith(
                ("Preview held:", "Authorize held:", "Dispatch held:")
            ):
                _set_label_text(
                    self._simulation_action_message,
                    "No current preview. Build a fresh preview before approval.",
                    tooltip=True,
                )
        elif preview_expired:
            _set_label_text(
                self._simulation_action_message,
                "Preview expired after 30 seconds. Build a fresh preview before "
                "approval.",
                tooltip=True,
            )
        elif auth_expired:
            _set_label_text(
                self._simulation_action_message,
                "Approval expired after 30 seconds. Authorize again or build a "
                "fresh preview.",
                tooltip=True,
            )
        elif self._owner_action_message:
            _set_label_text(
                self._simulation_action_message,
                self._owner_action_message,
                tooltip=True,
            )

    def _render_execution_review(
        self,
        *,
        snapshot: PortfolioManagerSnapshot,
        preview,  # noqa: ANN001
        authorization,  # noqa: ANN001
        matching_result,  # noqa: ANN001
        preview_consumed: bool,
        preview_remaining: float | None,
        auth_remaining: float | None,
        preview_expired: bool,
        auth_valid: bool,
        auth_expired: bool,
        is_simulation: bool,
        running: bool,
    ) -> None:
        if "preview" in self._busy:
            badge = "Building preview"
        elif "authorize" in self._busy:
            badge = "Authorizing"
        elif "dispatch" in self._busy:
            badge = "Executing"
        elif not is_simulation or not running:
            badge = "Stopped"
        elif preview_consumed:
            badge, _consumed_auth_state = _classify_dispatch_outcome(matching_result)
        elif preview is None:
            last_result = snapshot.synthetic_pilot_result
            if last_result is not None and (
                last_result.status is not None or last_result.reason is not None
            ):
                badge, _consumed_auth_state = _classify_dispatch_outcome(last_result)
            else:
                badge = "No preview"
        elif preview_expired:
            badge = "Preview expired"
        elif _pilot_status(preview) != "READY":
            badge = "Held or blocked"
        elif auth_valid:
            badge = "Authorized"
        elif auth_expired:
            badge = "Approval expired"
        else:
            badge = "Preview ready"
        _set_label_text(self._execution_state_badge, badge)

        if preview is None:
            for field in (
                self._review_order,
                self._review_quantity,
                self._review_price,
                self._review_order_value,
                self._review_current_allocation,
                self._review_proposed_allocation,
                self._review_risk_disposition,
                self._review_risk_reasons,
                self._review_provenance,
                self._review_preview_countdown,
                self._review_auth_countdown,
            ):
                _set_label_text(field, "—")
            _set_label_text(
                self._review_auth_state,
                "Stopped" if not running else "Not authorized",
            )
            return

        leg = None
        if preview.leg_id is not None:
            leg = next(
                (
                    item
                    for item in preview.composition.order_plan.legs
                    if item.leg_id == preview.leg_id
                ),
                None,
            )
        if leg is None:
            _set_label_text(self._review_order, "No order")
            _set_label_text(self._review_quantity, "—")
            _set_label_text(self._review_price, "—")
            _set_label_text(self._review_order_value, "—")
            _set_label_text(self._review_current_allocation, "Unavailable")
            _set_label_text(self._review_proposed_allocation, "Unavailable")
        else:
            _set_label_text(self._review_order, f"{leg.side.value} {leg.symbol}")
            _set_label_text(self._review_quantity, _format_quantity(leg.quantity))
            _set_label_text(self._review_price, _money(leg.reference_price))
            _set_label_text(self._review_order_value, _money(leg.gross_notional))
            current_alloc, proposed_alloc = _preview_allocations(
                preview.observation, leg
            )
            _set_label_text(self._review_current_allocation, current_alloc)
            _set_label_text(self._review_proposed_allocation, proposed_alloc)

        _set_label_text(self._review_risk_disposition, _pilot_status(preview))
        reasons = tuple(dict.fromkeys(preview.reason_codes))
        _set_label_text(
            self._review_risk_reasons,
            _format_reason_codes(reasons) if reasons else "None",
            tooltip=True,
        )
        _set_label_text(
            self._review_provenance,
            f"{preview.observation.provenance.value} · "
            f"{_format_timestamp(preview.decision_at)}",
            tooltip=True,
        )
        if preview_consumed:
            _set_label_text(self._review_preview_countdown, "Consumed")
        elif preview_expired:
            _set_label_text(self._review_preview_countdown, "Expired")
        else:
            _set_label_text(
                self._review_preview_countdown, _format_countdown(preview_remaining)
            )

        if "authorize" in self._busy:
            auth_state_text = "Authorizing…"
        elif preview_consumed:
            _outcome_badge, auth_state_text = _classify_dispatch_outcome(
                matching_result
            )
        elif auth_valid:
            auth_state_text = "Authorized (fake simulation only)"
        elif authorization is not None and (auth_expired or preview_expired):
            auth_state_text = "Expired"
        elif not running:
            auth_state_text = "Stopped"
        else:
            auth_state_text = "Not authorized"
        _set_label_text(self._review_auth_state, auth_state_text)
        if preview_consumed:
            _set_label_text(self._review_auth_countdown, "Consumed")
        elif authorization is not None and (auth_expired or preview_expired):
            _set_label_text(self._review_auth_countdown, "Expired")
        else:
            _set_label_text(
                self._review_auth_countdown,
                _format_countdown(auth_remaining) if authorization is not None else "—",
            )

    def _load_order_attribution_maps(
        self, account_fingerprint: str
    ) -> tuple[dict[str, Decimal], frozenset[str], frozenset[str]]:
        """Return (bot1_notional_by_order_id, bot1_ids, bot2_ids) for display."""
        bot1_notional: dict[str, Decimal] = {}
        bot1_ids: set[str] = set()
        bot2_ids: set[str] = set()

        if self._data_root is not None:
            try:
                intents = load_supervised_execution_history(
                    self._data_root, account_fingerprint
                )
                if not intents:
                    from trading_bot.portfolio_manager.live_shadow_capture import (
                        q6_accepted_account_scope_attestation,
                    )

                    live_fp = (
                        q6_accepted_account_scope_attestation().account_fingerprint
                    )
                    if live_fp != account_fingerprint:
                        intents = load_supervised_execution_history(
                            self._data_root, live_fp
                        )
                for item in intents:
                    if item.provider_order_id:
                        bot1_ids.add(item.provider_order_id)
                        bot1_notional[item.provider_order_id] = item.order_notional
            except Exception:
                pass

        registry_roots: list[Path] = []
        if self._data_root is not None:
            local_reg = self._data_root / "state" / "shared-order-registry"
            if local_reg.exists():
                registry_roots.append(local_reg)
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            registry_roots.append(SHARED_ORDER_REGISTRY_ROOT)

        for reg_root in registry_roots:
            try:
                reg = SharedOrderOwnershipRegistry(reg_root)
                bot1_ids.update(
                    reg.known_order_ids_for_bot(
                        account_fingerprint=account_fingerprint,
                        bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
                    )
                )
                bot2_ids.update(
                    reg.known_order_ids_for_bot(
                        account_fingerprint=account_fingerprint,
                        bot_id=BotId.INTRADAY_BOT2,
                    )
                )
            except Exception:
                continue

        return bot1_notional, frozenset(bot1_ids), frozenset(bot2_ids)

    def _render_observed_orders(self, observation: PortfolioObservation | None) -> None:
        if observation is None:
            self._orders_heading.setText("No order observation is available.")
            _set_rows(
                self._observed_orders, [], empty_label=self._observed_orders_empty
            )
            return
        scope = observation.coverage.order_scope
        if scope is OrderCoverage.UNKNOWN:
            self._orders_heading.setText(
                "Order scope UNKNOWN · total pending order count UNKNOWN. "
                "Zero returned rows do not establish an empty account-wide order set."
            )
            _set_rows(
                self._observed_orders, [], empty_label=self._observed_orders_empty
            )
            return
        bot1_notional, bot1_ids, bot2_ids = self._load_order_attribution_maps(
            observation.account_fingerprint
        )
        rows = [
            (
                _format_timestamp(order.created_at),
                str(order.symbol),
                order.side.upper(),
                _format_observed_order_status(order),
                _order_quantity(order.quantity),
                _format_quantity(order.filled_quantity),
                _format_observed_order_owner(
                    order, bot1_ids=bot1_ids, bot2_ids=bot2_ids
                ),
                (
                    f"${bot1_notional[order.order_id]:,.2f}"
                    if order.order_id in bot1_notional
                    else "—"
                ),
            )
            for order in observation.orders
        ]
        _set_rows(self._observed_orders, rows, empty_label=self._observed_orders_empty)
        if observation.provenance is ObservationProvenance.ROBINHOOD_READ_ONLY:
            self._orders_heading.setText(
                f"Robinhood broker order feed · {len(rows)} observed order(s) · "
                "cross-referenced with Bot 1 & Bot 2 ledgers."
            )
        else:
            self._orders_heading.setText(
                f"Scope {scope.value} / {observation.provenance.value} · "
                f"{len(rows)} observed rows; this does not expand source visibility."
            )

    def _render_history(self, history: tuple[HistoryEntry, ...]) -> None:
        rows = [
            (
                _format_timestamp(entry.presentation.decision_at),
                _format_strategy_label(
                    entry.presentation.strategy_id,
                    entry.presentation.strategy_version,
                ),
                _history_status(entry.presentation),
                _history_target_signal(entry.presentation),
                _history_universe_label(entry.presentation),
                _history_summary(entry.presentation),
            )
            for entry in reversed(history)
        ]
        _set_rows(self._history, rows, empty_label=self._history_empty)

    def _render_arch149(
        self, preview: Arch149PreviewDisplay | None, *, active: bool
    ) -> None:
        _set_visible(self._arch149_heading, active)
        _set_visible(self._arch149_summary, active)
        _set_visible(self._arch149_details, active)
        _set_visible(self._arch149_table, active)
        _set_visible(self._recommendations_heading, not active)
        _set_visible(self._previews_heading, not active)
        if active:
            _set_visible(self._recommendations, False)
            _set_visible(self._recommendations_empty, False)
            _set_visible(self._previews, False)
            _set_visible(self._previews_empty, False)
        if not active:
            _set_rows(self._arch149_table, [])
            return
        if preview is None:
            _set_label_text(
                self._arch149_summary,
                "A149 synthetic diagnostic selected; target and hypothetical legs "
                "appear after Start.",
            )
            _set_label_text(
                self._arch149_details,
                "Unadmitted research evidence only. No provider, brokerage, or "
                "dispatch is used.",
            )
            _set_rows(self._arch149_table, [])
            return
        self._arch149_summary.setText(
            f"{preview.strategy_id} · {preview.classification} · "
            f"evidence {preview.evidence_status} · authority {preview.authority_status}"
        )
        self._arch149_details.setText(
            f"Signal {preview.signal_date or 'unavailable'} → session "
            f"{preview.next_session or 'unavailable'} · target "
            f"{preview.selected_target or 'unavailable'} · "
            f"risk {preview.risk_status} · reasons "
            f"{', '.join(preview.risk_reasons) or 'none'} · "
            f"historical evidence {preview.historical_evidence_summary}"
        )
        rows = [
            (
                f"RANK {index}",
                symbol,
                _display_a149_score(score),
                "—",
                "SELECTED TARGET"
                if symbol == preview.selected_target
                else "SYNTHETIC SCORE",
            )
            for index, (symbol, score) in enumerate(preview.ranked_scores, start=1)
        ]
        rows.extend(
            (
                "HYPOTHETICAL LEG",
                item.symbol,
                item.side,
                f"{_format_quantity(item.quantity)} @ OPEN "
                f"{_money(item.reference_price)}",
                f"{item.cost_case}: {item.status} · {item.rationale}",
            )
            for item in preview.legs
        )
        if not rows:
            rows.append(
                (
                    "PLAN",
                    preview.selected_target or "unavailable",
                    "NONE",
                    "—",
                    preview.status,
                )
            )
        _set_rows(self._arch149_table, rows)

    def _engage_kill_switch(self) -> None:
        if self._closing:
            return
        if self._service.kill_switch_state() is None:
            self._refresh()
            return
        answer = QMessageBox.warning(
            self,
            "Engage kill switch",
            "Engage the durable supervised execution kill switch and halt all "
            "order dispatch?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes or self._closing:
            return
        try:
            self._service.engage_kill_switch("OWNER_DESKTOP_KILL_SWITCH")
        except Exception as error:
            self._set_action_message(f"Kill switch action failed: {error}")
        else:
            self._set_action_message("Kill switch engaged: OWNER_DESKTOP_KILL_SWITCH.")
        self._refresh()

    def _preview_synthetic_simulation(self) -> None:
        self._submit_background(
            "preview",
            self._service.preview_synthetic_pilot,
        )

    def _authorize_synthetic_simulation(self) -> None:
        snapshot = self._service.snapshot()
        preview = snapshot.synthetic_pilot_preview
        state = snapshot.synthetic_pilot_state
        if preview is None or _pilot_status(preview) != "READY":
            return
        if state.preview_expired:
            self._set_action_message(
                "Preview expired after 30 seconds. Build a fresh preview before "
                "approval."
            )
            self._refresh()
            return
        answer = QMessageBox.question(
            self,
            "Authorize one synthetic preview",
            "Authorize this exact synthetic preview for fake-only simulation? "
            "This does not authorize a broker or live order.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self._closing:
            return
        refreshed = self._service.snapshot()
        current = refreshed.synthetic_pilot_preview
        if (
            current is None
            or current.preview_id != preview.preview_id
            or not refreshed.synthetic_pilot_state.preview_ready
        ):
            self._set_action_message(
                "Preview changed or expired before approval was submitted. "
                "Build a fresh preview."
            )
            self._refresh()
            return
        self._submit_background(
            "authorize",
            lambda: self._service.authorize_synthetic_pilot(
                preview_id=preview.preview_id
            ),
        )

    def _dispatch_synthetic_simulation(self) -> None:
        snapshot = self._service.snapshot()
        preview = snapshot.synthetic_pilot_preview
        authorization = snapshot.synthetic_pilot_authorization
        state = snapshot.synthetic_pilot_state
        if (
            preview is None
            or authorization is None
            or authorization.preview_id != preview.preview_id
        ):
            return
        if not state.effective_authorized:
            self._set_action_message(
                "Preview or approval expired after 30 seconds. Build a fresh preview "
                "and authorize again."
                if (state.preview_expired or state.authorization_expired)
                else "Authorization is no longer active. Build a fresh preview and "
                "authorize again."
            )
            self._refresh()
            return
        self._submit_background(
            "dispatch",
            lambda: self._service.dispatch_synthetic_pilot(
                preview_id=preview.preview_id,
                authorization_id=authorization.authorization_id,
            ),
        )

    def _submit_background(
        self,
        label: str,
        function,  # noqa: ANN001
        *,
        passive: bool = False,
    ) -> None:
        busy_set = self._passive_busy if passive else self._busy
        if label in busy_set or self._closing:
            return
        busy_set.add(label)
        if not passive:
            self._set_action_message(f"{label.title()} in progress…")
        task = _BackgroundCall(function, label, passive=passive)
        task.signals.finished.connect(self._background_finished)
        self._background_calls.add(task)
        QThreadPool.globalInstance().start(task)
        if not passive:
            self._refresh()

    def _background_finished(self, task, result, error) -> None:  # noqa: ANN001
        self._background_calls.discard(task)
        if task.passive:
            self._passive_busy.discard(task.label)
            if error is not None:
                _set_label_text(
                    self._simulation_status_summary,
                    "Simulation history refresh failed; retained status may be stale.",
                    tooltip=True,
                )
            elif task.label == "simulation-status":
                self._simulation_records = tuple(result)
            self._refresh()
            return

        self._busy.discard(task.label)
        if task.label == "live-shadow-refresh":
            if error is not None:
                self._set_standby_status(f"Live shadow refresh failed: {error}")
            elif isinstance(result, AutoRefreshResult):
                self.replace_service(result.service, start_immediately=True)
                if self._data_root is not None:
                    try:
                        record_shadow_equity_point(self._data_root, result)
                        dirs = resolve_data_dirs(self._data_root)
                        has_backup = dirs.backups_dir.exists() and any(
                            p.is_dir() for p in dirs.backups_dir.iterdir()
                        )
                        if not has_backup:
                            run_post_session_maintenance(
                                self._data_root,
                                account_fingerprint=result.account_fingerprint,
                                now_utc=result.refreshed_at_utc,
                            )
                    except Exception:  # noqa: BLE001
                        pass
                self._set_standby_status(
                    f"Live data refreshed (session {result.valuation_session}, "
                    f"{result.quotes_count} quote(s), 0 orders placed)."
                )
            self._refresh()
            return
        if task.label == "prime-dry-run":
            self._standby_controller = None
            if self._prime_dry_run_button is not None:
                self._prime_dry_run_button.setText("Prime dry-run")
            if error is not None:
                self._set_standby_status(f"Prime dry-run failed: {error}")
            elif isinstance(result, StandbyPrimeSnapshot):
                self._standby_snapshot = result
                if (
                    result.state is StandbyPrimeState.COMPLETED
                    and result.refresh_result is not None
                ):
                    self.replace_service(
                        result.refresh_result.service, start_immediately=True
                    )
                    if self._data_root is not None:
                        try:
                            record_shadow_equity_point(
                                self._data_root, result.refresh_result
                            )
                        except Exception:  # noqa: BLE001
                            pass
                self._set_standby_status(result.message)
            self._refresh()
            return
        if task.label == "continuous-shadow":
            self._continuous_controller = None
            if self._continuous_shadow_button is not None:
                self._continuous_shadow_button.setText("Start continuous shadow")
            if error is not None:
                self._set_standby_status(f"Continuous shadow failed: {error}")
            elif isinstance(result, ContinuousLoopSnapshot):
                self._continuous_snapshot = result
                if (
                    result.latest_refresh is not None
                    and result.latest_refresh
                    is not self._last_applied_continuous_refresh
                ):
                    self._last_applied_continuous_refresh = result.latest_refresh
                    self.replace_service(
                        result.latest_refresh.service, start_immediately=True
                    )
                self._set_standby_status(result.message)
            self._refresh()
            return
        if task.label == "after-hours-research":
            if error is not None:
                self._set_standby_status(f"Research evaluation skipped: {error}")
            elif isinstance(result, AfterHoursResearchResult):
                self._set_standby_status(
                    f"Research evaluation complete (advisory only): "
                    f"{result.assessment.headline}"
                )
            self._refresh()
            return
        if task.label == "oauth-reconnect":
            if self._oauth_reconnect_label is not None:
                if error is not None:
                    self._oauth_reconnect_label.setText(
                        f"Robinhood reconnect failed: {error}"
                    )
                else:
                    quotes = (
                        result.get("quotes_count", 0) if isinstance(result, dict) else 0
                    )
                    self._oauth_reconnect_label.setText(
                        f"Robinhood read-only OAuth verified ({quotes} quote(s), "
                        "0 orders placed)."
                    )
            self._refresh()
            return
        if task.label == "pilot-prime-live":
            self._prime_live_armed_session = None
            self._prime_live_armed_summary = None
            self._set_standby_status("")
            if hasattr(self, "_pilot_status_label"):
                if error is not None:
                    self._pilot_status_label.setText(f"Prime live halted: {error}")
                    if self._ops_logger is not None:
                        self._ops_logger.log(
                            "PRIME_LIVE_HALT", str(error), level="WARNING"
                        )
                    self._send_discord_alert_async(
                        category=AlertCategory.CRITICAL_HALT,
                        severity=AlertSeverity.WARNING,
                        title="Live Pilot Halted",
                        message=f"Prime live halted: {error}",
                    )
                elif isinstance(result, dict):
                    placed = result.get("orders_placed", 0)
                    halt = result.get("halt_reason") or (
                        result.get("status") if result.get("ok") is False else None
                    )
                    if halt == "STANDBY_DISARMED_BY_OPERATOR":
                        msg = (
                            "Supervised live standby disarmed by operator "
                            "(0 orders placed)."
                        )
                        self._pilot_status_label.setText(msg)
                    elif halt:
                        msg = f"Prime live halted: {halt} ({placed} order(s) placed)."
                        self._pilot_status_label.setText(msg)
                        if self._ops_logger is not None:
                            self._ops_logger.log(
                                "PRIME_LIVE_HALT", msg, level="WARNING"
                            )
                        self._send_discord_alert_async(
                            category=AlertCategory.CRITICAL_HALT,
                            severity=AlertSeverity.WARNING,
                            title="Live Pilot Halted",
                            message=msg,
                        )
                    else:
                        msg = f"Prime live finished ({placed} order(s) placed)."
                        self._pilot_status_label.setText(msg)
                        if self._ops_logger is not None:
                            self._ops_logger.log("PRIME_LIVE_DONE", msg)
                        self._notify_tray("Live Pilot Completed", msg)
                        self._send_discord_alert_async(
                            category=AlertCategory.SESSION_SUMMARY,
                            severity=AlertSeverity.INFO,
                            title="Live Pilot Completed",
                            message=msg,
                        )
                        if (
                            self._data_root is not None
                            and int(placed or 0) > 0
                            and (
                                self._pilot_prime_live_fn is None
                                or self._auto_refresh_fn is not None
                            )
                        ):
                            self._trigger_auto_refresh()
            self._refresh()
            return
        if task.label == "pilot-cancel-orders":
            if hasattr(self, "_pilot_status_label"):
                if error is not None:
                    self._pilot_status_label.setText(
                        f"Cancel open bot orders failed: {error}"
                    )
                elif isinstance(result, dict):
                    cancelled = result.get("cancelled_count", 0)
                    self._pilot_status_label.setText(
                        f"Cancel open bot orders complete ({cancelled} cancelled)."
                    )
            self._refresh()
            return
        if task.label == "continuous-live":
            self._continuous_live_controller = None
            if hasattr(self, "_continuous_live_button"):
                days = DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS
                if self._data_root is not None:
                    try:
                        days = load_graduation_policy(
                            self._data_root
                        ).arming_validity_days
                    except LiveGraduationPolicyError:
                        days = DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS
                self._continuous_live_button.setText(
                    f"Start continuous live ({days}-day check-in)"
                )
            if error is not None:
                if hasattr(self, "_continuous_live_status_label"):
                    self._continuous_live_status_label.setText(
                        f"Continuous live halted: {error}"
                    )
                if self._ops_logger is not None:
                    self._ops_logger.log(
                        "CONTINUOUS_LIVE_HALT", str(error), level="WARNING"
                    )
            elif isinstance(result, ContinuousLiveSnapshot):
                self._continuous_live_snapshot = result
                if self._ops_logger is not None:
                    self._ops_logger.log(
                        "CONTINUOUS_LIVE_END",
                        f"Continuous live ended state={result.state.value} "
                        f"sessions={result.sessions_completed} "
                        f"orders={result.total_orders_placed}: {result.message}",
                        level=(
                            "WARNING"
                            if result.state
                            in {
                                ContinuousLiveState.HALTED_ERROR,
                                ContinuousLiveState.HALTED_DRAWDOWN_BREAKER,
                                ContinuousLiveState.HALTED_KILL_SWITCH,
                            }
                            else "INFO"
                        ),
                    )
                if result.state is ContinuousLiveState.DISARMED_ARMING_EXPIRED:
                    self._notify_tray(
                        "Continuous Live Check-In Due",
                        "Arming window expired cleanly; re-confirm when ready.",
                    )
                if result.sessions_completed > 0 and self._auto_refresh_enabled:
                    self._trigger_auto_refresh()
            self._refresh()
            return
        if error is not None:
            self._set_action_message(_sanitize_action_error(task.label, error))
        elif task.label == "preview":
            status = _pilot_status(result)
            reasons = (
                _format_reason_codes(getattr(result, "reason_codes", ())) or "none"
            )
            self._set_action_message(f"Fresh preview {status} · reasons {reasons}.")
        elif task.label == "authorize":
            self._set_action_message(
                "Exact preview authorized for one fake-only simulation."
            )
        elif task.label == "dispatch":
            self._set_action_message(_dispatch_message(result))
            self._load_simulation_status_async()
        self._refresh()

    def _load_simulation_status_async(self) -> None:
        if "simulation-status" in self._passive_busy or self._closing:
            return
        try:
            self._submit_background(
                "simulation-status",
                self._service.simulation_status,
                passive=True,
            )
        except RuntimeError:
            return

    def _render_simulation_records(self, records) -> None:  # noqa: ANN001
        rows = [
            (
                str(item.symbol),
                item.side.value,
                item.status.value,
                item.recovery_state.value,
                f"{_format_quantity(item.cumulative_filled_quantity)} / "
                f"{_format_quantity(item.requested_quantity)}",
                "YES" if item.terminal else "NO",
                "—"
                if item.account_changed_at is None
                else _format_timestamp(item.account_changed_at),
                "NONE"
                if item.reconciliation_status is None
                else item.reconciliation_status.value,
            )
            for item in records
        ]
        _set_rows(
            self._simulation_status_table,
            rows,
            empty_label=self._simulation_status_empty,
        )
        if not records:
            self._simulation_status_summary.setText(
                "No retained synthetic intents. Legacy diagnostics and explicit pilot "
                "state use separate namespaces."
            )
            return
        latest = records[-1]
        self._simulation_status_summary.setText(
            f"{len(records)} retained · {latest.status.value} · recovery "
            f"{latest.recovery_state.value} · filled "
            f"{_format_quantity(latest.cumulative_filled_quantity)} / "
            f"{_format_quantity(latest.requested_quantity)} · terminal "
            f"{'yes' if latest.terminal else 'no'}"
        )

    def _choose_simulation_status_export(self) -> None:
        destination, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export synthetic simulation status",
            "pm-simulation-status.json",
            "JSON files (*.json)",
        )
        if not destination:
            return
        try:
            saved = self._service.export_simulation_status(destination)
        except Exception:
            self._simulation_export_status.setText(
                "Export held; preserve the state and inspect the error before retrying."
            )
            return
        self._simulation_export_status.setText(
            f"Synthetic status export written: {saved}"
        )

    def _set_action_message(self, message: str) -> None:
        self._owner_action_message = message
        if hasattr(self, "_simulation_action_message"):
            _set_label_text(self._simulation_action_message, message, tooltip=True)

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        compact = self.width() < 1120
        self._sidebar.setFixedWidth(86 if compact else 210)
        self._brand.setText("PM" if compact else "PORTFOLIO\nMANAGER")
        abbreviated = ("Ov", "Ho", "AI", "Ac", "Ri", "Se", "Di")
        for index, (button, (label, _name), short_label) in enumerate(
            zip(self._nav_buttons, self._PAGES, abbreviated, strict=True), start=1
        ):
            button.setText(short_label if compact else label.replace("&", "&&"))
            button.setToolTip(f"Open {label} (keyboard shortcut Ctrl+{index})")
        self._update_theme_labels()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._closing:
            self._closing = True
            self._live_poll_timer.stop()
            self._prime_live_cancel_event.set()
            if self._standby_controller is not None:
                self._standby_controller.cancel()
            if self._continuous_controller is not None:
                self._continuous_controller.stop()
            if self._continuous_live_controller is not None:
                self._continuous_live_controller.request_stop()
            self._service.stop()
        if self._service.shutdown_complete():
            self._timer.stop()
            if self._ops_logger is not None:
                self._ops_logger.log("APP_CLOSE", "Portfolio Manager closed cleanly.")
                self._ops_logger.close()
                self._ops_logger = None
            if self._tray_icon is not None:
                self._tray_icon.hide()
            event.accept()
        else:
            self._lifecycle.setText(
                "Lifecycle  STOPPING · waiting for workers and actions"
            )
            event.ignore()


def _pilot_status(preview) -> str:  # noqa: ANN001
    if preview is None:
        return "UNAVAILABLE"
    status = getattr(preview, "status", "UNKNOWN")
    return str(getattr(status, "value", status))


def _dispatch_message(result) -> str:  # noqa: ANN001
    reason = getattr(result, "reason", None)
    status = getattr(result, "status", None)
    rendered_status = str(getattr(status, "value", status or "HELD"))
    detail = (
        _format_reason_code(reason)
        if isinstance(reason, str) and reason.strip()
        else "fake-only result recorded"
    )
    return f"Simulation {rendered_status} · {detail}"


_REASON_DESCRIPTIONS: dict[str, str] = {
    "ACCOUNT_BINDING_MISMATCH": "Observed account does not match bound account",
    "BROKERAGE_EXECUTION_QUALIFICATION_MISSING": (
        "Brokerage execution qualification is missing"
    ),
    "DURABLE_HISTORY_FAILED": "Durable history store operation failed",
    "LIVE_OR_PAPER_ORDER_DISPATCH_DISABLED": (
        "Live and paper order dispatch are disabled"
    ),
    "OPERATOR_AUTHORITY_NOT_QUALIFIED": "Operator authority is not qualified",
    "PORTFOLIO_OBSERVATION_FAILED": "Portfolio observation failed",
    "PORTFOLIO_RESEARCH_FAILED": "Portfolio research evaluation failed",
    "READ_ONLY_BROKERAGE_OBSERVATION_NOT_QUALIFIED": (
        "Read-only brokerage observation is not qualified"
    ),
    "REOBSERVATION_AFTER_ACCOUNT_CHANGE_REQUIRED": (
        "Fresh account observation required after account change"
    ),
    "SYNTHETIC_APPROVAL_EXPIRED": "Synthetic preview or approval expired",
    "SYNTHETIC_RECONCILIATION_REQUIRED": (
        "Unresolved simulation requires independent reconciliation"
    ),
    "SYNTHETIC_REFERENCE_UNVALIDATED": "Synthetic reference data is unvalidated",
    "SYNTHETIC_REQUEST_ALREADY_CONSUMED": (
        "Synthetic execution request was already consumed"
    ),
    "SYNTHETIC_RESTART_REOBSERVATION_REQUIRED": (
        "Fresh account observation required after restart"
    ),
    "SYNTHETIC_SIMULATION_COMPOSITION_NOT_SELECTED": (
        "Explicit synthetic simulation composition is not selected"
    ),
    "WORKER_START_FAILED": "Local worker failed to start",
}


def _format_reason_code(code: str) -> str:
    text = code.strip()
    if not text:
        return code
    if text in _REASON_DESCRIPTIONS:
        return f"{_REASON_DESCRIPTIONS[text]} ({text})"
    if (
        "_" in text
        and text == text.upper()
        and all(ch.isalnum() or ch == "_" for ch in text)
    ):
        readable = text.replace("_", " ").capitalize()
        return f"{readable} ({text})"
    return code


def _format_reason_codes(codes: tuple[str, ...] | list[str]) -> str:
    return "; ".join(
        _format_reason_code(str(code)) for code in codes if str(code).strip()
    )


_SELECTED_SYMBOLS_RE = re.compile(r"selected\s+([A-Z0-9,\s]+?)(?:[;.]|$)")
_SIGNAL_DATE_RE = re.compile(r"\((\d{4}-\d{2}-\d{2})\)")


def _format_strategy_label(strategy_id: str, strategy_version: str) -> str:
    upper = strategy_id.upper()
    if upper == "DUAL_SLEEVE_TREND_SECTOR_MOMENTUM_V1":
        return "Strategy K (Dual-Sleeve)"
    if "LOW_TURN_DUAL_TREND" in upper:
        return "Low-Turn Dual Trend"
    if "BALANCED_TOP3" in upper:
        return "Balanced Top-3"
    if "ARCH149" in upper or upper == "A149":
        return "A149 Diagnostic"
    return f"{strategy_id} v{strategy_version}"


def _history_status(presentation: OutcomePresentation) -> str:
    if presentation.preview_legs:
        return "Preview ready"
    if any(
        d.action.upper() in {"BUY", "SELL", "REBALANCE", "ENTER", "EXIT"}
        for d in presentation.decisions
    ):
        return "Actionable"
    return "Hold / Recorded"


def _history_target_signal(presentation: OutcomePresentation) -> str:
    if presentation.arch149_preview is not None:
        return _history_a149_target(presentation.arch149_preview)
    for decision in presentation.decisions:
        match = _SELECTED_SYMBOLS_RE.search(decision.rationale)
        if match:
            symbols = [tok.strip() for tok in match.group(1).split(",") if tok.strip()]
            if symbols:
                return ", ".join(symbols)
    actionable = [
        f"{d.action.upper()} {d.symbol}"
        for d in presentation.decisions
        if d.action.upper() in {"BUY", "SELL"}
    ]
    if actionable:
        return ", ".join(actionable[:4])
    return "Hold"


def _history_universe_label(presentation: OutcomePresentation) -> str:
    count = len(presentation.decisions)
    if count == 0:
        return "—"
    return f"{count} ETFs" if count > 1 else "1 symbol"


def _history_summary(presentation: OutcomePresentation) -> str:
    if presentation.preview_legs:
        return f"{len(presentation.preview_legs)} preview leg(s)"
    signal_date: str | None = None
    for decision in presentation.decisions:
        match = _SIGNAL_DATE_RE.search(decision.rationale)
        if match:
            signal_date = match.group(1)
            break
    actionable_count = sum(
        1
        for d in presentation.decisions
        if d.action.upper() in {"BUY", "SELL", "REBALANCE"}
    )
    if signal_date is not None:
        if actionable_count > 0:
            return f"Signal {signal_date} · {actionable_count} actionable"
        return f"Signal {signal_date} · no rebalance needed"
    if actionable_count > 0:
        return f"{actionable_count} actionable decision(s)"
    if presentation.diagnostics:
        return presentation.diagnostics[0][:80]
    return "No rebalance needed"


def _format_observed_order_status(order: OrderObservation) -> str:
    label = order.state.replace("_", " ").strip().title()
    if order.pending:
        suffix = "Unresolved" if order.state_uncertain else "Pending"
        return f"{label} ({suffix})"
    return label


def _format_observed_order_owner(
    order: OrderObservation,
    *,
    bot1_ids: frozenset[str],
    bot2_ids: frozenset[str],
) -> str:
    if order.order_id in bot1_ids:
        return "Bot 1 (PM)"
    if order.order_id in bot2_ids:
        return "Bot 2 (Intraday)"
    if order.ownership is OrderOwnership.BOT:
        return "Bot 1 (PM)"
    if order.ownership is OrderOwnership.EXTERNAL:
        return "Manual / External"
    return "Unattributed"


def _history_a149_target(preview: Arch149PreviewDisplay | None) -> str:
    if preview is None:
        return "—"
    return (
        f"{preview.selected_target or 'UNAVAILABLE'} @ "
        f"{preview.signal_date or 'NO SIGNAL'}"
    )


def _display_a149_score(value: str) -> str:
    try:
        return f"{(Decimal(value) * Decimal('100')).quantize(Decimal('0.0001'))}%"
    except Exception:
        return value


def _classify_dispatch_outcome(result) -> tuple[str, str]:  # noqa: ANN001
    status = getattr(result, "status", None)
    status_value = str(getattr(status, "value", status or ""))
    inner = getattr(result, "result", None)
    recovery_required = bool(getattr(inner, "recovery_required", False))
    if status_value == "FILLED" and not recovery_required:
        return "Completed", "Consumed / Executed"
    if recovery_required or status_value in {"PENDING", "UNKNOWN"}:
        return "Recovery required", "Consumed / Recovery required"
    return "Held or blocked", "Consumed / Held"


def _set_label_text(label: QLabel, text: str, *, tooltip: bool = False) -> None:
    if label.text() != text:
        label.setText(text)
    if tooltip and label.toolTip() != text:
        label.setToolTip(text)


def _set_visible(widget: QWidget, visible: bool) -> None:
    if widget.isHidden() == visible:
        widget.setVisible(visible)


def _set_enabled(widget: QWidget, enabled: bool) -> None:
    if widget.isEnabled() != enabled:
        widget.setEnabled(enabled)


def _table(
    headers: tuple[str, ...],
    parent: QWidget,
    *,
    max_height: int = 360,
) -> _StableTableWidget:
    return _StableTableWidget(headers, parent, max_height=max_height)


def _size_table_columns(table: QTableWidget) -> None:
    if isinstance(table, _StableTableWidget):
        table.size_columns(force=True)
        return
    header = table.horizontalHeader()
    metrics = QFontMetrics(header.font())
    table.resizeColumnsToContents()
    last_column = table.columnCount() - 1
    for column in range(table.columnCount()):
        header_item = table.horizontalHeaderItem(column)
        header_text = "" if header_item is None else header_item.text()
        header_width = metrics.horizontalAdvance(header_text) + 28
        content_width = table.columnWidth(column) + 12
        width = max(header_width, content_width)
        if column < last_column:
            width = min(width, 320)
        table.setColumnWidth(column, width)


def _size_table_height(table: QTableWidget) -> None:
    if isinstance(table, _StableTableWidget):
        table.update_height()
        return
    header_height = max(32, table.horizontalHeader().height())
    rows_height = sum(table.rowHeight(row) for row in range(table.rowCount()))
    total = header_height + rows_height + 6
    table.setFixedHeight(max(64, total))


def _set_rows(
    table: QTableWidget,
    rows: list[tuple[str, ...]],
    *,
    empty_label: QLabel | None = None,
) -> None:
    if isinstance(table, _StableTableWidget):
        table.set_rows(rows, empty_label=empty_label)
        return
    table.setRowCount(len(rows))
    for row_index, values in enumerate(rows):
        for column_index, value in enumerate(values):
            item = QTableWidgetItem(str(value))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(row_index, column_index, item)
    if empty_label is not None:
        has_rows = bool(rows)
        table.setVisible(has_rows)
        empty_label.setVisible(not has_rows)
    if rows:
        _size_table_columns(table)
        table.resizeRowsToContents()
        _size_table_height(table)


def _format_quantity(value: Decimal | str | None) -> str:
    if value is None:
        return "Unavailable"
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return str(value)
    normalized = dec.normalize()
    text = format(normalized, "f")
    if "." in text:
        integer_part, fractional_part = text.split(".", 1)
        fractional_part = fractional_part.rstrip("0")
        integer_formatted = f"{int(integer_part):,}"
        return (
            f"{integer_formatted}.{fractional_part}"
            if fractional_part
            else integer_formatted
        )
    return f"{int(text):,}"


def _money(value: Decimal | str | None) -> str:
    if value is None:
        return "Unavailable"
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return str(value)
    return f"${dec:,.2f}"


def _format_timestamp(value: datetime | None) -> str:
    if value is None:
        return "—"
    return _format_pacific_timestamp(value)


def _format_countdown(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    if seconds <= 0.0:
        return "Expired"
    return f"{int(seconds + 0.999)}s remaining"


def _preview_allocations(observation: PortfolioObservation, leg) -> tuple[str, str]:  # noqa: ANN001
    equity = observation.broker_reported_equity or observation.locally_computed_equity
    if equity is None or equity <= 0 or not observation.coverage.positions_complete:
        return "Unavailable", "Unavailable"
    position = next(
        (item for item in observation.positions if item.symbol == leg.symbol),
        None,
    )
    if position is None:
        current_value = Decimal("0")
    elif position.market_value is None:
        return "Unavailable", "Unavailable"
    else:
        current_value = position.market_value
    current_pct = (current_value / equity) * Decimal("100")
    if leg.side is PreviewSide.BUY:
        proposed_value = current_value + leg.gross_notional
    else:
        proposed_value = max(Decimal("0"), current_value - leg.gross_notional)
    proposed_pct = (proposed_value / equity) * Decimal("100")
    return f"{current_pct:.1f}%", f"{proposed_pct:.1f}%"


def _sanitize_action_error(label: str, error: Exception) -> str:
    detail = str(error).casefold()
    action = label.replace("-", " ").capitalize()
    if "expired" in detail:
        return (
            f"{action} held: preview or approval expired after 30 seconds. "
            "Build a fresh preview before approving."
        )
    if "stopped" in detail or "closing admission" in detail:
        return (
            f"{action} held: simulation is stopped. Start workers and build a "
            "fresh preview."
        )
    if "not current" in detail or "latest result" in detail or "changed" in detail:
        return (
            f"{action} held: preview is no longer current. Build a fresh preview "
            "and review it again."
        )
    if "only a ready" in detail:
        return (
            f"{action} held: only a READY preview can be authorized. Inspect the "
            "risk and blocking reasons."
        )
    return (
        f"{action} held: the requested action could not be completed. "
        "Inspect the durable simulation status and preserve state if unresolved."
    )


def _order_resolution(order: OrderObservation) -> str:
    if not order.pending:
        return "TERMINAL"
    return "UNRESOLVED STATE" if order.state_uncertain else "PENDING"


def _order_quantity(value: Decimal | None) -> str:
    return "Unknown" if value is None else _format_quantity(value)


__all__ = ["PortfolioManagerWindow"]
