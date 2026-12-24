# ruff: noqa: E402
"""Cross-workstream checks through the PM operating application entry points."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QWidget,
)

from trading_bot.domain import Symbol
from trading_bot.market_data.alpaca_http import AlpacaHttpResponse
from trading_bot.portfolio_manager import operational_market_inputs as omi
from trading_bot.portfolio_manager import shadow_preview
from trading_bot.portfolio_manager.application import (
    _parser,
    build_application_service,
    build_application_window,
)
from trading_bot.portfolio_manager.application_service import (
    OperatingMode,
    PortfolioManagerApplicationService,
    ServiceLifecycle,
)
from trading_bot.portfolio_manager.brokerage_readiness import (
    brokerage_qualification_path,
)
from trading_bot.portfolio_manager.execution_simulation import (
    SimulatedResponseLost,
    SimulationRecoveryState,
    SimulationStatus,
)
from trading_bot.portfolio_manager.models import AccountBinding, ObservationProvenance
from trading_bot.portfolio_manager.operational_composition import (
    CompositionStatus,
    execution_authorization_display,
    operating_composition,
)
from trading_bot.portfolio_manager.planning import PreviewSide
from trading_bot.portfolio_manager.pm_operational_strategy import (
    build_synthetic_a149_operational_fixture,
)
from trading_bot.portfolio_manager.shadow_preview import ShadowObservationAttestation
from trading_bot.portfolio_manager.simulated_pilot import (
    OperationalSyntheticPilotController,
    SyntheticPilotPreviewStatus,
)
from trading_bot.portfolio_manager.store import PortfolioManagerStore
from trading_bot.portfolio_manager.supervised_execution import (
    SupervisedExecutionCoordinator,
    SupervisedExecutionPolicy,
    SupervisedExecutionStore,
)
from trading_bot.portfolio_manager.synthetic_demo import synthetic_account_binding
from trading_bot.review_paper.alpaca_windows_credentials import ScopedAlpacaSecrets


def _button(window, name: str) -> QPushButton:
    button = window.findChild(QPushButton, name)
    assert button is not None, name
    return button


def _wait(application, condition, *, timeout: float = 10.0) -> None:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        application.processEvents()
        if condition():
            return
        sleep(0.005)
    assert condition()


def _schedule_messagebox_response(
    application: QApplication,
    *,
    button: QMessageBox.StandardButton | None,
    dismiss: bool = False,
) -> list[str]:
    """Interact with the ACTUAL modal QMessageBox through the Qt event loop."""
    seen: list[str] = []

    def _respond() -> None:
        modal = application.activeModalWidget()
        if isinstance(modal, QMessageBox):
            seen.append(modal.windowTitle())
            if dismiss:
                modal.reject()
            elif button is not None:
                target = modal.button(button)
                assert target is not None
                target.click()
            return
        QTimer.singleShot(10, _respond)

    QTimer.singleShot(10, _respond)
    return seen


@pytest.mark.parametrize("lose_response", [False, True], ids=["filled", "lost"])
def test_operating_desktop_simulation_requires_approval_and_restores_status(
    tmp_path, lose_response
):
    calls = []

    def lose_submitted_response(instruction):
        calls.append(instruction)
        raise SimulatedResponseLost

    arguments = _parser().parse_args(["--mode", "simulation"])
    application = QApplication.instance() or QApplication([])
    service = build_application_service(
        arguments,
        state_root_override=tmp_path,
        synthetic_pilot_fake_response=lose_submitted_response
        if lose_response
        else None,
    )
    window = build_application_window(service)
    window.show()
    try:
        start = _button(window, "pmStart")
        stop = _button(window, "pmStop")
        preview = _button(window, "pmPreviewSimulation")
        authorize = _button(window, "pmAuthorizeSimulation")
        dispatch = _button(window, "pmDispatchSimulation")
        assert not dispatch.isEnabled()
        start.click()
        _wait(application, lambda: service.snapshot().latest is not None)
        running = service.snapshot()
        assert running.lifecycle is ServiceLifecycle.RUNNING
        assert running.observation.provenance is ObservationProvenance.SYNTHETIC
        assert running.research is not None
        assert running.performance is None
        assert running.latest.preview_legs
        assert running.risk.approved >= 1
        assert not running.execution_authorization.authorized
        assert service.simulation_status() == ()

        _wait(application, preview.isEnabled)
        assert not authorize.isEnabled()
        assert not dispatch.isEnabled()
        preview.click()
        _wait(application, authorize.isEnabled)
        assert not dispatch.isEnabled()
        assert service.simulation_status() == ()

        seen = _schedule_messagebox_response(
            application, button=QMessageBox.StandardButton.Yes
        )
        authorize.click()
        _wait(application, dispatch.isEnabled)
        assert seen == ["Authorize one synthetic preview"]
        assert service.snapshot().execution_authorization.authorized
        assert service.simulation_status() == ()
        dispatch.click()
        _wait(application, lambda: len(service.simulation_status()) == 1)
        if lose_response:
            _wait(application, lambda: len(calls) == 1)
            retained = service.simulation_status()[0]
            assert retained.status in {
                SimulationStatus.PENDING,
                SimulationStatus.UNKNOWN,
            }
            assert retained.recovery_state is SimulationRecoveryState.REQUIRED
            assert not retained.terminal
        else:
            _wait(
                application,
                lambda: (
                    service.simulation_status()[0].status is SimulationStatus.FILLED
                ),
            )
            retained = service.simulation_status()[0]
            assert retained.reconciliation_status is not None
            assert retained.terminal
        stop.click()
        _wait(application, service.shutdown_complete)
        assert service.snapshot().lifecycle is ServiceLifecycle.STOPPED
        assert not service.snapshot().execution_authorization.authorized
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()

    restarted = build_application_service(
        arguments,
        state_root_override=tmp_path,
        synthetic_pilot_fake_response=lose_submitted_response
        if lose_response
        else None,
    )
    reopened = build_application_window(restarted)
    reopened.show()
    try:
        original = (retained.intent_id, retained.leg_id, retained.status)
        assert [
            (entry.intent_id, entry.leg_id, entry.status)
            for entry in restarted.simulation_status()
        ] == [original]
        _button(reopened, "pmStart").click()
        _wait(application, lambda: restarted.snapshot().latest is not None)
        assert not _button(reopened, "pmDispatchSimulation").isEnabled()
        assert len(restarted.simulation_status()) == 1
        assert len(calls) == int(lose_response)
    finally:
        restarted.stop()
        _wait(application, restarted.shutdown_complete)
        reopened.close()


@pytest.mark.parametrize(
    ("requested", "mode"),
    [
        ("shadow", OperatingMode.READ_ONLY_SHADOW),
        ("supervised", OperatingMode.QUALIFIED_SUPERVISED_EXECUTION),
    ],
)
def test_unqualified_operating_modes_remain_disarmed_in_gui_and_service(
    tmp_path, requested, mode
):
    arguments = _parser().parse_args(["--mode", requested])
    application = QApplication.instance() or QApplication([])
    service = build_application_service(arguments, state_root_override=tmp_path)
    window = build_application_window(service)
    window.show()
    application.processEvents()
    try:
        assert service.snapshot().operating_mode is mode
        assert service.snapshot().qualification
        assert not _button(window, "pmStart").isEnabled()
        assert not _button(window, "pmDispatchSimulation").isEnabled()
        assert not service.start()
        with pytest.raises(RuntimeError):
            service.preview_synthetic_pilot()
        assert service.snapshot().observation is None
        assert service.simulation_status() == ()
        assert not service.state_path.is_file()
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


@pytest.mark.parametrize(
    ("scenario", "actions", "sides"),
    [
        ("buy", {"BUY"}, (PreviewSide.BUY,)),
        ("hold", {"HOLD"}, ()),
        ("resize", {"REBALANCE"}, (PreviewSide.BUY,)),
        ("rotate", {"SELL", "BUY"}, (PreviewSide.SELL, PreviewSide.BUY)),
        ("cash", {"CASH"}, (PreviewSide.SELL,)),
    ],
)
def test_admitted_synthetic_a149_actions_flow_through_pm_risk(scenario, actions, sides):
    base = build_synthetic_a149_operational_fixture()
    holdings = {
        "buy": (),
        "hold": (("SPY", base.target_quantity),),
        "resize": (("SPY", base.target_quantity - Decimal(1)),),
        "rotate": (("QQQ", Decimal(10)),),
        "cash": (("SPY", Decimal(10)),),
    }
    fixture = build_synthetic_a149_operational_fixture(
        target_symbol=None if scenario == "cash" else "SPY",
        held_positions=holdings[scenario],
    )
    result = fixture.pipeline.compose(
        fixture.observation, decision_at=fixture.session_close
    )
    shown = result.pipeline_evaluation.presentation
    assert actions <= {decision.action for decision in shown.decisions}
    plan = result.order_plan
    assert tuple(leg.side for leg in plan.legs) == sides
    assert plan.preview_only is True
    assert plan.dispatch_authorized is False
    assert plan.sell_proceeds_assumed_available == 0
    assert result.pipeline_evaluation.audit_payload["research_lineage"]


def test_operating_rebalance_requires_fresh_plan_for_buy_after_sell(tmp_path):
    fixture = build_synthetic_a149_operational_fixture(
        held_positions=(("QQQ", Decimal(10)),)
    )
    account = synthetic_account_binding()
    controller = OperationalSyntheticPilotController(
        PortfolioManagerStore(tmp_path, account.fingerprint), fixture
    )
    arguments = _parser().parse_args(["--mode", "simulation"])
    service = build_application_service(
        arguments, state_root_override=tmp_path, synthetic_pilot_controller=controller
    )
    application = QApplication.instance() or QApplication([])
    assert service.start()
    try:
        _wait(
            application,
            lambda: service.snapshot().lifecycle is ServiceLifecycle.RUNNING,
        )
        first = service.preview_synthetic_pilot()
        assert first.status is SyntheticPilotPreviewStatus.READY
        assert first.composition.order_plan.legs[0].side is PreviewSide.SELL
        approval = service.authorize_synthetic_pilot(preview_id=first.preview_id)
        sold = service.dispatch_synthetic_pilot(
            preview_id=first.preview_id, authorization_id=approval.authorization_id
        )
        assert sold.status is SimulationStatus.FILLED
        assert not service.snapshot().execution_authorization.authorized
        assert controller.fake_call_count == 1
        assert service.simulation_status()[0].side is PreviewSide.SELL

        second = service.preview_synthetic_pilot()
        assert second.status is SyntheticPilotPreviewStatus.READY
        assert second.snapshot_id != first.snapshot_id
        assert second.observation.observed_at > first.observation.observed_at
        assert second.observation.cash == first.observation.cash
        (buy,) = second.composition.order_plan.legs
        assert buy.side is PreviewSide.BUY
        assert not buy.depends_on
        approval = service.authorize_synthetic_pilot(preview_id=second.preview_id)
        bought = service.dispatch_synthetic_pilot(
            preview_id=second.preview_id, authorization_id=approval.authorization_id
        )
        assert bought.status is SimulationStatus.FILLED
        assert controller.fake_call_count == 2
        assert {item.side for item in service.simulation_status()} == {
            PreviewSide.SELL,
            PreviewSide.BUY,
        }
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)


def test_operating_research_runs_a149_without_simulation_authority(tmp_path):
    arguments = _parser().parse_args(["--mode", "research"])
    service = build_application_service(arguments, state_root_override=tmp_path)
    application = QApplication.instance() or QApplication([])
    window = build_application_window(service)
    window.show()
    try:
        _button(window, "pmStart").click()
        _wait(application, lambda: service.snapshot().latest is not None)
        snapshot = service.snapshot()
        assert snapshot.research is not None
        assert snapshot.latest.preview_legs
        assert snapshot.performance is None
        assert not snapshot.execution_authorization.authorized
        assert not _button(window, "pmDispatchSimulation").isEnabled()
        with pytest.raises(RuntimeError):
            service.preview_synthetic_pilot()
        assert service.simulation_status() == ()
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def test_synthetic_approval_expires_independently_of_fixture_time(tmp_path):
    fixture = build_synthetic_a149_operational_fixture()
    account = synthetic_account_binding()
    elapsed = 0

    def monotonic_ns():
        return elapsed

    controller = OperationalSyntheticPilotController(
        PortfolioManagerStore(tmp_path, account.fingerprint),
        fixture,
        monotonic_ns=monotonic_ns,
    )
    controller.on_start()
    try:
        preview = controller.preview(decision_at=fixture.session_close)
        authorization = controller.authorize(preview, approved_at=fixture.session_close)
        elapsed = 31_000_000_000
        result = controller.dispatch(
            preview, authorization, decision_at=fixture.session_close
        )
        assert result.reason == "SYNTHETIC_APPROVAL_EXPIRED"
        assert controller.fake_call_count == 0
        assert controller.simulation_status() == ()
    finally:
        controller.on_stop()


def test_compact_operating_window_keeps_persistent_status_and_navigation(tmp_path):
    arguments = _parser().parse_args(["--mode", "simulation"])
    application = QApplication.instance() or QApplication([])
    service = build_application_service(arguments, state_root_override=tmp_path)
    window = build_application_window(service)
    window.resize(900, 670)
    window.show()
    application.processEvents()
    try:
        authorization = window.findChild(QLabel, "pmAuthorizationStatus")
        safety = window.findChild(QLabel, "portfolioManagerSafetyBanner")
        assert authorization.isVisible() and authorization.wordWrap()
        assert safety.isVisible() and safety.wordWrap()
        assert authorization.geometry().right() <= authorization.parentWidget().width()
        assert _button(window, "pmNavAIResearch").text() == "AI"
        assert _button(window, "pmNavActivity").text() == "Ac"
        _button(window, "pmThemeToggle").click()
        assert _button(window, "pmThemeToggle").text() == "Light"
        assert _button(window, "pmStart").isVisible()
        assert _button(window, "pmStop").isVisible()
    finally:
        window.close()


def test_actual_messagebox_no_dismiss_expiry_stop_and_replace_preview(tmp_path):
    fixture = build_synthetic_a149_operational_fixture()
    account = synthetic_account_binding()
    elapsed = 0

    def monotonic_ns() -> int:
        return elapsed

    controller = OperationalSyntheticPilotController(
        PortfolioManagerStore(tmp_path, account.fingerprint),
        fixture,
        monotonic_ns=monotonic_ns,
    )
    arguments = _parser().parse_args(["--mode", "simulation"])
    service = build_application_service(
        arguments, state_root_override=tmp_path, synthetic_pilot_controller=controller
    )
    application = QApplication.instance() or QApplication([])
    window = build_application_window(service)
    window.show()
    try:
        _button(window, "pmNavActivity").click()
        _button(window, "pmStart").click()
        _wait(application, lambda: service.snapshot().latest is not None)
        preview_btn = _button(window, "pmPreviewSimulation")
        auth_btn = _button(window, "pmAuthorizeSimulation")
        dispatch_btn = _button(window, "pmDispatchSimulation")
        stop_btn = _button(window, "pmStop")

        _wait(application, preview_btn.isEnabled)
        preview_btn.click()
        _wait(application, auth_btn.isEnabled)
        assert not dispatch_btn.isEnabled()

        # 1. Clicking No on actual QMessageBox must NOT authorize.
        seen_no = _schedule_messagebox_response(
            application, button=QMessageBox.StandardButton.No
        )
        auth_btn.click()
        application.processEvents()
        assert seen_no == ["Authorize one synthetic preview"]
        assert not service.snapshot().execution_authorization.authorized
        assert not dispatch_btn.isEnabled()

        # 2. Dismissing actual QMessageBox must NOT authorize.
        seen_dismiss = _schedule_messagebox_response(
            application, button=None, dismiss=True
        )
        auth_btn.click()
        application.processEvents()
        assert seen_dismiss == ["Authorize one synthetic preview"]
        assert not service.snapshot().execution_authorization.authorized
        assert not dispatch_btn.isEnabled()

        # 3. Clicking Yes on actual QMessageBox authorizes exact preview.
        seen_yes = _schedule_messagebox_response(
            application, button=QMessageBox.StandardButton.Yes
        )
        auth_btn.click()
        _wait(application, dispatch_btn.isEnabled)
        assert seen_yes == ["Authorize one synthetic preview"]
        assert service.snapshot().execution_authorization.authorized
        assert not auth_btn.isEnabled()

        # 4. Replacing preview clears authorization; new preview does not inherit it.
        preview_btn.click()
        _wait(
            application,
            lambda: not service.snapshot().execution_authorization.authorized,
        )
        _wait(application, auth_btn.isEnabled)
        assert not dispatch_btn.isEnabled()

        # 5. Expiring preview (> 30s) disables authorize and shows Preview expired.
        elapsed = 31_000_000_000
        window._refresh()
        assert not auth_btn.isEnabled()
        assert not dispatch_btn.isEnabled()
        assert (
            window.findChild(QLabel, "pmExecutionStateBadge").text()
            == "Preview expired"
        )
        assert window.findChild(QLabel, "pmReviewPreviewCountdown").text() == "Expired"

        # 6. Fresh preview -> authorize -> Stop immediately clears authorization.
        preview_btn.click()
        _wait(application, auth_btn.isEnabled)
        _schedule_messagebox_response(
            application, button=QMessageBox.StandardButton.Yes
        )
        auth_btn.click()
        _wait(application, dispatch_btn.isEnabled)
        assert service.snapshot().execution_authorization.authorized
        stop_btn.click()
        assert not service.snapshot().execution_authorization.authorized
        assert not dispatch_btn.isEnabled()
        _wait(application, service.shutdown_complete)
        assert controller.fake_call_count == 0
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def test_execution_review_panel_and_owner_gui_improvements_at_1440x920(tmp_path):
    arguments = _parser().parse_args(["--mode", "simulation"])
    application = QApplication.instance() or QApplication([])
    service = build_application_service(arguments, state_root_override=tmp_path)
    window = build_application_window(service)
    window.resize(1440, 920)
    window.show()
    try:
        # Compact status panel height (A3 #7) and no raw hex fingerprint (A3 #11).
        status_panel = window.findChild(QFrame, "pmStatusPanel")
        assert status_panel is not None
        assert status_panel.sizeHint().height() <= 140
        account_label = window.findChild(QLabel, "portfolioManagerAccount")
        assert account_label is not None
        assert service.snapshot().account_fingerprint[:12] not in account_label.text()

        # Switch to Activity page and verify simulation card is ABOVE history/orders.
        _button(window, "pmNavActivity").click()
        _button(window, "pmStart").click()
        _wait(application, lambda: service.snapshot().latest is not None)
        application.processEvents()

        sim_card = window.findChild(QFrame, "pmSyntheticSimulationCard")
        history_table = window.findChild(QTableWidget, "portfolioManagerHistory")
        orders_empty = window.findChild(QLabel, "pmObservedOrdersEmpty")
        assert sim_card is not None and sim_card.isVisible()
        assert history_table is not None
        assert sim_card.geometry().top() < history_table.parentWidget().geometry().top()
        # Empty observed orders table shows informative empty state (A3 #10).
        assert orders_empty is not None and orders_empty.isVisible()
        assert (
            history_table.verticalScrollBarPolicy()
            is Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

        # Build preview and verify A2 review panel values & formatting (A3 #1, #2).
        _button(window, "pmPreviewSimulation").click()
        _wait(application, _button(window, "pmAuthorizeSimulation").isEnabled)
        application.processEvents()
        boundary = window.findChild(QLabel, "pmExecutionBoundaryBanner")
        assert boundary is not None and "FAKE SIMULATION ONLY" in boundary.text()
        assert (
            window.findChild(QLabel, "pmExecutionStateBadge").text() == "Preview ready"
        )
        order_text = window.findChild(QLabel, "pmReviewOrder").text()
        qty_text = window.findChild(QLabel, "pmReviewQuantity").text()
        price_text = window.findChild(QLabel, "pmReviewPrice").text()
        value_text = window.findChild(QLabel, "pmReviewOrderValue").text()
        assert order_text.startswith(("BUY ", "SELL "))
        assert "e" not in qty_text.casefold()
        assert price_text.startswith("$") and "e" not in price_text.casefold()
        assert value_text.startswith("$")
        assert (
            "remaining" in window.findChild(QLabel, "pmReviewPreviewCountdown").text()
        )

        # Verify dark theme toggle works cleanly without regressions.
        _button(window, "pmThemeToggle").click()
        application.processEvents()
        assert "QScrollBar:vertical" in window.styleSheet()
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def _send_wheel(target, delta_y: int) -> None:
    pos = QPointF(10.0, 10.0)
    event = QWheelEvent(
        pos,
        pos,
        QPoint(0, 0),
        QPoint(0, delta_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(target, event)


def test_refresh_preserves_items_column_widths_selection_and_scroll_positions(tmp_path):
    arguments = _parser().parse_args(["--mode", "simulation"])
    application = QApplication.instance() or QApplication([])
    service = build_application_service(arguments, state_root_override=tmp_path)
    window = build_application_window(service)
    window.resize(1280, 800)
    window.show()
    try:
        _button(window, "pmNavActivity").click()
        _button(window, "pmStart").click()
        _wait(application, lambda: service.snapshot().latest is not None)
        window._refresh()
        application.processEvents()

        history_table = window.findChild(QTableWidget, "portfolioManagerHistory")
        activity_scroll = window.findChild(QScrollArea, "pmPageActivity")
        assert history_table is not None and activity_scroll is not None
        assert history_table.rowCount() >= 1

        # Capture exact QTableWidgetItem identities before repeated identical refreshes.
        original_items = [
            history_table.item(0, col) for col in range(history_table.columnCount())
        ]
        assert all(item is not None for item in original_items)

        # User-resized column width and row height.
        history_table.setColumnWidth(0, 222)
        original_row_height = history_table.rowHeight(0)

        # Scroll the Activity page down if scrollable.
        if activity_scroll.verticalScrollBar().maximum() > 0:
            activity_scroll.verticalScrollBar().setValue(
                min(40, activity_scroll.verticalScrollBar().maximum())
            )
        saved_page_scroll = activity_scroll.verticalScrollBar().value()

        # Repeated identical refreshes must not rebuild items or reset layout/scroll.
        for _ in range(5):
            window._refresh()
            application.processEvents()

        for col, original in enumerate(original_items):
            assert history_table.item(0, col) is original
        assert history_table.columnWidth(0) == 222
        assert history_table.rowHeight(0) == original_row_height
        assert activity_scroll.verticalScrollBar().value() == saved_page_scroll

        # Changed rows update visible text in place and preserve selection & user width.
        from trading_bot.portfolio_manager.operational_window import _set_rows

        rows = [
            (
                f"2026-01-{day:02d} 16:00 UTC",
                f"strat-{day}",
                "Recorded",
                "1",
                "1",
                "SPY",
            )
            for day in range(1, 26)
        ]
        _set_rows(history_table, rows, empty_label=window._history_empty)
        application.processEvents()
        history_table.selectRow(3)
        history_table.verticalScrollBar().setValue(
            min(50, history_table.verticalScrollBar().maximum())
        )
        saved_table_vscroll = history_table.verticalScrollBar().value()
        item_before = history_table.item(3, 1)

        updated_rows = list(rows)
        updated_rows[3] = (
            "2026-01-04 16:00 UTC",
            "strat-4-updated",
            "Preview ready",
            "2",
            "1",
            "QQQ",
        )
        _set_rows(history_table, updated_rows, empty_label=window._history_empty)
        application.processEvents()

        assert history_table.item(3, 1) is item_before
        assert history_table.item(3, 1).text() == "strat-4-updated"
        assert history_table.item(3, 1).toolTip() == "strat-4-updated"
        assert history_table.columnWidth(0) == 222
        assert history_table.verticalScrollBar().value() == saved_table_vscroll
        assert [idx.row() for idx in history_table.selectionModel().selectedRows()] == [
            3
        ]
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def test_table_wheel_propagation_bounded_height_and_hscroll_geometry(tmp_path):
    from trading_bot.portfolio_manager.operational_window import _set_rows

    arguments = _parser().parse_args(["--mode", "simulation"])
    application = QApplication.instance() or QApplication([])
    service = build_application_service(arguments, state_root_override=tmp_path)
    window = build_application_window(service)
    window.resize(900, 640)
    window.show()
    try:
        _button(window, "pmNavActivity").click()
        _button(window, "pmStart").click()
        _wait(application, lambda: service.snapshot().latest is not None)
        application.processEvents()

        activity_scroll = window.findChild(QScrollArea, "pmPageActivity")
        history_table = window.findChild(QTableWidget, "portfolioManagerHistory")
        assert activity_scroll is not None and history_table is not None

        # 1. Short table forwards QWheelEvent to parent QScrollArea.
        assert activity_scroll.verticalScrollBar().maximum() > 0
        activity_scroll.verticalScrollBar().setValue(0)
        assert (
            history_table.verticalScrollBarPolicy()
            is Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        _send_wheel(history_table.viewport(), -120)
        application.processEvents()
        assert activity_scroll.verticalScrollBar().value() > 0

        # 2. Horizontal scrollbar on a short table must NOT clip the last row.
        wide_rows = [
            (
                "2026-01-01 16:00 UTC",
                "very-long-strategy-identifier-for-horizontal-scroll-verification-0001",
                "Preview ready",
                "12",
                "4",
                "SPY @ 2026-01-01 — diagnostic payload requiring horizontal scrollbar",
            ),
            (
                "2026-01-02 16:00 UTC",
                "very-long-strategy-identifier-for-horizontal-scroll-verification-0002",
                "Recorded",
                "10",
                "2",
                "QQQ @ 2026-01-02 — second row must remain fully unclipped above hbar",
            ),
        ]
        _set_rows(history_table, wide_rows, empty_label=window._history_empty)
        for col in range(history_table.columnCount()):
            history_table.setColumnWidth(col, 260)
        application.processEvents()
        assert history_table.horizontalScrollBar().maximum() > 0
        last_row = history_table.rowCount() - 1
        last_rect = history_table.visualRect(history_table.model().index(last_row, 0))
        assert last_rect.isValid()
        assert last_rect.bottom() < history_table.viewport().height()

        # 3. Long history table has bounded height, internal vscroll, and boundary
        # wheel propagation to parent QScrollArea.
        long_rows = [
            (
                f"2026-02-{idx:02d} 16:00 UTC",
                f"strategy-{idx}",
                "Recorded",
                "1",
                "1",
                "SPY",
            )
            for idx in range(1, 41)
        ]
        _set_rows(history_table, long_rows, empty_label=window._history_empty)
        application.processEvents()
        assert history_table.height() <= history_table._max_height
        assert (
            history_table.verticalScrollBarPolicy()
            is Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        assert history_table.verticalScrollBar().maximum() > 0

        # At top of table, downward wheel scrolls table internally first.
        activity_scroll.verticalScrollBar().setValue(0)
        history_table.verticalScrollBar().setValue(0)
        _send_wheel(history_table.viewport(), -120)
        application.processEvents()
        assert history_table.verticalScrollBar().value() > 0
        assert activity_scroll.verticalScrollBar().value() == 0

        # At bottom boundary of scrollable table, downward wheel stays contained
        # inside the table instead of jerking the outer page.
        history_table.verticalScrollBar().setValue(
            history_table.verticalScrollBar().maximum()
        )
        _send_wheel(history_table.viewport(), -120)
        application.processEvents()
        assert activity_scroll.verticalScrollBar().value() == 0

        # At top boundary of scrollable table, upward wheel also stays contained.
        activity_scroll.verticalScrollBar().setValue(20)
        before_up = activity_scroll.verticalScrollBar().value()
        history_table.verticalScrollBar().setValue(0)
        _send_wheel(history_table.viewport(), 120)
        application.processEvents()
        assert activity_scroll.verticalScrollBar().value() == before_up
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def test_completed_execution_survives_refresh_ttl_and_resets_on_fresh_preview(
    tmp_path,
):
    fixture = build_synthetic_a149_operational_fixture(
        held_positions=(("QQQ", Decimal(10)),)
    )
    account = synthetic_account_binding()
    elapsed = 0

    def monotonic_ns() -> int:
        return elapsed

    controller = OperationalSyntheticPilotController(
        PortfolioManagerStore(tmp_path, account.fingerprint),
        fixture,
        monotonic_ns=monotonic_ns,
    )
    arguments = _parser().parse_args(["--mode", "simulation"])
    service = build_application_service(
        arguments, state_root_override=tmp_path, synthetic_pilot_controller=controller
    )
    application = QApplication.instance() or QApplication([])
    window = build_application_window(service)
    window.show()
    try:
        _button(window, "pmNavActivity").click()
        _button(window, "pmStart").click()
        _wait(application, lambda: service.snapshot().latest is not None)

        preview_btn = _button(window, "pmPreviewSimulation")
        auth_btn = _button(window, "pmAuthorizeSimulation")
        dispatch_btn = _button(window, "pmDispatchSimulation")
        badge = window.findChild(QLabel, "pmExecutionStateBadge")
        action_msg = window.findChild(QLabel, "pmSimulationActionMessage")
        preview_cd = window.findChild(QLabel, "pmReviewPreviewCountdown")
        auth_state = window.findChild(QLabel, "pmReviewAuthState")
        auth_cd = window.findChild(QLabel, "pmReviewAuthCountdown")
        assert all(
            w is not None for w in (badge, action_msg, preview_cd, auth_state, auth_cd)
        )

        # Preview -> Authorize -> Dispatch (FILLED).
        _wait(application, preview_btn.isEnabled)
        preview_btn.click()
        _wait(application, auth_btn.isEnabled)
        application.processEvents()

        # Check badge width stability: message x-coordinate does not jump on countdown.
        msg_x_before = action_msg.geometry().x()
        elapsed = 21_000_000_000
        window._refresh()
        application.processEvents()
        assert action_msg.geometry().x() == msg_x_before

        _schedule_messagebox_response(
            application, button=QMessageBox.StandardButton.Yes
        )
        auth_btn.click()
        _wait(application, dispatch_btn.isEnabled)
        dispatch_btn.click()
        _wait(application, lambda: len(window._simulation_records) == 1)
        _wait(application, lambda: not window._passive_busy and not window._busy)
        application.processEvents()

        # 1. Terminal message survives async simulation-status refresh.
        assert "Simulation FILLED" in action_msg.text()
        assert "Simulation-Status in progress" not in action_msg.text()
        assert badge.text() == "Completed"
        assert auth_state.text() == "Consumed / Executed"
        assert preview_cd.text() == "Consumed"
        assert auth_cd.text() == "Consumed"
        assert not auth_btn.isEnabled()
        assert not dispatch_btn.isEnabled()

        # Explicit re-trigger of passive history refresh must not clobber message.
        window._load_simulation_status_async()
        _wait(application, lambda: not window._passive_busy)
        application.processEvents()
        assert "Simulation FILLED" in action_msg.text()
        assert "Simulation-Status in progress" not in action_msg.text()

        # 2. Advancing past 30s TTL must NOT regress Completed to Preview expired.
        elapsed = 90_000_000_000
        for _ in range(3):
            window._refresh()
            application.processEvents()
        assert badge.text() == "Completed"
        assert "Simulation FILLED" in action_msg.text()
        assert "Preview expired" not in action_msg.text()
        assert preview_cd.text() == "Consumed"
        assert auth_cd.text() == "Consumed"
        assert auth_state.text() == "Consumed / Executed"
        assert not auth_btn.isEnabled()
        assert not dispatch_btn.isEnabled()
        assert (
            "ONE SYNTHETIC PREVIEW AUTHORIZED"
            not in window.findChild(QLabel, "pmAuthorizationStatus").text()
        )
        assert (
            "authorized no"
            in window.findChild(QLabel, "pmExecutionAuthorization").text()
        )

        # 3. Building a fresh preview cleanly resets review presentation.
        preview_btn.click()
        _wait(application, auth_btn.isEnabled)
        application.processEvents()
        assert badge.text() == "Preview ready"
        assert "remaining" in preview_cd.text()
        assert auth_state.text() == "Not authorized"
        assert auth_cd.text() == "—"
        assert "Fresh preview READY" in action_msg.text()
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def test_recovery_required_execution_survives_ttl_expiry(tmp_path):
    fixture = build_synthetic_a149_operational_fixture()
    account = synthetic_account_binding()
    elapsed = 0

    def monotonic_ns() -> int:
        return elapsed

    def lose_response(_instruction):
        raise SimulatedResponseLost

    controller = OperationalSyntheticPilotController(
        PortfolioManagerStore(tmp_path, account.fingerprint),
        fixture,
        fake_response=lose_response,
        monotonic_ns=monotonic_ns,
    )
    arguments = _parser().parse_args(["--mode", "simulation"])
    service = build_application_service(
        arguments, state_root_override=tmp_path, synthetic_pilot_controller=controller
    )
    application = QApplication.instance() or QApplication([])
    window = build_application_window(service)
    window.show()
    try:
        _button(window, "pmNavActivity").click()
        _button(window, "pmStart").click()
        _wait(application, lambda: service.snapshot().latest is not None)
        _wait(application, _button(window, "pmPreviewSimulation").isEnabled)
        _button(window, "pmPreviewSimulation").click()
        _wait(application, _button(window, "pmAuthorizeSimulation").isEnabled)
        _schedule_messagebox_response(
            application, button=QMessageBox.StandardButton.Yes
        )
        _button(window, "pmAuthorizeSimulation").click()
        _wait(application, _button(window, "pmDispatchSimulation").isEnabled)
        _button(window, "pmDispatchSimulation").click()
        _wait(application, lambda: len(window._simulation_records) == 1)
        _wait(application, lambda: not window._passive_busy and not window._busy)

        elapsed = 90_000_000_000
        window._refresh()
        application.processEvents()

        assert (
            window.findChild(QLabel, "pmExecutionStateBadge").text()
            == "Recovery required"
        )
        assert (
            window.findChild(QLabel, "pmReviewAuthState").text()
            == "Consumed / Recovery required"
        )
        assert window.findChild(QLabel, "pmReviewPreviewCountdown").text() == "Consumed"
        assert not _button(window, "pmAuthorizeSimulation").isEnabled()
        assert not _button(window, "pmDispatchSimulation").isEnabled()
        assert (
            "ONE SYNTHETIC PREVIEW AUTHORIZED"
            not in window.findChild(QLabel, "pmAuthorizationStatus").text()
        )
        assert (
            "authorized no"
            in window.findChild(QLabel, "pmExecutionAuthorization").text()
        )
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def test_responsive_resizing_and_theme_switching_across_all_pages(tmp_path):
    arguments = _parser().parse_args(["--mode", "simulation"])
    application = QApplication.instance() or QApplication([])
    service = build_application_service(arguments, state_root_override=tmp_path)
    window = build_application_window(service)
    window.show()
    try:
        _button(window, "pmStart").click()
        _wait(application, lambda: service.snapshot().latest is not None)

        nav_names = (
            "pmNavOverview",
            "pmNavHoldings",
            "pmNavAIResearch",
            "pmNavActivity",
            "pmNavRiskSafety",
            "pmNavSettings",
            "pmNavDiagnostics",
        )
        for width, height in ((900, 640), (1280, 800), (1440, 920), (1920, 1080)):
            window.resize(width, height)
            application.processEvents()
            for control_name in ("pmStart", "pmStop", "pmRefresh"):
                control = _button(window, control_name)
                assert control.isVisible()
                assert control.width() > 0 and control.height() > 0
                assert control.geometry().right() <= control.parentWidget().width()
            for nav_name in nav_names:
                nav = _button(window, nav_name)
                nav.click()
                application.processEvents()
                assert nav.isVisible() and nav.width() > 0 and nav.height() > 0
            # Verify simulation action buttons remain accessible on Activity page.
            _button(window, "pmNavActivity").click()
            application.processEvents()
            for action_name in (
                "pmPreviewSimulation",
                "pmAuthorizeSimulation",
                "pmDispatchSimulation",
                "portfolioManagerSimulationExportButton",
            ):
                action = _button(window, action_name)
                assert action.isVisible()
                assert action.width() > 0 and action.height() > 0
                assert action.geometry().right() <= action.parentWidget().width()

        # Verify theme switching updates coherent scrollbar & focus styles.
        for _ in range(2):
            _button(window, "pmThemeToggle").click()
            application.processEvents()
            stylesheet = window.styleSheet()
            assert "QScrollBar::add-page:vertical" in stylesheet
            assert "QScrollBar::sub-page:vertical" in stylesheet
            assert "QAbstractScrollArea::corner" in stylesheet
            assert "QTableWidget:focus" in stylesheet
            assert "QFrame#pmSyntheticSimulationCard" in stylesheet
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def test_authorization_consistency_across_deadline_pages_stop_and_replacement(
    tmp_path,
):
    fixture = build_synthetic_a149_operational_fixture()
    account = synthetic_account_binding()
    elapsed = 0

    def monotonic_ns() -> int:
        return elapsed

    controller = OperationalSyntheticPilotController(
        PortfolioManagerStore(tmp_path, account.fingerprint),
        fixture,
        monotonic_ns=monotonic_ns,
    )
    arguments = _parser().parse_args(["--mode", "simulation"])
    service = build_application_service(
        arguments, state_root_override=tmp_path, synthetic_pilot_controller=controller
    )
    application = QApplication.instance() or QApplication([])
    window = build_application_window(service)
    window.show()
    try:
        _button(window, "pmNavActivity").click()
        _button(window, "pmStart").click()
        _wait(application, lambda: service.snapshot().latest is not None)

        preview_btn = _button(window, "pmPreviewSimulation")
        auth_btn = _button(window, "pmAuthorizeSimulation")
        dispatch_btn = _button(window, "pmDispatchSimulation")
        global_auth = window.findChild(QLabel, "pmAuthorizationStatus")
        risk_auth = window.findChild(QLabel, "pmExecutionAuthorization")
        badge = window.findChild(QLabel, "pmExecutionStateBadge")
        auth_state = window.findChild(QLabel, "pmReviewAuthState")
        auth_cd = window.findChild(QLabel, "pmReviewAuthCountdown")
        preview_cd = window.findChild(QLabel, "pmReviewPreviewCountdown")
        assert all(
            w is not None
            for w in (global_auth, risk_auth, badge, auth_state, auth_cd, preview_cd)
        )

        # Build preview at t=0 and authorize at t=5s.
        _wait(application, preview_btn.isEnabled)
        preview_btn.click()
        _wait(application, auth_btn.isEnabled)
        elapsed = 5_000_000_000
        _schedule_messagebox_response(
            application, button=QMessageBox.StandardButton.Yes
        )
        auth_btn.click()
        _wait(application, dispatch_btn.isEnabled)
        application.processEvents()

        # 1. Just before the 30s preview deadline (t=29.999999999s): still valid.
        elapsed = 29_999_999_999
        window._refresh()
        application.processEvents()
        snap_before = service.snapshot()
        assert snap_before.synthetic_pilot_state.effective_authorized is True
        assert snap_before.execution_authorization.authorized is True
        assert "ONE SYNTHETIC PREVIEW AUTHORIZED" in global_auth.text()
        assert "authorized yes" in risk_auth.text()
        assert badge.text() == "Authorized"
        assert auth_state.text() == "Authorized (fake simulation only)"
        assert dispatch_btn.isEnabled()

        # Record DB bytes before expiry ticks to verify zero DB writes on timer refresh.
        db_bytes_before = (
            service.state_path.read_bytes() if service.state_path.is_file() else None
        )

        # 2. At the exact 30s deadline (t=30_000_000_000ns): automatically expired
        # across global status, Activity, and Risk & Safety without user action.
        elapsed = 30_000_000_000
        window._refresh()
        application.processEvents()
        snap_at_deadline = service.snapshot()
        assert snap_at_deadline.synthetic_pilot_state.preview_expired is True
        assert snap_at_deadline.synthetic_pilot_state.effective_authorized is False
        assert snap_at_deadline.execution_authorization.authorized is False
        assert "ONE SYNTHETIC PREVIEW AUTHORIZED" not in global_auth.text()
        assert "AUTHORIZATION EXPIRED — DISARMED" in global_auth.text()
        assert "authorized no" in risk_auth.text()
        assert "authorized yes" not in risk_auth.text()
        assert badge.text() == "Preview expired"
        assert auth_state.text() == "Expired"
        assert preview_cd.text() == "Expired"
        assert auth_cd.text() == "Expired"
        assert not auth_btn.isEnabled()
        assert not dispatch_btn.isEnabled()

        # Timer refresh across expiration performed no database writes.
        db_bytes_after = (
            service.state_path.read_bytes() if service.state_path.is_file() else None
        )
        assert db_bytes_after == db_bytes_before

        # 3. Direct dispatch at/after expiration is authoritatively rejected.
        preview_obj = snap_at_deadline.synthetic_pilot_preview
        auth_obj = snap_at_deadline.synthetic_pilot_authorization
        assert preview_obj is not None and auth_obj is not None
        rejected = service.dispatch_synthetic_pilot(
            preview_id=preview_obj.preview_id,
            authorization_id=auth_obj.authorization_id,
        )
        assert rejected.status is None
        assert rejected.reason == "SYNTHETIC_APPROVAL_EXPIRED"
        assert controller.fake_call_count == 0
        assert service.simulation_status() == ()

        # 4. Replacement preview resets expired state cleanly across all pages.
        elapsed = 35_000_000_000
        preview_btn.click()
        _wait(application, auth_btn.isEnabled)
        application.processEvents()
        snap_replaced = service.snapshot()
        assert snap_replaced.synthetic_pilot_state.preview_ready is True
        assert snap_replaced.synthetic_pilot_state.effective_authorized is False
        assert "SIMULATION READY — DISARMED" in global_auth.text()
        assert "authorized no" in risk_auth.text()
        assert badge.text() == "Preview ready"
        assert auth_state.text() == "Not authorized"
        assert not dispatch_btn.isEnabled()

        # 5. Authorize again, then Stop: global, Risk & Safety, and Activity all disarm.
        _schedule_messagebox_response(
            application, button=QMessageBox.StandardButton.Yes
        )
        auth_btn.click()
        _wait(application, dispatch_btn.isEnabled)
        assert "ONE SYNTHETIC PREVIEW AUTHORIZED" in global_auth.text()
        _button(window, "pmStop").click()
        _wait(application, service.shutdown_complete)
        window._refresh()
        application.processEvents()
        assert not service.snapshot().execution_authorization.authorized
        assert "ONE SYNTHETIC PREVIEW AUTHORIZED" not in global_auth.text()
        assert "authorized no" in risk_auth.text()
        assert badge.text() == "Stopped"
        assert not dispatch_btn.isEnabled()
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def test_gui_readability_table_wrapping_empty_portfolio_and_diagnostic_codes(
    tmp_path,
):
    from trading_bot.portfolio_manager.operational_window import (
        _format_reason_code,
        _set_rows,
    )

    arguments = _parser().parse_args(["--mode", "simulation"])
    application = QApplication.instance() or QApplication([])
    service = build_application_service(arguments, state_root_override=tmp_path)
    window = build_application_window(service)
    window.resize(1280, 800)
    window.show()
    application.processEvents()
    try:
        # 1. Stopped state before first observation: holdings unavailable.
        holdings_empty = window.findChild(QLabel, "pmHoldingsEmpty")
        assert holdings_empty is not None
        assert "unavailable" in holdings_empty.text().casefold()
        assert "Start monitoring" in holdings_empty.text()

        # 2. Running with observed empty portfolio (100% cash, positions_complete=True):
        # distinguishes observed empty portfolio and does NOT say "Start monitoring".
        _button(window, "pmStart").click()
        _wait(application, lambda: service.snapshot().latest is not None)
        window._refresh()
        application.processEvents()
        assert "Observed empty portfolio" in holdings_empty.text()
        assert "Start monitoring" not in holdings_empty.text()
        assert "Start monitoring" not in window._recommendations_empty.text()
        assert "Start monitoring" not in window._history_empty.text()

        # 3. Long explanatory text in the last column wraps instead of blowing out
        # column width, while keeping full-text tooltips and manual resize preservation.
        _button(window, "pmNavAIResearch").click()
        application.processEvents()
        rec_table = window.findChild(QTableWidget, "portfolioManagerRecommendations")
        assert rec_table is not None
        long_rationale = (
            "Detailed synthetic research rationale explaining multi-horizon trend "
            "filtering, risk policy constraints, and diagnostic provenance "
            "across the full defensive rotation universe without truncating "
            "operator context — " * 4
        )
        _set_rows(
            rec_table,
            [
                (
                    "SPY",
                    "synthetic research",
                    "BUY",
                    "208",
                    "PREVIEW_ONLY",
                    "available",
                    long_rationale,
                )
            ],
            empty_label=window._recommendations_empty,
        )
        application.processEvents()
        last_col = rec_table.columnCount() - 1
        assert rec_table.columnWidth(last_col) <= 600
        assert rec_table.item(0, last_col).toolTip() == long_rationale
        assert rec_table.rowHeight(0) > 36

        # Manual column resize is preserved on subsequent updates.
        rec_table.setColumnWidth(last_col, 410)
        application.processEvents()
        _set_rows(
            rec_table,
            [
                (
                    "SPY",
                    "synthetic research",
                    "BUY",
                    "208",
                    "PREVIEW_ONLY",
                    "available",
                    long_rationale + " (updated)",
                )
            ],
            empty_label=window._recommendations_empty,
        )
        application.processEvents()
        assert rec_table.columnWidth(last_col) == 410

        # 4. Readable diagnostic descriptions preserve original reason codes.
        formatted = _format_reason_code("SYNTHETIC_RESTART_REOBSERVATION_REQUIRED")
        assert "SYNTHETIC_RESTART_REOBSERVATION_REQUIRED" in formatted
        assert "Fresh account observation required after restart" in formatted
        generic = _format_reason_code("CUSTOM_OPERATOR_HOLD")
        assert "CUSTOM_OPERATOR_HOLD" in generic
        assert "Custom operator hold" in generic

        # Risk & Safety qualification table displays readable reasons with codes intact.
        _button(window, "pmNavRiskSafety").click()
        application.processEvents()
        qual_table = window.findChild(QTableWidget, "pmQualificationTable")
        assert qual_table is not None and qual_table.rowCount() >= 4
        supervised_text = qual_table.item(3, 2).text()
        assert "OPERATOR_AUTHORITY_NOT_QUALIFIED" in supervised_text
        assert "Operator authority is not qualified" in supervised_text
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def test_shadow_mode_operating_composition_and_authorization_gates():
    stages = brokerage_qualification_path()
    expected_default_shadow_blockers = tuple(step.blocker for step in stages[:-1])

    # 1. Default composition keeps READ_ONLY_SHADOW GATED with original blockers.
    default_entries = {
        entry.mode: entry
        for entry in operating_composition(
            OperatingMode.READ_ONLY_SHADOW,
            synthetic_pilot_available=False,
        )
    }
    default_shadow = default_entries[OperatingMode.READ_ONLY_SHADOW]
    assert default_shadow.status is CompositionStatus.GATED
    assert default_shadow.reasons == expected_default_shadow_blockers
    assert default_shadow.summary == "No real-account observation source is connected."

    default_auth = execution_authorization_display(
        mode=OperatingMode.READ_ONLY_SHADOW,
        synthetic_pilot_available=False,
        synthetic_pilot_authorized=False,
    )
    assert default_auth.authorized is False
    assert default_auth.status == "DISARMED"

    # 2. Partial admission (only one flag True) stays GATED with explicit gate reason.
    only_obs = {
        entry.mode: entry
        for entry in operating_composition(
            OperatingMode.READ_ONLY_SHADOW,
            synthetic_pilot_available=False,
            shadow_observation_attested=True,
            shadow_market_inputs_admitted=False,
        )
    }
    assert only_obs[OperatingMode.READ_ONLY_SHADOW].status is CompositionStatus.GATED
    assert only_obs[OperatingMode.READ_ONLY_SHADOW].reasons == (
        "SHADOW_MARKET_INPUTS_NOT_ADMITTED",
    )

    only_market = {
        entry.mode: entry
        for entry in operating_composition(
            OperatingMode.READ_ONLY_SHADOW,
            synthetic_pilot_available=False,
            shadow_observation_attested=False,
            shadow_market_inputs_admitted=True,
        )
    }
    assert only_market[OperatingMode.READ_ONLY_SHADOW].status is CompositionStatus.GATED
    assert only_market[OperatingMode.READ_ONLY_SHADOW].reasons == (
        "SHADOW_ACCOUNT_OBSERVATION_NOT_ATTESTED",
    )

    # 3. Full shadow admission activates/exposes READ_ONLY_SHADOW while staying disarmed
    # and leaving QUALIFIED_SUPERVISED_EXECUTION permanently GATED.
    active_shadow_entries = {
        entry.mode: entry
        for entry in operating_composition(
            OperatingMode.READ_ONLY_SHADOW,
            synthetic_pilot_available=False,
            shadow_observation_attested=True,
            shadow_market_inputs_admitted=True,
        )
    }
    active_shadow = active_shadow_entries[OperatingMode.READ_ONLY_SHADOW]
    assert active_shadow.status is CompositionStatus.ACTIVE
    assert active_shadow.reasons == ()
    assert (
        active_shadow.summary
        == "Attested read-only shadow preview with admitted dual-basis market inputs; "
        "disarmed."
    )
    assert (
        active_shadow_entries[OperatingMode.QUALIFIED_SUPERVISED_EXECUTION].status
        is CompositionStatus.GATED
    )

    available_shadow_entries = {
        entry.mode: entry
        for entry in operating_composition(
            OperatingMode.RESEARCH,
            synthetic_pilot_available=False,
            shadow_observation_attested=True,
            shadow_market_inputs_admitted=True,
        )
    }
    assert (
        available_shadow_entries[OperatingMode.READ_ONLY_SHADOW].status
        is CompositionStatus.AVAILABLE
    )
    assert available_shadow_entries[OperatingMode.READ_ONLY_SHADOW].reasons == ()

    shadow_auth = execution_authorization_display(
        mode=OperatingMode.READ_ONLY_SHADOW,
        synthetic_pilot_available=False,
        synthetic_pilot_authorized=False,
        shadow_ready=True,
    )
    assert shadow_auth.authorized is False
    assert shadow_auth.status == "READ-ONLY SHADOW — DISARMED"
    assert (
        shadow_auth.reason
        == "Read-only shadow preview is active; live and paper order dispatch remain "
        "permanently disabled."
    )

    supervised_auth = execution_authorization_display(
        mode=OperatingMode.QUALIFIED_SUPERVISED_EXECUTION,
        synthetic_pilot_available=False,
        synthetic_pilot_authorized=False,
        shadow_ready=True,
    )
    assert supervised_auth.authorized is False
    assert supervised_auth.status == "DISARMED"

    # 4. Non-bool flags fail closed with TypeError.
    with pytest.raises(TypeError):
        operating_composition(
            OperatingMode.READ_ONLY_SHADOW,
            synthetic_pilot_available=False,
            shadow_observation_attested=1,  # type: ignore[arg-type]
        )
    with pytest.raises(TypeError):
        operating_composition(
            OperatingMode.READ_ONLY_SHADOW,
            synthetic_pilot_available=False,
            shadow_market_inputs_admitted="yes",  # type: ignore[arg-type]
        )
    with pytest.raises(TypeError):
        execution_authorization_display(
            mode=OperatingMode.READ_ONLY_SHADOW,
            synthetic_pilot_available=False,
            synthetic_pilot_authorized=False,
            shadow_ready=1,  # type: ignore[arg-type]
        )


def test_shadow_mode_service_start_gating_and_supervised_fail_closed(tmp_path):
    fixture = build_synthetic_a149_operational_fixture()
    binding = synthetic_account_binding()

    class _FixtureObservationSource:
        def observe(self):
            return fixture.observation

    def _build_service(
        subpath: str,
        *,
        mode: OperatingMode,
        attested: bool,
        admitted: bool,
        controller=None,
    ) -> PortfolioManagerApplicationService:
        root = tmp_path / subpath
        return PortfolioManagerApplicationService(
            account_binding=binding,
            state_root=root,
            observation_source=_FixtureObservationSource(),
            pipeline=fixture.pipeline,
            state_store=PortfolioManagerStore(root, binding.fingerprint),
            clock=lambda: fixture.session_close + timedelta(seconds=1),
            operating_mode=mode,
            synthetic_pilot_controller=controller,
            shadow_observation_attested=attested,
            shadow_market_inputs_admitted=admitted,
        )

    application = QApplication.instance() or QApplication([])

    # Partial shadow gates fail closed with exact diagnostic codes.
    no_attest = _build_service(
        "no_attest",
        mode=OperatingMode.READ_ONLY_SHADOW,
        attested=False,
        admitted=True,
    )
    assert no_attest.start() is False
    assert (
        no_attest.snapshot().diagnostic
        == "READ_ONLY_BROKERAGE_OBSERVATION_NOT_QUALIFIED"
    )

    no_market = _build_service(
        "no_market",
        mode=OperatingMode.READ_ONLY_SHADOW,
        attested=True,
        admitted=False,
    )
    assert no_market.start() is False
    assert no_market.snapshot().diagnostic == "SHADOW_MARKET_INPUTS_NOT_ADMITTED"

    # Injecting a synthetic pilot controller is forbidden in READ_ONLY_SHADOW.
    pilot_root = tmp_path / "pilot_forbidden"
    controller = OperationalSyntheticPilotController(
        PortfolioManagerStore(pilot_root, binding.fingerprint),
        fixture,
    )
    with_pilot = _build_service(
        "pilot_forbidden",
        mode=OperatingMode.READ_ONLY_SHADOW,
        attested=True,
        admitted=True,
        controller=controller,
    )
    assert with_pilot.start() is False
    assert (
        with_pilot.snapshot().diagnostic == "SYNTHETIC_PILOT_FORBIDDEN_IN_SHADOW_MODE"
    )
    assert with_pilot.snapshot().execution_authorization.authorized is False

    # QUALIFIED_SUPERVISED_EXECUTION stays permanently GATED and refuses start().
    supervised = _build_service(
        "supervised",
        mode=OperatingMode.QUALIFIED_SUPERVISED_EXECUTION,
        attested=True,
        admitted=True,
    )
    supervised_qual = {
        entry.mode: entry for entry in supervised.snapshot().qualification
    }
    assert (
        supervised_qual[OperatingMode.QUALIFIED_SUPERVISED_EXECUTION].status
        is CompositionStatus.GATED
    )
    assert supervised.snapshot().execution_authorization.authorized is False
    assert supervised.start() is False
    assert (
        supervised.snapshot().diagnostic == "BROKERAGE_EXECUTION_QUALIFICATION_MISSING"
    )

    # Full shadow admission without synthetic pilot starts and stays disarmed.
    shadow = _build_service(
        "shadow_active",
        mode=OperatingMode.READ_ONLY_SHADOW,
        attested=True,
        admitted=True,
    )
    try:
        before = shadow.snapshot()
        shadow_qual = {entry.mode: entry for entry in before.qualification}
        assert (
            shadow_qual[OperatingMode.READ_ONLY_SHADOW].status
            is CompositionStatus.ACTIVE
        )
        assert before.execution_authorization.authorized is False
        assert before.execution_authorization.status == "READ-ONLY SHADOW — DISARMED"
        assert shadow.start() is True
        _wait(application, lambda: shadow.snapshot().latest is not None)
        running = shadow.snapshot()
        assert running.lifecycle is ServiceLifecycle.RUNNING
        assert running.execution_authorization.authorized is False
        assert running.execution_authorization.status == "READ-ONLY SHADOW — DISARMED"
        with pytest.raises(RuntimeError):
            shadow.preview_synthetic_pilot()
    finally:
        shadow.stop()
        _wait(application, shadow.shutdown_complete)


def test_cli_theme_argument_and_operational_window_initial_theme(tmp_path):
    default_args = _parser().parse_args(["--mode", "research"])
    assert default_args.theme == "light"
    assert default_args.demo == "pm1"

    dark_args = _parser().parse_args(["--mode", "research", "--theme", "dark"])
    assert dark_args.theme == "dark"

    application = QApplication.instance() or QApplication([])
    service = build_application_service(
        dark_args, state_root_override=tmp_path / "theme"
    )

    light_window = build_application_window(service)
    dark_window = build_application_window(service, theme=dark_args.theme)
    try:
        assert light_window._theme == "light"
        assert "#F4F7F8" in light_window.styleSheet()
        assert "dark theme" in _button(light_window, "pmThemeToggle").text().casefold()

        assert dark_window._theme == "dark"
        assert "#111820" in dark_window.styleSheet()
        assert "light theme" in _button(dark_window, "pmThemeToggle").text().casefold()

        with pytest.raises(ValueError, match="theme must be 'light' or 'dark'"):
            build_application_window(service, theme="neon")
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        light_window.close()
        dark_window.close()


def _create_shadow_market_inputs_dir(
    out_dir: Path,
    *,
    valuation_session: date,
    as_of_utc: datetime,
    universe: tuple[str, ...] | None = None,
) -> None:
    """Write a complete offline dual-basis packet using local fake transport."""
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=valuation_session,
        as_of_utc=as_of_utc,
    )
    ny_tz = ZoneInfo("America/New_York")
    slopes = {
        "SPY": Decimal("0.80"),
        "QQQ": Decimal("0.60"),
        "IWM": Decimal("0.45"),
        "EFA": Decimal("0.20"),
        "EEM": Decimal("0.10"),
        "TLT": Decimal("-0.05"),
        "GLD": Decimal("-0.10"),
        "PDBC": Decimal("-0.15"),
    }

    class _FakeBarsTransport:
        def __init__(self) -> None:
            self._call_num = 0

        def execute(
            self,
            request,
            *,
            api_key_id: str,
            api_secret_key: str,
        ) -> AlpacaHttpResponse:
            assert api_key_id and api_secret_key
            self._call_num += 1
            qs = parse_qs(urlsplit(request.target).query)
            symbol = qs["symbols"][0]
            adjustment = qs["adjustment"][0]
            sessions = (
                scope.expected_signal_sessions
                if adjustment == "all"
                else scope.expected_execution_sessions
            )
            slope = slopes.get(symbol, Decimal("0.25"))
            bars = []
            for idx, session in enumerate(sessions):
                ts_utc = datetime(
                    session.year, session.month, session.day, 0, 0, tzinfo=ny_tz
                ).astimezone(UTC)
                if adjustment == "all":
                    close_p = (Decimal("100.00") + Decimal(idx) * slope).quantize(
                        Decimal("0.01")
                    )
                else:
                    close_p = Decimal("100.00")
                bars.append(
                    {
                        "t": ts_utc.isoformat().replace("+00:00", "Z"),
                        "o": float(close_p),
                        "h": float(close_p + Decimal("0.50")),
                        "l": float(close_p - Decimal("0.50")),
                        "c": float(close_p),
                        "v": 1_000_000 + idx,
                    }
                )
            body = json.dumps(
                {
                    "bars": {symbol: bars},
                    "next_page_token": None,
                    "currency": "USD",
                },
                separators=(",", ":"),
            ).encode("utf-8")
            return AlpacaHttpResponse(
                status=200,
                headers=(("Content-Type", "application/json; charset=utf-8"),),
                body=body,
                body_sha256=hashlib.sha256(body).hexdigest(),
                body_byte_length=len(body),
                request_id=f"shadow-test-{adjustment}-{symbol}-{self._call_num}",
                media_type="application/json",
            )

    omi.acquire_operational_dual_basis_market_inputs(
        output_dir=out_dir,
        valuation_session=valuation_session,
        as_of_utc=as_of_utc,
        owner_consent=True,
        agreement_acknowledged=True,
        universe=universe,
        secrets_factory=lambda: ScopedAlpacaSecrets(
            "PKTESTSHADOWKEY00001", "SECRETTESTSHADOWKEY00000000000000001"
        ),
        transport_factory=_FakeBarsTransport,
    )


def _create_shadow_observation_json(
    path: Path,
    *,
    raw_account: str,
    observed_at: datetime,
) -> ShadowObservationAttestation:
    """Write a Q6-shaped read-only shadow observation JSON for synthetic tests."""
    fingerprint = hashlib.sha256(raw_account.encode("utf-8")).hexdigest()
    payload = {
        "schema": "arch152-pm-shadow-account-scope-observation/v1",
        "account_fingerprint": fingerprint,
        "account_payload": {
            "data": {
                "accounts": [
                    {"account_number": raw_account, "agentic_allowed": True},
                ]
            }
        },
        "portfolio_payload": {
            "data": {
                "total_value": "10000.00",
                "cash": "10000.00",
                "equity_value": "0.00",
                "currency": "USD",
                "buying_power": {
                    "buying_power": "10000.00",
                    "unleveraged_buying_power": "10000.00",
                    "display_currency": "USD",
                },
            }
        },
        "position_pages": [{"data": {"positions": []}}],
        "order_pages": [{"data": {"orders": []}}],
        "observed_at": observed_at.isoformat(),
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return ShadowObservationAttestation(
        account_fingerprint=fingerprint,
        schema_baseline_attempt_id="41396c3bfff9422ab9a31de38172396e",
        account_scope_attempt_id="14caf747bc4c4c94a6c6122b3bf19fc6",
        account_scope_evidence_sha256=(
            "ffc42e6cebf9b6063e59f4d2bc805f90b2fc6e7e6be829de2e9dfbf98971bb1d"
        ),
        account_scope_receipt_sha256=(
            "57900e82953253e9f871aa4d76f437892947a1dbc0e5e20a0ba40aa595f5aaa5"
        ),
    )


@pytest.mark.parametrize("strategy", ["a149", "balanced_top3"])
def test_shadow_mode_end_to_end_cli_flags_and_desktop_window(
    tmp_path, monkeypatch, strategy
):
    valuation_session = date(2026, 12, 7)
    as_of_utc = datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    packet_dir = tmp_path / f"packet_{strategy}"
    _create_shadow_market_inputs_dir(
        packet_dir,
        valuation_session=valuation_session,
        as_of_utc=as_of_utc,
    )
    obs_json = tmp_path / f"shadow_obs_{strategy}.json"
    attestation = _create_shadow_observation_json(
        obs_json,
        raw_account="SYNTHETIC-SHADOW-ACCOUNT-0001",
        observed_at=as_of_utc - timedelta(seconds=30),
    )
    monkeypatch.setattr(
        shadow_preview,
        "q6_accepted_account_scope_attestation",
        lambda: attestation,
    )

    arguments = _parser().parse_args(
        [
            "--mode",
            "shadow",
            "--market-inputs-dir",
            str(packet_dir),
            "--shadow-observation-json",
            str(obs_json),
            "--shadow-strategy",
            strategy,
            "--theme",
            "dark",
        ]
    )
    assert arguments.market_inputs_dir == packet_dir
    assert arguments.shadow_observation_json == obs_json
    assert arguments.shadow_strategy == strategy
    assert arguments.theme == "dark"

    application = QApplication.instance() or QApplication([])
    service = build_application_service(
        arguments,
        state_root_override=tmp_path / f"state_{strategy}",
        shadow_clock=lambda: as_of_utc,
    )
    window = build_application_window(service, theme=arguments.theme)
    window.show()
    application.processEvents()
    try:
        assert window._theme == "dark"
        assert "#111820" in window.styleSheet()

        before = service.snapshot()
        assert before.operating_mode is OperatingMode.READ_ONLY_SHADOW
        before_qual = {item.mode: item for item in before.qualification}
        assert before_qual[OperatingMode.READ_ONLY_SHADOW].status is (
            CompositionStatus.ACTIVE
        )
        assert before_qual[OperatingMode.QUALIFIED_SUPERVISED_EXECUTION].status is (
            CompositionStatus.GATED
        )
        assert before.execution_authorization.authorized is False
        assert before.execution_authorization.status == "READ-ONLY SHADOW — DISARMED"
        assert _button(window, "pmStart").isEnabled()
        assert not _button(window, "pmDispatchSimulation").isEnabled()

        _button(window, "pmStart").click()
        _wait(application, lambda: service.snapshot().latest is not None)
        window._refresh()
        application.processEvents()

        running = service.snapshot()
        assert running.lifecycle is ServiceLifecycle.RUNNING
        assert running.observation is not None
        assert (
            running.observation.provenance is ObservationProvenance.ROBINHOOD_READ_ONLY
        )
        assert running.execution_authorization.authorized is False
        assert running.execution_authorization.status == "READ-ONLY SHADOW — DISARMED"
        running_qual = {item.mode: item for item in running.qualification}
        assert running_qual[OperatingMode.QUALIFIED_SUPERVISED_EXECUTION].status is (
            CompositionStatus.GATED
        )
        assert running.research is not None
        assert running.research.lineage is not None
        assert running.latest is not None
        assert running.latest.preview_legs

        account_label = window.findChild(QLabel, "portfolioManagerAccount").text()
        assert "ROBINHOOD_READ_ONLY" in account_label
        assert f"account {running.account_fingerprint[:12]}…" in account_label
        assert "demo account" not in account_label

        safety_text = window.findChild(QLabel, "portfolioManagerSafetyBanner").text()
        assert "READ-ONLY SHADOW — DISARMED" in safety_text
        assert "SYNTHETIC" not in safety_text

        auth_text = window.findChild(QLabel, "pmAuthorizationStatus").text()
        assert "READ-ONLY SHADOW — DISARMED" in auth_text

        value_prov = window.findChild(QLabel, "pmPortfolioValueSource").text()
        assert value_prov.startswith("Read-only shadow observed equity at ")
        assert "Synthetic observed equity" not in value_prov

        lineage_table = window.findChild(QTableWidget, "pmResearchLineageTable")
        rec_table = window.findChild(QTableWidget, "portfolioManagerRecommendations")
        plan_table = window.findChild(QTableWidget, "portfolioManagerPlanPreview")
        assert lineage_table is not None and lineage_table.rowCount() >= 10
        assert rec_table is not None and rec_table.rowCount() >= 1
        assert rec_table.item(0, 1).text() == "read-only shadow"
        assert plan_table is not None and plan_table.rowCount() >= 1
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def test_shadow_mode_partial_flags_stay_gated_and_non_shadow_rejects_flags(
    tmp_path, monkeypatch
):
    valuation_session = date(2026, 12, 7)
    as_of_utc = datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    packet_dir = tmp_path / "packet_partial"
    _create_shadow_market_inputs_dir(
        packet_dir,
        valuation_session=valuation_session,
        as_of_utc=as_of_utc,
    )
    obs_json = tmp_path / "obs_partial.json"
    attestation = _create_shadow_observation_json(
        obs_json,
        raw_account="SYNTHETIC-SHADOW-ACCOUNT-0001",
        observed_at=as_of_utc - timedelta(seconds=30),
    )
    monkeypatch.setattr(
        shadow_preview,
        "q6_accepted_account_scope_attestation",
        lambda: attestation,
    )

    # 1. --market-inputs-dir without --shadow-observation-json stays GATED.
    market_only_args = _parser().parse_args(
        ["--mode", "shadow", "--market-inputs-dir", str(packet_dir)]
    )
    market_only_service = build_application_service(
        market_only_args,
        state_root_override=tmp_path / "state_market_only",
        shadow_clock=lambda: as_of_utc,
    )
    assert market_only_service.start() is False
    market_qual = {
        item.mode: item for item in market_only_service.snapshot().qualification
    }
    assert market_qual[OperatingMode.READ_ONLY_SHADOW].status is CompositionStatus.GATED
    assert market_only_service.snapshot().execution_authorization.authorized is False

    # 2. --shadow-observation-json without --market-inputs-dir stays GATED.
    obs_only_args = _parser().parse_args(
        ["--mode", "shadow", "--shadow-observation-json", str(obs_json)]
    )
    obs_only_service = build_application_service(
        obs_only_args,
        state_root_override=tmp_path / "state_obs_only",
        shadow_clock=lambda: as_of_utc,
    )
    assert obs_only_service.start() is False
    obs_qual = {item.mode: item for item in obs_only_service.snapshot().qualification}
    assert obs_qual[OperatingMode.READ_ONLY_SHADOW].status is CompositionStatus.GATED
    assert obs_only_service.snapshot().execution_authorization.authorized is False

    # 3. --market-inputs-dir with --mode research raises ValueError.
    research_args = _parser().parse_args(
        ["--mode", "research", "--market-inputs-dir", str(packet_dir)]
    )
    with pytest.raises(
        ValueError,
        match="--market-inputs-dir and --shadow-observation-json require --mode shadow",
    ):
        build_application_service(
            research_args,
            state_root_override=tmp_path / "state_research_reject",
        )


def test_shadow_mode_balanced_top3_with_8_etf_universe_and_research_rejects_universe(
    tmp_path, monkeypatch
):
    valuation_session = date(2026, 12, 7)
    as_of_utc = datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    packet_dir = tmp_path / "packet_universe"
    _create_shadow_market_inputs_dir(
        packet_dir,
        valuation_session=valuation_session,
        as_of_utc=as_of_utc,
    )
    obs_json = tmp_path / "obs_universe.json"
    attestation = _create_shadow_observation_json(
        obs_json,
        raw_account="SYNTHETIC-SHADOW-ACCOUNT-0001",
        observed_at=as_of_utc - timedelta(seconds=30),
    )
    monkeypatch.setattr(
        shadow_preview,
        "q6_accepted_account_scope_attestation",
        lambda: attestation,
    )

    universe_csv = "SPY,QQQ,IWM,EFA,EEM,TLT,GLD,PDBC"
    research_args = _parser().parse_args(
        ["--mode", "research", "--universe", universe_csv]
    )
    with pytest.raises(ValueError, match="--universe requires --mode shadow"):
        build_application_service(
            research_args,
            state_root_override=tmp_path / "state_research_universe_reject",
        )

    arguments = _parser().parse_args(
        [
            "--mode",
            "shadow",
            "--market-inputs-dir",
            str(packet_dir),
            "--shadow-observation-json",
            str(obs_json),
            "--shadow-strategy",
            "balanced_top3",
            "--universe",
            universe_csv,
        ]
    )
    assert arguments.universe == universe_csv

    application = QApplication.instance() or QApplication([])
    service = build_application_service(
        arguments,
        state_root_override=tmp_path / "state_shadow_universe",
        shadow_clock=lambda: as_of_utc,
    )
    window = build_application_window(service)
    window.show()
    application.processEvents()
    try:
        _button(window, "pmStart").click()
        _wait(application, lambda: service.snapshot().latest is not None)
        window._refresh()
        application.processEvents()

        running = service.snapshot()
        assert running.lifecycle is ServiceLifecycle.RUNNING
        assert running.execution_authorization.authorized is False
        assert running.research is not None
        assert tuple(running.research.symbols) == (
            "SPY",
            "QQQ",
            "IWM",
            "EFA",
            "EEM",
            "TLT",
            "GLD",
            "PDBC",
        )
        assert running.research.lineage is not None
        assert len(running.research.lineage.ranked_scores) == 8
        assert running.latest is not None
        assert running.latest.preview_legs

        ks_label = window.findChild(QLabel, "pmKillSwitchStatus")
        ks_button = _button(window, "pmKillSwitchButton")
        assert ks_label is not None
        assert ks_label.text() == "Kill switch: not attached (disarmed mode)"
        assert not ks_button.isEnabled()
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def test_desktop_kill_switch_risk_safety_controls_and_durable_persistence(tmp_path):
    class _NoopTransport:
        def review_equity_order(self, **_kwargs):
            raise AssertionError("transport must not be called")

        def place_equity_order(self, **_kwargs):
            raise AssertionError("transport must not be called")

        def cancel_equity_order(self, **_kwargs):
            raise AssertionError("transport must not be called")

    application = QApplication.instance() or QApplication([])

    # 1. Without supervised coordinator attached, control is disabled and fails closed.
    disarmed = build_application_service(
        _parser().parse_args(["--mode", "research"]),
        state_root_override=tmp_path / "disarmed_state",
    )
    disarmed_window = build_application_window(disarmed)
    disarmed_window.show()
    application.processEvents()
    try:
        assert disarmed.kill_switch_state() is None
        with pytest.raises(RuntimeError, match="SUPERVISED_COORDINATOR_NOT_ATTACHED"):
            disarmed.engage_kill_switch("TEST_REASON")
        assert (
            disarmed_window.findChild(QLabel, "pmKillSwitchStatus").text()
            == "Kill switch: not attached (disarmed mode)"
        )
        assert not _button(disarmed_window, "pmKillSwitchButton").isEnabled()
    finally:
        disarmed.stop()
        _wait(application, disarmed.shutdown_complete)
        disarmed_window.close()

    # 2. With SupervisedExecutionCoordinator attached, confirmation engages SQLite.
    fixture = build_synthetic_a149_operational_fixture()
    binding: AccountBinding = synthetic_account_binding()

    class _FixtureSource:
        def observe(self):
            return fixture.observation

    ks_root = tmp_path / "supervised_ks_root"
    ks_store = SupervisedExecutionStore(ks_root, binding.fingerprint)
    coordinator = SupervisedExecutionCoordinator(
        account_binding=binding,
        policy=SupervisedExecutionPolicy(
            max_order_notional_usd=Decimal("1000"),
            approved_symbols=frozenset({Symbol("SPY")}),
        ),
        store=ks_store,
        transport=_NoopTransport(),
    )
    service_root = tmp_path / "supervised_service_state"
    service = PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=service_root,
        observation_source=_FixtureSource(),
        pipeline=fixture.pipeline,
        research_interval=0.0,
        state_store=PortfolioManagerStore(service_root, binding.fingerprint),
        clock=lambda: fixture.session_close + timedelta(seconds=1),
        operating_mode=OperatingMode.RESEARCH,
        supervised_coordinator=coordinator,
    )
    window = build_application_window(service)
    window.show()
    application.processEvents()
    try:
        ks_label = window.findChild(QLabel, "pmKillSwitchStatus")
        ks_button = _button(window, "pmKillSwitchButton")
        assert ks_label is not None
        assert ks_label.text() == "Kill switch: READY (standby)"
        assert ks_button.isEnabled()
        assert service.snapshot().kill_switch_engaged is False

        assert service.start() is True
        _wait(
            application,
            lambda: service.snapshot().lifecycle is ServiceLifecycle.RUNNING,
        )

        # Answering No leaves the kill switch disengaged.
        seen_no = _schedule_messagebox_response(
            application, button=QMessageBox.StandardButton.No
        )
        ks_button.click()
        application.processEvents()
        assert seen_no == ["Engage kill switch"]
        assert service.kill_switch_state().engaged is False
        assert ks_button.isEnabled()
        assert ks_label.text() == "Kill switch: READY (standby)"

        # Answering Yes engages durable SQLite kill switch, stops workers, updates UI.
        seen_yes = _schedule_messagebox_response(
            application, button=QMessageBox.StandardButton.Yes
        )
        ks_button.click()
        _wait(application, service.shutdown_complete)
        application.processEvents()

        assert seen_yes == ["Engage kill switch"]
        snapshot = service.snapshot()
        assert snapshot.kill_switch_engaged is True
        assert snapshot.kill_switch_reason == "OWNER_DESKTOP_KILL_SWITCH"
        assert ks_label.text().startswith("KILL SWITCH ENGAGED")
        assert "OWNER_DESKTOP_KILL_SWITCH" in ks_label.text()
        assert not ks_button.isEnabled()

        reopened_store = SupervisedExecutionStore(ks_root, binding.fingerprint)
        persisted = reopened_store.kill_switch_state()
        assert persisted.engaged is True
        assert persisted.reason == "OWNER_DESKTOP_KILL_SWITCH"
        assert persisted.updated_by == "owner"
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)
        window.close()


def test_desktop_oauth_token_expiry_diagnostics_states(tmp_path):
    application = QApplication.instance() or QApplication([])

    # 1. Default service without oauth_expires_at_utc
    default_service = build_application_service(
        _parser().parse_args(["--mode", "research"]),
        state_root_override=tmp_path / "default_oauth_state",
    )
    default_window = build_application_window(default_service)
    default_window.show()
    application.processEvents()
    try:
        default_snap = default_service.snapshot()
        assert default_snap.oauth_expiry_status is None
        assert default_snap.oauth_expiry_detail is None
        assert default_snap.equity_curve_points == ()
        diag_page = default_window.findChild(QWidget, "pmPageDiagnostics")
        assert diag_page is not None
        oauth_label = diag_page.findChild(QLabel, "pmOAuthExpiryStatus")
        assert oauth_label is not None
        assert oauth_label.wordWrap() is True
        assert (
            oauth_label.text()
            == "OAuth token expiry: not configured (offline/synthetic mode)"
        )
    finally:
        default_service.stop()
        _wait(application, default_service.shutdown_complete)
        default_window.close()

    # 2. FRESH (5 days ahead), EXPIRING_SOON (6 hours ahead), EXPIRED (10 min past)
    fixture = build_synthetic_a149_operational_fixture()
    binding: AccountBinding = synthetic_account_binding()

    class _FixtureSource:
        def observe(self):
            return fixture.observation

    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    cases = [
        (
            "fresh",
            now + timedelta(days=5),
            "FRESH",
            "OAuth token fresh (5d 0h remaining;",
        ),
        (
            "expiring_soon",
            now + timedelta(hours=6),
            "EXPIRING_SOON",
            "OAuth token expires soon (6h remaining;",
        ),
        (
            "expired",
            now - timedelta(minutes=10),
            "EXPIRED",
            "OAuth token EXPIRED at",
        ),
    ]

    for slug, expires_at, expected_status, expected_fragment in cases:
        state_root = tmp_path / f"oauth_state_{slug}"
        service = PortfolioManagerApplicationService(
            account_binding=binding,
            state_root=state_root,
            observation_source=_FixtureSource(),
            pipeline=fixture.pipeline,
            research_interval=0.0,
            state_store=PortfolioManagerStore(state_root, binding.fingerprint),
            clock=lambda: now,
            operating_mode=OperatingMode.RESEARCH,
            oauth_expires_at_utc=expires_at,
        )
        window = build_application_window(service)
        window.show()
        application.processEvents()
        try:
            snap = service.snapshot()
            assert snap.oauth_expiry_status == expected_status
            assert snap.oauth_expiry_detail is not None
            assert expected_fragment in snap.oauth_expiry_detail
            assert expires_at.isoformat() in snap.oauth_expiry_detail
            diag_page = window.findChild(QWidget, "pmPageDiagnostics")
            assert diag_page is not None
            oauth_label = diag_page.findChild(QLabel, "pmOAuthExpiryStatus")
            assert oauth_label is not None
            assert oauth_label.wordWrap() is True
            assert (
                oauth_label.text()
                == f"OAuth token ({expected_status}): {snap.oauth_expiry_detail}"
            )
        finally:
            service.stop()
            _wait(application, service.shutdown_complete)
            window.close()


def test_snapshot_cached_kill_switch_and_start_blocks_on_kill_switch_or_expired_oauth(
    tmp_path, monkeypatch
):
    class _NoopTransport:
        def review_equity_order(self, **_kwargs):
            raise AssertionError("transport must not be called")

        def place_equity_order(self, **_kwargs):
            raise AssertionError("transport must not be called")

        def cancel_equity_order(self, **_kwargs):
            raise AssertionError("transport must not be called")

    fixture = build_synthetic_a149_operational_fixture()
    binding: AccountBinding = synthetic_account_binding()

    class _FixtureSource:
        def observe(self):
            return fixture.observation

    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)

    # 1. snapshot() must NOT poll SQLite on UI thread; refresh_kill_switch_state() does.
    ks_root = tmp_path / "cached_ks_root"
    ks_store = SupervisedExecutionStore(ks_root, binding.fingerprint)
    coordinator = SupervisedExecutionCoordinator(
        account_binding=binding,
        policy=SupervisedExecutionPolicy(
            max_order_notional_usd=Decimal("1000"),
            approved_symbols=frozenset({Symbol("SPY")}),
        ),
        store=ks_store,
        transport=_NoopTransport(),
    )
    read_count = 0
    original_read = ks_store.kill_switch_state

    def _counting_read():
        nonlocal read_count
        read_count += 1
        return original_read()

    monkeypatch.setattr(ks_store, "kill_switch_state", _counting_read)

    service_root = tmp_path / "cached_ks_service_state"
    service = PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=service_root,
        observation_source=_FixtureSource(),
        pipeline=fixture.pipeline,
        research_interval=0.0,
        state_store=PortfolioManagerStore(service_root, binding.fingerprint),
        clock=lambda: now,
        operating_mode=OperatingMode.RESEARCH,
        supervised_coordinator=coordinator,
    )
    assert read_count == 1
    for _ in range(5):
        snap = service.snapshot()
        assert snap.kill_switch_engaged is False
    assert read_count == 1

    # Engaging kill switch updates cache and blocks subsequent start() calls.
    service.engage_kill_switch("OPERATOR_EMERGENCY_HALT", actor="owner")
    assert service.snapshot().kill_switch_engaged is True
    assert service.start() is False
    blocked_ks = service.snapshot()
    assert blocked_ks.lifecycle is ServiceLifecycle.STOPPED
    assert blocked_ks.diagnostic is not None
    assert "KILL_SWITCH_ENGAGED" in blocked_ks.diagnostic

    # Explicit refresh_kill_switch_state() reloads from SQLite.
    refreshed = service.refresh_kill_switch_state()
    assert refreshed is not None and refreshed.engaged is True
    assert read_count == 2

    # 2. Expired OAuth token blocks start() with OAUTH_TOKEN_EXPIRED diagnostic.
    expired_root = tmp_path / "expired_oauth_service_state"
    expired_service = PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=expired_root,
        observation_source=_FixtureSource(),
        pipeline=fixture.pipeline,
        research_interval=0.0,
        state_store=PortfolioManagerStore(expired_root, binding.fingerprint),
        clock=lambda: now,
        operating_mode=OperatingMode.RESEARCH,
        oauth_expires_at_utc=now - timedelta(minutes=5),
    )
    assert expired_service.start() is False
    blocked_oauth = expired_service.snapshot()
    assert blocked_oauth.lifecycle is ServiceLifecycle.STOPPED
    assert blocked_oauth.oauth_expiry_status == "EXPIRED"
    assert blocked_oauth.diagnostic == "OAUTH_TOKEN_EXPIRED"


@pytest.mark.parametrize(
    ("strategy", "universe_attr", "expected_pipeline_name", "expected_strategy_id"),
    [
        (
            "low_turn_dual_trend",
            "LOW_TURN_DUAL_TREND_UNIVERSE",
            "LowTurnDualTrendShadowEvaluationPipeline",
            "LOW_TURN_DUAL_TREND_INCOME_V1",
        ),
        (
            "strategy_k",
            "STRATEGY_K_UNIVERSE",
            "StrategyKShadowEvaluationPipeline",
            "DUAL_SLEEVE_TREND_SECTOR_MOMENTUM_V1",
        ),
    ],
)
def test_shadow_mode_income_strategies_cli_wiring_and_withdrawal_reserve(
    tmp_path,
    monkeypatch,
    strategy,
    universe_attr,
    expected_pipeline_name,
    expected_strategy_id,
):
    from trading_bot.portfolio_manager import pm_shadow_strategy as pms

    universe = getattr(pms, universe_attr)
    expected_pipeline_cls = getattr(pms, expected_pipeline_name)
    valuation_session = date(2026, 12, 7)
    as_of_utc = datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    packet_dir = tmp_path / f"packet_{strategy}"
    _create_shadow_market_inputs_dir(
        packet_dir,
        valuation_session=valuation_session,
        as_of_utc=as_of_utc,
        universe=universe,
    )
    obs_json = tmp_path / f"obs_{strategy}.json"
    attestation = _create_shadow_observation_json(
        obs_json,
        raw_account="SYNTHETIC-SHADOW-ACCOUNT-0001",
        observed_at=as_of_utc - timedelta(seconds=30),
    )
    monkeypatch.setattr(
        shadow_preview,
        "q6_accepted_account_scope_attestation",
        lambda: attestation,
    )

    arguments = _parser().parse_args(
        [
            "--mode",
            "shadow",
            "--market-inputs-dir",
            str(packet_dir),
            "--shadow-observation-json",
            str(obs_json),
            "--shadow-strategy",
            strategy,
            "--universe",
            ",".join(universe),
            "--withdrawal-reserve-pct",
            "10",
        ]
    )
    assert arguments.shadow_strategy == strategy
    assert arguments.withdrawal_reserve_pct == Decimal("10")

    application = QApplication.instance() or QApplication([])
    service = build_application_service(
        arguments,
        state_root_override=tmp_path / f"state_{strategy}",
        shadow_clock=lambda: as_of_utc,
    )
    try:
        assert isinstance(service._pipeline, expected_pipeline_cls)
        assert service.snapshot().operating_mode is OperatingMode.READ_ONLY_SHADOW
        assert service.snapshot().execution_authorization.authorized is False
        qual = {item.mode: item for item in service.snapshot().qualification}
        assert qual[OperatingMode.READ_ONLY_SHADOW].status is CompositionStatus.ACTIVE
        assert (
            qual[OperatingMode.QUALIFIED_SUPERVISED_EXECUTION].status
            is CompositionStatus.GATED
        )

        assert service.start() is True
        _wait(application, lambda: service.snapshot().latest is not None)
        running = service.snapshot()
        assert running.lifecycle is ServiceLifecycle.RUNNING
        assert running.execution_authorization.authorized is False
        assert running.research is not None
        assert running.research.lineage is not None
        assert running.research.lineage.strategy_id == expected_strategy_id
    finally:
        service.stop()
        _wait(application, service.shutdown_complete)


def test_withdrawal_reserve_pct_validation_and_mode_gating(tmp_path):
    default_args = _parser().parse_args(["--mode", "shadow"])
    assert default_args.withdrawal_reserve_pct == Decimal("0")

    for bad_value in ("-1", "50.1", "NaN"):
        bad_args = _parser().parse_args(
            [
                "--mode",
                "shadow",
                "--shadow-strategy",
                "low_turn_dual_trend",
                "--withdrawal-reserve-pct",
                bad_value,
            ]
        )
        with pytest.raises(
            ValueError, match="--withdrawal-reserve-pct must be between 0 and 50"
        ):
            build_application_service(
                bad_args,
                state_root_override=tmp_path / f"bad_{bad_value}",
            )

    for non_shadow_mode in ("research", "simulation"):
        non_shadow_args = _parser().parse_args(
            [
                "--mode",
                non_shadow_mode,
                "--withdrawal-reserve-pct",
                "10",
            ]
        )
        with pytest.raises(
            ValueError, match="--withdrawal-reserve-pct requires --mode shadow"
        ):
            build_application_service(
                non_shadow_args,
                state_root_override=tmp_path / f"non_shadow_{non_shadow_mode}",
            )

    for unsupported_strategy in ("a149", "balanced_top3"):
        unsupported_args = _parser().parse_args(
            [
                "--mode",
                "shadow",
                "--shadow-strategy",
                unsupported_strategy,
                "--withdrawal-reserve-pct",
                "10",
            ]
        )
        with pytest.raises(
            ValueError,
            match="--withdrawal-reserve-pct requires --shadow-strategy "
            "low_turn_dual_trend or strategy_k",
        ):
            build_application_service(
                unsupported_args,
                state_root_override=tmp_path / f"unsupported_{unsupported_strategy}",
            )
