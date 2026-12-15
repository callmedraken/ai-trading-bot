# ruff: noqa: E402

from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from threading import Event, get_ident
from time import monotonic, sleep
from zoneinfo import ZoneInfo

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTableWidget

from trading_bot.domain import Bar, Symbol
from trading_bot.experiments.filtered_trend_data import UNIVERSE
from trading_bot.portfolio_manager.application_service import (
    PortfolioManagerApplicationService,
)
from trading_bot.portfolio_manager.arch149_market_inputs import (
    MarketInputPanel,
    MarketInputSeries,
    bind_synthetic_session_shape,
)
from trading_bot.portfolio_manager.decision_composition import (
    DecisionCompositionPipeline,
    InjectedDirective,
    InjectedDirectiveAction,
)
from trading_bot.portfolio_manager.historical_research import HistoricalPriceBasis
from trading_bot.portfolio_manager.models import (
    ObservationCondition,
    OrderCoverage,
    OrderObservation,
    OrderOwnership,
)
from trading_bot.portfolio_manager.operational_window import (
    PortfolioManagerWindow as OperationalPortfolioManagerWindow,
)
from trading_bot.portfolio_manager.synthetic_demo import (
    SyntheticDemoObservationSource,
    SyntheticPortfolioPipeline,
    synthetic_account_binding,
)
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowAssessment,
    TradingWindowState,
)
from trading_bot.portfolio_manager.window import PortfolioManagerWindow

from .conftest import make_observation

_NEW_YORK = ZoneInfo("America/New_York")
_DECISION_SESSION = date(2025, 1, 2)
_DECISION_AT = datetime.combine(_DECISION_SESSION, time(16, 0), _NEW_YORK).astimezone(
    UTC
)


def _application() -> QApplication:
    current = QApplication.instance()
    return current if current is not None else QApplication([])


def _pump_until(application, condition, timeout: float = 5.0) -> bool:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        application.processEvents()
        if condition():
            return True
        sleep(0.005)
    application.processEvents()
    return condition()


def _decision_composition_pipeline():
    series = []
    for offset, value in enumerate(UNIVERSE):
        price = Decimal(100 + offset)
        bar = Bar(
            Symbol(value),
            _DECISION_AT,
            price,
            price + Decimal(1),
            price - Decimal(1),
            price,
            1000 + offset,
        )
        series.append(MarketInputSeries(Symbol(value), (bar,)))
    binding = bind_synthetic_session_shape(
        MarketInputPanel(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, tuple(series)),
        MarketInputPanel(HistoricalPriceBasis.EXECUTION_RAW, tuple(series)),
    )
    return DecisionCompositionPipeline(
        binding,
        (
            InjectedDirective(
                Symbol("GLD"),
                InjectedDirectiveAction.BUY,
                "Offscreen synthetic UI fixture",
                Decimal("4"),
            ),
        ),
    )


def test_window_renders_cached_synthetic_portfolio_and_preview(tmp_path):
    application = _application()
    now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    service = PortfolioManagerApplicationService(
        account_binding=synthetic_account_binding(),
        state_root=tmp_path,
        observation_source=SyntheticDemoObservationSource(clock=lambda: now),
        pipeline=SyntheticPortfolioPipeline(),
        monitoring_interval=0.05,
        clock=lambda: now,
    )
    window = PortfolioManagerWindow(service, refresh_ms=50)
    window.show()
    application.processEvents()
    try:
        safety = window.findChild(QLabel, "portfolioManagerSafetyBanner")
        research_view = window.findChild(QLabel, "portfolioManagerResearchView")
        allocation = window.findChild(QLabel, "portfolioManagerAllocation")
        refresh = window.findChild(QPushButton, "portfolioManagerRefresh")
        start = window.findChild(QPushButton, "portfolioManagerStart")
        assert safety is not None and "SYNTHETIC / DISARMED" in safety.text()
        assert research_view is not None and allocation is not None
        assert refresh is not None and not refresh.isEnabled()
        assert start is not None and start.isEnabled()
        start.click()
        assert _pump_until(application, lambda: service.snapshot().latest is not None)
        assert _pump_until(
            application,
            lambda: any(
                item.text() == "GLD"
                for item in window._recommendations.findItems(
                    "GLD", Qt.MatchFlag.MatchExactly
                )
            ),
        )
        assert refresh.isEnabled()
        assert "Research view:" in research_view.text()
        assert "Allocation" in allocation.text()
        tables = window.findChildren(QTableWidget)
        assert window._holdings in tables
        assert window._recommendations in tables
        assert window._previews in tables
        assert window._history in tables
        assert window._arch149_table in tables
        assert not window._arch149_table.isVisible()
        assert any(
            item.text() == "3.25"
            for table in tables
            for item in table.findItems("3.25", Qt.MatchFlag.MatchExactly)
        )
        assert any(
            item.text() == "GLD"
            for table in tables
            for item in table.findItems("GLD", Qt.MatchFlag.MatchExactly)
        )
        gld_row = window._recommendations.findItems("GLD", Qt.MatchFlag.MatchExactly)[
            0
        ].row()
        provider_notes = window._recommendations.item(gld_row, 6)
        assert provider_notes is not None
        assert "SYNTHETIC_REFERENCE_UNVALIDATED" in provider_notes.text()
        stop = window.findChild(QPushButton, "portfolioManagerStop")
        assert stop is not None and stop.isEnabled()
        stop.click()
        assert _pump_until(application, service.shutdown_complete)
        assert service.snapshot().observation is not None
        assert service.snapshot().observation.positions[0].quantity == Decimal("3.25")
    finally:
        window.close()
        application.processEvents()
        service.stop()
        assert _pump_until(application, service.shutdown_complete)


