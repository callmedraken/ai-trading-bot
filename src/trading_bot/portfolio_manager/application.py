"""Runnable, fake-only Architecture 152 Portfolio Manager desktop app."""

# The worktree src root must be installed before importing the local package.
# ruff: noqa: E402
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from time import sleep
from typing import TYPE_CHECKING

_SOURCE_ROOT = Path(__file__).resolve().parents[2]
if str(_SOURCE_ROOT) not in sys.path:
    # Direct-file launch binds imports to this exact F: worktree, regardless of
    # the shared virtual environment's editable-install target.
    sys.path.insert(0, str(_SOURCE_ROOT))

if TYPE_CHECKING:
    from collections.abc import Callable

    from trading_bot.portfolio_manager.risk import RiskPolicy
    from trading_bot.portfolio_manager.shadow_preview import ShadowObservationSource
    from trading_bot.portfolio_manager.strategy_pivot import PivotAssessment
    from trading_bot.portfolio_manager.window import PortfolioManagerWindow

from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.application_service import (
    PortfolioManagerApplicationService,
)
from trading_bot.portfolio_manager.campaign_simulation import (
    CampaignObservationSource,
    CampaignPipeline,
)
from trading_bot.portfolio_manager.models import AccountBinding
from trading_bot.portfolio_manager.state_maintenance import (
    OPERATIONAL_RESEARCH_STATE_ROOT,
    OPERATIONAL_SHADOW_STATE_ROOT,
    OPERATIONAL_SIMULATION_STATE_ROOT,
    PM1_STATE_ROOT,
    SIMULATION_STATE_ROOT,
    PortfolioManagerStateLock,
    StateMaintenanceError,
)
from trading_bot.portfolio_manager.store import PortfolioManagerStore
from trading_bot.portfolio_manager.synthetic_demo import synthetic_account_binding
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowError,
    TradingWindowEvaluator,
)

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
    parser.add_argument(
        "--market-inputs-dir",
        type=Path,
        default=None,
        help="Admitted dual-basis Alpaca packet directory for --mode shadow.",
    )
    parser.add_argument(
        "--shadow-observation-json",
        type=Path,
        default=None,
        help="Q6-attested read-only shadow observation JSON file for --mode shadow.",
    )
    parser.add_argument(
        "--shadow-strategy",
        choices=("a149", "balanced_top3", "low_turn_dual_trend", "strategy_k"),
        default="a149",
        help=(
            "Shadow strategy for --mode shadow: frozen a149 or exploratory "
            "balanced_top3, low_turn_dual_trend, or strategy_k."
        ),
    )
    parser.add_argument(
        "--withdrawal-reserve-pct",
        type=Decimal,
        default=Decimal("0"),
        help=(
            "Optional cash withdrawal reserve percentage (0..50, default: 0) "
            "for --mode shadow with low_turn_dual_trend or strategy_k."
        ),
    )
    parser.add_argument(
        "--universe",
        type=str,
        default=None,
        help=(
            "Optional comma-separated equity/ETF universe for --mode shadow "
            "(default: 8 major ETFs)."
        ),
    )
    parser.add_argument(
        "--open-buffer-minutes",
        type=int,
        default=0,
        help=(
            "Optional NYSE open buffer in minutes (0..179, default: 0) "
            "before the trading window opens."
        ),
    )
    parser.add_argument(
        "--close-buffer-minutes",
        type=int,
        default=0,
        help=(
            "Optional NYSE close buffer in minutes (0..179, default: 0) "
            "before the trading window closes."
        ),
    )
    parser.add_argument(
        "--whole-shares-only",
        action="store_true",
        default=False,
        help=(
            "Restrict shadow sizing for non-A149 strategies to whole shares only "
            "(default allows Robinhood fractional shares)."
        ),
    )
    parser.add_argument(
        "--pivot-evidence-json",
        type=Path,
        default=None,
        help=(
            "Optional advisory-only strategy pivot evidence JSON file "
            "(schema pm-strategy-pivot-evidence/v1)."
        ),
    )
    parser.add_argument(
        "--data-root",
        type=Path,
        default=None,
        help=(
            "Optional durable F: data root (e.g. F:\\AI\\PortfolioManagerData) "
            "enabling persisted GUI preferences, one-click live shadow refresh, "
            "and in-app off-hours dry-run priming."
        ),
    )
    return parser


