from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from textwrap import dedent
from uuid import NAMESPACE_URL, uuid5

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from trading_bot.portfolio_manager import simulated_pilot
from trading_bot.portfolio_manager.application import (
    _parser,
    build_application_service,
)
from trading_bot.portfolio_manager.application import (
    main as application_main,
)
from trading_bot.portfolio_manager.application_service import ServiceLifecycle
from trading_bot.portfolio_manager.execution_simulation import (
    SimulationRecoveryState,
    SimulationStatus,
)
from trading_bot.portfolio_manager.state_maintenance import SIMULATION_STATE_ROOT


def test_simulation_cli_rejects_a_pm1_state_root_before_qt(capsys):
    result = application_main(
        ["--demo", "simulation", "--state-root", r"F:\AI\portfolio-manager-state\pm1"]
    )

    assert result == 2
    assert "separate F: state namespace" in capsys.readouterr().err
    assert SIMULATION_STATE_ROOT != Path(r"F:\AI\portfolio-manager-state\pm1")


def test_cli_builder_selects_fixed_synthetic_composition(tmp_path):
    arguments = _parser().parse_args(["--demo", "simulation"])

    service = build_application_service(arguments, state_root_override=tmp_path)

    assert service.state_path.is_relative_to(tmp_path)
    assert service.snapshot().lifecycle is ServiceLifecycle.STOPPED
    assert service.simulation_status() == ()
    assert not service.state_path.exists()


def test_simulation_status_export_is_create_only_and_outside_restorable_roots(
    tmp_path,
):
    state_root = tmp_path / "state"
    state_root.mkdir()
    export_root = tmp_path / "exports"
    export_root.mkdir()
    arguments = _parser().parse_args(["--demo", "simulation"])
    service = build_application_service(arguments, state_root_override=state_root)

    with pytest.raises(ValueError, match="restorable state and backup areas"):
        service.export_simulation_status(state_root / "status.json")

    existing = export_root / "existing.json"
    existing.write_text("retain this file", encoding="utf-8")
    with pytest.raises(FileExistsError):
        service.export_simulation_status(existing)
    assert existing.read_text(encoding="utf-8") == "retain this file"

    created = export_root / "status.json"
    assert service.export_simulation_status(created) == created
    assert created.is_file()
    with pytest.raises(FileExistsError):
        service.export_simulation_status(created)