def test_order_visibility_unknown_is_not_rendered_as_zero(tmp_path):
    application = _application()
    service = PortfolioManagerApplicationService(
        account_binding=synthetic_account_binding(),
        state_root=tmp_path,
        observation_source=SyntheticDemoObservationSource(),
        pipeline=SyntheticPortfolioPipeline(),
    )
    window = PortfolioManagerWindow(service)
    try:
        unknown = make_observation(
            account_fingerprint=synthetic_account_binding().fingerprint,
            order_scope=OrderCoverage.UNKNOWN,
        )
        window._render_observed_orders(unknown)
        assert window._observed_orders.rowCount() == 0
        assert "Scope UNKNOWN" in window._orders_heading.text()
        assert "total pending order count UNKNOWN" in window._orders_heading.text()
        assert "Zero returned rows do not establish" in window._orders_heading.text()
        assert "0 pending" not in window._orders_heading.text()

        complete = make_observation(
            account_fingerprint=synthetic_account_binding().fingerprint,
            order_scope=OrderCoverage.SYNTHETIC_COMPLETE,
        )
        window._render_observed_orders(complete)
        assert "SYNTHETIC_COMPLETE / SYNTHETIC" in window._orders_heading.text()
        assert (
            "0 pending, 0 unresolved-state, 0 terminal" in window._orders_heading.text()
        )

        now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
        orders = (
            OrderObservation(
                order_id="private-raw-order-id-1",
                symbol=Symbol("GLD"),
                side="buy",
                state="partially_filled",
                quantity=Decimal("3"),
                filled_quantity=Decimal("1"),
                created_at=now,
                ownership=OrderOwnership.BOT,
            ),
            OrderObservation(
                order_id="private-raw-order-id-2",
                symbol=Symbol("SPY"),
                side="sell",
                state="routing_unknown",
                quantity=None,
                filled_quantity=Decimal("0"),
                created_at=now,
                ownership=OrderOwnership.UNKNOWN,
            ),
        )
        partial = make_observation(
            account_fingerprint=synthetic_account_binding().fingerprint,
            orders=orders,
            order_scope=OrderCoverage.UNKNOWN,
        )
        window._render_observed_orders(partial)
        assert window._observed_orders.rowCount() == 2
        assert "at least 2 nonterminal rows observed" in window._orders_heading.text()
        assert "total pending order count UNKNOWN" in window._orders_heading.text()
        cells = [
            window._observed_orders.item(row, column).text()
            for row in range(window._observed_orders.rowCount())
            for column in range(window._observed_orders.columnCount())
        ]
        assert "PENDING" in cells
        assert "UNRESOLVED STATE" in cells
        assert "Unknown" in cells
        assert "UNKNOWN" in cells
        assert "routing_unknown" not in cells
        assert not any("private-raw-order-id" in cell for cell in cells)
        assert ObservationCondition.UNKNOWN_ORDER_STATE in partial.conditions
    finally:
        window.close()
        service.stop()
        application.processEvents()


