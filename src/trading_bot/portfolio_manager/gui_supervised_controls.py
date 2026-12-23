"""Fail-closed GUI bridge for bounded supervised live pilot and kill-switch actions.

Wraps ``supervised_pilot_cli.run_supervised_pilot`` so the desktop UI enforces
the exact same hard notional ceilings, NYSE trading-window checks, durable
kill switch, and exact typed confirmation phrases as the CLI.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.bot_isolation import (
    INTRADAY_BOT2_DEFAULT_DATA_ROOT,
)
from trading_bot.portfolio_manager.gui_preferences import (
    VALID_PEER_BOT_RESERVE_MODES,
    resolve_data_dirs,
)
from trading_bot.portfolio_manager.live_graduation_policy import (
    SCALED_HARD_MAX_ORDER_NOTIONAL,
    SCALED_HARD_MAX_ORDERS_PER_SESSION,
    SCALED_HARD_MAX_SESSION_NOTIONAL,
    LiveGraduationPolicy,
    LivePolicyTier,
)
from trading_bot.portfolio_manager.live_shadow_capture import (
    _build_default_windows_transport,
    capture_live_shadow_observation_json,
    q6_accepted_account_scope_attestation,
)
from trading_bot.portfolio_manager.models import AccountBinding, PortfolioObservation
from trading_bot.portfolio_manager.pm_shadow_strategy import (
    LOW_TURN_DUAL_TREND_UNIVERSE,
    STRATEGY_K_UNIVERSE,
)
from trading_bot.portfolio_manager.shadow_preview import (
    load_shadow_observation_from_json,
)
from trading_bot.portfolio_manager.supervised_execution import (
    KillSwitchState,
    SupervisedExecutionError,
    SupervisedExecutionStore,
)
from trading_bot.portfolio_manager.supervised_pilot_cli import (
    DEFAULT_MIN_TRADE_NOTIONAL,
    PILOT_HARD_MAX_ORDER_NOTIONAL,
    PILOT_HARD_MAX_ORDERS_PER_SESSION,
    PILOT_HARD_MAX_SESSION_NOTIONAL,
    VALID_STRATEGIES,
    SupervisedPilotCliError,
    _build_default_windows_adapter,
    expected_prime_live_phrase,
    run_supervised_pilot,
)
from trading_bot.portfolio_manager.trading_window import TradingWindowEvaluator


class GuiSupervisedControlError(RuntimeError):
    """Fail-closed error for invalid supervised GUI control configuration."""


@dataclass(frozen=True, slots=True)
class SupervisedPilotGuiConfig:
    """Validated bounded configuration for in-app supervised live pilot actions."""

    strategy: str = "low_turn_dual_trend"
    max_order_notional: Decimal = Decimal("50.00")
    max_session_notional: Decimal = Decimal("100.00")
    max_orders_per_session: int = 2
    whole_shares_only: bool = False
    min_trade_notional: Decimal = DEFAULT_MIN_TRADE_NOTIONAL
    open_buffer_minutes: int = 5
    close_buffer_minutes: int = 5
    poll_interval_seconds: float = 30.0
    graduation_policy: LiveGraduationPolicy | None = None
    withdrawal_reserve_pct: Decimal = Decimal("0")
    peer_bot_reserve_mode: str = "auto_bot2"
    peer_bot_reserve_pct: Decimal = Decimal("0")
    peer_bot_reserve_cap_usd: Decimal | None = None
    bot2_data_root: Path = INTRADAY_BOT2_DEFAULT_DATA_ROOT

    def __post_init__(self) -> None:
        if self.strategy not in VALID_STRATEGIES:
            raise GuiSupervisedControlError(f"UNSUPPORTED_STRATEGY:{self.strategy}")
        if self.graduation_policy is not None and not isinstance(
            self.graduation_policy, LiveGraduationPolicy
        ):
            raise GuiSupervisedControlError("INVALID_GRADUATION_POLICY")
        scaled = (
            self.graduation_policy is not None
            and self.graduation_policy.tier is LivePolicyTier.SCALED_PORTFOLIO
        )
        hard_order = (
            SCALED_HARD_MAX_ORDER_NOTIONAL if scaled else PILOT_HARD_MAX_ORDER_NOTIONAL
        )
        hard_session = (
            SCALED_HARD_MAX_SESSION_NOTIONAL
            if scaled
            else PILOT_HARD_MAX_SESSION_NOTIONAL
        )
        hard_orders = (
            SCALED_HARD_MAX_ORDERS_PER_SESSION
            if scaled
            else PILOT_HARD_MAX_ORDERS_PER_SESSION
        )
        if (
            not isinstance(self.max_order_notional, Decimal)
            or not self.max_order_notional.is_finite()
            or self.max_order_notional <= Decimal("0")
            or self.max_order_notional > hard_order
        ):
            raise GuiSupervisedControlError("MAX_ORDER_NOTIONAL_OUT_OF_BOUNDS")
        if (
            not isinstance(self.max_session_notional, Decimal)
            or not self.max_session_notional.is_finite()
            or self.max_session_notional <= Decimal("0")
            or self.max_session_notional > hard_session
        ):
            raise GuiSupervisedControlError("MAX_SESSION_NOTIONAL_OUT_OF_BOUNDS")
        if self.max_order_notional > self.max_session_notional:
            raise GuiSupervisedControlError("ORDER_CAP_EXCEEDS_SESSION_CAP")
        if type(self.max_orders_per_session) is not int or not (
            1 <= self.max_orders_per_session <= hard_orders
        ):
            raise GuiSupervisedControlError("MAX_ORDERS_PER_SESSION_OUT_OF_BOUNDS")
        if type(self.whole_shares_only) is not bool:
            raise GuiSupervisedControlError("INVALID_WHOLE_SHARES_ONLY")
        if (
            not isinstance(self.min_trade_notional, Decimal)
            or not self.min_trade_notional.is_finite()
            or self.min_trade_notional < Decimal("1.00")
            or self.min_trade_notional > self.max_order_notional
        ):
            raise GuiSupervisedControlError("MIN_TRADE_NOTIONAL_OUT_OF_BOUNDS")
        if (
            not isinstance(self.withdrawal_reserve_pct, Decimal)
            or not self.withdrawal_reserve_pct.is_finite()
            or self.withdrawal_reserve_pct < Decimal("0")
            or self.withdrawal_reserve_pct > Decimal("50")
        ):
            raise GuiSupervisedControlError("WITHDRAWAL_RESERVE_PCT_OUT_OF_BOUNDS")
        if self.peer_bot_reserve_mode not in VALID_PEER_BOT_RESERVE_MODES:
            raise GuiSupervisedControlError("INVALID_PEER_BOT_RESERVE_MODE")
        if (
            not isinstance(self.peer_bot_reserve_pct, Decimal)
            or not self.peer_bot_reserve_pct.is_finite()
            or self.peer_bot_reserve_pct < Decimal("0")
            or self.peer_bot_reserve_pct > Decimal("90")
        ):
            raise GuiSupervisedControlError("PEER_BOT_RESERVE_PCT_OUT_OF_BOUNDS")
        if self.peer_bot_reserve_cap_usd is not None and (
            not isinstance(self.peer_bot_reserve_cap_usd, Decimal)
            or not self.peer_bot_reserve_cap_usd.is_finite()
            or self.peer_bot_reserve_cap_usd <= Decimal("0")
        ):
            raise GuiSupervisedControlError("PEER_BOT_RESERVE_CAP_USD_OUT_OF_BOUNDS")
        if type(self.open_buffer_minutes) is not int or not (
            0 <= self.open_buffer_minutes <= 179
        ):
            raise GuiSupervisedControlError("OPEN_BUFFER_MINUTES_OUT_OF_BOUNDS")
        if type(self.close_buffer_minutes) is not int or not (
            0 <= self.close_buffer_minutes <= 179
        ):
            raise GuiSupervisedControlError("CLOSE_BUFFER_MINUTES_OUT_OF_BOUNDS")
        if (
            isinstance(self.poll_interval_seconds, bool)
            or not isinstance(self.poll_interval_seconds, (int, float))
            or self.poll_interval_seconds <= 0.0
        ):
            raise GuiSupervisedControlError("POLL_INTERVAL_OUT_OF_BOUNDS")


def compute_prime_live_confirmation(
    config: SupervisedPilotGuiConfig,
    *,
    now_utc: datetime | None = None,
) -> tuple[date, str]:
    """Return ``(target_session_date, required_phrase)`` for in-app priming."""
    if not isinstance(config, SupervisedPilotGuiConfig):
        raise TypeError("config must be SupervisedPilotGuiConfig")
    current_utc = normalize_utc(
        datetime.now(UTC) if now_utc is None else now_utc,
        field_name="now_utc",
    )
    evaluator = TradingWindowEvaluator(
        open_buffer_minutes=config.open_buffer_minutes,
        close_buffer_minutes=config.close_buffer_minutes,
    )
    assessment = evaluator.evaluate(current_utc)
    if assessment.is_within_trading_window and assessment.session_date is not None:
        target_session = assessment.session_date
    elif assessment.next_window_open_utc is not None:
        next_assessment = evaluator.evaluate(assessment.next_window_open_utc)
        if next_assessment.session_date is None:
            raise GuiSupervisedControlError("TARGET_SESSION_UNAVAILABLE")
        target_session = next_assessment.session_date
    else:
        raise GuiSupervisedControlError("TARGET_SESSION_UNAVAILABLE")

    scaled = (
        config.graduation_policy is not None
        and config.graduation_policy.tier is LivePolicyTier.SCALED_PORTFOLIO
    )
    phrase = expected_prime_live_phrase(
        config.strategy,
        max_order_notional=config.max_order_notional,
        max_session_notional=config.max_session_notional,
        target_session_date=target_session,
        hard_max_order_notional=(
            SCALED_HARD_MAX_ORDER_NOTIONAL if scaled else PILOT_HARD_MAX_ORDER_NOTIONAL
        ),
        hard_max_session_notional=(
            SCALED_HARD_MAX_SESSION_NOTIONAL
            if scaled
            else PILOT_HARD_MAX_SESSION_NOTIONAL
        ),
    )
    return target_session, phrase


def engage_pilot_kill_switch(
    data_root: str | Path,
    *,
    reason: str = "Desktop operator emergency kill switch",
    actor: str = "owner",
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Persist durable kill switch in ``data_root/state`` with zero broker calls."""
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()
    return run_supervised_pilot(
        action="engage-kill-switch",
        state_root=dirs.state_dir,
        kill_switch_reason=reason,
        actor=actor,
        now_utc=now_utc,
    )


