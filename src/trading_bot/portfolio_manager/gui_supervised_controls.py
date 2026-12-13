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

from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.gui_preferences import resolve_data_dirs
from trading_bot.portfolio_manager.supervised_pilot_cli import (
    PILOT_HARD_MAX_ORDER_NOTIONAL,
    PILOT_HARD_MAX_ORDERS_PER_SESSION,
    PILOT_HARD_MAX_SESSION_NOTIONAL,
    VALID_STRATEGIES,
    SupervisedPilotCliError,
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
    open_buffer_minutes: int = 5
    close_buffer_minutes: int = 5
    poll_interval_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.strategy not in VALID_STRATEGIES:
            raise GuiSupervisedControlError(f"UNSUPPORTED_STRATEGY:{self.strategy}")
        if (
            not isinstance(self.max_order_notional, Decimal)
            or not self.max_order_notional.is_finite()
            or self.max_order_notional <= Decimal("0")
            or self.max_order_notional > PILOT_HARD_MAX_ORDER_NOTIONAL
        ):
            raise GuiSupervisedControlError("MAX_ORDER_NOTIONAL_OUT_OF_BOUNDS")
        if (
            not isinstance(self.max_session_notional, Decimal)
            or not self.max_session_notional.is_finite()
            or self.max_session_notional <= Decimal("0")
            or self.max_session_notional > PILOT_HARD_MAX_SESSION_NOTIONAL
        ):
            raise GuiSupervisedControlError("MAX_SESSION_NOTIONAL_OUT_OF_BOUNDS")
        if self.max_order_notional > self.max_session_notional:
            raise GuiSupervisedControlError("ORDER_CAP_EXCEEDS_SESSION_CAP")
        if type(self.max_orders_per_session) is not int or not (
            1 <= self.max_orders_per_session <= PILOT_HARD_MAX_ORDERS_PER_SESSION
        ):
            raise GuiSupervisedControlError("MAX_ORDERS_PER_SESSION_OUT_OF_BOUNDS")
        if type(self.whole_shares_only) is not bool:
            raise GuiSupervisedControlError("INVALID_WHOLE_SHARES_ONLY")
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

    phrase = expected_prime_live_phrase(
        config.strategy,
        max_order_notional=config.max_order_notional,
        max_session_notional=config.max_session_notional,
        target_session_date=target_session,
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
    return run_supervised_pilot(
        action="cancel-open-bot-orders",
        state_root=dirs.state_dir,
        owner_live_consent=True,
        actor=actor,
        transport=transport,
        now_utc=now_utc,
    )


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
    try:
        return run_supervised_pilot(
            action="prime-live",
            state_root=dirs.state_dir,
            strategy=config.strategy,
            whole_shares_only=config.whole_shares_only,
            max_order_notional=config.max_order_notional,
            max_session_notional=config.max_session_notional,
            max_orders_per_session=config.max_orders_per_session,
            open_buffer_minutes=config.open_buffer_minutes,
            close_buffer_minutes=config.close_buffer_minutes,
            execute_live_orders=True,
            owner_live_consent=True,
            live_order_dispatch_enabled=True,
            actor=actor,
            transport=transport,
            confirm_prime_fn=lambda _req, _ctx: confirmed_phrase.strip(),
            clock=clock,
            sleep_fn=sleep_fn,
            poll_interval_seconds=config.poll_interval_seconds,
            work_dir=dirs.runs_dir / "primed-live",
            refresh_inputs_fn=refresh_inputs_fn,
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
]
