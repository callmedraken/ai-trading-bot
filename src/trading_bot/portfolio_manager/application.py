"""Runnable, fake-only Architecture 152 Portfolio Manager desktop app."""

# The worktree src root must be installed before importing the local package.
# ruff: noqa: E402
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from time import sleep
from typing import TYPE_CHECKING

_SOURCE_ROOT = Path(__file__).resolve().parents[2]
if str(_SOURCE_ROOT) not in sys.path:
    # Direct-file launch binds imports to this exact F: worktree, regardless of
    # the shared virtual environment's editable-install target.
    sys.path.insert(0, str(_SOURCE_ROOT))

if TYPE_CHECKING:
    from trading_bot.portfolio_manager.window import PortfolioManagerWindow

from trading_bot.portfolio_manager.application_service import (
    PortfolioManagerApplicationService,
)
from trading_bot.portfolio_manager.campaign_simulation import (
    CampaignObservationSource,
    CampaignPipeline,
)
from trading_bot.portfolio_manager.state_maintenance import (
    OPERATIONAL_RESEARCH_STATE_ROOT,
    OPERATIONAL_SIMULATION_STATE_ROOT,
    PM1_STATE_ROOT,
    SIMULATION_STATE_ROOT,
    PortfolioManagerStateLock,
    StateMaintenanceError,
)
from trading_bot.portfolio_manager.store import PortfolioManagerStore
from trading_bot.portfolio_manager.synthetic_demo import synthetic_account_binding

A149_STATE_ROOT_PARENT = Path(r"F:\AI\temp")


def build_synthetic_service(
    *, state_root: str | Path = PM1_STATE_ROOT, research_interval: float = 0.0
) -> PortfolioManagerApplicationService:
    """Build the no-provider demo service; no files open until Start."""
    binding = synthetic_account_binding()
    store = PortfolioManagerStore(state_root, binding.fingerprint)
    return PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=state_root,
        observation_source=CampaignObservationSource(),
        pipeline=CampaignPipeline(
            account_binding=binding,
            reconciliation_store=store,
        ),
        research_interval=research_interval,
        state_store=store,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="portfolio-manager-pm1",
        description=(
            "Synthetic, disarmed Portfolio Manager demo. Start and Stop control "
            "local workers only; provider and order dispatch are absent."
        ),
    )
    parser.add_argument(
        "--demo",
        choices=("pm1", "a149", "simulation"),
        default="pm1",
        help="synthetic demo composition; PM1 remains the default",
    )
    parser.add_argument(
        "--state-root",
        type=Path,
        help=(
            "absolute F:\\AI\\temp child for an isolated launch; required for "
            "the A149 demo"
        ),
    )
    parser.add_argument(
        "--mode",
        choices=("research", "simulation", "shadow", "supervised"),
        default=None,
        help=(
            "explicit operating composition; omitted preserves legacy --demo "
            "behavior, including the separate --demo simulation diagnostic"
        ),
    )
    parser.add_argument(
        "--a149-scenario",
        choices=(
            "hold",
            "switch",
            "cash",
            "missing-input",
            "stale-input",
            "unknown-account",
            "unresolved-order",
            "risk-rejected",
        ),
        default="switch",
        help="fake A149 diagnostic scenario; only used with --demo a149",
    )
    parser.add_argument(
        "--a149-cost-case",
        choices=("base", "stress"),
        default="base",
        help="frozen A149 synthetic preview costs; only used with --demo a149",
    )
    parser.add_argument(
        "--research-interval",
        type=float,
        default=0.0,
        help="process-local research cadence in seconds; zero means immediate",
    )
    parser.add_argument(
        "--theme",
        choices=("light", "dark"),
        default="light",
        help="Initial desktop UI theme for operational modes (default: light).",
    )
    return parser


def build_application_service(
    arguments: argparse.Namespace,
    *,
    state_root_override: str | Path | None = None,
    synthetic_pilot_controller=None,  # noqa: ANN001
    synthetic_pilot_fake_response=None,  # noqa: ANN001
) -> PortfolioManagerApplicationService:
    """Build the selected CLI composition without starting workers or Qt."""
    mode = getattr(arguments, "mode", None)
    state_root = state_root_override or arguments.state_root
    if mode is not None:
        if arguments.demo != "pm1":
            raise ValueError("--mode cannot be combined with a diagnostic --demo")
        if mode == "simulation":
            from trading_bot.portfolio_manager.simulated_pilot import (
                build_operational_simulation_service,
            )

            return build_operational_simulation_service(
                state_root=state_root or OPERATIONAL_SIMULATION_STATE_ROOT,
                research_interval=arguments.research_interval,
                synthetic_pilot_controller=synthetic_pilot_controller,
                fake_response=synthetic_pilot_fake_response,
            )
        return _build_operational_research_service(
            state_root=state_root or OPERATIONAL_RESEARCH_STATE_ROOT,
            research_interval=arguments.research_interval,
            mode=mode,
        )
    if arguments.demo == "a149":
        from trading_bot.experiments.filtered_trend_campaign import (
            BASE_COSTS,
            STRESS_COSTS,
        )
        from trading_bot.portfolio_manager.arch149_demo import (
            build_arch149_demo_service,
        )

        return build_arch149_demo_service(
            state_root=state_root,
            scenario=arguments.a149_scenario,
            costs=BASE_COSTS if arguments.a149_cost_case == "base" else STRESS_COSTS,
            research_interval=arguments.research_interval,
        )
    if arguments.demo == "simulation":
        from trading_bot.portfolio_manager.simulated_pilot import (
            build_simulated_pilot_service,
        )

        return build_simulated_pilot_service(
            state_root=state_root or SIMULATION_STATE_ROOT,
            research_interval=arguments.research_interval,
        )
    return build_synthetic_service(
        state_root=state_root or PM1_STATE_ROOT,
        research_interval=arguments.research_interval,
    )