def read_pilot_kill_switch_state(data_root: str | Path) -> KillSwitchState:
    """Read the durable pilot kill-switch state from ``data_root/state``."""
    dirs = resolve_data_dirs(data_root)
    attestation = q6_accepted_account_scope_attestation()
    store = SupervisedExecutionStore(dirs.state_dir, attestation.account_fingerprint)
    return store.kill_switch_state()


def reset_pilot_kill_switch(
    data_root: str | Path,
    *,
    actor: str = "owner",
    now_utc: datetime | None = None,
) -> KillSwitchState:
    """Clear the durable pilot kill switch (fail-closed if ambiguous hold active)."""
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()
    attestation = q6_accepted_account_scope_attestation()
    store = SupervisedExecutionStore(dirs.state_dir, attestation.account_fingerprint)
    at_utc = normalize_utc(
        datetime.now(UTC) if now_utc is None else now_utc,
        field_name="now_utc",
    )
    try:
        return store.reset_kill_switch(actor=actor, at=at_utc)
    except SupervisedExecutionError as exc:
        raise GuiSupervisedControlError(str(exc)) from exc


def _extract_verified_account_number(
    obs_path: Path, expected_fingerprint: str
) -> str | None:
    from trading_bot.portfolio_manager.supervised_pilot_cli import (
        extract_verified_account_number_from_observation,
    )

    return extract_verified_account_number_from_observation(
        obs_path, expected_fingerprint
    )