def test_v3_unknown_is_not_migrated_or_recovered(tmp_path, monkeypatch):
    arguments = _parser().parse_args(["--demo", "simulation"])
    service = build_application_service(
        arguments, state_root_override=tmp_path / "state"
    )
    pipeline = service._pipeline
    observation = service._source.observe()
    real_recover = simulated_pilot.recover_simulated_intent

    def interrupt_before_recovery(_store, _fact):
        raise RuntimeError("fixture interruption before recovery transaction")

    monkeypatch.setattr(
        simulated_pilot, "recover_simulated_intent", interrupt_before_recovery
    )
    with pytest.raises(RuntimeError, match="before recovery transaction"):
        pipeline(observation, decision_at=observation.observed_at)

    assert pipeline.fake_call_count == 1
    retained = service.simulation_status()
    assert len(retained) == 1
    assert retained[0].status is SimulationStatus.UNKNOWN
    assert retained[0].recovery_state is SimulationRecoveryState.REQUIRED
    store = pipeline._store
    with sqlite3.connect(store.path) as connection:
        row = connection.execute(
            "SELECT intent_id, leg_id, response_json FROM simulation_intents"
        ).fetchone()
        envelope = json.loads(row[2])
        response_record = envelope["response"]
        response_record["response_id"] = str(
            uuid5(NAMESPACE_URL, "unattributed-pilot-response/v1")
        )
        response_bytes = json.dumps(
            response_record,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        connection.execute(
            "UPDATE simulation_intents SET response_digest = ?, response_json = ? "
            "WHERE intent_id = ? AND leg_id = ?",
            (
                hashlib.sha256(response_bytes).hexdigest(),
                json.dumps(
                    envelope,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=True,
                    allow_nan=False,
                ),
                row[0],
                row[1],
            ),
        )

    monkeypatch.setattr(simulated_pilot, "recover_simulated_intent", real_recover)
    pipeline(observation, decision_at=observation.observed_at)
    assert pipeline.fake_call_count == 1
    assert pipeline._store.load_simulated_recovery_events() == ()

    with sqlite3.connect(store.path) as connection:
        connection.execute("DROP TABLE simulation_recovery_events")
        connection.execute(
            "UPDATE store_metadata SET value = ? WHERE name = 'schema'",
            ("portfolio-manager-history/v3",),
        )

    pipeline(observation, decision_at=observation.observed_at)

    assert pipeline.fake_call_count == 1
    with sqlite3.connect(store.path) as connection:
        assert connection.execute(
            "SELECT value FROM store_metadata WHERE name = 'schema'"
        ).fetchone() == ("portfolio-manager-history/v3",)
    retained = service.simulation_status()
    assert len(retained) == 1
    assert retained[0].status is SimulationStatus.UNKNOWN
    assert retained[0].recovery_state is SimulationRecoveryState.REQUIRED
    assert store.load_simulated_recovery_events() == ()


@pytest.mark.parametrize("interrupt_recovery", [False, True])
def test_offscreen_cli_composition_recovers_and_survives_real_process_restart(
    tmp_path,
    interrupt_recovery,
):
    helper = tmp_path / "simulation_process.py"
    helper.write_text(
        dedent(
            """
            from __future__ import annotations

            import json
            import sys
            from pathlib import Path
            from time import monotonic, sleep
            from unittest.mock import patch
            from uuid import NAMESPACE_URL, uuid5

            from PySide6.QtWidgets import QApplication, QPushButton

            from trading_bot.portfolio_manager.application import (
                _parser,
                build_application_service,
            )
            from trading_bot.portfolio_manager.application_service import (
                ServiceLifecycle,
            )
            from trading_bot.portfolio_manager.execution_simulation import (
                SimulationRecoveryState,
                SimulationStatus,
            )
            from trading_bot.portfolio_manager.state_maintenance import (
                PortfolioManagerStateLock,
            )
            from trading_bot.portfolio_manager.window import PortfolioManagerWindow
            from PySide6.QtWidgets import QFileDialog

            state_root = Path(sys.argv[1])
            phase = sys.argv[2]
            export_path = Path(sys.argv[3])
            if phase == "interrupted":
                import trading_bot.portfolio_manager.simulated_pilot as pilot_module

                def interrupt_recovery(_store, _fact):
                    return None

                pilot_module.recover_simulated_intent = interrupt_recovery
            arguments = _parser().parse_args(["--demo", "simulation"])
            service = build_application_service(
                arguments, state_root_override=state_root
            )
            pipeline = service._pipeline
            state_lock = PortfolioManagerStateLock(service.state_path)
            state_lock.__enter__()
            application = QApplication([])
            window = PortfolioManagerWindow(
                service, demo_mode="simulation", refresh_ms=50
            )
            window.show()
            application.processEvents()

            def wait_for(predicate, timeout=8.0):
                deadline = monotonic() + timeout
                while monotonic() < deadline:
                    application.processEvents()
                    if predicate():
                        return True
                    sleep(0.005)
                application.processEvents()
                return predicate()

            try:
                if phase in {"second", "recovery"}:
                    records = service.simulation_status()
                    assert len(records) == 1
                    assert window._simulation_status_table.rowCount() == 1
                    if phase == "second":
                        assert records[0].status is SimulationStatus.FILLED
                        assert (
                            records[0].recovery_state
                            is SimulationRecoveryState.RECOVERED
                        )
                    else:
                        assert records[0].status is SimulationStatus.UNKNOWN
                        assert (
                            records[0].recovery_state
                            is SimulationRecoveryState.REQUIRED
                        )

                start = window.findChild(QPushButton, "portfolioManagerStart")
                stop = window.findChild(QPushButton, "portfolioManagerStop")
                assert start is not None and stop is not None
                start.click()
                if phase == "interrupted":
                    assert wait_for(
                        lambda: bool(service.simulation_status())
                        and service.simulation_status()[0].status
                        is SimulationStatus.UNKNOWN
                    )
                else:
                    assert wait_for(lambda: service.snapshot().latest is not None)
                snapshot = service.snapshot()
                assert snapshot.observation is not None
                if phase != "interrupted":
                    assert snapshot.latest is not None
                    assert snapshot.latest.strategy_id == (
                        "INJECTED_SYNTHETIC_FIXTURE_DIRECTIVES"
                    )
                    assert any(
                        decision.symbol == "GLD"
                        and decision.action == "BUY"
                        and decision.risk_status == "PREVIEW_ONLY"
                        for decision in snapshot.latest.decisions
                    )
                    assert any(
                        preview.symbol == "GLD"
                        and preview.status == "PREVIEW_ONLY"
                        for preview in snapshot.latest.preview_legs
                    )
                expected_status = "UNKNOWN" if phase == "interrupted" else "FILLED"
                assert wait_for(
                    lambda: window._simulation_status_table.rowCount() == 1
                    and window._simulation_status_table.item(0, 2).text()
                    == expected_status
                )
                records = service.simulation_status()
                assert len(records) == 1
                if phase == "interrupted":
                    assert records[0].status is SimulationStatus.UNKNOWN
                    assert (
                        records[0].recovery_state
                        is SimulationRecoveryState.REQUIRED
                    )
                    assert records[0].recovery_required is True
                    assert records[0].terminal is False
                    assert pipeline._store.load_simulated_recovery_events() == ()
                else:
                    assert records[0].status is SimulationStatus.FILLED
                    assert (
                        records[0].recovery_state
                        is SimulationRecoveryState.RECOVERED
                    )
                    assert (
                        records[0].cumulative_filled_quantity
                        == records[0].requested_quantity
                    )
                    assert records[0].terminal is True
                if phase in {"first", "interrupted"}:
                    assert pipeline.fake_call_count == 1
                else:
                    assert pipeline.fake_call_count == 0
                    events = pipeline._store.load_simulated_recovery_events()
                    assert len(events) == 1
                    event = json.loads(events[0].payload_json)
                    expected_response_id = uuid5(
                        NAMESPACE_URL,
                        "pm-synthetic-pilot-late-fill/v1:"
                        f"{records[0].intent_id}:{records[0].leg_id}",
                    )
                    assert event["fact"]["response_id"] == str(
                        expected_response_id
                    )
                    with patch.object(
                        QFileDialog,
                        "getSaveFileName",
                        staticmethod(lambda *_args: (str(export_path), "JSON")),
                    ):
                        export = window.findChild(
                            QPushButton, "portfolioManagerSimulationExportButton"
                        )
                        assert export is not None
                        export.click()
                    assert export_path.is_file()
                    payload = json.loads(export_path.read_text(encoding="utf-8"))
                    assert payload["schema"] == "pm-simulated-recovery-status/v1"
                    assert payload["records"][0]["recovery_state"] == "RECOVERED"
                    assert payload["records"][0]["status"] == "FILLED"
                stop.click()
                assert wait_for(service.shutdown_complete)
                assert service.snapshot().lifecycle is ServiceLifecycle.STOPPED
                print(
                    f"{phase}: fake_calls={pipeline.fake_call_count}; "
                    f"recovery={records[0].recovery_state.value}"
                )
            finally:
                service.stop()
                wait_for(service.shutdown_complete)
                window.close()
                application.processEvents()
                state_lock.__exit__(None, None, None)
            """
        ),
        encoding="utf-8",
    )
    repository_root = Path(__file__).resolve().parents[2]
    environment = os.environ.copy()
    environment["QT_QPA_PLATFORM"] = "offscreen"
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(
            None,
            (
                str(repository_root / "src"),
                environment.get("PYTHONPATH"),
            ),
        )
    )
    export_root = tmp_path / "exports"
    export_root.mkdir()
    export_path = export_root / "recovered-status.json"
    first_phase = "interrupted" if interrupt_recovery else "first"
    second_phase = "recovery" if interrupt_recovery else "second"

    first = subprocess.run(
        [
            sys.executable,
            "-B",
            str(helper),
            str(tmp_path / "state"),
            first_phase,
            str(export_path),
        ],
        cwd=repository_root,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert first.returncode == 0, f"stdout:\n{first.stdout}\nstderr:\n{first.stderr}"
    expected_first_state = "REQUIRED" if interrupt_recovery else "RECOVERED"
    assert (
        f"{first_phase}: fake_calls=1; recovery={expected_first_state}" in first.stdout
    )

    second = subprocess.run(
        [
            sys.executable,
            "-B",
            str(helper),
            str(tmp_path / "state"),
            second_phase,
            str(export_path),
        ],
        cwd=repository_root,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert second.returncode == 0, f"stdout:\n{second.stdout}\nstderr:\n{second.stderr}"
    assert f"{second_phase}: fake_calls=0; recovery=RECOVERED" in second.stdout