def _build_operational_research_service(
    *, state_root: str | Path, research_interval: float, mode: str
) -> PortfolioManagerApplicationService:
    """Build the synthetic A149-session composition used by explicit modes."""
    from datetime import timedelta

    from trading_bot.portfolio_manager.operational_composition import OperatingMode
    from trading_bot.portfolio_manager.pm_operational_strategy import (
        build_synthetic_a149_operational_fixture,
    )
    from trading_bot.portfolio_manager.store import PortfolioManagerStore

    binding = synthetic_account_binding()
    fixture = build_synthetic_a149_operational_fixture()

    class _FixtureObservationSource:
        def observe(self):  # noqa: ANN001
            return fixture.observation

    selected_mode = {
        "research": OperatingMode.RESEARCH,
        "shadow": OperatingMode.READ_ONLY_SHADOW,
        "supervised": OperatingMode.QUALIFIED_SUPERVISED_EXECUTION,
    }[mode]
    return PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=state_root,
        observation_source=_FixtureObservationSource(),
        pipeline=fixture.pipeline,
        research_interval=research_interval,
        state_store=PortfolioManagerStore(state_root, binding.fingerprint),
        clock=lambda: fixture.session_close + timedelta(seconds=1),
        operating_mode=selected_mode,
    )


def build_application_window(
    service: PortfolioManagerApplicationService,
    *,
    demo_mode: str | None = None,
    theme: str = "light",
) -> PortfolioManagerWindow:
    """Choose the operating desktop or an explicit compatibility diagnostic."""
    if theme not in {"light", "dark"}:
        raise ValueError("theme must be 'light' or 'dark'")
    if demo_mode is None:
        from trading_bot.portfolio_manager.operational_window import (
            PortfolioManagerWindow as OperationalWindow,
        )

        return OperationalWindow(service, theme=theme)
    from trading_bot.portfolio_manager.window import PortfolioManagerWindow

    return PortfolioManagerWindow(service, demo_mode=demo_mode)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if arguments.demo == "a149" and arguments.state_root is None:
        parser.error("--state-root is required when --demo a149 is selected")
    if arguments.mode is not None:
        default_state_root = (
            OPERATIONAL_SIMULATION_STATE_ROOT
            if arguments.mode == "simulation"
            else OPERATIONAL_RESEARCH_STATE_ROOT
        )
        state_root = arguments.state_root or default_state_root
        if arguments.demo != "pm1":
            parser.error("--mode cannot be combined with a diagnostic --demo")
        if arguments.state_root is not None:
            temp_root = A149_STATE_ROOT_PARENT.resolve()
            resolved_state_root = state_root.resolve()
            if (
                not state_root.is_absolute()
                or state_root.drive.casefold() != "f:"
                or resolved_state_root == temp_root
                or temp_root not in resolved_state_root.parents
            ):
                parser.error("Operating --state-root must be under F:\\AI\\temp")
    else:
        state_root = arguments.state_root or (
            SIMULATION_STATE_ROOT if arguments.demo == "simulation" else PM1_STATE_ROOT
        )
    if arguments.demo == "pm1":
        if not state_root.is_absolute() or state_root.drive.casefold() != "f:":
            print(
                "Portfolio Manager state must be an absolute path on F:",
                file=sys.stderr,
            )
            return 2
    elif arguments.demo == "a149":
        if (
            not A149_STATE_ROOT_PARENT.is_absolute()
            or not state_root.is_absolute()
            or state_root.drive.casefold() != A149_STATE_ROOT_PARENT.drive.casefold()
        ):
            print(
                "A149 demo state must be an absolute child of F:\\AI\\temp",
                file=sys.stderr,
            )
            return 2
        temp_root = A149_STATE_ROOT_PARENT.resolve()
        resolved_state_root = state_root.resolve()
        if (
            resolved_state_root == temp_root
            or temp_root not in resolved_state_root.parents
        ):
            print(
                "A149 demo state must be a child of F:\\AI\\temp",
                file=sys.stderr,
            )
            return 2
        state_root = resolved_state_root
    elif arguments.mode is None and arguments.demo == "simulation":
        expected_state_root = SIMULATION_STATE_ROOT.resolve(strict=False)
        if (
            not state_root.is_absolute()
            or state_root.drive.casefold() != "f:"
            or state_root.resolve(strict=False) != expected_state_root
        ):
            print(
                "Synthetic simulation state must use its separate F: state namespace",
                file=sys.stderr,
            )
            return 2
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print(
            "PySide6 is required for the Portfolio Manager desktop app", file=sys.stderr
        )
        return 2

    try:
        service = build_application_service(arguments, state_root_override=state_root)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    application = QApplication.instance() or QApplication([])
    application.setApplicationName("AI Trading Bot Portfolio Manager")
    try:
        with PortfolioManagerStateLock(service.state_path):
            window = build_application_window(
                service,
                demo_mode=arguments.demo if arguments.mode is None else None,
                theme=arguments.theme,
            )
            window.show()
            try:
                return application.exec()
            finally:
                service.stop()
                while not service.shutdown_complete():
                    application.processEvents()
                    sleep(0.01)
    except StateMaintenanceError as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