def _resolve_account_number_from_runs_dir(runs_dir: Path, fingerprint: str) -> str:
    if not runs_dir.is_dir():
        raise SupervisedPilotCliError("ACCOUNT_NUMBER_RESOLVER_UNAVAILABLE")
    raw_candidates = [
        *runs_dir.rglob("observation.json"),
        *runs_dir.rglob("rh-shadow-observation.json"),
    ]
    candidates = sorted(
        raw_candidates,
        key=lambda p: p.stat().st_mtime if p.is_file() else 0.0,
        reverse=True,
    )
    for obs_path in candidates:
        raw = _extract_verified_account_number(obs_path, fingerprint)
        if raw is not None:
            return raw
    raise SupervisedPilotCliError("ACCOUNT_NUMBER_RESOLVER_UNAVAILABLE")


def _build_gui_windows_transport(runs_dir: Path):  # noqa: ANN202
    attestation = q6_accepted_account_scope_attestation()
    binding = AccountBinding(attestation.account_fingerprint)
    return _build_default_windows_adapter(
        account_binding=binding,
        account_number_resolver=lambda fp: _resolve_account_number_from_runs_dir(
            runs_dir, fp
        ),
    )


def _build_gui_readonly_observer(
    *,
    runs_dir: Path,
    strategy: str,
) -> Callable[[], PortfolioObservation]:
    """Build a strictly read-only Robinhood observer for post-dispatch polling."""
    attestation = q6_accepted_account_scope_attestation()
    binding = AccountBinding(attestation.account_fingerprint)
    symbols: tuple[str, ...] = (
        STRATEGY_K_UNIVERSE
        if strategy == "strategy_k"
        else LOW_TURN_DUAL_TREND_UNIVERSE
    )
    poll_dir = runs_dir / "primed-live" / "lifecycle-polls"

    def _observe() -> PortfolioObservation:
        poll_dir.mkdir(parents=True, exist_ok=True)
        out_file = poll_dir / f"poll-{uuid4().hex}.json"
        ro_transport = _build_default_windows_transport()
        capture_live_shadow_observation_json(
            output_file=out_file,
            transport=ro_transport,
            symbols=symbols,
        )
        return load_shadow_observation_from_json(
            out_file,
            account_binding=binding,
            attestation=attestation,
        )

    return _observe


