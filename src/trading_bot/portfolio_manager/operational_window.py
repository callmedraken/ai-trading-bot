"""Accessible, seven-page native Portfolio Manager operations console."""

from __future__ import annotations

from decimal import Decimal

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from trading_bot.portfolio_manager.application_service import (
    Arch149PreviewDisplay,
    HistoryEntry,
    PortfolioManagerApplicationService,
    PortfolioManagerSnapshot,
    ServiceLifecycle,
)
from trading_bot.portfolio_manager.models import (
    OrderCoverage,
    OrderObservation,
    PortfolioObservation,
    canonical_decimal,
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


class _BackgroundSignals(QObject):
    finished = Signal(object, object, object)


class _BackgroundCall(QRunnable):
    def __init__(self, function, label: str) -> None:  # noqa: ANN001
        super().__init__()
        self.function = function
        self.label = label
        self.signals = _BackgroundSignals()

    def run(self) -> None:
        try:
            self.signals.finished.emit(self, self.function(), None)
        except Exception as error:
            self.signals.finished.emit(self, None, error)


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
        self._closing = False
        self._busy: set[str] = set()
        self._background_calls: set[_BackgroundCall] = set()
        self._synthetic_preview = None
        self._synthetic_authorization = None
        self._simulation_records = ()
        self._page_layouts: list[QVBoxLayout] = []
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
        status_layout.setContentsMargins(14, 12, 14, 12)
        status_layout.setSpacing(9)
        indicators = QGridLayout()
        self._lifecycle = QLabel(self._status_frame)
        self._lifecycle.setObjectName("portfolioManagerLifecycle")
        self._lifecycle.setAccessibleName("Worker lifecycle")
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
        status_layout.addLayout(indicators)
        actions = QHBoxLayout()
        self._safety = QLabel(self._status_frame)
        self._safety.setObjectName("portfolioManagerSafetyBanner")
        self._safety.setWordWrap(True)
        self._safety.setTextFormat(Qt.TextFormat.PlainText)
        self._safety.setAccessibleName("Safety and effect boundary")
        status_layout.addWidget(self._safety)
        actions.addStretch(1)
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
        status_layout.addLayout(actions)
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
        self._nav_buttons[0].setChecked(True)
        self._update_theme_labels()
        self._apply_theme()
        self._timer = QTimer(self)
        self._timer.setInterval(refresh_ms)
        self._timer.timeout.connect(self._refresh)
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
                "Unrealized P&L",
            ),
            card,
        )
        self._holdings.setObjectName("portfolioManagerHoldings")
        self._holdings.setAccessibleName("Observed holdings table")
        card_layout.addWidget(self._holdings)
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
        self._research_lineage_table = _table(
            ("Evidence field", "Observed value"), research_card
        )
        self._research_lineage_table.setObjectName("pmResearchLineageTable")
        research_layout.addWidget(self._research_summary)
        research_layout.addWidget(self._progress)
        research_layout.addWidget(self._lineage_summary)
        research_layout.addWidget(self._research_lineage_table)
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
        layout.addWidget(self._recommendations_heading)
        layout.addWidget(self._recommendations)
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
        layout.addWidget(self._previews_heading)
        layout.addWidget(self._previews)
        layout.addStretch(1)

    def _build_activity_page(self) -> None:
        layout = self._page_layout(3)
        history_card, history_layout = self._card(
            "Decision and research history", self._pages[3]
        )
        self._history = _table(
            (
                "Decision time",
                "Strategy",
                "Snapshot",
                "Recommendations",
                "Preview legs",
                "A149 target @ signal",
            ),
            history_card,
        )
        self._history.setObjectName("portfolioManagerHistory")
        history_layout.addWidget(self._history)
        layout.addWidget(history_card)
        order_card, order_layout = self._card("Observed orders", self._pages[3])
        self._orders_heading = QLabel(
            "Visibility is limited to the observation's declared order scope.",
            order_card,
        )
        self._orders_heading.setObjectName("portfolioManagerObservedOrdersHeading")
        self._observed_orders = _table(
            (
                "Symbol",
                "Side",
                "State",
                "Resolution",
                "Quantity",
                "Filled",
                "Ownership",
                "Created at",
            ),
            order_card,
        )
        self._observed_orders.setObjectName("portfolioManagerObservedOrders")
        order_layout.addWidget(self._orders_heading)
        order_layout.addWidget(self._observed_orders)
        layout.addWidget(order_card)

        self._simulation_card, simulation_layout = self._card(
            "Synthetic simulation lifecycle", self._pages[3]
        )
        self._simulation_card.setObjectName("pmSyntheticSimulationCard")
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
        self._simulation_export_status = self._label(
            "portfolioManagerSimulationExport", self._simulation_card
        )
        self._simulation_export = QPushButton(
            "Export synthetic status", self._simulation_card
        )
        self._simulation_export.setObjectName("portfolioManagerSimulationExportButton")
        self._simulation_export.clicked.connect(self._choose_simulation_status_export)
        self._simulation_action_message = self._label(
            "pmSimulationActionMessage", self._simulation_card
        )
        simulation_layout.addWidget(self._simulation_status_summary)
        simulation_layout.addWidget(self._simulation_status_table)
        simulation_layout.addWidget(self._simulation_export_status)
        simulation_layout.addWidget(self._simulation_export)
        simulation_layout.addWidget(self._simulation_action_message)
        action_row = QHBoxLayout()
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
        self._preview_simulation.clicked.connect(self._preview_synthetic_simulation)
        self._authorize_simulation.clicked.connect(self._authorize_synthetic_simulation)
        self._dispatch_simulation.clicked.connect(self._dispatch_synthetic_simulation)
        simulation_layout.addLayout(action_row)
        layout.addWidget(self._simulation_card)
        self._simulation_card.hide()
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
        layout.addWidget(risk_card)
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
            "Changing mode requires stopped workers. Research and simulation are "
            "separate synthetic compositions. Shadow and supervised execution "
            "remain gated until their evidence is accepted."
        )
        mode_layout.addWidget(self._mode_summary)
        mode_layout.addWidget(mode_help)
        layout.addWidget(mode_card)
        cadence_card, cadence_layout = self._card("Research cadence", self._pages[5])
        cadence_help = QLabel(
            "Zero runs once immediately. A positive value repeats research locally.",
            cadence_card,
        )
        self._research_interval = QDoubleSpinBox(cadence_card)
        self._research_interval.setObjectName("portfolioManagerResearchInterval")
        self._research_interval.setRange(0.0, 3600.0)
        self._research_interval.setDecimals(2)
        self._research_interval.setSingleStep(1.0)
        self._research_interval.setSuffix(" s")
        self._research_interval.setValue(self._service.research_interval)
        self._research_interval.setAccessibleName(
            "Process-local research cadence in seconds"
        )
        self._research_interval.valueChanged.connect(self._set_research_interval)
        cadence_layout.addWidget(cadence_help)
        cadence_layout.addWidget(self._research_interval)
        layout.addWidget(cadence_card)
        theme_card, theme_layout = self._card(
            "Appearance and accessibility", self._pages[5]
        )
        self._settings_theme_button = QPushButton("Toggle theme", theme_card)
        self._settings_theme_button.setObjectName("pmSettingsThemeToggle")
        self._settings_theme_button.clicked.connect(self._toggle_theme)
        theme_layout.addWidget(self._settings_theme_button)
        layout.addWidget(theme_card)
        layout.addStretch(1)

    def _build_diagnostics_page(self) -> None:
        layout = self._page_layout(6)
        worker_card, worker_layout = self._card("Worker health", self._pages[6])
        self._worker_health = self._label("portfolioManagerWorkerHealth", worker_card)
        worker_layout.addWidget(self._worker_health)
        layout.addWidget(worker_card)
        sources_card, sources_layout = self._card(
            "Data and dependency diagnostics", self._pages[6]
        )
        self._diagnostics_summary = self._label("pmDiagnosticsSummary", sources_card)
        sources_layout.addWidget(self._diagnostics_summary)
        layout.addWidget(sources_card)
        layout.addStretch(1)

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
        self._update_theme_labels()
        self._apply_theme()

    def _apply_theme(self) -> None:
        if self._theme == "dark":
            background, surface, foreground = "#111820", "#1B2630", "#E7EDF2"
            muted, border, accent = "#A8B5C1", "#33424E", "#53B8C4"
        else:
            background, surface, foreground = "#F4F7F8", "#FFFFFF", "#17232D"
            muted, border, accent = "#5D6B75", "#D9E1E5", "#167D8D"
        self.setStyleSheet(
            f"QMainWindow, QWidget {{ background: {background}; color: {foreground}; }}"
            f"QFrame#pmSidebar {{ background: {surface}; border-right: 1px solid "
            f"{border}; }}"
            f"QFrame#pmStatusPanel, QFrame#pmCard {{ background: {surface}; border: "
            f"1px solid {border}; border-radius: 12px; }}"
            f"QLabel#pmPageTitle {{ font-size: 24px; font-weight: 700; }}"
            f"QLabel#pmBrand {{ color: {accent}; font-size: 18px; font-weight: 800; "
            f"letter-spacing: 1px; }}"
            "QLabel { background: transparent; }"
            "QLabel#portfolioManagerTotals { font-size: 28px; font-weight: 700; }"
            f"QLabel#pmCardTitle {{ font-size: 15px; font-weight: 650; }}"
            f"QLabel#portfolioManagerSafetyBanner {{ color: {muted}; font-weight: "
            f"600; }}"
            f"QPushButton {{ background: {surface}; border: 1px solid {border}; "
            f"border-radius: 8px; padding: 8px 12px; }}"
            f"QPushButton:hover, QComboBox:hover {{ border-color: {accent}; }}"
            f"QPushButton:focus, QComboBox:focus, QDoubleSpinBox:focus {{ border: 2px "
            f"solid {accent}; }}"
            f"QPushButton:checked {{ background: {accent}; color: #FFFFFF; "
            f"border-color: {accent}; }}"
            f"QPushButton:disabled {{ color: {muted}; }}"
            f"QComboBox, QDoubleSpinBox {{ background: {surface}; border: 1px solid "
            f"{border}; border-radius: 7px; padding: 6px; }}"
            f"QTableWidget {{ background: {surface}; alternate-background-color: "
            f"{background}; gridline-color: {border}; border: 1px solid {border}; "
            f"border-radius: 8px; }}"
            f"QHeaderView::section {{ background: {background}; color: {muted}; "
            f"border: 0; padding: 7px; font-weight: 600; }}"
        )

    def _change_mode(self, index: int) -> None:
        mode = self._mode_select.itemData(index)
        if not isinstance(mode, OperatingMode):
            return
        try:
            self._service.set_operating_mode(mode)
        except (RuntimeError, ValueError):
            snapshot = self._service.snapshot()
            self._mode_select.blockSignals(True)
            self._mode_select.setCurrentIndex(
                self._mode_select.findData(snapshot.operating_mode)
            )
            self._mode_select.blockSignals(False)
            self._simulation_action_message.setText(
                "Stop workers before changing the operating mode."
            )
        self._refresh()

    def _start_workers(self) -> None:
        started = self._service.start()
        if not started:
            diagnostic = self._service.snapshot().diagnostic or "MODE_GATED"
            self._set_action_message(f"Start held: {diagnostic}")
        self._refresh()
        if (
            self._service.snapshot().operating_mode
            is OperatingMode.SYNTHETIC_SIMULATION
        ):
            self._load_simulation_status_async()

    def _stop_workers(self) -> None:
        self._service.stop()
        self._synthetic_authorization = None
        self._refresh()

    def _refresh_now(self) -> None:
        self._service.refresh()
        self._refresh()

    def _set_research_interval(self, value: float) -> None:
        self._service.set_research_interval(value)

    def _refresh(self) -> None:
        snapshot = self._service.snapshot()
        self._synthetic_preview = snapshot.synthetic_pilot_preview
        self._synthetic_authorization = snapshot.synthetic_pilot_authorization
        self._render_status(snapshot)
        self._render_overview(snapshot)
        self._render_holdings(snapshot)
        self._render_research(snapshot)
        self._render_activity(snapshot)
        self._render_risk(snapshot)
        self._render_diagnostics(snapshot)
        self._render_simulation_actions(snapshot)
        if self._closing and self._service.shutdown_complete():
            self._timer.stop()
            self.close()

    def _render_status(self, snapshot: PortfolioManagerSnapshot) -> None:
        self._lifecycle.setText(f"Lifecycle  {snapshot.lifecycle.value}")
        provenance = (
            snapshot.observation.provenance.value
            if snapshot.observation is not None
            else "SYNTHETIC"
        )
        self._account.setText(
            f"{provenance} · "
            f"account {snapshot.account_fingerprint[:12]}… · "
            f"freshness {snapshot.freshness.status}"
        )
        hold = (
            " · unresolved simulation"
            if any(item.recovery_required for item in self._simulation_records)
            else ""
        )
        self._risk_indicator.setText(
            f"Risk  {snapshot.risk.blocked} blocked · {snapshot.risk.unavailable} "
            f"unavailable{hold}"
        )
        self._authorization_indicator.setText(
            f"Execution  {snapshot.execution_authorization.status}"
        )
        running = snapshot.lifecycle in {
            ServiceLifecycle.STARTING,
            ServiceLifecycle.RUNNING,
            ServiceLifecycle.STOPPING,
        }
        can_start = snapshot.operating_mode in {
            OperatingMode.RESEARCH,
            OperatingMode.SYNTHETIC_SIMULATION,
        }
        if snapshot.operating_mode is OperatingMode.SYNTHETIC_SIMULATION:
            can_start = any(
                item.mode is snapshot.operating_mode
                and item.status is not CompositionStatus.GATED
                for item in snapshot.qualification
            )
        self._start.setEnabled(can_start and not running and not self._closing)
        self._stop.setEnabled(running and not self._closing)
        self._refresh_button.setEnabled(running and not self._closing)
        self._mode_select.setEnabled(not running and not self._closing)
        self._research_interval.setEnabled(not self._closing)
        self._safety.setText(self._safety_text(snapshot))
        self._mode_summary.setText(
            f"Selected composition: "
            f"{snapshot.operating_mode.name.replace('_', ' ').title()}. "
            "Research fixtures are synthetic; shadow and supervised execution remain "
            "gated."
        )
        self._mode_select.blockSignals(True)
        current = self._mode_select.findData(snapshot.operating_mode)
        if current >= 0:
            self._mode_select.setCurrentIndex(current)
        self._mode_select.blockSignals(False)
        if (
            snapshot.operating_mode is OperatingMode.SYNTHETIC_SIMULATION
            or self._demo_mode == "simulation"
        ):
            self._simulation_card.show()
        else:
            self._simulation_card.hide()

    def _safety_text(self, snapshot: PortfolioManagerSnapshot) -> str:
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
            self._portfolio_summary.setText("Portfolio value unavailable")
            self._portfolio_value_provenance.setText("Start to observe the fixture.")
            self._holdings_provenance.setText("No portfolio observation is available.")
        else:
            equity = observation.broker_reported_equity
            self._portfolio_summary.setText(_money(equity))
            self._portfolio_value_provenance.setText(
                f"Synthetic observed equity at {observation.observed_at.isoformat()}"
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
        self._allocation_summary.setText(
            "Observed allocation" if allocation else "Allocation unavailable"
        )
        self._allocation_chart.set_allocations(allocation)
        self._allocation_chart.setVisible(self._allocation_chart.available)
        decisions = () if snapshot.latest is None else snapshot.latest.decisions
        if decisions:
            latest = next(
                (item for item in decisions if item.action != "HOLD"), decisions[0]
            )
            self._overview_decision.setText(
                f"{latest.action} {latest.symbol} ({latest.risk_status})\n"
                f"{latest.rationale}"
            )
        else:
            self._overview_decision.setText("Decision unavailable")
        samples = tuple(
            (
                entry.stored.recorded_at.strftime("%Y-%m-%d"),
                entry.performance.portfolio_return,
                entry.performance.benchmark_return,
            )
            for entry in snapshot.history
            if entry.performance is not None
        )
        self._performance_chart.set_samples(
            samples,
            unavailable_reason=(
                "Performance chart unavailable · no admitted portfolio and benchmark "
                "time series."
            ),
        )
        self._performance_chart.setVisible(self._performance_chart.available)
        if snapshot.performance is None:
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
        rows = []
        if observation is not None:
            for position in observation.positions:
                rows.append(
                    (
                        str(position.symbol),
                        canonical_decimal(position.quantity),
                        canonical_decimal(position.available_to_sell),
                        _money(position.average_cost),
                        _money(position.current_price),
                        _money(position.unrealized_pnl),
                    )
                )
        _set_rows(self._holdings, rows)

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
        latest = snapshot.latest
        decisions = () if latest is None else latest.decisions
        decision_rows = [
            (
                item.symbol,
                "synthetic research",
                item.action,
                item.target_quantity or "—",
                item.risk_status,
                "available" if item.evidence_available else "unavailable",
                "; ".join(
                    (item.rationale, *item.risk_reasons, *item.provider_diagnostics)
                ),
            )
            for item in decisions
        ]
        _set_rows(self._recommendations, decision_rows)
        preview_rows = (
            []
            if latest is None
            else [
                (
                    item.symbol,
                    item.side,
                    item.quantity,
                    item.reference_price,
                    item.status,
                    "; ".join(item.reasons) or "none",
                )
                for item in latest.preview_legs
            ]
        )
        _set_rows(self._previews, preview_rows)
        a149 = None if latest is None else latest.arch149_preview
        self._render_arch149(a149, active=self._demo_mode == "a149" or a149 is not None)

    def _render_lineage(self, lineage: ResearchLineageDisplay | None) -> None:
        if lineage is None:
            self._lineage_summary.setText(
                "Lineage unavailable · no typed research-lineage record was supplied."
            )
            _set_rows(self._research_lineage_table, [])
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
            ("Source replay", lineage.source_replay_id),
            ("Signal date", lineage.signal_date),
            ("Effective session", lineage.effective_session),
            ("Target symbol", lineage.target_symbol),
            ("Market binding", lineage.market_input_binding_id),
            ("Market session", lineage.market_input_session),
            ("Sizing policy", lineage.sizing_policy),
            ("Order authority", str(lineage.order_authority).lower()),
            ("Production status", lineage.production_status),
        )
        fields += tuple(
            (f"Research rank {index}", f"{symbol} · {score}")
            for index, (symbol, score) in enumerate(lineage.ranked_scores, start=1)
        )
        _set_rows(self._research_lineage_table, list(fields))

    def _render_activity(self, snapshot: PortfolioManagerSnapshot) -> None:
        self._render_history(snapshot.history)
        self._render_observed_orders(snapshot.observation)
        self._render_simulation_records(self._simulation_records)

    def _render_risk(self, snapshot: PortfolioManagerSnapshot) -> None:
        risk = snapshot.risk
        self._risk_summary.setText(
            f"Preview {risk.approved} · blocked {risk.blocked} · unavailable "
            f"{risk.unavailable} · "
            f"reasons {', '.join(risk.reasons) or 'none'}"
        )
        auth = snapshot.execution_authorization
        self._execution_authorization.setText(
            f"Authorization {auth.status} · authorized "
            f"{'yes' if auth.authorized else 'no'} · {auth.reason}"
        )
        _set_rows(
            self._qualification_table,
            [
                (
                    item.label,
                    item.status.value,
                    item.summary
                    + (
                        " · Reasons: " + "; ".join(item.reasons) if item.reasons else ""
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
                    f"{item.scope}: {item.code} — {item.message}"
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
            self._reconciliation_summary.setText(
                f"{reconciliation.status} · filled "
                f"{reconciliation.cumulative_filled_quantity} · "
                f"facts {reconciliation.fact_count} · recovery required "
                f"{'yes' if reconciliation.recovery_required else 'no'} · "
                f"{reconciliation.reason or 'none'}"
            )

    def _render_diagnostics(self, snapshot: PortfolioManagerSnapshot) -> None:
        self._worker_health.setText(
            f"Monitoring {snapshot.monitor_health.value} · research "
            f"{snapshot.research_health.value} · "
            f"lifecycle {snapshot.lifecycle.value} · diagnostic "
            f"{snapshot.diagnostic or 'none'}"
        )
        provenance = (
            snapshot.observation.provenance.value
            if snapshot.observation is not None
            else "unavailable"
        )
        self._diagnostics_summary.setText(
            f"Mode {snapshot.operating_mode.value} · source "
            f"{provenance} · "
            f"freshness {snapshot.freshness.status} · account binding "
            f"{snapshot.account_fingerprint[:12]}… · "
            f"state {self._service.state_path.name}"
        )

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
        self._preview_simulation.setEnabled(can_act)
        preview_ready = _pilot_status(self._synthetic_preview) == "READY"
        self._authorize_simulation.setEnabled(can_act and preview_ready)
        self._dispatch_simulation.setEnabled(
            can_act and self._synthetic_authorization is not None
        )
        if not is_simulation:
            self._simulation_action_message.setText(
                "Select --mode simulation at launch to use the separate explicit "
                "fake-only pilot."
            )
        elif not running:
            self._simulation_action_message.setText(
                "Start the selected synthetic simulation to enable preview actions."
            )
        elif self._synthetic_preview is None:
            self._simulation_action_message.setText(
                "No current preview. Build a fresh preview before approval."
            )

    def _render_observed_orders(self, observation: PortfolioObservation | None) -> None:
        if observation is None:
            self._orders_heading.setText("No order observation is available.")
            _set_rows(self._observed_orders, [])
            return
        scope = observation.coverage.order_scope
        if scope is OrderCoverage.UNKNOWN:
            self._orders_heading.setText(
                "Order scope UNKNOWN · total pending order count UNKNOWN. "
                "Zero returned rows do not establish an empty account-wide order set."
            )
            _set_rows(self._observed_orders, [])
            return
        rows = [
            (
                str(order.symbol),
                order.side.casefold(),
                order.state,
                _order_resolution(order),
                _order_quantity(order.quantity),
                canonical_decimal(order.filled_quantity),
                order.ownership.value,
                order.created_at.isoformat(),
            )
            for order in observation.orders
        ]
        _set_rows(self._observed_orders, rows)
        self._orders_heading.setText(
            f"Scope {scope.value} / {observation.provenance.value} · "
            f"{len(rows)} observed rows; this does not expand source visibility."
        )

    def _render_history(self, history: tuple[HistoryEntry, ...]) -> None:
        rows = [
            (
                entry.presentation.decision_at.isoformat(),
                f"{entry.presentation.strategy_id} "
                f"v{entry.presentation.strategy_version}",
                str(entry.stored.snapshot_id)[:12] + "…",
                str(len(entry.presentation.decisions)),
                str(len(entry.presentation.preview_legs)),
                _history_a149_target(entry.presentation.arch149_preview),
            )
            for entry in reversed(history)
        ]
        _set_rows(self._history, rows)

    def _render_arch149(
        self, preview: Arch149PreviewDisplay | None, *, active: bool
    ) -> None:
        self._arch149_heading.setVisible(active)
        self._arch149_summary.setVisible(active)
        self._arch149_details.setVisible(active)
        self._arch149_table.setVisible(active)
        self._recommendations_heading.setVisible(not active)
        self._recommendations.setVisible(not active)
        self._previews_heading.setVisible(not active)
        self._previews.setVisible(not active)
        if not active:
            self._arch149_table.setRowCount(0)
            return
        if preview is None:
            self._arch149_summary.setText(
                "A149 synthetic diagnostic selected; target and hypothetical legs "
                "appear after Start."
            )
            self._arch149_details.setText(
                "Unadmitted research evidence only. No provider, brokerage, or "
                "dispatch is used."
            )
            self._arch149_table.setRowCount(0)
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
                f"{item.quantity} @ OPEN {item.reference_price}",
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

    def _preview_synthetic_simulation(self) -> None:
        self._submit_background(
            "preview",
            self._service.preview_synthetic_pilot,
        )

    def _authorize_synthetic_simulation(self) -> None:
        preview = self._synthetic_preview
        if preview is None:
            return
        answer = QMessageBox.question(
            self,
            "Authorize one synthetic preview",
            "Authorize this exact synthetic preview for fake-only simulation? "
            "This does not authorize a broker or live order.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer is not QMessageBox.StandardButton.Yes:
            return
        self._submit_background(
            "authorize",
            lambda: self._service.authorize_synthetic_pilot(
                preview_id=preview.preview_id
            ),
        )

    def _dispatch_synthetic_simulation(self) -> None:
        preview = self._synthetic_preview
        authorization = self._synthetic_authorization
        if preview is None or authorization is None:
            return
        self._submit_background(
            "dispatch",
            lambda: self._service.dispatch_synthetic_pilot(
                preview_id=preview.preview_id,
                authorization_id=authorization.authorization_id,
            ),
        )

    def _submit_background(self, label: str, function) -> None:  # noqa: ANN001
        if label in self._busy or self._closing:
            return
        self._busy.add(label)
        self._set_action_message(f"{label.title()} in progress…")
        task = _BackgroundCall(function, label)
        task.signals.finished.connect(self._background_finished)
        self._background_calls.add(task)
        self._refresh()
        QThreadPool.globalInstance().start(task)

    def _background_finished(self, task, result, error) -> None:  # noqa: ANN001
        self._background_calls.discard(task)
        self._busy.discard(task.label)
        if error is not None:
            self._set_action_message(
                f"{task.label.title()} held: {type(error).__name__}. "
                "Inspect the durable simulation status and preserve state if "
                "unresolved."
            )
        elif task.label == "preview":
            self._synthetic_preview = result
            status = _pilot_status(result)
            reasons = "; ".join(getattr(result, "reason_codes", ())) or "none"
            self._set_action_message(f"Fresh preview {status} · reasons {reasons}.")
        elif task.label == "authorize":
            self._synthetic_authorization = result
            self._set_action_message(
                "Exact preview authorized for one fake-only simulation."
            )
        elif task.label == "dispatch":
            self._synthetic_authorization = None
            self._set_action_message(_dispatch_message(result))
            self._load_simulation_status_async()
        elif task.label == "simulation-status":
            self._simulation_records = tuple(result)
        self._refresh()

    def _load_simulation_status_async(self) -> None:
        if "simulation-status" in self._busy or self._closing:
            return
        try:
            self._submit_background(
                "simulation-status", self._service.simulation_status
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
                f"{item.cumulative_filled_quantity} / {item.requested_quantity}",
                "YES" if item.terminal else "NO",
                "—"
                if item.account_changed_at is None
                else item.account_changed_at.isoformat(),
                "NONE"
                if item.reconciliation_status is None
                else item.reconciliation_status.value,
            )
            for item in records
        ]
        _set_rows(self._simulation_status_table, rows)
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
            f"{latest.cumulative_filled_quantity} / "
            f"{latest.requested_quantity} · terminal "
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
        if hasattr(self, "_simulation_action_message"):
            self._simulation_action_message.setText(message)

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
            self._service.stop()
        if self._service.shutdown_complete():
            self._timer.stop()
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
    return f"Simulation {rendered_status} · {reason or 'fake-only result recorded'}"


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


def _table(headers: tuple[str, ...], parent: QWidget) -> QTableWidget:
    table = QTableWidget(parent)
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setSortingEnabled(False)
    table.setAlternatingRowColors(True)
    table.verticalHeader().setVisible(False)
    table.horizontalHeader().setStretchLastSection(True)
    table.setMinimumHeight(120)
    return table


def _set_rows(table: QTableWidget, rows: list[tuple[str, ...]]) -> None:
    table.setRowCount(len(rows))
    for row_index, values in enumerate(rows):
        for column_index, value in enumerate(values):
            item = QTableWidgetItem(str(value))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(row_index, column_index, item)


def _money(value: Decimal | None) -> str:
    if value is None:
        return "Unavailable"
    return f"${value:,.2f}"


def _order_resolution(order: OrderObservation) -> str:
    if not order.pending:
        return "TERMINAL"
    return "UNRESOLVED STATE" if order.state_uncertain else "PENDING"


def _order_quantity(value: Decimal | None) -> str:
    return "Unknown" if value is None else canonical_decimal(value)


__all__ = ["PortfolioManagerWindow"]
