# ruff: noqa: E402

from __future__ import annotations

import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from threading import Event, get_ident
from time import monotonic, sleep

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTableWidget

from trading_bot.portfolio_manager.application_service import (
    PortfolioManagerApplicationService,
)
from trading_bot.portfolio_manager.synthetic_demo import (
    SyntheticDemoObservationSource,
    SyntheticPortfolioPipeline,
    synthetic_account_binding,
)
from trading_bot.portfolio_manager.window import PortfolioManagerWindow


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