def cancel_pilot_open_orders(
    data_root: str | Path,
    *,
    actor: str = "owner",
    transport=None,  # noqa: ANN001
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Cancel open bot-placed orders under explicit owner consent."""
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()
    active_transport = (
        transport
        if transport is not None
        else _build_gui_windows_transport(dirs.runs_dir)
    )
    try:
        return run_supervised_pilot(
            action="cancel-open-bot-orders",
            state_root=dirs.state_dir,
            owner_live_consent=True,
            actor=actor,
            transport=active_transport,
            now_utc=now_utc,
        )
    except SupervisedPilotCliError as exc:
        raise GuiSupervisedControlError(str(exc)) from exc


def execute_pilot_prime_live(
    data_root: str | Path,
    config: SupervisedPilotGuiConfig,
    *,
    confirmed_phrase: str,
    actor: str = "owner",
    transport=None,  # noqa: ANN001
    clock: Callable[[], datetime] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    refresh_inputs_fn=None,  # noqa: ANN001
    observe_after_dispatch_fn: Callable[[], PortfolioObservation] | None = None,
    monitor_lifecycle: bool | None = None,
) -> dict[str, object]:
    """Run ``prime-live`` only after verifying the operator's exact phrase."""
    if not isinstance(config, SupervisedPilotGuiConfig):
        raise TypeError("config must be SupervisedPilotGuiConfig")
    current_utc = datetime.now(UTC) if clock is None else clock()
    _target_session, required_phrase = compute_prime_live_confirmation(
        config, now_utc=current_utc
    )
    if not isinstance(confirmed_phrase, str) or (
        confirmed_phrase.strip() != required_phrase
    ):
        raise GuiSupervisedControlError("CONFIRMATION_PHRASE_MISMATCH")

    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()
    using_live_transport = transport is None
    active_transport = (
        _build_gui_windows_transport(dirs.runs_dir)
        if using_live_transport
        else transport
    )
    effective_observer = observe_after_dispatch_fn
    if effective_observer is None and using_live_transport:
        effective_observer = _build_gui_readonly_observer(
            runs_dir=dirs.runs_dir,
            strategy=config.strategy,
        )
    effective_monitor = (
        effective_observer is not None
        if monitor_lifecycle is None
        else bool(monitor_lifecycle)
    )
    try:
        return run_supervised_pilot(
            action="prime-live",
            state_root=dirs.state_dir,
            strategy=config.strategy,
            allow_fractional_shares=not config.whole_shares_only,
            max_order_notional=config.max_order_notional,
            max_session_notional=config.max_session_notional,
            max_orders_per_session=config.max_orders_per_session,
            min_trade_notional=config.min_trade_notional,
            open_buffer_minutes=config.open_buffer_minutes,
            close_buffer_minutes=config.close_buffer_minutes,
            execute_live_orders=True,
            owner_live_consent=True,
            live_order_dispatch_enabled=True,
            actor=actor,
            transport=active_transport,
            confirm_prime_fn=lambda _req, _ctx: confirmed_phrase.strip(),
            clock=clock,
            sleep_fn=sleep_fn,
            poll_interval_seconds=config.poll_interval_seconds,
            work_dir=dirs.runs_dir / "primed-live",
            refresh_inputs_fn=refresh_inputs_fn,
            monitor_lifecycle=effective_monitor,
            observe_after_dispatch_fn=effective_observer,
            graduation_policy=config.graduation_policy,
            withdrawal_reserve_pct=config.withdrawal_reserve_pct,
            peer_bot_reserve_mode=config.peer_bot_reserve_mode,
            peer_bot_reserve_pct=config.peer_bot_reserve_pct,
            peer_bot_reserve_cap_usd=config.peer_bot_reserve_cap_usd,
            bot2_data_root=config.bot2_data_root,
        )
    except SupervisedPilotCliError as exc:
        raise GuiSupervisedControlError(str(exc)) from exc


__all__ = [
    "GuiSupervisedControlError",
    "PILOT_HARD_MAX_ORDER_NOTIONAL",
    "PILOT_HARD_MAX_ORDERS_PER_SESSION",
    "PILOT_HARD_MAX_SESSION_NOTIONAL",
    "SupervisedPilotGuiConfig",
    "cancel_pilot_open_orders",
    "compute_prime_live_confirmation",
    "engage_pilot_kill_switch",
    "execute_pilot_prime_live",
    "read_pilot_kill_switch_state",
    "reset_pilot_kill_switch",
]
