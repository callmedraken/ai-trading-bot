"""Strictly bounded, fail-closed supervised live-pilot operator CLI.

Supports six explicit operator actions:
- ``review-only`` (default): offline packet admission, shadow observation and
  live quote loading, strategy preview, pilot intent construction, trading
  window / kill-switch / reconciliation checks, and optional read-only
  ``review_equity_order`` preview (never places orders).
- ``execute-live``: fails closed unless all three explicit consent flags
  (``--execute-live-orders``, ``--owner-live-consent``,
  ``--live-order-dispatch-enabled``), active NYSE trading window, disarmed kill
  switch, clean reconciliation, hard micro-pilot notional/order ceilings, and
  per-order exact interactive confirmation phrase all pass.
- ``prime-review``: off-hours standby loop that wakes on the next NYSE trading
  window, refreshes fresh market inputs and quotes, and executes read-only
  broker review with zero live orders.
- ``prime-live``: off-hours pre-authorized standby loop that validates all
  three consent flags, hard caps, and exact priming confirmation phrase before
  entering standby, checks the kill switch on every poll tick, fails closed if
  the primed session expires, and executes bounded live orders on wake.
- ``engage-kill-switch``: persists the durable kill switch in
  ``SupervisedExecutionStore`` with zero broker calls.
- ``cancel-open-bot-orders``: cancels only tracked bot orders via
  ``SupervisedExecutionCoordinator`` (requires ``--owner-live-consent``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Final
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from trading_bot.portfolio_manager.live_graduation_policy import (
        LiveGraduationPolicy,
    )

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.bot_isolation import (
    INTRADAY_BOT2_DEFAULT_DATA_ROOT,
    SHARED_ORDER_REGISTRY_ROOT,
    BotId,
    BotIsolationError,
    SharedOrderOwnershipRegistry,
    build_bot1_sleeve_adjusted_snapshot,
    load_bot2_open_lot_quantities,
    resolve_peer_bot_reserve,
)
from trading_bot.portfolio_manager.live_order_lifecycle import (
    LiveOrderLifecycleMonitor,
    LiveOrderLifecyclePolicy,
)
from trading_bot.portfolio_manager.live_shadow_capture import (
    LiveShadowCaptureError,
    align_decision_clock_for_broker_skew,
    load_market_quotes_from_capture_json,
)
from trading_bot.portfolio_manager.models import AccountBinding, PortfolioObservation
from trading_bot.portfolio_manager.operational_market_inputs import (
    OperationalMarketInputError,
    admit_operational_market_input_packet,
)
from trading_bot.portfolio_manager.pm_shadow_strategy import (
    LOW_TURN_DUAL_TREND_UNIVERSE,
    STRATEGY_K_UNIVERSE,
    BalancedTop3ShadowStrategyPipeline,
    LowTurnDualTrendShadowStrategyPipeline,
    ShadowStrategyError,
    StrategyKShadowStrategyPipeline,
    low_turn_dual_trend_risk_policy,
    strategy_k_risk_policy,
)
from trading_bot.portfolio_manager.risk import RiskDisposition, RiskPolicy
from trading_bot.portfolio_manager.shadow_preview import (
    ShadowObservationAttestation,
    ShadowPreviewError,
    ShadowRiskPreview,
    adopt_shadow_observation,
    load_shadow_observation_from_json,
    q6_accepted_account_scope_attestation,
)
from trading_bot.portfolio_manager.supervised_execution import (
    BrokerExecutionTransport,
    SupervisedExecutionCoordinator,
    SupervisedExecutionError,
    SupervisedExecutionPolicy,
    SupervisedExecutionStore,
    SupervisedOrderIntent,
)
from trading_bot.portfolio_manager.supervised_robinhood_adapter import (
    RobinhoodLimitOrderExecutionAdapter,
    RobinhoodLimitOrderLiveTransport,
)
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowAssessment,
    TradingWindowError,
    TradingWindowEvaluator,
    TradingWindowState,
)

PILOT_HARD_MAX_ORDER_NOTIONAL: Final[Decimal] = Decimal("250.00")
PILOT_HARD_MAX_SESSION_NOTIONAL: Final[Decimal] = Decimal("500.00")
PILOT_HARD_MAX_ORDERS_PER_SESSION: Final[int] = 4

DEFAULT_MAX_ORDER_NOTIONAL: Final[Decimal] = Decimal("50.00")
DEFAULT_MAX_SESSION_NOTIONAL: Final[Decimal] = Decimal("100.00")
DEFAULT_MAX_ORDERS_PER_SESSION: Final[int] = 2
DEFAULT_MIN_TRADE_NOTIONAL: Final[Decimal] = Decimal("1.00")
DEFAULT_OPEN_BUFFER_MINUTES: Final[int] = 5
DEFAULT_CLOSE_BUFFER_MINUTES: Final[int] = 5
DEFAULT_POLL_INTERVAL_SECONDS: Final[float] = 30.0
DEFAULT_REDIRECT_URI: Final[str] = "http://127.0.0.1:8765/robinhood/callback"

_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")

VALID_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        "review-only",
        "execute-live",
        "prime-review",
        "prime-live",
        "engage-kill-switch",
        "cancel-open-bot-orders",
    }
)
VALID_STRATEGIES: Final[frozenset[str]] = frozenset(
    {
        "low_turn_dual_trend",
        "strategy_k",
        "balanced_top3",
    }
)

_ZERO: Final[Decimal] = Decimal("0")
_CENT: Final[Decimal] = Decimal("0.01")
_MIN_FRACTIONAL_DOLLAR: Final[Decimal] = Decimal("1.00")
_TEN_THOUSAND: Final[Decimal] = Decimal("10000")
_HEX64: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_PILOT_NAMESPACE: Final[UUID] = UUID("3a7c9e10-5b2d-5e84-a1c6-9f4e2d8b7a53")


class SupervisedPilotCliError(RuntimeError):
    """Fail-closed error for supervised live-pilot CLI validation and gating."""


class _DisarmedNoOpTransport:
    """Sentinel transport used in disarmed review-only mode with zero broker calls."""

    def review_equity_order(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        raise SupervisedPilotCliError("BROKER_TRANSPORT_DISARMED")

    def place_equity_order(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        raise SupervisedPilotCliError("BROKER_TRANSPORT_DISARMED")

    def cancel_equity_order(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        raise SupervisedPilotCliError("BROKER_TRANSPORT_DISARMED")


def _require_hex64(value: object, field_name: str) -> str:
    if not isinstance(value, str) or _HEX64.fullmatch(value) is None:
        raise SupervisedPilotCliError(f"INVALID_{field_name.upper()}")
    return value


def _validate_positive_decimal(
    value: object, field_name: str, *, hard_max: Decimal
) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value <= _ZERO:
        raise SupervisedPilotCliError(f"INVALID_{field_name.upper()}")
    if value > hard_max:
        raise SupervisedPilotCliError(f"{field_name.upper()}_EXCEEDS_PILOT_HARD_CAP")
    return value


def _pilot_uuid5(kind: str, material: tuple[str, ...]) -> str:
    payload = "|".join((kind, *material))
    return str(uuid5(_PILOT_NAMESPACE, payload))


def expected_confirmation_phrase(intent: SupervisedOrderIntent) -> str:
    """Return the exact interactive confirmation phrase required for one intent."""
    if not isinstance(intent, SupervisedOrderIntent):
        raise TypeError("intent must be a SupervisedOrderIntent")
    if intent.order_type == "market":
        assert intent.dollar_amount is not None
        return f"APPROVE LIVE ORDER {intent.symbol.value} ${intent.dollar_amount:.2f}"
    assert intent.quantity is not None and intent.limit_price is not None
    return (
        f"APPROVE LIVE ORDER {intent.symbol.value} "
        f"{intent.quantity}@${intent.limit_price:.2f}"
    )


def expected_prime_live_phrase(
    strategy: str,
    *,
    max_order_notional: Decimal,
    max_session_notional: Decimal,
    target_session_date: date,
    hard_max_order_notional: Decimal = PILOT_HARD_MAX_ORDER_NOTIONAL,
    hard_max_session_notional: Decimal = PILOT_HARD_MAX_SESSION_NOTIONAL,
) -> str:
    """Return the exact priming confirmation phrase required for prime-live."""
    if strategy not in VALID_STRATEGIES:
        raise SupervisedPilotCliError(f"UNSUPPORTED_STRATEGY:{strategy}")
    order_cap = _validate_positive_decimal(
        max_order_notional,
        "max_order_notional",
        hard_max=hard_max_order_notional,
    )
    session_cap = _validate_positive_decimal(
        max_session_notional,
        "max_session_notional",
        hard_max=hard_max_session_notional,
    )
    if not isinstance(target_session_date, date) or isinstance(
        target_session_date, datetime
    ):
        raise SupervisedPilotCliError("INVALID_TARGET_SESSION_DATE")
    return (
        f"PRIME LIVE PILOT {strategy} "
        f"MAX_ORDER=${order_cap:.2f} "
        f"MAX_SESSION=${session_cap:.2f} "
        f"SESSION={target_session_date.isoformat()}"
    )


def _resolve_target_session_date(assessment: TradingWindowAssessment) -> date:
    if (
        assessment.state
        in {TradingWindowState.PRE_MARKET, TradingWindowState.OPEN_TRADING_WINDOW}
        and assessment.session_date is not None
    ):
        return assessment.session_date
    if assessment.next_window_open_utc is not None:
        return assessment.next_window_open_utc.astimezone(_NEW_YORK).date()
    raise SupervisedPilotCliError("UNABLE_TO_RESOLVE_TARGET_SESSION")


def build_pilot_intents_from_preview(
    preview: ShadowRiskPreview,
    *,
    account_fingerprint: str,
    allow_fractional_shares: bool = True,
    max_order_notional: Decimal = DEFAULT_MAX_ORDER_NOTIONAL,
    min_trade_notional: Decimal = DEFAULT_MIN_TRADE_NOTIONAL,
    hard_max_order_notional: Decimal = PILOT_HARD_MAX_ORDER_NOTIONAL,
    limit_price_collar_bps: int = 25,
) -> tuple[SupervisedOrderIntent, ...]:
    """Convert PREVIEW_APPROVED evaluations into deterministic supervised intents.

    Orders SELL intents before BUY intents, skips sub-threshold drift orders
    (while still permitting clean full-position exits down to $1.00), and avoids
    leaving stranded sub-$1.00 fractional dust on partial sells.
    """
    if not isinstance(preview, ShadowRiskPreview):
        raise SupervisedPilotCliError("INVALID_SHADOW_RISK_PREVIEW")
    fingerprint = _require_hex64(account_fingerprint, "account_fingerprint")
    if type(allow_fractional_shares) is not bool:
        raise SupervisedPilotCliError("INVALID_ALLOW_FRACTIONAL_SHARES")
    if (
        not isinstance(hard_max_order_notional, Decimal)
        or not hard_max_order_notional.is_finite()
        or hard_max_order_notional <= _ZERO
    ):
        raise SupervisedPilotCliError("INVALID_HARD_MAX_ORDER_NOTIONAL")
    cap = _validate_positive_decimal(
        max_order_notional,
        "max_order_notional",
        hard_max=hard_max_order_notional,
    )
    if (
        not isinstance(min_trade_notional, Decimal)
        or not min_trade_notional.is_finite()
        or min_trade_notional < _MIN_FRACTIONAL_DOLLAR
        or min_trade_notional > cap
    ):
        raise SupervisedPilotCliError("INVALID_MIN_TRADE_NOTIONAL")
    if (
        type(limit_price_collar_bps) is not int
        or limit_price_collar_bps < 0
        or limit_price_collar_bps > 500
    ):
        raise SupervisedPilotCliError("INVALID_LIMIT_PRICE_COLLAR_BPS")

    preview_digest = hashlib.sha256(
        f"{preview.preview_id}:{preview.decision_batch_id}".encode()
    ).hexdigest()
    snapshot_id = preview.shadow_snapshot.observation.snapshot_id
    positions_by_symbol = {
        pos.symbol: pos for pos in preview.shadow_snapshot.observation.positions
    }

    sell_intents: list[SupervisedOrderIntent] = []
    buy_intents: list[SupervisedOrderIntent] = []
    for evaluation in preview.evaluations:
        if evaluation.disposition is not RiskDisposition.PREVIEW_APPROVED:
            continue
        if evaluation.order_side is None or evaluation.order_quantity <= _ZERO:
            continue
        raw_side = evaluation.order_side
        side = raw_side.value if hasattr(raw_side, "value") else str(raw_side)
        if side not in {"BUY", "SELL"}:
            raise SupervisedPilotCliError("UNSUPPORTED_ORDER_SIDE")

        position = positions_by_symbol.get(evaluation.symbol)
        is_full_exit = (
            side == "SELL"
            and position is not None
            and position.available_to_sell > _ZERO
            and evaluation.order_quantity >= position.available_to_sell
        )

        if allow_fractional_shares:
            dollar_amount = evaluation.estimated_gross_notional.quantize(
                _CENT, rounding=ROUND_DOWN
            )
            if (
                side == "SELL"
                and position is not None
                and position.available_to_sell > _ZERO
            ):
                pos_price = (
                    position.current_price
                    if position.current_price is not None
                    and position.current_price > _ZERO
                    else evaluation.price
                )
                if pos_price is not None and pos_price > _ZERO:
                    position_value_cents = (
                        position.available_to_sell * pos_price
                    ).quantize(_CENT, rounding=ROUND_DOWN)
                    if not is_full_exit and position_value_cents > dollar_amount:
                        remaining_value = position_value_cents - dollar_amount
                        if (
                            remaining_value < _MIN_FRACTIONAL_DOLLAR
                            and position_value_cents <= cap
                            and position_value_cents <= hard_max_order_notional
                        ):
                            dollar_amount = position_value_cents
                            is_full_exit = True
            if dollar_amount < _MIN_FRACTIONAL_DOLLAR:
                continue
            if not is_full_exit and dollar_amount < min_trade_notional:
                continue
            if dollar_amount > cap or dollar_amount > hard_max_order_notional:
                raise SupervisedPilotCliError("ORDER_NOTIONAL_EXCEEDS_PILOT_CAP")
            material = (
                fingerprint,
                preview.preview_id,
                evaluation.symbol.value,
                side,
                "market",
                format(dollar_amount, "f"),
            )
            intent_id = _pilot_uuid5("pilot-intent", material)
            leg_id = _pilot_uuid5("pilot-leg", material)
            intent = SupervisedOrderIntent(
                intent_id=intent_id,
                leg_id=leg_id,
                account_fingerprint=fingerprint,
                symbol=evaluation.symbol,
                side=side,
                quantity=None,
                limit_price=None,
                preview_digest=preview_digest,
                observation_snapshot_id=snapshot_id,
                time_in_force="gfd",
                market_hours="regular_hours",
                order_type="market",
                dollar_amount=dollar_amount,
            )
            if side == "SELL":
                sell_intents.append(intent)
            else:
                buy_intents.append(intent)
        else:
            quantity = int(
                evaluation.order_quantity.to_integral_value(rounding=ROUND_DOWN)
            )
            if quantity < 1:
                continue
            if evaluation.price is None or evaluation.price <= _ZERO:
                raise SupervisedPilotCliError("MISSING_EXECUTION_PRICE")
            collar = Decimal(limit_price_collar_bps) / _TEN_THOUSAND
            multiplier = (
                Decimal("1") + collar if side == "BUY" else Decimal("1") - collar
            )
            limit_price = (evaluation.price * multiplier).quantize(
                _CENT, rounding=ROUND_DOWN
            )
            if limit_price <= _ZERO:
                raise SupervisedPilotCliError("INVALID_COLLARED_LIMIT_PRICE")
            notional = Decimal(quantity) * limit_price
            if not is_full_exit and notional < min_trade_notional:
                continue
            if notional > cap or notional > hard_max_order_notional:
                raise SupervisedPilotCliError("ORDER_NOTIONAL_EXCEEDS_PILOT_CAP")
            material = (
                fingerprint,
                preview.preview_id,
                evaluation.symbol.value,
                side,
                "limit",
                str(quantity),
                format(limit_price, "f"),
            )
            intent_id = _pilot_uuid5("pilot-intent", material)
            leg_id = _pilot_uuid5("pilot-leg", material)
            intent = SupervisedOrderIntent(
                intent_id=intent_id,
                leg_id=leg_id,
                account_fingerprint=fingerprint,
                symbol=evaluation.symbol,
                side=side,
                quantity=quantity,
                limit_price=limit_price,
                preview_digest=preview_digest,
                observation_snapshot_id=snapshot_id,
                time_in_force="gfd",
                market_hours="regular_hours",
                order_type="limit",
                dollar_amount=None,
            )
            if side == "SELL":
                sell_intents.append(intent)
            else:
                buy_intents.append(intent)

    return tuple(sell_intents + buy_intents)


def _rebind_intent_observation(
    intent: SupervisedOrderIntent,
    snapshot_id: UUID,
) -> SupervisedOrderIntent:
    """Bind a Phase-2 intent to a fresh post-SELL observation snapshot ID."""
    return SupervisedOrderIntent(
        intent_id=intent.intent_id,
        leg_id=intent.leg_id,
        account_fingerprint=intent.account_fingerprint,
        symbol=intent.symbol,
        side=intent.side,
        quantity=intent.quantity,
        limit_price=intent.limit_price,
        preview_digest=intent.preview_digest,
        observation_snapshot_id=snapshot_id,
        time_in_force=intent.time_in_force,
        market_hours=intent.market_hours,
        order_type=intent.order_type,
        dollar_amount=intent.dollar_amount,
    )


def _available_unleveraged_buying_power(
    observation: PortfolioObservation,
    store: SupervisedExecutionStore,
) -> Decimal | None:
    """Return unleveraged buying power net of currently open bot BUY intents."""
    if observation.unleveraged_buying_power is None:
        return None
    open_statuses = {"RESERVED", "SUBMITTED", "PARTIALLY_FILLED"}
    committed_buy = _ZERO
    for existing in store.list_intents():
        if existing.side != "BUY" or existing.status not in open_statuses:
            continue
        if existing.quantity is None or existing.limit_price is None:
            committed_buy += existing.order_notional
        elif existing.quantity > existing.filled_quantity:
            committed_buy += Decimal(existing.quantity - existing.filled_quantity) * (
                existing.limit_price
            )
    return observation.unleveraged_buying_power - committed_buy


def _intent_summary_dict(intent: SupervisedOrderIntent) -> dict[str, object]:
    return {
        "intent_id": intent.intent_id,
        "leg_id": intent.leg_id,
        "ref_id": intent.ref_id,
        "symbol": intent.symbol.value,
        "side": intent.side,
        "order_type": intent.order_type,
        "quantity": intent.quantity,
        "limit_price": (
            None if intent.limit_price is None else format(intent.limit_price, "f")
        ),
        "dollar_amount": (
            None if intent.dollar_amount is None else format(intent.dollar_amount, "f")
        ),
        "order_notional": format(intent.order_notional, "f"),
        "expected_confirmation_phrase": expected_confirmation_phrase(intent),
    }


def _call_broker_review(
    transport: BrokerExecutionTransport,
    account_fingerprint: str,
    intent: SupervisedOrderIntent,
) -> dict[str, object]:
    if intent.order_type == "market":
        response = transport.review_equity_order(
            account_fingerprint=account_fingerprint,
            symbol=intent.symbol.value,
            side=intent.side,
            quantity=None,
            limit_price=None,
            time_in_force=intent.time_in_force,
            market_hours=intent.market_hours,
            order_type="market",
            dollar_amount=intent.dollar_amount,
        )
    else:
        response = transport.review_equity_order(
            account_fingerprint=account_fingerprint,
            symbol=intent.symbol.value,
            side=intent.side,
            quantity=intent.quantity,
            limit_price=intent.limit_price,
            time_in_force=intent.time_in_force,
            market_hours=intent.market_hours,
        )
    if not isinstance(response, Mapping):
        raise SupervisedPilotCliError("BROKER_REVIEW_MALFORMED_RESPONSE")
    return dict(response)


def _default_interactive_confirm(
    intent: SupervisedOrderIntent,
    broker_review: Mapping[str, object] | None,
) -> str:
    phrase = expected_confirmation_phrase(intent)
    print(
        json.dumps(
            {
                "live_order_confirmation_required": True,
                "intent": _intent_summary_dict(intent),
                "broker_review": (
                    None if broker_review is None else dict(broker_review)
                ),
                "required_phrase": phrase,
            },
            indent=2,
            sort_keys=True,
        ),
        file=sys.stderr,
    )
    return input(
        f"Type exact phrase [{phrase}] to dispatch, or anything else to abort: "
    )


def _default_interactive_prime_confirm(
    required_phrase: str,
    context: Mapping[str, object],
) -> str:
    print(
        json.dumps(
            {
                "prime_live_confirmation_required": True,
                "context": dict(context),
                "required_phrase": required_phrase,
            },
            indent=2,
            sort_keys=True,
        ),
        file=sys.stderr,
    )
    return input(
        f"Type exact phrase [{required_phrase}] to arm prime-live standby, "
        "or anything else to abort: "
    )


def _default_refresh_inputs(
    *,
    now_utc: datetime,
    work_dir: Path,
    strategy: str,
    redirect_uri: str,
    timeout_seconds: float,
) -> tuple[Path, Path]:
    """Acquire a fresh Alpaca packet and live Robinhood observation in-process.

    Runs in-process (no ``subprocess`` / ``sys.executable`` spawn) so both the
    CLI and the frozen standalone ``PortfolioManager.exe`` behave identically.
    """
    from trading_bot.portfolio_manager.live_shadow_capture import (
        _build_default_windows_transport,
        capture_live_shadow_observation_json,
    )
    from trading_bot.portfolio_manager.operational_market_inputs import (
        acquire_operational_dual_basis_market_inputs,
    )
    from trading_bot.portfolio_manager.trading_window import (
        resolve_latest_settled_session,
    )

    stamp = now_utc.strftime("%Y%m%dT%H%M%SZ")
    run_dir = work_dir / f"primed-{strategy}-{stamp}"
    packet_dir = run_dir / "packet"
    obs_file = run_dir / "observation.json"
    run_dir.mkdir(parents=True, exist_ok=True)

    if strategy == "low_turn_dual_trend":
        symbols = LOW_TURN_DUAL_TREND_UNIVERSE
    elif strategy == "strategy_k":
        symbols = STRATEGY_K_UNIVERSE
    else:
        symbols = LOW_TURN_DUAL_TREND_UNIVERSE

    try:
        valuation_session = resolve_latest_settled_session(now_utc)
        acquire_operational_dual_basis_market_inputs(
            output_dir=packet_dir,
            valuation_session=valuation_session,
            as_of_utc=now_utc,
            owner_consent=True,
            agreement_acknowledged=True,
            universe=symbols,
        )
    except Exception as exc:  # noqa: BLE001
        raise SupervisedPilotCliError(f"REFRESH_ALPACA_PACKET_FAILED:{exc}") from None

    try:
        transport = _build_default_windows_transport(
            redirect_uri=redirect_uri,
            timeout_seconds=timeout_seconds,
        )
        capture_live_shadow_observation_json(
            output_file=obs_file,
            transport=transport,
            symbols=symbols,
        )
    except Exception as exc:  # noqa: BLE001
        raise SupervisedPilotCliError(
            f"REFRESH_ROBINHOOD_OBSERVATION_FAILED:{exc}"
        ) from None

    return packet_dir, obs_file


def run_supervised_pilot(
    *,
    action: str = "review-only",
    state_root: str | Path,
    packet_dir: str | Path | None = None,
    observation_file: str | Path | None = None,
    strategy: str = "low_turn_dual_trend",
    allow_fractional_shares: bool = True,
    max_order_notional: Decimal = DEFAULT_MAX_ORDER_NOTIONAL,
    max_session_notional: Decimal = DEFAULT_MAX_SESSION_NOTIONAL,
    max_orders_per_session: int = DEFAULT_MAX_ORDERS_PER_SESSION,
    min_trade_notional: Decimal = DEFAULT_MIN_TRADE_NOTIONAL,
    open_buffer_minutes: int = DEFAULT_OPEN_BUFFER_MINUTES,
    close_buffer_minutes: int = DEFAULT_CLOSE_BUFFER_MINUTES,
    limit_price_collar_bps: int = 25,
    broker_review: bool = False,
    execute_live_orders: bool = False,
    owner_live_consent: bool = False,
    live_order_dispatch_enabled: bool = False,
    kill_switch_reason: str | None = None,
    actor: str = "owner",
    now_utc: datetime | None = None,
    now_monotonic_ns_fn: Callable[[], int] = time.monotonic_ns,
    attestation: ShadowObservationAttestation | None = None,
    transport: BrokerExecutionTransport | None = None,
    confirm_order_fn: (
        Callable[[SupervisedOrderIntent, Mapping[str, object] | None], str] | None
    ) = None,
    confirm_prime_fn: (Callable[[str, Mapping[str, object]], str] | None) = None,
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    work_dir: str | Path | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    refresh_inputs_fn: (
        Callable[[datetime], tuple[str | Path, str | Path]] | None
    ) = None,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
    timeout_seconds: float = 120.0,
    max_observation_age: timedelta = timedelta(minutes=5),
    max_packet_age_sessions: int = 1,
    max_equity_drift_usd: Decimal = Decimal("1.00"),
    monitor_lifecycle: bool = False,
    observe_after_dispatch_fn: Callable[[], PortfolioObservation] | None = None,
    lifecycle_policy: LiveOrderLifecyclePolicy | None = None,
    graduation_policy: LiveGraduationPolicy | None = None,
    high_water_mark_equity: Decimal | None = None,
    withdrawal_reserve_pct: Decimal = _ZERO,
    peer_bot_reserve_mode: str = "off",
    peer_bot_reserve_pct: Decimal = _ZERO,
    peer_bot_reserve_cap_usd: Decimal | None = None,
    bot2_data_root: str | Path = INTRADAY_BOT2_DEFAULT_DATA_ROOT,
    shared_order_registry: SharedOrderOwnershipRegistry | None = None,
) -> dict[str, object]:
    """Execute one bounded, fail-closed supervised live-pilot operator action."""
    if action not in VALID_ACTIONS:
        raise SupervisedPilotCliError(f"UNSUPPORTED_ACTION:{action}")
    if strategy not in VALID_STRATEGIES:
        raise SupervisedPilotCliError(f"UNSUPPORTED_STRATEGY:{strategy}")
    if (
        isinstance(poll_interval_seconds, bool)
        or not isinstance(poll_interval_seconds, (int, float))
        or not math.isfinite(poll_interval_seconds)
        or poll_interval_seconds <= 0
    ):
        raise SupervisedPilotCliError("INVALID_POLL_INTERVAL_SECONDS")

    hard_max_order = PILOT_HARD_MAX_ORDER_NOTIONAL
    hard_max_session = PILOT_HARD_MAX_SESSION_NOTIONAL
    hard_max_orders = PILOT_HARD_MAX_ORDERS_PER_SESSION
    if graduation_policy is not None:
        from trading_bot.portfolio_manager.live_graduation_policy import (
            SCALED_HARD_MAX_ORDER_NOTIONAL,
            SCALED_HARD_MAX_ORDERS_PER_SESSION,
            SCALED_HARD_MAX_SESSION_NOTIONAL,
            LiveGraduationPolicy,
            LivePolicyTier,
        )

        if not isinstance(graduation_policy, LiveGraduationPolicy):
            raise SupervisedPilotCliError("INVALID_GRADUATION_POLICY")
        if graduation_policy.tier is LivePolicyTier.SCALED_PORTFOLIO:
            hard_max_order = SCALED_HARD_MAX_ORDER_NOTIONAL
            hard_max_session = SCALED_HARD_MAX_SESSION_NOTIONAL
            hard_max_orders = SCALED_HARD_MAX_ORDERS_PER_SESSION

    order_cap = _validate_positive_decimal(
        max_order_notional,
        "max_order_notional",
        hard_max=hard_max_order,
    )
    session_cap = _validate_positive_decimal(
        max_session_notional,
        "max_session_notional",
        hard_max=hard_max_session,
    )
    if (
        type(max_orders_per_session) is not int
        or max_orders_per_session < 1
        or max_orders_per_session > hard_max_orders
    ):
        raise SupervisedPilotCliError("MAX_ORDERS_EXCEEDS_PILOT_HARD_CAP")

    active_attestation = (
        q6_accepted_account_scope_attestation() if attestation is None else attestation
    )
    account_binding = AccountBinding(active_attestation.account_fingerprint)
    store = SupervisedExecutionStore(state_root, account_binding.fingerprint)

    def _read_now() -> datetime:
        if clock is not None:
            return normalize_utc(clock(), "clock")
        if now_utc is not None:
            return normalize_utc(now_utc, "now_utc")
        return datetime.now(UTC)

    now = _read_now()

    if action == "engage-kill-switch":
        reason = (
            kill_switch_reason.strip()
            if isinstance(kill_switch_reason, str) and kill_switch_reason.strip()
            else "OPERATOR_EMERGENCY_STOP"
        )
        ks_state = store.engage_kill_switch(reason, actor=actor, at=now)
        return {
            "ok": True,
            "action": action,
            "account_fingerprint": account_binding.fingerprint,
            "kill_switch_engaged": ks_state.engaged,
            "kill_switch_reason": ks_state.reason,
            "updated_at": ks_state.updated_at.isoformat(),
            "orders_placed": 0,
            "live_order_dispatch_enabled": False,
        }

    if action == "cancel-open-bot-orders":
        if not owner_live_consent:
            raise SupervisedPilotCliError("MISSING_OWNER_LIVE_CONSENT_FLAG")
        if transport is None:
            raise SupervisedPilotCliError("BROKER_TRANSPORT_REQUIRED")
        cancel_policy = SupervisedExecutionPolicy(
            live_order_dispatch_enabled=False,
            max_order_notional_usd=order_cap,
            max_equity_drift_usd=max_equity_drift_usd,
            approved_symbols=frozenset(Symbol(s) for s in LOW_TURN_DUAL_TREND_UNIVERSE),
            maximum_observation_age=max_observation_age,
        )
        coordinator = SupervisedExecutionCoordinator(
            account_binding=account_binding,
            policy=cancel_policy,
            store=store,
            transport=transport,
            enforce_trading_window=True,
            trading_window_evaluator=TradingWindowEvaluator(
                open_buffer_minutes=open_buffer_minutes,
                close_buffer_minutes=close_buffer_minutes,
            ),
        )
        cancelled = coordinator.cancel_open_bot_orders(actor=actor, at=now)
        return {
            "ok": True,
            "action": action,
            "account_fingerprint": account_binding.fingerprint,
            "cancelled_count": len(cancelled),
            "cancelled_intent_ids": [item.intent_id for item in cancelled],
            "orders_placed": 0,
            "live_order_dispatch_enabled": False,
        }

    try:
        window_evaluator = TradingWindowEvaluator(
            open_buffer_minutes=open_buffer_minutes,
            close_buffer_minutes=close_buffer_minutes,
        )
        window = window_evaluator.evaluate(now)
    except TradingWindowError as exc:
        raise SupervisedPilotCliError(f"TRADING_WINDOW_ERROR:{exc}") from None

    ks_state = store.kill_switch_state()

    is_primed = action in {"prime-review", "prime-live"}
    target_session_date: date | None = None
    waited_cycles = 0

    if action == "prime-live":
        if not execute_live_orders:
            raise SupervisedPilotCliError("MISSING_EXECUTE_LIVE_ORDERS_FLAG")
        if not owner_live_consent:
            raise SupervisedPilotCliError("MISSING_OWNER_LIVE_CONSENT_FLAG")
        if not live_order_dispatch_enabled:
            raise SupervisedPilotCliError("LIVE_ORDER_DISPATCH_DISABLED")
        if ks_state.engaged:
            raise SupervisedPilotCliError("KILL_SWITCH_ENGAGED")
        if transport is None:
            raise SupervisedPilotCliError("BROKER_TRANSPORT_REQUIRED")
        target_session_date = _resolve_target_session_date(window)
        expected_prime = expected_prime_live_phrase(
            strategy,
            max_order_notional=order_cap,
            max_session_notional=session_cap,
            target_session_date=target_session_date,
            hard_max_order_notional=hard_max_order,
            hard_max_session_notional=hard_max_session,
        )
        prime_confirmer = (
            _default_interactive_prime_confirm
            if confirm_prime_fn is None
            else confirm_prime_fn
        )
        prime_reply = prime_confirmer(
            expected_prime,
            {
                "action": "prime-live",
                "strategy": strategy,
                "target_session_date": target_session_date.isoformat(),
                "max_order_notional": format(order_cap, "f"),
                "max_session_notional": format(session_cap, "f"),
                "max_orders_per_session": max_orders_per_session,
            },
        )
        if not isinstance(prime_reply, str) or prime_reply.strip() != expected_prime:
            raise SupervisedPilotCliError("PRIME_CONFIRMATION_PHRASE_MISMATCH")
    elif action == "prime-review":
        target_session_date = _resolve_target_session_date(window)

    if is_primed:
        assert target_session_date is not None
        while True:
            ks_state = store.kill_switch_state()
            if ks_state.engaged:
                return {
                    "ok": False,
                    "action": action,
                    "status": "HALT_KILL_SWITCH",
                    "reason": ks_state.reason,
                    "account_fingerprint": account_binding.fingerprint,
                    "strategy": strategy,
                    "primed_target_session": target_session_date.isoformat(),
                    "evaluated_at_utc": now.isoformat(),
                    "waited_cycles": waited_cycles,
                    "kill_switch_engaged": True,
                    "orders_placed": 0,
                    "live_order_dispatch_enabled": False,
                }
            if window.is_within_trading_window:
                break
            if action == "prime-live":
                current_ny_date = now.astimezone(_NEW_YORK).date()
                if current_ny_date > target_session_date:
                    raise SupervisedPilotCliError("PRIMED_SESSION_EXPIRED")
            print(
                json.dumps(
                    {
                        "status": "STANDBY_OUTSIDE_TRADING_WINDOW",
                        "action": action,
                        "strategy": strategy,
                        "evaluated_at_utc": now.isoformat(),
                        "trading_window_state": window.state.value,
                        "next_window_open_utc": (
                            None
                            if window.next_window_open_utc is None
                            else window.next_window_open_utc.isoformat()
                        ),
                        "primed_target_session": target_session_date.isoformat(),
                        "waited_cycles": waited_cycles,
                        "poll_interval_seconds": poll_interval_seconds,
                    },
                    sort_keys=True,
                ),
                file=sys.stderr,
            )
            cancelled = sleep_fn(poll_interval_seconds)
            if cancelled is True:
                return {
                    "ok": True,
                    "action": action,
                    "strategy": strategy,
                    "status": "STANDBY_DISARMED_BY_OPERATOR",
                    "halt_reason": "STANDBY_DISARMED_BY_OPERATOR",
                    "evaluated_at_utc": now.isoformat(),
                    "trading_window_state": window.state.value,
                    "trading_window_open": False,
                    "kill_switch_engaged": False,
                    "orders_placed": 0,
                    "live_order_dispatch_enabled": False,
                }
            waited_cycles += 1
            now = _read_now()
            try:
                window = window_evaluator.evaluate(now)
            except TradingWindowError as exc:
                raise SupervisedPilotCliError(f"TRADING_WINDOW_ERROR:{exc}") from None

        if action == "prime-live" and window.session_date != target_session_date:
            raise SupervisedPilotCliError("PRIMED_SESSION_EXPIRED")

        resolved_work_dir = (
            Path(state_root) / "primed-runs" if work_dir is None else Path(work_dir)
        )
        if refresh_inputs_fn is not None:
            packet_dir, observation_file = refresh_inputs_fn(now)
        else:
            packet_dir, observation_file = _default_refresh_inputs(
                now_utc=now,
                work_dir=resolved_work_dir,
                strategy=strategy,
                redirect_uri=redirect_uri,
                timeout_seconds=timeout_seconds,
            )

        # Refresh ``now`` after network I/O completes so fresh Robinhood
        # captures are never rejected as OBSERVATION_FROM_FUTURE.
        now = _read_now()
        try:
            window = window_evaluator.evaluate(now)
        except TradingWindowError as exc:
            raise SupervisedPilotCliError(f"TRADING_WINDOW_ERROR:{exc}") from None

        ks_state = store.kill_switch_state()
        if ks_state.engaged:
            return {
                "ok": False,
                "action": action,
                "status": "HALT_KILL_SWITCH",
                "reason": ks_state.reason,
                "account_fingerprint": account_binding.fingerprint,
                "strategy": strategy,
                "primed_target_session": target_session_date.isoformat(),
                "evaluated_at_utc": now.isoformat(),
                "waited_cycles": waited_cycles,
                "kill_switch_engaged": True,
                "orders_placed": 0,
                "live_order_dispatch_enabled": False,
            }

    if action == "execute-live":
        if not execute_live_orders:
            raise SupervisedPilotCliError("MISSING_EXECUTE_LIVE_ORDERS_FLAG")
        if not owner_live_consent:
            raise SupervisedPilotCliError("MISSING_OWNER_LIVE_CONSENT_FLAG")
        if not live_order_dispatch_enabled:
            raise SupervisedPilotCliError("LIVE_ORDER_DISPATCH_DISABLED")
        if ks_state.engaged:
            raise SupervisedPilotCliError("KILL_SWITCH_ENGAGED")
        if not window.is_within_trading_window:
            raise SupervisedPilotCliError("OUTSIDE_TRADING_WINDOW")
        if transport is None:
            raise SupervisedPilotCliError("BROKER_TRANSPORT_REQUIRED")

    if packet_dir is None or observation_file is None:
        raise SupervisedPilotCliError("MISSING_PACKET_OR_OBSERVATION_INPUT")

    expected_universe: tuple[str, ...] | None
    if strategy == "low_turn_dual_trend":
        expected_universe = LOW_TURN_DUAL_TREND_UNIVERSE
    elif strategy == "strategy_k":
        expected_universe = STRATEGY_K_UNIVERSE
    else:
        expected_universe = None

    obs_path = Path(observation_file)
    try:
        observation = load_shadow_observation_from_json(
            obs_path,
            account_binding=account_binding,
            attestation=active_attestation,
        )
    except ShadowPreviewError as exc:
        raise SupervisedPilotCliError(f"OBSERVATION_LOAD_FAILED:{exc}") from None

    market_quotes = None
    try:
        market_quotes = load_market_quotes_from_capture_json(
            obs_path,
            expected_symbols=expected_universe,
        )
    except LiveShadowCaptureError:
        market_quotes = None

    # Align local UTC clock to minor Robinhood server clock skew (<=10s) so
    # 1–2s of Windows NTP drift cannot trigger false STALE_PRICE blocks.
    now = align_decision_clock_for_broker_skew(
        now,
        (
            observation.observed_at,
            *(
                pos.price_observed_at
                for pos in observation.positions
                if pos.quantity > _ZERO
            ),
            *(q.observed_at for q in (market_quotes or ())),
        ),
    )

    try:
        admission, packet = admit_operational_market_input_packet(
            Path(packet_dir),
            as_of_utc=now,
            max_age_sessions=max_packet_age_sessions,
            expected_universe=expected_universe,
            allow_custom_universe=(expected_universe is not None),
        )
    except OperationalMarketInputError as exc:
        raise SupervisedPilotCliError(f"PACKET_ADMISSION_FAILED:{exc}") from None

    try:
        shadow_snapshot = adopt_shadow_observation(
            observation,
            account_binding,
            attestation=active_attestation,
            as_of=now,
            maximum_observation_age=max_observation_age,
            allow_live_positions=True,
        )
    except ShadowPreviewError as exc:
        raise SupervisedPilotCliError(f"OBSERVATION_LOAD_FAILED:{exc}") from None

    effective_max_orders = max_orders_per_session
    if graduation_policy is not None:
        from trading_bot.portfolio_manager.live_graduation_policy import (
            LiveGraduationPolicyError,
            evaluate_drawdown_circuit_breaker,
            resolve_effective_session_caps,
        )

        observed_equity = (
            observation.broker_reported_equity
            if observation.broker_reported_equity is not None
            else observation.locally_computed_equity
        )
        if observed_equity is None or observed_equity <= _ZERO:
            raise SupervisedPilotCliError("MISSING_PORTFOLIO_EQUITY_FOR_GRADUATION")
        try:
            resolved_caps = resolve_effective_session_caps(
                observed_equity, graduation_policy
            )
        except LiveGraduationPolicyError as exc:
            raise SupervisedPilotCliError(f"GRADUATION_POLICY_ERROR:{exc}") from None
        order_cap = min(order_cap, resolved_caps.effective_order_cap_usd)
        session_cap = min(session_cap, resolved_caps.effective_session_cap_usd)
        effective_max_orders = min(
            max_orders_per_session, resolved_caps.max_orders_per_session
        )

        effective_hwm = high_water_mark_equity
        if effective_hwm is None:
            from trading_bot.portfolio_manager.autonomous_runtime import (
                AutonomousRuntimeError,
                EquityCurveStore,
            )

            try:
                eq_store = EquityCurveStore(state_root, account_binding.fingerprint)
                points = eq_store.list_points()
                if points:
                    effective_hwm = max(p.portfolio_equity for p in points)
            except AutonomousRuntimeError:
                effective_hwm = None

        if effective_hwm is not None and effective_hwm > _ZERO:
            cb_eval = evaluate_drawdown_circuit_breaker(
                current_equity=observed_equity,
                high_water_mark_equity=effective_hwm,
                policy=graduation_policy,
            )
            if cb_eval.tripped:
                store.engage_kill_switch(cb_eval.reason, actor=actor, at=now)
                return {
                    "ok": False,
                    "action": action,
                    "status": "HALT_DRAWDOWN_CIRCUIT_BREAKER",
                    "reason": cb_eval.reason,
                    "drawdown_pct": format(cb_eval.drawdown_pct, "f"),
                    "threshold_pct": format(cb_eval.threshold_pct, "f"),
                    "account_fingerprint": account_binding.fingerprint,
                    "strategy": strategy,
                    "evaluated_at_utc": now.isoformat(),
                    "kill_switch_engaged": True,
                    "orders_placed": 0,
                    "live_order_dispatch_enabled": False,
                }

    packet_universe = tuple(series.symbol for series in packet.signal_bars)

    observed_equity_for_reserve = (
        observation.broker_reported_equity
        if observation.broker_reported_equity is not None
        else (
            observation.locally_computed_equity
            if observation.locally_computed_equity is not None
            else _ZERO
        )
    )
    try:
        peer_reserve = resolve_peer_bot_reserve(
            account_equity=max(_ZERO, observed_equity_for_reserve),
            mode=peer_bot_reserve_mode,
            manual_reserve_pct=peer_bot_reserve_pct,
            manual_reserve_cap_usd=peer_bot_reserve_cap_usd,
            withdrawal_reserve_pct=withdrawal_reserve_pct,
            bot2_data_root=bot2_data_root,
        )
        peer_open_quantities = (
            load_bot2_open_lot_quantities(bot2_data_root)
            if peer_reserve.reserved_cash_usd > _ZERO
            else {}
        )
        sizing_snapshot, unallocated_peer_cash = build_bot1_sleeve_adjusted_snapshot(
            shadow_snapshot,
            peer_bot_reserved_cash_usd=peer_reserve.reserved_cash_usd,
            bot1_managed_symbols=packet_universe,
            peer_bot_open_quantities=peer_open_quantities,
        )
    except BotIsolationError as exc:
        raise SupervisedPilotCliError(f"PEER_BOT_ISOLATION_FAILED:{exc}") from None

    withdrawal_reserve_fraction = withdrawal_reserve_pct / Decimal("100")

    if market_quotes is None and expected_universe is None:
        try:
            market_quotes = load_market_quotes_from_capture_json(
                obs_path,
                expected_symbols=packet_universe,
            )
        except LiveShadowCaptureError:
            market_quotes = None

    try:
        if strategy == "low_turn_dual_trend":
            pipeline = LowTurnDualTrendShadowStrategyPipeline(
                packet,
                admission,
                policy=low_turn_dual_trend_risk_policy(withdrawal_reserve_fraction),
                withdrawal_reserve_fraction=withdrawal_reserve_fraction,
                limit_price_collar_bps=limit_price_collar_bps,
                allow_fractional_shares=allow_fractional_shares,
                market_quotes=market_quotes,
            )
            preview, _lineage = pipeline.preview(sizing_snapshot, decision_at=now)
        elif strategy == "strategy_k":
            pipeline_k = StrategyKShadowStrategyPipeline(
                packet,
                admission,
                policy=strategy_k_risk_policy(withdrawal_reserve_fraction),
                withdrawal_reserve_fraction=withdrawal_reserve_fraction,
                limit_price_collar_bps=limit_price_collar_bps,
                allow_fractional_shares=allow_fractional_shares,
                market_quotes=market_quotes,
            )
            preview, _lineage = pipeline_k.preview(sizing_snapshot, decision_at=now)
        else:
            balanced_policy = (
                RiskPolicy(minimum_cash_reserve_weight=withdrawal_reserve_fraction)
                if withdrawal_reserve_fraction > Decimal("0")
                else None
            )
            pipeline_b = BalancedTop3ShadowStrategyPipeline(
                packet,
                admission,
                policy=balanced_policy,
                limit_price_collar_bps=limit_price_collar_bps,
                allow_fractional_shares=allow_fractional_shares,
                market_quotes=market_quotes,
            )
            preview, _lineage = pipeline_b.preview(sizing_snapshot, decision_at=now)
    except (ShadowStrategyError, ShadowPreviewError) as exc:
        raise SupervisedPilotCliError(f"STRATEGY_PREVIEW_FAILED:{exc}") from None

    intents = build_pilot_intents_from_preview(
        preview,
        account_fingerprint=account_binding.fingerprint,
        allow_fractional_shares=allow_fractional_shares,
        max_order_notional=order_cap,
        min_trade_notional=min_trade_notional,
        hard_max_order_notional=hard_max_order,
        limit_price_collar_bps=limit_price_collar_bps,
    )
    if sizing_snapshot is not shadow_snapshot:
        intents = tuple(
            _rebind_intent_observation(intent, observation.snapshot_id)
            for intent in intents
        )

    if len(intents) > effective_max_orders:
        raise SupervisedPilotCliError("ORDER_COUNT_EXCEEDS_SESSION_CAP")
    total_session_notional = sum(
        (intent.order_notional for intent in intents), start=_ZERO
    )
    if total_session_notional > session_cap:
        raise SupervisedPilotCliError("SESSION_NOTIONAL_EXCEEDS_PILOT_CAP")

    approved_symbols = frozenset(Symbol(sym) for sym in packet_universe)
    exec_policy = SupervisedExecutionPolicy(
        live_order_dispatch_enabled=(
            action in {"execute-live", "prime-live"} and live_order_dispatch_enabled
        ),
        max_order_notional_usd=order_cap,
        max_equity_drift_usd=max_equity_drift_usd,
        approved_symbols=approved_symbols,
        maximum_observation_age=max_observation_age,
    )
    active_transport: BrokerExecutionTransport = (
        _DisarmedNoOpTransport() if transport is None else transport
    )
    coordinator = SupervisedExecutionCoordinator(
        account_binding=account_binding,
        policy=exec_policy,
        store=store,
        transport=active_transport,
        enforce_trading_window=True,
        trading_window_evaluator=window_evaluator,
    )
    active_registry: SharedOrderOwnershipRegistry = (
        shared_order_registry
        if shared_order_registry is not None
        else SharedOrderOwnershipRegistry(
            (Path(state_root) / "shared-order-registry").resolve(strict=False)
            if os.environ.get("PYTEST_CURRENT_TEST")
            else SHARED_ORDER_REGISTRY_ROOT
        )
    )
    peer_order_ids = active_registry.known_peer_bot_order_ids(
        account_fingerprint=account_binding.fingerprint,
        own_bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
    )
    reconciliation = coordinator.reconcile_broker_state(
        observation,
        as_of=now,
        peer_bot_order_ids=peer_order_ids,
    )

    order_plan = getattr(preview, "order_plan", None)
    blocked_evals = getattr(order_plan, "blocked", ()) if order_plan is not None else ()
    blocked_leg_count = len(blocked_evals)
    blocked_leg_reasons = sorted(
        {code.value for ev in blocked_evals for code in ev.codes}
    )

    if action in {"review-only", "prime-review"}:
        broker_reviews: list[dict[str, object]] = []
        do_broker_review = broker_review or action == "prime-review"
        if do_broker_review:
            if transport is None:
                raise SupervisedPilotCliError("BROKER_TRANSPORT_REQUIRED")
            for intent in intents:
                review_payload = _call_broker_review(
                    transport, account_binding.fingerprint, intent
                )
                broker_reviews.append(
                    {
                        "intent_id": intent.intent_id,
                        "symbol": intent.symbol.value,
                        "review": review_payload,
                    }
                )
        review_result: dict[str, object] = {
            "ok": True,
            "action": action,
            "account_fingerprint": account_binding.fingerprint,
            "strategy": strategy,
            "peer_bot_reserve_mode": peer_reserve.mode.value,
            "peer_bot_reserved_cash_usd": format(peer_reserve.reserved_cash_usd, "f"),
            "bot1_investable_equity_usd": format(
                peer_reserve.bot1_investable_equity_usd, "f"
            ),
            "peer_bot_order_ids": list(reconciliation.peer_bot_order_ids),
            "evaluated_at_utc": now.isoformat(),
            "trading_window_open": window.is_within_trading_window,
            "trading_window_state": window.state.value,
            "kill_switch_engaged": ks_state.engaged,
            "reconciliation_clean": reconciliation.clean,
            "reconciliation_blockers": list(reconciliation.blockers),
            "intents": [_intent_summary_dict(intent) for intent in intents],
            "blocked_leg_count": blocked_leg_count,
            "blocked_leg_reasons": blocked_leg_reasons,
            "broker_reviews": broker_reviews,
            "orders_placed": 0,
            "live_order_dispatch_enabled": False,
        }
        if action == "prime-review":
            assert target_session_date is not None
            review_result["primed_target_session"] = target_session_date.isoformat()
            review_result["waited_cycles"] = waited_cycles
        return review_result

    # action in {"execute-live", "prime-live"}
    assert transport is not None
    confirmer = (
        _default_interactive_confirm if confirm_order_fn is None else confirm_order_fn
    )
    broker_reviews_live: list[dict[str, object]] = []
    dispatch_results: list[dict[str, object]] = []
    orders_placed = 0
    deferred_buy_count = 0
    sell_intents = [intent for intent in intents if intent.side == "SELL"]
    buy_intents = [intent for intent in intents if intent.side == "BUY"]
    two_phase_rebalance = bool(sell_intents and buy_intents)
    uses_wall_clock = clock is None and now_utc is None

    def _dispatch_phase(
        phase_intents: Sequence[SupervisedOrderIntent],
        phase_observation: PortfolioObservation,
        *,
        check_buying_power: bool,
    ) -> tuple[int, list[tuple[str, str]], bool]:
        nonlocal orders_placed, deferred_buy_count
        phase_placed = 0
        submitted_keys: list[tuple[str, str]] = []
        halted = False
        for intent in phase_intents:
            if check_buying_power and intent.side == "BUY":
                existing_intents = coordinator.store.list_intents()
                is_duplicate = any(
                    (
                        existing.intent_id == intent.intent_id
                        and existing.leg_id == intent.leg_id
                    )
                    or existing.ref_id == intent.ref_id
                    for existing in existing_intents
                )
                if not is_duplicate:
                    available_bp = _available_unleveraged_buying_power(
                        phase_observation, coordinator.store
                    )
                    spendable_bp = (
                        max(_ZERO, available_bp - unallocated_peer_cash)
                        if available_bp is not None
                        else None
                    )
                    if spendable_bp is None or spendable_bp < intent.order_notional:
                        deferred_buy_count += 1
                        defer_reason = (
                            "PEER_BOT_CASH_RESERVE_PROTECTED"
                            if (
                                available_bp is not None
                                and available_bp >= intent.order_notional
                            )
                            else "INSUFFICIENT_UNLEVERAGED_BUYING_POWER"
                        )
                        dispatch_results.append(
                            {
                                "intent_id": intent.intent_id,
                                "leg_id": intent.leg_id,
                                "ref_id": intent.ref_id,
                                "symbol": intent.symbol.value,
                                "status": "DEFERRED_INSUFFICIENT_BUYING_POWER",
                                "reason": defer_reason,
                                "dispatched": False,
                                "provider_order_id": None,
                                "ambiguous_hold_latched": False,
                            }
                        )
                        continue

            review_payload = _call_broker_review(
                transport, account_binding.fingerprint, intent
            )
            broker_reviews_live.append(
                {
                    "intent_id": intent.intent_id,
                    "symbol": intent.symbol.value,
                    "review": review_payload,
                }
            )
            if action == "execute-live":
                expected_phrase = expected_confirmation_phrase(intent)
                operator_reply = confirmer(intent, review_payload)
                if (
                    not isinstance(operator_reply, str)
                    or operator_reply.strip() != expected_phrase
                ):
                    dispatch_results.append(
                        {
                            "intent_id": intent.intent_id,
                            "leg_id": intent.leg_id,
                            "symbol": intent.symbol.value,
                            "status": "ABORTED_BY_OPERATOR",
                            "reason": "CONFIRMATION_PHRASE_MISMATCH",
                            "dispatched": False,
                            "provider_order_id": None,
                        }
                    )
                    halted = True
                    break

            try:
                approval = coordinator.authorize_order(
                    intent,
                    approved_by=actor,
                    approved_at=now,
                    approved_monotonic_ns=now_monotonic_ns_fn(),
                )
            except SupervisedExecutionError as exc:
                dispatch_results.append(
                    {
                        "intent_id": intent.intent_id,
                        "leg_id": intent.leg_id,
                        "symbol": intent.symbol.value,
                        "status": "REJECTED",
                        "reason": str(exc),
                        "dispatched": False,
                        "provider_order_id": None,
                    }
                )
                halted = True
                break

            dispatch_peer_ids = active_registry.known_peer_bot_order_ids(
                account_fingerprint=account_binding.fingerprint,
                own_bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
            )
            result = coordinator.dispatch_order(
                approval,
                phase_observation,
                now_utc=now,
                now_monotonic_ns=now_monotonic_ns_fn(),
                peer_bot_order_ids=dispatch_peer_ids,
            )
            if result.status == "SUBMITTED":
                orders_placed += 1
                phase_placed += 1
                submitted_keys.append((result.intent_id, result.leg_id))
                if result.provider_order_id:
                    try:
                        active_registry.register_order(
                            account_fingerprint=account_binding.fingerprint,
                            broker_order_id=result.provider_order_id,
                            ref_id=result.ref_id,
                            bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
                            symbol=intent.symbol.value,
                            side=intent.side,
                            recorded_at=now,
                        )
                    except Exception:  # noqa: BLE001
                        pass
            dispatch_results.append(
                {
                    "intent_id": result.intent_id,
                    "leg_id": result.leg_id,
                    "ref_id": result.ref_id,
                    "symbol": intent.symbol.value,
                    "status": result.status,
                    "reason": result.reason,
                    "dispatched": result.dispatched,
                    "provider_order_id": result.provider_order_id,
                    "ambiguous_hold_latched": result.ambiguous_hold_latched,
                }
            )
            if result.ambiguous_hold_latched or coordinator.store.has_ambiguous_hold():
                halted = True
                break
        return phase_placed, submitted_keys, halted

    def _run_lifecycle_for_keys(
        submitted_keys: Sequence[tuple[str, str]],
    ):
        assert observe_after_dispatch_fn is not None
        records = [
            stored
            for intent_id, leg_id in submitted_keys
            for stored in (coordinator.store.get_intent(intent_id, leg_id),)
            if stored is not None
        ]
        if not records:
            return None
        monitor = LiveOrderLifecycleMonitor(
            coordinator=coordinator,
            observe_fn=observe_after_dispatch_fn,
            policy=lifecycle_policy,
            clock=clock,
            sleep_fn=sleep_fn,
        )
        return monitor.monitor_and_reconcile(records, actor=actor)

    def _defer_buys_unsettled(target_buys: Sequence[SupervisedOrderIntent]) -> None:
        nonlocal deferred_buy_count
        for intent in target_buys:
            deferred_buy_count += 1
            dispatch_results.append(
                {
                    "intent_id": intent.intent_id,
                    "leg_id": intent.leg_id,
                    "ref_id": intent.ref_id,
                    "symbol": intent.symbol.value,
                    "status": "DEFERRED_UNSETTLED_PROCEEDS",
                    "reason": "UNSETTLED_SELL_PROCEEDS_RISK",
                    "dispatched": False,
                    "provider_order_id": None,
                    "ambiguous_hold_latched": False,
                }
            )

    active_observation = observation
    sell_orders_placed = 0
    sell_submitted_keys: list[tuple[str, str]] = []
    sell_halted = False
    sell_lifecycle_report = None
    buy_lifecycle_report = None
    phase_2_halted_reason: str | None = None
    buys_deferred_unsettled = False

    # Phase 1: SELL legs first.
    if sell_intents:
        sell_orders_placed, sell_submitted_keys, sell_halted = _dispatch_phase(
            sell_intents, active_observation, check_buying_power=False
        )

    # Inter-phase confirmation & fresh re-observation before Phase 2 BUY legs.
    if (
        sell_orders_placed > 0
        and buy_intents
        and not sell_halted
        and monitor_lifecycle
        and observe_after_dispatch_fn is not None
    ):
        sell_lifecycle_report = _run_lifecycle_for_keys(sell_submitted_keys)
        if sell_lifecycle_report is not None:
            if (
                sell_lifecycle_report.kill_switch_engaged
                or coordinator.store.has_ambiguous_hold()
            ):
                phase_2_halted_reason = "SELL_PHASE_KILL_SWITCH_OR_AMBIGUOUS_HOLD"
            elif not sell_lifecycle_report.reconciliation_clean:
                if sell_lifecycle_report.reconciliation_blockers == (
                    "UNSETTLED_SELL_PROCEEDS_RISK",
                ):
                    _defer_buys_unsettled(buy_intents)
                    buys_deferred_unsettled = True
                else:
                    phase_2_halted_reason = "SELL_PHASE_RECONCILIATION_BLOCKED"
            else:
                try:
                    fresh_observation = observe_after_dispatch_fn()
                    if uses_wall_clock:
                        now = _read_now()
                    post_sell_peer_ids = active_registry.known_peer_bot_order_ids(
                        account_fingerprint=account_binding.fingerprint,
                        own_bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
                    )
                    post_sell_recon = coordinator.reconcile_broker_state(
                        fresh_observation,
                        as_of=now,
                        peer_bot_order_ids=post_sell_peer_ids,
                    )
                except Exception as exc:  # noqa: BLE001
                    phase_2_halted_reason = f"POST_SELL_REOBSERVE_FAILED:{exc}"
                else:
                    if not post_sell_recon.clean:
                        if post_sell_recon.blockers == (
                            "UNSETTLED_SELL_PROCEEDS_RISK",
                        ):
                            _defer_buys_unsettled(buy_intents)
                            buys_deferred_unsettled = True
                        else:
                            phase_2_halted_reason = "POST_SELL_RECONCILIATION_BLOCKED"
                    else:
                        active_observation = fresh_observation
                        reconciliation = post_sell_recon
                        buy_intents = [
                            _rebind_intent_observation(
                                intent, fresh_observation.snapshot_id
                            )
                            for intent in buy_intents
                        ]

    # Phase 2: BUY legs against confirmed unleveraged buying power.
    buy_orders_placed = 0
    buy_submitted_keys: list[tuple[str, str]] = []
    if (
        buy_intents
        and not sell_halted
        and phase_2_halted_reason is None
        and not buys_deferred_unsettled
    ):
        buy_orders_placed, buy_submitted_keys, _buy_halted = _dispatch_phase(
            buy_intents, active_observation, check_buying_power=True
        )

    final_lifecycle_report = None
    if monitor_lifecycle and observe_after_dispatch_fn is not None:
        if buy_orders_placed > 0:
            buy_lifecycle_report = _run_lifecycle_for_keys(buy_submitted_keys)
            final_lifecycle_report = buy_lifecycle_report
        elif sell_orders_placed > 0:
            if sell_lifecycle_report is None:
                sell_lifecycle_report = _run_lifecycle_for_keys(sell_submitted_keys)
            final_lifecycle_report = sell_lifecycle_report

    live_result: dict[str, object] = {
        "ok": True,
        "action": action,
        "account_fingerprint": account_binding.fingerprint,
        "strategy": strategy,
        "evaluated_at_utc": now.isoformat(),
        "trading_window_open": window.is_within_trading_window,
        "trading_window_state": window.state.value,
        "kill_switch_engaged": ks_state.engaged,
        "reconciliation_clean": reconciliation.clean,
        "reconciliation_blockers": list(reconciliation.blockers),
        "peer_bot_reserve_mode": peer_reserve.mode.value,
        "peer_bot_reserved_cash_usd": format(peer_reserve.reserved_cash_usd, "f"),
        "bot1_investable_equity_usd": format(
            peer_reserve.bot1_investable_equity_usd, "f"
        ),
        "peer_bot_order_ids": list(reconciliation.peer_bot_order_ids),
        "intents": [_intent_summary_dict(intent) for intent in intents],
        "blocked_leg_count": blocked_leg_count,
        "blocked_leg_reasons": blocked_leg_reasons,
        "dispatch_results": dispatch_results,
        "orders_placed": orders_placed,
        "two_phase_rebalance": two_phase_rebalance,
        "deferred_buy_count": deferred_buy_count,
        "live_order_dispatch_enabled": True,
    }
    res_equity = (
        observation.broker_reported_equity
        if observation.broker_reported_equity is not None
        else observation.locally_computed_equity
    )
    if res_equity is not None and res_equity > _ZERO:
        live_result["observed_equity"] = str(res_equity)
    if observation.cash is not None and observation.cash >= _ZERO:
        live_result["observed_cash"] = str(observation.cash)
    from trading_bot.portfolio_manager.spy_benchmark_tracker import (
        extract_spy_benchmark_price,
    )

    spy_bench_px = extract_spy_benchmark_price(obs_path)
    if spy_bench_px is not None:
        live_result["benchmark_symbol"] = "SPY"
        live_result["benchmark_close"] = str(spy_bench_px)
    if packet_dir is not None:
        live_result["packet_dir"] = str(Path(packet_dir))
    if phase_2_halted_reason is not None:
        live_result["phase_2_halted_reason"] = phase_2_halted_reason
    if sell_lifecycle_report is not None:
        live_result["sell_lifecycle_report"] = sell_lifecycle_report.to_dict()
    if buy_lifecycle_report is not None:
        live_result["buy_lifecycle_report"] = buy_lifecycle_report.to_dict()
    if final_lifecycle_report is not None:
        live_result["lifecycle_report"] = final_lifecycle_report.to_dict()
        live_result["kill_switch_engaged"] = final_lifecycle_report.kill_switch_engaged
        live_result["reconciliation_clean"] = (
            final_lifecycle_report.reconciliation_clean
        )
        live_result["reconciliation_blockers"] = list(
            final_lifecycle_report.reconciliation_blockers
        )
    if action == "prime-live":
        assert target_session_date is not None
        live_result["primed_target_session"] = target_session_date.isoformat()
        live_result["waited_cycles"] = waited_cycles
        live_result["broker_reviews"] = broker_reviews_live
    return live_result


def _build_default_windows_adapter(
    *,
    account_binding: AccountBinding,
    account_number_resolver: Callable[[str], str],
    redirect_uri: str = DEFAULT_REDIRECT_URI,
    timeout_seconds: float = 120.0,
) -> RobinhoodLimitOrderExecutionAdapter:
    from trading_bot.robinhood_mcp.windows_oauth import (
        create_windows_robinhood_oauth_factory,
    )

    oauth_factory = create_windows_robinhood_oauth_factory(
        redirect_uri=redirect_uri,
        timeout_seconds=timeout_seconds,
    )
    live_transport = RobinhoodLimitOrderLiveTransport(oauth_factory)
    return RobinhoodLimitOrderExecutionAdapter(
        transport=live_transport,
        account_binding=account_binding,
        account_number_resolver=account_number_resolver,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m trading_bot.portfolio_manager.supervised_pilot_cli",
        description=(
            "Strictly bounded, fail-closed supervised live-pilot operator CLI."
        ),
    )
    parser.add_argument(
        "--action",
        choices=sorted(VALID_ACTIONS),
        default="review-only",
        help="Operator action (default: review-only).",
    )
    parser.add_argument(
        "--state-root",
        type=str,
        required=True,
        help="Directory for account-namespaced SupervisedExecutionStore SQLite DB.",
    )
    parser.add_argument(
        "--packet-dir",
        type=str,
        default=None,
        help="Path to operational dual-basis Alpaca market-input packet directory.",
    )
    parser.add_argument(
        "--observation-file",
        type=str,
        default=None,
        help="Path to live shadow observation JSON artifact.",
    )
    parser.add_argument(
        "--strategy",
        choices=sorted(VALID_STRATEGIES),
        default="low_turn_dual_trend",
        help="Strategy pipeline (default: low_turn_dual_trend).",
    )
    parser.add_argument(
        "--whole-shares-only",
        action="store_true",
        default=False,
        help=(
            "Use whole-share collared limit orders instead of fractional dollar orders."
        ),
    )
    parser.add_argument(
        "--max-order-notional",
        type=str,
        default=str(DEFAULT_MAX_ORDER_NOTIONAL),
        help=(
            f"Per-order notional cap in USD (default: {DEFAULT_MAX_ORDER_NOTIONAL}, "
            f"hard max: {PILOT_HARD_MAX_ORDER_NOTIONAL})."
        ),
    )
    parser.add_argument(
        "--max-session-notional",
        type=str,
        default=str(DEFAULT_MAX_SESSION_NOTIONAL),
        help=(
            f"Per-session notional cap in USD "
            f"(default: {DEFAULT_MAX_SESSION_NOTIONAL}, "
            f"hard max: {PILOT_HARD_MAX_SESSION_NOTIONAL})."
        ),
    )
    parser.add_argument(
        "--max-orders-per-session",
        type=int,
        default=DEFAULT_MAX_ORDERS_PER_SESSION,
        help=(
            f"Max orders per session (default: {DEFAULT_MAX_ORDERS_PER_SESSION}, "
            f"hard max: {PILOT_HARD_MAX_ORDERS_PER_SESSION})."
        ),
    )
    parser.add_argument(
        "--min-trade-notional",
        type=str,
        default=str(DEFAULT_MIN_TRADE_NOTIONAL),
        help=(
            "Minimum USD notional for non-full-exit rebalance trades "
            f"(default: {DEFAULT_MIN_TRADE_NOTIONAL})."
        ),
    )
    parser.add_argument(
        "--open-buffer-minutes",
        type=int,
        default=DEFAULT_OPEN_BUFFER_MINUTES,
        help=f"NYSE open buffer in minutes (default: {DEFAULT_OPEN_BUFFER_MINUTES}).",
    )
    parser.add_argument(
        "--close-buffer-minutes",
        type=int,
        default=DEFAULT_CLOSE_BUFFER_MINUTES,
        help=f"NYSE close buffer in minutes (default: {DEFAULT_CLOSE_BUFFER_MINUTES}).",
    )
    parser.add_argument(
        "--broker-review",
        action="store_true",
        default=False,
        help=(
            "In review-only mode, call read-only review_equity_order "
            "(never places orders)."
        ),
    )
    parser.add_argument(
        "--execute-live-orders",
        action="store_true",
        default=False,
        help="Required flag #1 for execute-live.",
    )
    parser.add_argument(
        "--owner-live-consent",
        action="store_true",
        default=False,
        help="Required flag #2 for execute-live and cancel-open-bot-orders.",
    )
    parser.add_argument(
        "--live-order-dispatch-enabled",
        action="store_true",
        default=False,
        help="Required flag #3 for execute-live.",
    )
    parser.add_argument(
        "--kill-switch-reason",
        type=str,
        default=None,
        help="Reason recorded when engaging the kill switch.",
    )
    parser.add_argument(
        "--actor",
        type=str,
        default="owner",
        help="Operator actor name for audit trail (default: owner).",
    )
    parser.add_argument(
        "--redirect-uri",
        type=str,
        default=DEFAULT_REDIRECT_URI,
        help=f"Loopback OAuth redirect URI (default: {DEFAULT_REDIRECT_URI}).",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=120.0,
        help="OAuth loopback callback timeout in seconds (default: 120.0).",
    )
    parser.add_argument(
        "--poll-interval-seconds",
        type=float,
        default=DEFAULT_POLL_INTERVAL_SECONDS,
        help=(
            "Standby polling interval in seconds for prime-review / prime-live "
            f"(default: {DEFAULT_POLL_INTERVAL_SECONDS})."
        ),
    )
    parser.add_argument(
        "--work-dir",
        type=str,
        default=None,
        help=(
            "Directory for primed run refreshed artifacts "
            "(default: <state-root>/primed-runs)."
        ),
    )
    return parser


def extract_verified_account_number_from_observation(
    obs_path: Path,
    expected_fingerprint: str,
) -> str | None:
    """Return the bound account number from observation JSON when SHA-256 matches."""
    if not isinstance(expected_fingerprint, str) or not expected_fingerprint.strip():
        return None
    try:
        payload = json.loads(obs_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, Mapping):
        return None
    acct_payload = payload.get("account_payload", {})
    if not isinstance(acct_payload, Mapping):
        return None

    candidates: list[str] = []
    direct = acct_payload.get("account_number")
    if isinstance(direct, str) and direct.strip():
        candidates.append(direct)

    data = acct_payload.get("data")
    account_lists: list[object] = []
    if isinstance(data, Mapping):
        account_lists.append(data.get("accounts"))
    account_lists.append(acct_payload.get("accounts"))
    for accounts in account_lists:
        if not isinstance(accounts, list):
            continue
        for entry in accounts:
            if not isinstance(entry, Mapping):
                continue
            raw = entry.get("account_number")
            if isinstance(raw, str) and raw.strip():
                candidates.append(raw)

    for raw in candidates:
        if hashlib.sha256(raw.encode("utf-8")).hexdigest() == expected_fingerprint:
            return raw
    return None


def main(
    argv: Sequence[str] | None = None,
    *,
    transport_factory: Callable[[], BrokerExecutionTransport] | None = None,
    confirm_order_fn: (
        Callable[[SupervisedOrderIntent, Mapping[str, object] | None], str] | None
    ) = None,
    confirm_prime_fn: (Callable[[str, Mapping[str, object]], str] | None) = None,
    now_utc: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    refresh_inputs_fn: (
        Callable[[datetime], tuple[str | Path, str | Path]] | None
    ) = None,
) -> int:
    """CLI entrypoint for supervised live-pilot operations."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    needs_transport = args.action in {
        "execute-live",
        "cancel-open-bot-orders",
        "prime-review",
        "prime-live",
    } or (args.action == "review-only" and args.broker_review)
    try:
        max_order_notional = Decimal(args.max_order_notional)
        max_session_notional = Decimal(args.max_session_notional)
        min_trade_notional = Decimal(args.min_trade_notional)
    except Exception:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "INVALID_DECIMAL_ARGUMENT",
                    "orders_placed": 0,
                    "live_order_dispatch_enabled": False,
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2

    transport: BrokerExecutionTransport | None = None
    if needs_transport:
        if transport_factory is not None:
            transport = transport_factory()
        else:
            attestation = q6_accepted_account_scope_attestation()
            binding = AccountBinding(attestation.account_fingerprint)
            obs_path = (
                Path(args.observation_file)
                if isinstance(args.observation_file, str)
                and args.observation_file.strip()
                else None
            )

            def _resolve_from_observation(fingerprint: str) -> str:
                if obs_path is None or not obs_path.exists():
                    raise SupervisedPilotCliError("ACCOUNT_NUMBER_RESOLVER_UNAVAILABLE")
                raw = extract_verified_account_number_from_observation(
                    obs_path, fingerprint
                )
                if raw is None:
                    raise SupervisedPilotCliError("ACCOUNT_NUMBER_FINGERPRINT_MISMATCH")
                return raw

            transport = _build_default_windows_adapter(
                account_binding=binding,
                account_number_resolver=_resolve_from_observation,
                redirect_uri=args.redirect_uri,
                timeout_seconds=args.timeout_seconds,
            )

    try:
        result = run_supervised_pilot(
            action=args.action,
            state_root=args.state_root,
            packet_dir=args.packet_dir,
            observation_file=args.observation_file,
            strategy=args.strategy,
            allow_fractional_shares=not args.whole_shares_only,
            max_order_notional=max_order_notional,
            max_session_notional=max_session_notional,
            max_orders_per_session=args.max_orders_per_session,
            min_trade_notional=min_trade_notional,
            open_buffer_minutes=args.open_buffer_minutes,
            close_buffer_minutes=args.close_buffer_minutes,
            broker_review=args.broker_review,
            execute_live_orders=args.execute_live_orders,
            owner_live_consent=args.owner_live_consent,
            live_order_dispatch_enabled=args.live_order_dispatch_enabled,
            kill_switch_reason=args.kill_switch_reason,
            actor=args.actor,
            now_utc=now_utc,
            transport=transport,
            confirm_order_fn=confirm_order_fn,
            confirm_prime_fn=confirm_prime_fn,
            poll_interval_seconds=args.poll_interval_seconds,
            work_dir=args.work_dir,
            clock=clock,
            sleep_fn=sleep_fn,
            refresh_inputs_fn=refresh_inputs_fn,
            redirect_uri=args.redirect_uri,
            timeout_seconds=args.timeout_seconds,
        )
    except (SupervisedPilotCliError, SupervisedExecutionError) as error:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": str(error),
                    "orders_placed": 0,
                    "live_order_dispatch_enabled": False,
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1

    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


__all__ = [
    "DEFAULT_CLOSE_BUFFER_MINUTES",
    "DEFAULT_MAX_ORDERS_PER_SESSION",
    "DEFAULT_MAX_ORDER_NOTIONAL",
    "DEFAULT_MAX_SESSION_NOTIONAL",
    "DEFAULT_MIN_TRADE_NOTIONAL",
    "DEFAULT_OPEN_BUFFER_MINUTES",
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "DEFAULT_REDIRECT_URI",
    "PILOT_HARD_MAX_ORDERS_PER_SESSION",
    "PILOT_HARD_MAX_ORDER_NOTIONAL",
    "PILOT_HARD_MAX_SESSION_NOTIONAL",
    "VALID_ACTIONS",
    "VALID_STRATEGIES",
    "SupervisedPilotCliError",
    "build_pilot_intents_from_preview",
    "expected_confirmation_phrase",
    "expected_prime_live_phrase",
    "main",
    "run_supervised_pilot",
]

if __name__ == "__main__":
    raise SystemExit(main())