def test_window_renders_synthetic_pipeline_strategy_and_blocked_dependencies(tmp_path):
    application = _application()
    binding = synthetic_account_binding()
    observation = make_observation(
        account_fingerprint=binding.fingerprint,
        observed_at=_DECISION_AT,
        order_scope=OrderCoverage.UNKNOWN,
    )

    class StaticSource:
        def observe(self):
            return observation

    service = PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=tmp_path,
        observation_source=StaticSource(),
        pipeline=_decision_composition_pipeline(),
        monitoring_interval=0.05,
        clock=lambda: _DECISION_AT,
    )
    window = PortfolioManagerWindow(service, refresh_ms=50)
    window.show()
    application.processEvents()
    try:
        start = window.findChild(QPushButton, "portfolioManagerStart")
        assert start is not None
        start.click()
        assert _pump_until(application, lambda: service.snapshot().latest is not None)
        assert _pump_until(
            application,
            lambda: (
                "INJECTED_SYNTHETIC_FIXTURE_DIRECTIVES" in window._mode_summary.text()
            ),
        )
        assert "Mode: SYNTHETIC / DISARMED" in window._mode_summary.text()
        assert "INJECTED_SYNTHETIC_FIXTURE_DIRECTIVES" in window._mode_summary.text()
        assert "ORDER_SCOPE_INCOMPLETE" in window._dependencies_summary.text()
        assert "RISK_BLOCKED" in window._recommendations.item(0, 4).text()
        assert window._previews.rowCount() == 1
        assert window._previews.item(0, 4).text() == "BLOCKED"
        assert "dispatch" in window._safety.text().casefold()

        stop = window.findChild(QPushButton, "portfolioManagerStop")
        assert stop is not None and stop.isEnabled()
        stop.click()
        assert _pump_until(application, service.shutdown_complete)
    finally:
        window.close()
        service.stop()
        assert _pump_until(application, service.shutdown_complete)


def test_close_waits_asynchronously_for_slow_observation_worker(tmp_path):
    application = _application()
    started = Event()
    release = Event()
    ui_thread = get_ident()

    class SlowSource:
        def observe(self):
            started.set()
            release.wait(timeout=4)
            return SyntheticDemoObservationSource().observe()

    service = PortfolioManagerApplicationService(
        account_binding=synthetic_account_binding(),
        state_root=tmp_path,
        observation_source=SlowSource(),
        pipeline=SyntheticPortfolioPipeline(),
        monitoring_interval=0.05,
    )
    window = PortfolioManagerWindow(service, refresh_ms=50)
    window.show()
    application.processEvents()
    try:
        start = window.findChild(QPushButton, "portfolioManagerStart")
        assert start is not None
        start.click()
        assert started.wait(timeout=2)
        before = monotonic()
        window.close()
        assert monotonic() - before < 0.5
        application.processEvents()
        assert window.isVisible()
        assert not service.shutdown_complete()
        assert get_ident() == ui_thread

        release.set()
        assert _pump_until(application, lambda: not window.isVisible())
        assert service.shutdown_complete()
    finally:
        release.set()
        service.stop()
        assert _pump_until(application, service.shutdown_complete)
        if window.isVisible():
            window.close()
            application.processEvents()


