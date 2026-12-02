"""Small Qt dashboard over cached Portfolio Manager worker state."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Context, Decimal, localcontext

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollArea,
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
)
from trading_bot.portfolio_manager.models import (
    ObservationProvenance,
    OrderCoverage,
    OrderObservation,
    PortfolioObservation,
    canonical_decimal,
    decimal_sum,
)


class PortfolioManagerWindow(QMainWindow):
    """Start/Stop dashboard with no provider or execution controls."""

    def __init__(
        self,
        service: PortfolioManagerApplicationService,
        *,
        refresh_ms: int = 250,
        demo_mode: str = "pm1",
    ) -> None:
        super().__init__()
        if not isinstance(service, PortfolioManagerApplicationService):
            raise TypeError("PortfolioManagerApplicationService required")
        if type(refresh_ms) is not int or refresh_ms < 50:
            raise ValueError("refresh_ms must be at least 50 milliseconds")
        if demo_mode not in {"pm1", "a149", "simulation"}:
            raise ValueError("demo_mode must be 'pm1', 'a149', or 'simulation'")
        self._service = service
        self._demo_mode = demo_mode
        self._closing = False
        self.setWindowTitle("Portfolio Manager — Synthetic Preview")
        self.resize(1280, 850)
        self.setMinimumSize(1000, 700)

        central = QWidget(self)
        layout = QVBoxLayout(central)
        self._safety = QLabel(central)
        self._safety.setObjectName("portfolioManagerSafetyBanner")
        self._safety.setTextFormat(Qt.TextFormat.PlainText)
        self._safety.setWordWrap(True)
        layout.addWidget(self._safety)
        self._mode_summary = QLabel(central)
        self._mode_summary.setObjectName("portfolioManagerMode")
        self._mode_summary.setTextFormat(Qt.TextFormat.PlainText)
        self._mode_summary.setWordWrap(True)
        layout.addWidget(self._mode_summary)
        self._dependencies_summary = QLabel(central)
        self._dependencies_summary.setObjectName("portfolioManagerDependencies")
        self._dependencies_summary.setTextFormat(Qt.TextFormat.PlainText)
        self._dependencies_summary.setWordWrap(True)
        layout.addWidget(self._dependencies_summary)
        self._arch149_summary = QLabel(central)
        self._arch149_summary.setObjectName("portfolioManagerArch149Summary")
        self._arch149_summary.setWordWrap(True)
        self._arch149_summary.hide()
        layout.addWidget(self._arch149_summary)
        self._arch149_details = QLabel(central)
        self._arch149_details.setObjectName("portfolioManagerArch149Details")
        self._arch149_details.setWordWrap(True)
        self._arch149_details.setMinimumHeight(210)
        self._arch149_details.hide()
        layout.addWidget(self._arch149_details)
        if demo_mode == "a149":
            self._arch149_summary.show()
            self._arch149_details.setText(
                "A149 synthetic diagnostic details will appear after Start; "
                "no provider or brokerage access is used."
            )
            self._arch149_details.show()

        controls = QHBoxLayout()
        self._lifecycle = QLabel(central)
        self._lifecycle.setObjectName("portfolioManagerLifecycle")
        self._start = QPushButton("Start monitoring and research", central)
        self._start.setObjectName("portfolioManagerStart")
        self._stop = QPushButton("Stop workers", central)
        self._stop.setObjectName("portfolioManagerStop")
        self._refresh_button = QPushButton("Refresh now", central)
        self._refresh_button.setObjectName("portfolioManagerRefresh")
        self._research_interval = QDoubleSpinBox(central)
        self._research_interval.setObjectName("portfolioManagerResearchInterval")
        self._research_interval.setRange(0.0, 3600.0)
        self._research_interval.setDecimals(2)
        self._research_interval.setSingleStep(1.0)
        self._research_interval.setSuffix(" s")
        self._research_interval.setValue(service.research_interval)
        self._start.clicked.connect(self._start_workers)
        self._stop.clicked.connect(self._stop_workers)
        self._refresh_button.clicked.connect(self._refresh_now)
        self._research_interval.valueChanged.connect(self._set_research_interval)
        controls.addWidget(self._lifecycle, 1)
        controls.addWidget(self._start)
        controls.addWidget(self._stop)
        controls.addWidget(self._refresh_button)
        controls.addWidget(QLabel("Research cadence:", central))
        controls.addWidget(self._research_interval)
        layout.addLayout(controls)

        self._account = QLabel(central)
        self._account.setObjectName("portfolioManagerAccount")
        self._portfolio_summary = QLabel(central)
        self._portfolio_summary.setObjectName("portfolioManagerTotals")
        self._worker_health = QLabel(central)
        self._worker_health.setObjectName("portfolioManagerWorkerHealth")
        self._progress = QLabel(central)
        self._progress.setObjectName("portfolioManagerResearchProgress")
        self._research_summary = QLabel(central)
        self._research_summary.setObjectName("portfolioManagerResearchView")
        self._allocation_summary = QLabel(central)
        self._allocation_summary.setObjectName("portfolioManagerAllocation")
        self._risk_summary = QLabel(central)
        self._risk_summary.setObjectName("portfolioManagerRiskSummary")
        self._performance_summary = QLabel(central)
        self._performance_summary.setObjectName("portfolioManagerPerformance")
        self._reconciliation_summary = QLabel(central)
        self._reconciliation_summary.setObjectName("portfolioManagerReconciliation")
        self._simulation_status_summary = QLabel(central)
        self._simulation_status_summary.setObjectName(
            "portfolioManagerSimulationStatus"
        )
        self._simulation_export_status = QLabel(central)
        self._simulation_export_status.setObjectName("portfolioManagerSimulationExport")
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
            central,
        )
        self._simulation_status_table.setObjectName("portfolioManagerSimulationHistory")
        self._simulation_status_summary.hide()
        self._simulation_export_status.hide()
        self._simulation_status_table.hide()
        self._simulation_export = QPushButton("Export simulation status", central)
        self._simulation_export.setObjectName("portfolioManagerSimulationExportButton")
        self._simulation_export.clicked.connect(self._choose_simulation_status_export)
        self._simulation_export.hide()
        layout.addWidget(self._account)
        layout.addWidget(self._portfolio_summary)
        layout.addWidget(self._worker_health)
        layout.addWidget(self._progress)
        layout.addWidget(self._research_summary)
        layout.addWidget(self._allocation_summary)
        layout.addWidget(self._risk_summary)
        layout.addWidget(self._performance_summary)
        layout.addWidget(self._reconciliation_summary)
        layout.addWidget(self._simulation_status_summary)
        layout.addWidget(self._simulation_export_status)
        layout.addWidget(self._simulation_export)

        summary_layout = QGridLayout()
        self._holdings = _table(
            (
                "Symbol",
                "Quantity",
                "Available to sell",
                "Average cost",
                "Price",
                "Unrealized P&L",
            ),
            central,
        )
        self._holdings.setObjectName("portfolioManagerHoldings")
        self._recommendations = _table(
            (
                "Symbol",
                "Scope",
                "Action",
                "Target quantity",
                "Risk",
                "Evidence",
                "Rationale / provider diagnostics",
            ),
            central,
        )
        self._recommendations.setObjectName("portfolioManagerRecommendations")
        self._arch149_table = _table(
            (
                "Row",
                "Rank / ETF",
                "Score / Side",
                "Quantity / OPEN",
                "Status / explanation",
            ),
            central,
        )
        self._arch149_table.setObjectName("portfolioManagerArch149Diagnostics")
        self._arch149_table.setMinimumHeight(350)
        self._arch149_table.hide()
        self._previews = _table(
            ("Symbol", "Side", "Quantity", "Reference price", "Plan status", "Reasons"),
            central,
        )
        self._previews.setObjectName("portfolioManagerPlanPreview")
        self._history = _table(
            (
                "Decision time",
                "Strategy",
                "Snapshot",
                "Recommendations",
                "Preview legs",
                "A149 target @ signal",
            ),
            central,
        )
        self._history.setObjectName("portfolioManagerHistory")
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
            central,
        )
        self._observed_orders.setObjectName("portfolioManagerObservedOrders")
        self._observed_orders.setMinimumHeight(100)
        summary_layout.addWidget(QLabel("Adopted holdings", central), 0, 0)
        summary_layout.addWidget(self._holdings, 1, 0)
        self._arch149_heading = QLabel(
            "A149 ranked signals and hypothetical legs — research diagnostic only",
            central,
        )
        self._arch149_heading.setObjectName("portfolioManagerArch149Heading")
        self._arch149_heading.hide()
        summary_layout.addWidget(self._arch149_heading, 2, 0)
        summary_layout.addWidget(self._arch149_table, 3, 0)
        self._recommendations_heading = QLabel("Recommendations and risk", central)
        summary_layout.addWidget(self._recommendations_heading, 4, 0)
        summary_layout.addWidget(self._recommendations, 5, 0)
        self._previews_heading = QLabel("Preview only — no dispatch", central)
        summary_layout.addWidget(self._previews_heading, 6, 0)
        summary_layout.addWidget(self._previews, 7, 0)
        summary_layout.addWidget(QLabel("Durable decision history", central), 8, 0)
        summary_layout.addWidget(self._history, 9, 0)
        self._orders_heading = QLabel(
            "Observed orders — visibility limited to the stated scope", central
        )
        self._orders_heading.setObjectName("portfolioManagerObservedOrdersHeading")
        summary_layout.addWidget(self._orders_heading, 10, 0)
        summary_layout.addWidget(self._observed_orders, 11, 0)
        summary_layout.addWidget(self._simulation_status_table, 12, 0)
        layout.addLayout(summary_layout, 1)
        scroll_area = QScrollArea(self)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setWidget(central)
        self.setCentralWidget(scroll_area)

        self._timer = QTimer(self)
        self._timer.setInterval(refresh_ms)
        self._timer.timeout.connect(self._refresh)
        self._refresh()
        self._timer.start()

        if demo_mode == "simulation":
            self._simulation_status_summary.show()
            self._simulation_export.show()
            self._simulation_status_table.show()

    def _start_workers(self) -> None:
        self._service.start()
        self._refresh()

    def _stop_workers(self) -> None:
        self._service.stop()
        self._refresh()

    def _refresh_now(self) -> None:
        self._service.refresh()
        self._refresh()

    def _set_research_interval(self, value: float) -> None:
        self._service.set_research_interval(value)

    def _refresh(self) -> None:
        snapshot = self._service.snapshot()
        self._lifecycle.setText(f"Lifecycle: {snapshot.lifecycle.value}")
        self._account.setText(
            "Synthetic account binding: " + snapshot.account_fingerprint[:12] + "…"
        )
        a149_preview = (
            None if snapshot.latest is None else snapshot.latest.arch149_preview
        )
        a149_mode = self._demo_mode == "a149" or a149_preview is not None
        simulation_mode = self._demo_mode == "simulation"
        strategy = (
            "not evaluated"
            if snapshot.latest is None
            else f"{snapshot.latest.strategy_id} v{snapshot.latest.strategy_version}"
        )
        if a149_mode:
            strategy = (
                "A149 synthetic diagnostic not evaluated"
                if a149_preview is None
                else (
                    f"{a149_preview.strategy_id} (exploratory diagnostic) | "
                    f"PM reference: {strategy}"
                )
            )
        self._mode_summary.setText(f"Mode: {snapshot.mode} | Strategy: {strategy}")
        for summary in (
            self._research_summary,
            self._allocation_summary,
            self._risk_summary,
            self._performance_summary,
        ):
            summary.setVisible(not a149_mode)
        if simulation_mode:
            strategy = (
                "SYNTHETIC_COMPOSITION_FIXTURE v1"
                if snapshot.latest is not None
                else "not evaluated"
            )
            self._mode_summary.setText(f"Mode: {snapshot.mode} | Strategy: {strategy}")
        if not a149_mode:
            self.setWindowTitle("Portfolio Manager — Synthetic Preview")
            self._safety.setText(
                "SYNTHETIC / DISARMED — preview plans are informational; "
                "order dispatch, live placement, and provider credentials "
                "are unavailable."
            )
            self._recommendations_heading.setText("Recommendations and risk")
        elif a149_mode:
            self.setWindowTitle("Portfolio Manager — A149 Synthetic Preview")
            self._safety.setText(
                "SYNTHETIC / DISARMED — A149 evidence is unadmitted and its "
                "hypothetical legs are non-executable diagnostics. Provider access, "
                "credentials, order dispatch, and live effects are unavailable."
            )
            self._recommendations_heading.setText(
                "Synthetic PM reference recommendations and risk (not A149)"
            )
        if simulation_mode:
            self.setWindowTitle("Portfolio Manager — Synthetic Simulation")
            self._safety.setText(
                "SYNTHETIC / DISARMED — fixed in-memory session fixture and fake-only "
                "simulation; no provider, credentials, broker, order dispatch, or "
                "live effects are available. A simulated result is not a broker order."
            )
        self._worker_health.setText(
            f"Monitoring: {snapshot.monitor_health.value} | "
            f"Research: {snapshot.research_health.value} | "
            f"Diagnostic: {snapshot.diagnostic or 'NONE'}"
        )
        progress = snapshot.progress
        self._progress.setText(
            f"Research: {progress.status.value} | {progress.message or 'Idle'} | "
            f"generation {progress.generation} | "
            f"{progress.completed}/{progress.total} | "
            f"Observation freshness: {snapshot.freshness.status}"
            + (
                f" ({snapshot.freshness.age_seconds:.1f}s old)"
                if snapshot.freshness.age_seconds is not None
                else ""
            )
        )
        if snapshot.research is None:
            self._research_summary.setText("Research view: unavailable")
        else:
            unavailable = len(snapshot.research.unavailable)
            evidence_status = (
                "AVAILABLE" if snapshot.research.evidence_available else "UNAVAILABLE"
            )
            self._research_summary.setText(
                "Research view: "
                f"{snapshot.research.provider_id} "
                f"{snapshot.research.provider_version} | "
                f"symbols {', '.join(snapshot.research.symbols) or 'NONE'} | "
                f"evidence {evidence_status} | "
                f"unavailable slots {unavailable}"
            )
        allocation = (
            "; ".join(
                f"{item.symbol} {item.weight or 'Unknown'}"
                for item in snapshot.allocation
            )
            or "NONE"
        )
        self._allocation_summary.setText(
            "Allocation (descriptive current weights; no target inferred): "
            + allocation
        )
        risk = snapshot.risk
        self._risk_summary.setText(
            "Risk summary: "
            f"preview {risk.approved} | blocked {risk.blocked} | "
            f"unavailable {risk.unavailable} | "
            f"reasons {', '.join(risk.reasons) or 'NONE'}"
        )
        if snapshot.performance is None:
            self._performance_summary.setText(
                "Benchmark/performance: unavailable (no supplied performance data)"
            )
        else:
            performance = snapshot.performance
            self._performance_summary.setText(
                "Benchmark/performance: "
                f"{performance.benchmark} | portfolio {performance.portfolio_return} | "
                f"benchmark {performance.benchmark_return} | "
                f"excess {performance.excess_return or 'Unknown'}"
            )
        if snapshot.reconciliation is None:
            self._reconciliation_summary.setText(
                "A149 reconciliation: no A149 order or broker reconciliation exists; "
                "the displayed account and order scope are synthetic only."
                if a149_mode
                else (
                    "Synthetic reconciliation: unavailable; account-wide "
                    "order visibility is not established."
                )
            )
        else:
            reconciliation = snapshot.reconciliation
            self._reconciliation_summary.setText(
                "Synthetic reconciliation / DISARMED: "
                f"{reconciliation.status} | filled "
                f"{reconciliation.cumulative_filled_quantity} | "
                f"facts {reconciliation.fact_count} | recovery required "
                f"{'YES' if reconciliation.recovery_required else 'NO'} | "
                f"{reconciliation.reason or 'NONE'} | account-wide order visibility "
                "is not established."
            )
        running = snapshot.lifecycle.value in {"STARTING", "RUNNING", "STOPPING"}
        self._start.setEnabled(not running and not self._closing)
        self._stop.setEnabled(running and not self._closing)
        self._refresh_button.setEnabled(running and not self._closing)
        self._research_interval.setEnabled(not self._closing)
        self._render_portfolio(snapshot)
        self._render_dependencies(snapshot)
        self._render_observed_orders(snapshot.observation)
        self._render_presentation(snapshot.latest, snapshot.observation)
        self._render_arch149(a149_preview, active=a149_mode)
        self._render_history(snapshot.history)
        if simulation_mode:
            self._render_simulation_status()
        else:
            self._simulation_status_table.setRowCount(0)
        if self._closing and self._service.shutdown_complete():
            self._timer.stop()
            self.close()

    def _render_portfolio(self, snapshot: PortfolioManagerSnapshot) -> None:
        observation = snapshot.observation
        if observation is None:
            self._portfolio_summary.setText("Portfolio: waiting for an observation")
            self._holdings.setRowCount(0)
            return
        long_positions = tuple(
            position for position in observation.positions if position.quantity > 0
        )
        exposure = (
            None
            if any(
                position.market_value is None or not position.supported
                for position in long_positions
            )
            else decimal_sum([position.market_value for position in long_positions])
        )
        self._portfolio_summary.setText(
            "Cash: "
            f"{_money(observation.cash)} | Broker-reported equity: "
            f"{_money(observation.broker_reported_equity)} | Locally valued equity: "
            f"{_money(observation.locally_computed_equity)} | Long exposure: "
            f"{_money(exposure)} | Order coverage: "
            f"{observation.coverage.order_scope.value} | Observed: "
            f"{observation.observed_at.isoformat()}"
        )
        account_mismatch = snapshot.diagnostic == "ACCOUNT_BINDING_MISMATCH" or (
            observation.observed_account_fingerprint is not None
            and observation.observed_account_fingerprint != snapshot.account_fingerprint
        )
        account_status = (
            "MISMATCH"
            if account_mismatch
            else "BOUND"
            if observation.coverage.account_bound
            else "UNBOUND"
        )
        self._account.setText(
            "Account status: "
            + account_status
            + " | Observation status: "
            + ("COMPLETE" if observation.preview_eligible else "INCOMPLETE")
            + " | Conditions: "
            + (", ".join(item.value for item in observation.conditions) or "NONE")
            + " | Fingerprint: "
            + snapshot.account_fingerprint[:12]
            + "…"
        )
        rows = []
        for position in observation.positions:
            rows.append(
                (
                    str(position.symbol),
                    _money(position.quantity),
                    _money(position.available_to_sell),
                    _money(position.average_cost),
                    _money(position.current_price),
                    _money(position.unrealized_pnl),
                )
            )
        _set_rows(self._holdings, rows)

    def _render_dependencies(self, snapshot: PortfolioManagerSnapshot) -> None:
        blockers: list[str] = []
        if snapshot.diagnostic is not None:
            blockers.append(f"Worker/service diagnostic: {snapshot.diagnostic}")
        observation = snapshot.observation
        if observation is None:
            self._dependencies_summary.setText(
                "Dependencies: not evaluated; waiting for an observation after Start."
                if not blockers
                else "Current blockers: " + " | ".join(blockers)
            )
            return
        if observation.conditions:
            blockers.extend(
                f"Observation: {condition.value}"
                for condition in observation.conditions
            )
        blockers.extend(
            f"{item.symbol}: {item.code} — {item.message}"
            for item in snapshot.unavailable
        )
        if snapshot.latest is not None:
            for decision in snapshot.latest.decisions:
                if decision.risk_status not in {
                    "BLOCKED",
                    "RISK_BLOCKED",
                    "UNAVAILABLE",
                }:
                    continue
                reasons = ", ".join(decision.risk_reasons) or decision.risk_status
                blockers.append(f"{decision.symbol}: {reasons}")
        blockers = list(dict.fromkeys(blockers))
        if blockers:
            self._dependencies_summary.setText(
                "Current blockers / unavailable dependencies: " + " | ".join(blockers)
            )
        elif snapshot.latest is None:
            self._dependencies_summary.setText(
                "Observation has no reported blocking conditions; decision evaluation "
                "is pending. Outputs remain synthetic and disarmed."
            )
        else:
            self._dependencies_summary.setText(
                "No blocking dependencies reported for this synthetic observation. "
                "Any previews remain disarmed and non-executable."
            )

    def _render_observed_orders(self, observation: PortfolioObservation | None) -> None:
        if observation is None:
            self._observed_orders.setRowCount(0)
            self._orders_heading.setText(
                "Observed orders — pending count UNKNOWN until an observation arrives"
            )
            return

        orders = observation.orders
        scope = observation.coverage.order_scope
        pending = sum(_order_resolution(item) == "PENDING" for item in orders)
        unresolved = sum(
            _order_resolution(item) == "UNRESOLVED STATE" for item in orders
        )
        terminal = sum(_order_resolution(item) == "TERMINAL" for item in orders)
        complete_synthetic_scope = (
            observation.provenance is ObservationProvenance.SYNTHETIC
            and scope is OrderCoverage.SYNTHETIC_COMPLETE
        )
        if complete_synthetic_scope:
            summary = (
                f"Scope {scope.value} / {observation.provenance.value} "
                "(complete synthetic observation only): "
                f"{pending} pending, {unresolved} unresolved-state, "
                f"{terminal} terminal rows. This is not broker account evidence."
            )
        else:
            observed_unsettled = sum(order.pending for order in orders)
            if observed_unsettled:
                count_text = f"at least {observed_unsettled} nonterminal rows observed"
            else:
                count_text = "no pending/unresolved rows observed"
            summary = (
                f"Scope {scope.value} / {observation.provenance.value}: {count_text}; "
                "total pending order count "
                "UNKNOWN because this scope/provenance does not establish complete "
                "order visibility. Zero returned rows do not establish that no "
                "orders exist."
            )
        self._orders_heading.setText("Observed orders — " + summary)
        _set_rows(
            self._observed_orders,
            [
                (
                    str(order.symbol),
                    order.side.upper(),
                    "UNKNOWN" if order.state_uncertain else order.state.upper(),
                    _order_resolution(order),
                    _display_order_quantity(order.quantity),
                    _display_order_quantity(order.filled_quantity),
                    order.ownership.value,
                    order.created_at.isoformat(),
                )
                for order in orders
            ],
        )

    def _render_presentation(
        self, result: OutcomePresentation | None, observation
    ) -> None:
        if result is None:
            self._recommendations.setRowCount(0)
            self._previews.setRowCount(0)
            return
        held_symbols = (
            set()
            if observation is None
            else {str(item.symbol) for item in observation.positions}
        )
        _set_rows(
            self._recommendations,
            [
                (
                    item.symbol,
                    "HELD" if item.symbol in held_symbols else "OPPORTUNITY",
                    item.action,
                    item.target_quantity or "—",
                    item.risk_status
                    + (
                        ": " + ", ".join(item.risk_reasons) if item.risk_reasons else ""
                    ),
                    "AVAILABLE" if item.evidence_available else "UNAVAILABLE",
                    item.rationale
                    + (
                        " | Provider: " + "; ".join(item.provider_diagnostics)
                        if item.provider_diagnostics
                        else ""
                    ),
                )
                for item in result.decisions
            ],
        )
        _set_rows(
            self._previews,
            [
                (
                    item.symbol,
                    item.side,
                    item.quantity,
                    item.reference_price or "—",
                    item.status,
                    ", ".join(item.reasons) or "No risk block; disarmed preview only",
                )
                for item in result.preview_legs
            ],
        )

    def _render_history(self, history: tuple[HistoryEntry, ...]) -> None:
        _set_rows(
            self._history,
            [
                (
                    entry.presentation.decision_at.isoformat(),
                    entry.presentation.strategy_id
                    + " "
                    + entry.presentation.strategy_version,
                    str(entry.stored.snapshot_id)[:12] + "…",
                    str(len(entry.presentation.decisions)),
                    str(len(entry.presentation.preview_legs)),
                    _history_a149_target(entry.presentation.arch149_preview),
                )
                for entry in reversed(history)
            ],
        )

    def _render_simulation_status(self) -> None:
        try:
            records = self._service.simulation_status()
        except Exception:
            self._simulation_status_summary.setText(
                "Durable simulation status: unavailable; preserve the state for review."
            )
            self._simulation_status_table.setRowCount(0)
            return
        rows = []
        for item in records:
            rows.append(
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
            )
        _set_rows(self._simulation_status_table, rows)
        if not records:
            self._simulation_status_summary.setText(
                "Durable fake simulation: no retained intents; start to run the "
                "single synthetic composition."
            )
            return
        latest = records[-1]
        self._simulation_status_summary.setText(
            "Durable fake simulation: "
            f"{len(records)} retained | {latest.status.value} | "
            f"recovery {latest.recovery_state.value} | "
            f"filled {latest.cumulative_filled_quantity} / "
            f"{latest.requested_quantity} | terminal "
            f"{'YES' if latest.terminal else 'NO'}"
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
                "Simulation status export failed; preserve the state and retry only "
                "after review."
            )
            return
        self._simulation_export_status.setText(
            f"Synthetic status export written: {saved}"
        )

    def _render_arch149(self, preview, *, active: bool) -> None:  # type: ignore[no-untyped-def]
        self._arch149_summary.setVisible(active)
        self._arch149_details.setVisible(active)
        self._arch149_heading.setVisible(active)
        self._arch149_table.setVisible(active)
        self._recommendations_heading.setVisible(not active)
        self._recommendations.setVisible(not active)
        self._previews_heading.setVisible(not active)
        self._previews.setVisible(not active)
        if preview is None:
            self._arch149_table.setRowCount(0)
            if active:
                self._arch149_summary.setText(
                    "A149 synthetic diagnostic selected — press Start to "
                    "observe its unadmitted target and hypothetical legs."
                )
                self._arch149_details.setText(
                    "A149 synthetic diagnostic details will appear after Start; "
                    "no provider or brokerage access is used."
                )
            else:
                self._arch149_details.clear()
            return
        evidence = preview.historical_evidence_summary
        checks = " | ".join(preview.data_checks)
        risk_reasons = " | ".join(preview.risk_reasons) or "NONE"
        reasons = " | ".join(preview.reasons)
        self._arch149_summary.setText(
            f"{preview.strategy_id} | {preview.classification} | "
            f"Evidence {preview.evidence_status} | "
            f"Authority {preview.authority_status}"
        )
        self._arch149_details.setText(
            f"Signal {preview.signal_date or 'UNAVAILABLE'} → next session "
            f"{preview.next_session or 'UNAVAILABLE'} | "
            f"Input {preview.input_status} | Target "
            f"{preview.selected_target or 'UNAVAILABLE'}\n"
            f"Account {_display_a149_amount(preview.account_value)} | "
            f"Current {_display_a149_allocations(preview.current_allocation)} | "
            f"Target {_display_a149_target_allocation(preview.target_allocation)}\n"
            f"Preview {preview.status} | Risk {preview.risk_status}: {risk_reasons}\n"
            f"Data checks: {checks}\n"
            f"Historical exploratory evidence: {evidence}"
            + (f"\nRationale: {reasons}" if reasons else "")
        )
        rows = [
            (
                "RANK",
                f"{rank} / {symbol}",
                _display_a149_score(score),
                "—",
                "SELECTED TARGET"
                if symbol == preview.selected_target
                else "SYNTHETIC SCORE",
            )
            for rank, (symbol, score) in enumerate(preview.ranked_scores, start=1)
        ]
        rows.extend(
            (
                "HYPOTHETICAL LEG",
                item.symbol,
                item.side,
                (
                    f"{_display_a149_number(item.quantity)} @ OPEN "
                    f"{_display_a149_number(item.reference_price)} / est. fill "
                    f"{_display_a149_number(item.estimated_fill_price)}"
                ),
                f"{item.cost_case} commission "
                f"{_display_a149_number(item.estimated_commission)}; "
                f"{item.status}: {item.rationale}",
            )
            for item in preview.legs
        )
        if not preview.legs:
            rows.append(
                (
                    "PLAN",
                    preview.selected_target or "UNAVAILABLE",
                    "NONE",
                    "—",
                    preview.status
                    + ": "
                    + ("; ".join(preview.risk_reasons) or "No rebalance leg"),
                )
            )
        _set_rows(self._arch149_table, rows)
        for row, (_, score) in enumerate(preview.ranked_scores):
            score_item = self._arch149_table.item(row, 2)
            if score_item is not None:
                score_item.setToolTip(f"Canonical research score: {score}")

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._closing:
            self._closing = True
            self._service.stop()
        if self._service.shutdown_complete():
            self._timer.stop()
            event.accept()
        else:
            self._lifecycle.setText("Lifecycle: STOPPING — waiting for worker shutdown")
            event.ignore()


def _history_a149_target(preview: Arch149PreviewDisplay | None) -> str:
    if preview is None:
        return "—"
    return (
        f"{preview.selected_target or 'UNAVAILABLE'} @ "
        f"{preview.signal_date or 'NO SIGNAL'}"
    )


def _display_a149_number(value: str) -> str:
    return _money(Decimal(value))


def _display_a149_amount(value: str | None) -> str:
    return "UNKNOWN" if value is None else f"${_display_a149_number(value)}"


def _display_a149_allocations(value: str) -> str:
    if value.startswith("Unknown:"):
        return value
    rendered: list[str] = []
    for part in value.split(";"):
        symbol, separator, weight = part.strip().rpartition(" ")
        if not separator:
            return value
        rendered.append(f"{symbol} {_display_a149_percent(weight)}")
    return "; ".join(rendered)


def _display_a149_target_allocation(value: str) -> str:
    amount, separator, suffix = value.partition(" allocation")
    if not separator:
        return value
    return f"{_display_a149_percent(amount)} allocation{suffix}"


def _display_a149_score(value: str) -> str:
    return _display_a149_percent(value)


def _display_a149_percent(value: str) -> str:
    with localcontext(Context(prec=96, rounding=ROUND_HALF_UP)):
        percent = Decimal(value) * Decimal("100")
        rendered = format(percent.quantize(Decimal("0.0001")), "f")
    rendered = rendered.rstrip("0").rstrip(".")
    return f"{rendered or '0'}%"


def _table(headers: tuple[str, ...], parent: QWidget) -> QTableWidget:
    table = QTableWidget(parent)
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setSortingEnabled(False)
    table.verticalHeader().setVisible(False)
    table.horizontalHeader().setStretchLastSection(True)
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
        return "Unknown"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _order_resolution(order: OrderObservation) -> str:
    if not order.pending:
        return "TERMINAL"
    return "UNRESOLVED STATE" if order.state_uncertain else "PENDING"


def _display_order_quantity(value: Decimal | None) -> str:
    return "Unknown" if value is None else canonical_decimal(value)