def build_application_service(
    arguments: argparse.Namespace,
    *,
    state_root_override: str | Path | None = None,
    synthetic_pilot_controller=None,  # noqa: ANN001
    synthetic_pilot_fake_response=None,  # noqa: ANN001
    shadow_observation_source: ShadowObservationSource | None = None,
    shadow_clock: Callable[[], datetime] | None = None,
    shadow_max_age_sessions: int = 1,
    shadow_policy: RiskPolicy | None = None,
) -> PortfolioManagerApplicationService:
    """Build the selected CLI composition without starting workers or Qt."""
    mode = getattr(arguments, "mode", None)
    market_inputs_dir = getattr(arguments, "market_inputs_dir", None)
    shadow_observation_json = getattr(arguments, "shadow_observation_json", None)
    shadow_strategy = getattr(arguments, "shadow_strategy", "a149")
    universe = getattr(arguments, "universe", None)
    whole_shares_only = bool(getattr(arguments, "whole_shares_only", False))
    pivot_evidence_json = getattr(arguments, "pivot_evidence_json", None)
    strategy_pivot: PivotAssessment | None = None
    if pivot_evidence_json is not None:
        from trading_bot.portfolio_manager.strategy_pivot import (
            evaluate_strategy_pivot,
            load_pivot_evidence_json,
        )

        active_evidence, candidate_evidences = load_pivot_evidence_json(
            pivot_evidence_json
        )
        strategy_pivot = evaluate_strategy_pivot(active_evidence, candidate_evidences)
    raw_open_buffer = getattr(arguments, "open_buffer_minutes", 0)
    raw_close_buffer = getattr(arguments, "close_buffer_minutes", 0)
    open_buffer_minutes = 0 if raw_open_buffer is None else raw_open_buffer
    close_buffer_minutes = 0 if raw_close_buffer is None else raw_close_buffer
    try:
        trading_window_evaluator = TradingWindowEvaluator(
            open_buffer_minutes=open_buffer_minutes,
            close_buffer_minutes=close_buffer_minutes,
        )
    except TradingWindowError as exc:
        raise ValueError(str(exc)) from exc
    raw_reserve_pct = getattr(arguments, "withdrawal_reserve_pct", Decimal("0"))
    if raw_reserve_pct is None:
        raw_reserve_pct = Decimal("0")
    try:
        withdrawal_reserve_pct = Decimal(str(raw_reserve_pct))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(
            "--withdrawal-reserve-pct must be a finite percentage in 0..50"
        ) from exc
    if (
        not withdrawal_reserve_pct.is_finite()
        or withdrawal_reserve_pct < Decimal("0")
        or withdrawal_reserve_pct > Decimal("50")
    ):
        raise ValueError("--withdrawal-reserve-pct must be between 0 and 50")
    if withdrawal_reserve_pct > Decimal("0"):
        if mode != "shadow":
            raise ValueError("--withdrawal-reserve-pct requires --mode shadow")
        if shadow_strategy not in ("low_turn_dual_trend", "strategy_k"):
            raise ValueError(
                "--withdrawal-reserve-pct requires --shadow-strategy "
                "low_turn_dual_trend or strategy_k"
            )
    if mode != "shadow" and universe is not None:
        raise ValueError("--universe requires --mode shadow")
    if mode != "shadow" and whole_shares_only:
        raise ValueError("--whole-shares-only requires --mode shadow")
    if mode != "shadow" and (
        market_inputs_dir is not None
        or shadow_observation_json is not None
        or shadow_observation_source is not None
    ):
        raise ValueError(
            "--market-inputs-dir and --shadow-observation-json require --mode shadow"
        )
    state_root = state_root_override or arguments.state_root
    if mode is not None:
        if arguments.demo != "pm1":
            raise ValueError("--mode cannot be combined with a diagnostic --demo")
        if mode == "simulation":
            from trading_bot.portfolio_manager.simulated_pilot import (
                build_operational_simulation_service,
            )

            service = build_operational_simulation_service(
                state_root=state_root or OPERATIONAL_SIMULATION_STATE_ROOT,
                research_interval=arguments.research_interval,
                synthetic_pilot_controller=synthetic_pilot_controller,
                fake_response=synthetic_pilot_fake_response,
            )
            service._trading_window_evaluator = trading_window_evaluator
            if strategy_pivot is not None:
                service._strategy_pivot = strategy_pivot
                service._snapshot = replace(
                    service._snapshot, strategy_pivot=strategy_pivot
                )
            return service
        if mode == "shadow":
            if (
                market_inputs_dir is None
                and shadow_observation_json is None
                and shadow_observation_source is None
            ):
                return _build_operational_research_service(
                    state_root=state_root or OPERATIONAL_SHADOW_STATE_ROOT,
                    research_interval=arguments.research_interval,
                    mode=mode,
                    trading_window_evaluator=trading_window_evaluator,
                    strategy_pivot=strategy_pivot,
                )
            return _build_operational_shadow_service(
                state_root=state_root or OPERATIONAL_SHADOW_STATE_ROOT,
                research_interval=arguments.research_interval,
                market_inputs_dir=market_inputs_dir,
                shadow_observation_json=shadow_observation_json,
                shadow_observation_source=shadow_observation_source,
                shadow_strategy=shadow_strategy,
                universe=universe,
                withdrawal_reserve_pct=withdrawal_reserve_pct,
                whole_shares_only=whole_shares_only,
                shadow_clock=shadow_clock,
                shadow_max_age_sessions=shadow_max_age_sessions,
                shadow_policy=shadow_policy,
                trading_window_evaluator=trading_window_evaluator,
                strategy_pivot=strategy_pivot,
            )
        return _build_operational_research_service(
            state_root=state_root or OPERATIONAL_RESEARCH_STATE_ROOT,
            research_interval=arguments.research_interval,
            mode=mode,
            trading_window_evaluator=trading_window_evaluator,
            strategy_pivot=strategy_pivot,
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
    *,
    state_root: str | Path,
    research_interval: float,
    mode: str,
    trading_window_evaluator: TradingWindowEvaluator | None = None,
    strategy_pivot: PivotAssessment | None = None,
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
        trading_window_evaluator=trading_window_evaluator,
        strategy_pivot=strategy_pivot,
    )