def test_actual_a149_entrypoint_starts_renders_and_shuts_down(tmp_path, monkeypatch):
    from trading_bot.portfolio_manager import application as application_module

    application_main = application_module.main
    fixed_parent = application_module.A149_STATE_ROOT_PARENT
    assert fixed_parent == Path(r"F:\AI\temp")
    for rejected_root in (
        Path(r"C:\Users\runneradmin\AppData\Local\Temp\pm-par7-negative"),
        application_module.PM1_STATE_ROOT,
    ):
        assert (
            application_main(["--demo", "a149", "--state-root", str(rejected_root)])
            == 2
        )

    resolved_tmp_path = tmp_path.resolve()
    if fixed_parent.resolve() not in resolved_tmp_path.parents:
        monkeypatch.setattr(application_module, "A149_STATE_ROOT_PARENT", tmp_path)

    application = _application()
    image_path = tmp_path / "a149-dashboard.png"
    state_root = tmp_path / "a149-app-state"
    errors: list[str] = []
    state: dict[str, object] = {}
    deadline = monotonic() + 12

    def close_after_shutdown() -> None:
        window = state.get("window")
        if window is None:
            application.quit()
            return
        service = window._service  # type: ignore[attr-defined]
        if service.shutdown_complete():
            window.close()  # type: ignore[attr-defined]
        elif monotonic() < deadline:
            QTimer.singleShot(10, close_after_shutdown)
        else:
            errors.append(
                "application workers did not stop within the bounded test wait"
            )
            application.quit()

    def inspect_when_ready() -> None:
        window = state.get("window")
        if window is None:
            active = application.activeWindow()
            if active is None:
                if monotonic() < deadline:
                    QTimer.singleShot(10, inspect_when_ready)
                else:
                    errors.append("actual application window did not appear")
                    application.quit()
                return
            state["window"] = active
            window = active
            if "A149 Synthetic Preview" not in window.windowTitle():
                errors.append("A149 mode is not visible before workers start")
            if not window._arch149_summary.isVisible():
                errors.append("A149 pre-start explanation is not visible")
            if not window._arch149_details.isVisible():
                errors.append("A149 detail area is not reserved before Start")
            if "will appear after Start" not in window._arch149_details.text():
                errors.append("A149 pre-start details guidance is missing")
            if window._recommendations.isVisible() or window._previews.isVisible():
                errors.append("PM1 panels appear before starting the A149 demo")
            if any(
                summary.isVisible()
                for summary in (
                    window._research_summary,
                    window._allocation_summary,
                    window._risk_summary,
                    window._performance_summary,
                )
            ):
                errors.append("generic PM1 summaries appear before starting A149")
            if "press Start" not in window._arch149_summary.text():
                errors.append("A149 pre-start guidance is missing")
            if (
                "no A149 order or broker reconciliation exists"
                not in window._reconciliation_summary.text()
            ):
                errors.append("A149 pre-start reconciliation boundary is missing")
            start = window.findChild(QPushButton, "portfolioManagerStart")
            if start is None:
                errors.append("actual application Start control is missing")
                close_after_shutdown()
                return
            start.click()

        service = window._service  # type: ignore[attr-defined]
        snapshot = service.snapshot()
        if snapshot.latest is None:
            if monotonic() < deadline:
                QTimer.singleShot(10, inspect_when_ready)
            else:
                errors.append("A149 application did not publish its first diagnostic")
                service.stop()
                QTimer.singleShot(10, close_after_shutdown)
            return

        try:
            preview = snapshot.latest.arch149_preview
            if preview is None or preview.selected_target != "SPY":
                errors.append("A149 target was not rendered from the selected demo")
            if snapshot.latest.decisions or snapshot.latest.preview_legs:
                errors.append("A149 output leaked normal recommendation or plan legs")
            window._refresh()  # type: ignore[attr-defined]
            if window._arch149_table.rowCount() < 10:  # type: ignore[attr-defined]
                errors.append("A149 ranked signals or hypothetical legs are missing")
            if window._arch149_table.minimumHeight() < 300:  # type: ignore[attr-defined]
                errors.append(
                    "A149 diagnostics table is too short for default-size use"
                )
            if window._recommendations.rowCount() != 0:  # type: ignore[attr-defined]
                errors.append("normal PM recommendations escaped into the A149 demo")
            if window._recommendations.isVisible() or window._previews.isVisible():  # type: ignore[attr-defined]
                errors.append(
                    "unrelated PM1 tables consume space in the A149 dashboard"
                )
            if "EXPLORATORY_CANDIDATE_ONLY" not in window._arch149_summary.text():  # type: ignore[attr-defined]
                errors.append("A149 classification and authority summary is missing")
            for summary_item in (
                "Signal ",
                "Account ",
                "Data checks:",
                "Historical exploratory evidence:",
                "Rationale:",
            ):
                if summary_item not in window._arch149_details.text():  # type: ignore[attr-defined]
                    errors.append(
                        f"A149 wrapped summary field is missing: {summary_item}"
                    )
            for formatted_summary in (
                "Account $2019.92",
                "Current QQQ 50%; CASH 50%",
                "Target 95% allocation",
            ):
                if formatted_summary not in window._arch149_details.text():  # type: ignore[attr-defined]
                    errors.append(
                        f"A149 amount formatting is missing: {formatted_summary}"
                    )
            top_score = window._arch149_table.item(0, 2)  # type: ignore[attr-defined]
            if top_score is None or top_score.toolTip() == "":
                errors.append("A149 compact score lacks its full canonical tooltip")
            else:
                if preview is not None and preview.ranked_scores:
                    expected_tooltip = (
                        "Canonical research score: " + preview.ranked_scores[0][1]
                    )
                    if top_score.toolTip() != expected_tooltip:
                        errors.append("A149 score tooltip changed the canonical value")
                if "e" in top_score.text().casefold():
                    errors.append("A149 score is still shown in exponential notation")
                if not top_score.text().endswith("%"):
                    errors.append("A149 ranked score is missing its percentage unit")
            if window._arch149_details.minimumHeight() < 200:  # type: ignore[attr-defined]
                errors.append(
                    "A149 detailed summary is too short to display its fields"
                )
            if (
                window._arch149_details.geometry().bottom()
                >= window._lifecycle.geometry().top()
            ):
                errors.append("A149 details overlap the worker controls")
            if (
                "frozen 95% cash-after-sells strategy sizing basis"
                not in window._arch149_details.text()
            ):  # type: ignore[attr-defined]
                errors.append("A149 diagnostic risk profile is not visible")
            if "total exposure limit 95%" not in window._arch149_details.text():  # type: ignore[attr-defined]
                errors.append("A149 proposed resulting exposure limit is not visible")
            if (
                "no A149 order or broker reconciliation exists"
                not in window._reconciliation_summary.text()
            ):  # type: ignore[attr-defined]
                errors.append("A149 synthetic reconciliation boundary is not visible")
            if not window.grab().save(str(image_path)):  # type: ignore[attr-defined]
                errors.append("offscreen dashboard screenshot could not be saved")
            stop = window.findChild(QPushButton, "portfolioManagerStop")  # type: ignore[attr-defined]
            if stop is None or not stop.isEnabled():
                errors.append("actual application Stop control was not enabled")
            else:
                stop.click()
            QTimer.singleShot(10, close_after_shutdown)
        except Exception as error:
            errors.append(f"actual A149 GUI inspection failed: {error!r}")
            service.stop()
            QTimer.singleShot(10, close_after_shutdown)

    QTimer.singleShot(0, inspect_when_ready)
    result = application_main(
        [
            "--demo",
            "a149",
            "--a149-scenario",
            "switch",
            "--a149-cost-case",
            "base",
            "--state-root",
            str(state_root),
        ]
    )

    assert result == 0
    assert not errors, "; ".join(errors)
    assert image_path.is_file()
    window = state["window"]
    assert window._service.shutdown_complete()  # type: ignore[attr-defined]