def _build_operational_shadow_service(
    *,
    state_root: str | Path,
    research_interval: float,
    market_inputs_dir: Path | None,
    shadow_observation_json: Path | None,
    shadow_observation_source: ShadowObservationSource | None,
    shadow_strategy: str,
    universe: str | None = None,
    withdrawal_reserve_pct: Decimal = Decimal("0"),
    whole_shares_only: bool = False,
    shadow_clock: Callable[[], datetime] | None,
    shadow_max_age_sessions: int,
    shadow_policy: RiskPolicy | None,
    trading_window_evaluator: TradingWindowEvaluator | None = None,
    strategy_pivot: PivotAssessment | None = None,
) -> PortfolioManagerApplicationService:
    """Build the disarmed READ_ONLY_SHADOW composition from admitted inputs."""
    from trading_bot.portfolio_manager.operational_composition import OperatingMode
    from trading_bot.portfolio_manager.operational_market_inputs import (
        admit_operational_market_input_packet,
        validate_operational_universe,
    )
    from trading_bot.portfolio_manager.pm_shadow_strategy import (
        A149ShadowEvaluationPipeline,
        A149ShadowStrategyPipeline,
        BalancedTop3ShadowEvaluationPipeline,
        BalancedTop3ShadowStrategyPipeline,
        LowTurnDualTrendShadowEvaluationPipeline,
        LowTurnDualTrendShadowStrategyPipeline,
        ShadowStrategyError,
        StrategyKShadowEvaluationPipeline,
        StrategyKShadowStrategyPipeline,
        low_turn_dual_trend_risk_policy,
        q2_confirmed_a149_reference,
        strategy_k_risk_policy,
    )
    from trading_bot.portfolio_manager.shadow_preview import (
        ShadowObservationSource,
        ShadowPreviewError,
        q6_accepted_account_scope_attestation,
    )

    if shadow_observation_json is not None and shadow_observation_source is not None:
        raise ValueError(
            "Specify either --shadow-observation-json or shadow_observation_source, "
            "not both"
        )
    if shadow_strategy not in (
        "a149",
        "balanced_top3",
        "low_turn_dual_trend",
        "strategy_k",
    ):
        raise ValueError(
            "shadow_strategy must be 'a149', 'balanced_top3', "
            "'low_turn_dual_trend', or 'strategy_k'"
        )
    if (
        not withdrawal_reserve_pct.is_finite()
        or withdrawal_reserve_pct < Decimal("0")
        or withdrawal_reserve_pct > Decimal("50")
    ):
        raise ValueError("--withdrawal-reserve-pct must be between 0 and 50")
    with localcontext() as ctx:
        ctx.prec = 28
        withdrawal_reserve_fraction = withdrawal_reserve_pct / Decimal("100")

    effective_clock = shadow_clock or (lambda: datetime.now(UTC))
    as_of_utc = normalize_utc(effective_clock(), "as_of_utc")

    parsed_universe = (
        None
        if universe is None
        else validate_operational_universe(
            [part.strip() for part in universe.split(",")]
        )
    )

    packet = None
    admission = None
    if market_inputs_dir is not None:
        admission, packet = admit_operational_market_input_packet(
            Path(market_inputs_dir)
            if isinstance(market_inputs_dir, str)
            else market_inputs_dir,
            as_of_utc=as_of_utc,
            max_age_sessions=shadow_max_age_sessions,
            expected_universe=parsed_universe,
        )
        market_inputs_admitted = True
    else:
        market_inputs_admitted = False

    attestation = q6_accepted_account_scope_attestation()
    binding = AccountBinding(attestation.account_fingerprint)

    if shadow_observation_source is not None:
        if not isinstance(shadow_observation_source, ShadowObservationSource):
            raise ShadowPreviewError("SHADOW_OBSERVATION_SOURCE_INVALID")
        if shadow_observation_source.account_binding != binding:
            raise ShadowPreviewError("ACCOUNT_BINDING_MISMATCH")
        if shadow_observation_source.attestation != attestation:
            raise ShadowPreviewError("ATTESTATION_INVALID")
        obs_source = shadow_observation_source
        obs_attested = True
    elif shadow_observation_json is not None:
        obs_source = ShadowObservationSource(
            account_binding=binding,
            attestation=attestation,
            observation_json_path=shadow_observation_json,
            clock=effective_clock,
            allow_live_positions=True,
        )
        obs_attested = True
    else:

        class _MissingShadowObservationSource:
            def observe(self):  # noqa: ANN202
                raise ShadowPreviewError("SHADOW_OBSERVATION_REQUIRED")

        obs_source = _MissingShadowObservationSource()
        obs_attested = False

    if market_inputs_admitted and obs_attested:
        assert packet is not None and admission is not None
        allow_fractional = not whole_shares_only
        loaded_market_quotes = None
        if shadow_observation_json is not None and shadow_strategy in (
            "balanced_top3",
            "low_turn_dual_trend",
            "strategy_k",
        ):
            import json as _json

            from trading_bot.portfolio_manager.live_shadow_capture import (
                load_market_quotes_from_capture_json,
            )

            try:
                _obs_raw = _json.loads(
                    Path(shadow_observation_json).read_text(encoding="utf-8")
                )
            except (OSError, _json.JSONDecodeError):
                _obs_raw = None
            if isinstance(_obs_raw, dict) and _obs_raw.get("market_quote_payloads"):
                loaded_market_quotes = (
                    load_market_quotes_from_capture_json(shadow_observation_json)
                    or None
                )
        if shadow_strategy == "balanced_top3":
            eval_pipeline = BalancedTop3ShadowEvaluationPipeline(
                BalancedTop3ShadowStrategyPipeline(
                    packet,
                    admission,
                    policy=shadow_policy,
                    allow_fractional_shares=allow_fractional,
                    market_quotes=loaded_market_quotes,
                ),
                account_binding=binding,
                attestation=attestation,
            )
        elif shadow_strategy == "low_turn_dual_trend":
            effective_policy = (
                shadow_policy
                if shadow_policy is not None
                else low_turn_dual_trend_risk_policy(
                    withdrawal_reserve_fraction=withdrawal_reserve_fraction
                )
            )
            eval_pipeline = LowTurnDualTrendShadowEvaluationPipeline(
                LowTurnDualTrendShadowStrategyPipeline(
                    packet,
                    admission,
                    policy=effective_policy,
                    withdrawal_reserve_fraction=withdrawal_reserve_fraction,
                    allow_fractional_shares=allow_fractional,
                    market_quotes=loaded_market_quotes,
                ),
                account_binding=binding,
                attestation=attestation,
            )
        elif shadow_strategy == "strategy_k":
            effective_policy = (
                shadow_policy
                if shadow_policy is not None
                else strategy_k_risk_policy(
                    withdrawal_reserve_fraction=withdrawal_reserve_fraction
                )
            )
            eval_pipeline = StrategyKShadowEvaluationPipeline(
                StrategyKShadowStrategyPipeline(
                    packet,
                    admission,
                    policy=effective_policy,
                    withdrawal_reserve_fraction=withdrawal_reserve_fraction,
                    allow_fractional_shares=allow_fractional,
                    market_quotes=loaded_market_quotes,
                ),
                account_binding=binding,
                attestation=attestation,
            )
        else:
            eval_pipeline = A149ShadowEvaluationPipeline(
                A149ShadowStrategyPipeline(
                    packet,
                    admission,
                    q2_confirmed_a149_reference(),
                    policy=shadow_policy,
                ),
                account_binding=binding,
                attestation=attestation,
            )
    else:

        class _IncompleteShadowPipeline:
            def __call__(self, observation, *, decision_at):  # noqa: ANN001, ANN202
                raise ShadowStrategyError("SHADOW_GATES_INCOMPLETE")

        eval_pipeline = _IncompleteShadowPipeline()

    return PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=state_root,
        observation_source=obs_source,
        pipeline=eval_pipeline,
        research_interval=research_interval,
        state_store=PortfolioManagerStore(state_root, binding.fingerprint),
        clock=effective_clock,
        operating_mode=OperatingMode.READ_ONLY_SHADOW,
        synthetic_pilot_controller=None,
        shadow_observation_attested=obs_attested,
        shadow_market_inputs_admitted=market_inputs_admitted,
        trading_window_evaluator=trading_window_evaluator,
        strategy_pivot=strategy_pivot,
    )