def test_trading_window_status_badge_renders_open_closed_and_none(tmp_path):
    application = _application()
    service = PortfolioManagerApplicationService(
        account_binding=synthetic_account_binding(),
        state_root=tmp_path,
        observation_source=SyntheticDemoObservationSource(),
        pipeline=SyntheticPortfolioPipeline(),
    )
    window = OperationalPortfolioManagerWindow(service)
    try:
        label = window.findChild(QLabel, "pmTradingWindowStatus")
        assert label is not None
        base_snapshot = service.snapshot()

        open_assessment = TradingWindowAssessment(
            evaluated_at_utc=datetime(2026, 6, 15, 15, 0, tzinfo=UTC),
            state=TradingWindowState.OPEN_TRADING_WINDOW,
            is_within_trading_window=True,
            session_date=date(2026, 6, 15),
            window_open_utc=datetime(2026, 6, 15, 13, 35, tzinfo=UTC),
            window_close_utc=datetime(2026, 6, 15, 19, 55, tzinfo=UTC),
            next_window_open_utc=None,
            reason_code="OPEN_TRADING_WINDOW",
        )
        window._render_diagnostics(
            replace(base_snapshot, trading_window=open_assessment)
        )
        assert (
            label.text()
            == "NYSE trading window: OPEN (2026-06-15, closes 2026-06-15 12:55 PM PDT)"
        )
        assert label.toolTip() == label.text()

        after_hours_assessment = TradingWindowAssessment(
            evaluated_at_utc=datetime(2026, 6, 15, 21, 0, tzinfo=UTC),
            state=TradingWindowState.AFTER_HOURS,
            is_within_trading_window=False,
            session_date=date(2026, 6, 15),
            window_open_utc=datetime(2026, 6, 15, 13, 35, tzinfo=UTC),
            window_close_utc=datetime(2026, 6, 15, 19, 55, tzinfo=UTC),
            next_window_open_utc=datetime(2026, 6, 16, 13, 35, tzinfo=UTC),
            reason_code="AFTER_HOURS",
        )
        window._render_diagnostics(
            replace(base_snapshot, trading_window=after_hours_assessment)
        )
        assert (
            label.text()
            == "NYSE trading window: AFTER_HOURS — next open 2026-06-16 06:35 AM PDT"
        )
        assert label.toolTip() == label.text()

        closed_no_next = TradingWindowAssessment(
            evaluated_at_utc=datetime(2026, 6, 13, 15, 0, tzinfo=UTC),
            state=TradingWindowState.CLOSED_WEEKEND_OR_HOLIDAY,
            is_within_trading_window=False,
            session_date=None,
            window_open_utc=None,
            window_close_utc=None,
            next_window_open_utc=None,
            reason_code="CLOSED_WEEKEND_OR_HOLIDAY",
        )
        window._render_diagnostics(
            replace(base_snapshot, trading_window=closed_no_next)
        )
        assert (
            label.text()
            == "NYSE trading window: CLOSED_WEEKEND_OR_HOLIDAY — next open unavailable"
        )

        window._render_diagnostics(replace(base_snapshot, trading_window=None))
        assert (
            label.text()
            == "NYSE trading window: unavailable (out-of-range synthetic clock)"
        )
        assert label.toolTip() == label.text()
    finally:
        window.close()
        service.stop()
        application.processEvents()


def test_operational_window_renders_strategy_pivot_advisory_states(tmp_path):
    from trading_bot.portfolio_manager.strategy_pivot import (
        StrategyEvidence,
        evaluate_strategy_pivot,
    )

    application = _application()
    now = datetime(2026, 6, 15, 15, 0, tzinfo=UTC)
    service = PortfolioManagerApplicationService(
        account_binding=synthetic_account_binding(),
        state_root=tmp_path,
        observation_source=SyntheticDemoObservationSource(clock=lambda: now),
        pipeline=SyntheticPortfolioPipeline(),
        monitoring_interval=0.05,
        clock=lambda: now,
    )
    window = OperationalPortfolioManagerWindow(service, refresh_ms=50)
    try:
        label = window.findChild(QLabel, "pmStrategyPivotAdvisory")
        assert label is not None
        base_snapshot = service.snapshot()

        # State 1: None
        window._render_research(replace(base_snapshot, strategy_pivot=None))
        assert label.text() == "Strategy pivot review: no candidate evidence supplied"

        active = StrategyEvidence(
            strategy_id="a149",
            evaluation_window="OOS 2016-01..2026-11",
            cagr=Decimal("0.1100"),
            sharpe=Decimal("0.85"),
            max_drawdown=Decimal("-0.1134"),
            positive_month_fraction=Decimal("0.62"),
            observations=131,
            after_tax=True,
        )

        # State 2: pivot_advisory=True
        qualifying_candidate = StrategyEvidence(
            strategy_id="strategy_k",
            evaluation_window="OOS 2016-01..2026-11",
            cagr=Decimal("0.1350"),
            sharpe=Decimal("1.02"),
            max_drawdown=Decimal("-0.1200"),
            positive_month_fraction=Decimal("0.65"),
            observations=131,
            after_tax=True,
        )
        advisory = evaluate_strategy_pivot(active, [qualifying_candidate])
        window._render_research(replace(base_snapshot, strategy_pivot=advisory))
        text = label.text()
        assert "Possible strategy pivot: strategy_k (requires owner review)" in text
        assert "Sharpe +0.17" in text
        assert "CAGR +2.50pp" in text
        assert "MaxDD -0.66pp" in text
        assert "OOS 2016-01..2026-11" in text
        assert (
            "Advisory only — the running strategy is unchanged; "
            "restart with the new --shadow-strategy after owner review."
        ) in text
        assert "e-" not in text.lower() and "e+" not in text.lower()

        # State 3: pivot_advisory=False
        weak_candidate = StrategyEvidence(
            strategy_id="balanced_top3",
            evaluation_window="OOS 2016-01..2026-11",
            cagr=Decimal("0.1050"),
            sharpe=Decimal("0.88"),
            max_drawdown=Decimal("-0.1200"),
            positive_month_fraction=Decimal("0.60"),
            observations=131,
            after_tax=True,
        )
        no_pivot = evaluate_strategy_pivot(active, [weak_candidate])
        window._render_research(replace(base_snapshot, strategy_pivot=no_pivot))
        assert label.text() == "No strategy pivot: active strategy remains preferred"
    finally:
        window.close()
        service.stop()
        application.processEvents()