def build_application_window(
    service: PortfolioManagerApplicationService,
    *,
    demo_mode: str | None = None,
    theme: str = "light",
    data_root: str | Path | None = None,
    preferences=None,  # noqa: ANN001
    auto_refresh_fn=None,  # noqa: ANN001
    oauth_reconnect_fn=None,  # noqa: ANN001
    standby_clock=None,  # noqa: ANN001
) -> PortfolioManagerWindow:
    """Choose the operating desktop or an explicit compatibility diagnostic."""
    if theme not in {"light", "dark"}:
        raise ValueError("theme must be 'light' or 'dark'")
    if demo_mode is None:
        from trading_bot.portfolio_manager.operational_window import (
            PortfolioManagerWindow as OperationalWindow,
        )

        return OperationalWindow(
            service,
            theme=theme,
            data_root=data_root,
            preferences=preferences,
            auto_refresh_fn=auto_refresh_fn,
            oauth_reconnect_fn=oauth_reconnect_fn,
            standby_clock=standby_clock,
        )
    from trading_bot.portfolio_manager.window import PortfolioManagerWindow

    return PortfolioManagerWindow(service, demo_mode=demo_mode)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if arguments.demo == "a149" and arguments.state_root is None:
        parser.error("--state-root is required when --demo a149 is selected")
    if arguments.mode is not None:
        if arguments.mode == "simulation":
            default_state_root = OPERATIONAL_SIMULATION_STATE_ROOT
        elif arguments.mode == "shadow":
            default_state_root = OPERATIONAL_SHADOW_STATE_ROOT
        else:
            default_state_root = OPERATIONAL_RESEARCH_STATE_ROOT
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

    from trading_bot.portfolio_manager.gui_preferences import (
        GuiPreferencesError,
        load_preferences,
    )
    from trading_bot.portfolio_manager.live_shadow_capture import (
        LiveShadowCaptureError,
    )
    from trading_bot.portfolio_manager.operational_market_inputs import (
        OperationalMarketInputError,
    )
    from trading_bot.portfolio_manager.pm_shadow_strategy import ShadowStrategyError
    from trading_bot.portfolio_manager.shadow_preview import ShadowPreviewError

    data_root = getattr(arguments, "data_root", None)
    loaded_preferences = None
    effective_theme = arguments.theme
    if data_root is not None:
        if not data_root.is_absolute() or data_root.drive.casefold() != "f:":
            print(
                "Portfolio Manager --data-root must be an absolute path on F:",
                file=sys.stderr,
            )
            return 2
        try:
            loaded_preferences = load_preferences(data_root)
        except GuiPreferencesError as error:
            print(str(error), file=sys.stderr)
            return 2
        if argv is None or "--theme" not in argv:
            effective_theme = loaded_preferences.theme

    try:
        service = build_application_service(arguments, state_root_override=state_root)
    except (
        ValueError,
        LiveShadowCaptureError,
        OperationalMarketInputError,
        ShadowPreviewError,
        ShadowStrategyError,
    ) as error:
        print(str(error), file=sys.stderr)
        return 2
    application = QApplication.instance() or QApplication([])
    application.setApplicationName("AI Trading Bot Portfolio Manager")
    try:
        with PortfolioManagerStateLock(service.state_path):
            window = build_application_window(
                service,
                demo_mode=arguments.demo if arguments.mode is None else None,
                theme=effective_theme,
                data_root=data_root,
                preferences=loaded_preferences,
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
