"""Strictly bounded, fail-closed supervised live-pilot operator CLI.

Supports four explicit operator actions:
- ``review-only`` (default): offline packet admission, shadow observation and
  live quote loading, strategy preview, pilot intent construction, trading
  window / kill-switch / reconciliation checks, and optional read-only
  ``review_equity_order`` preview (never places orders).
- ``execute-live``: fails closed unless all three explicit consent flags
  (``--execute-live-orders``, ``--owner-live-consent``,
  ``--live-order-dispatch-enabled``), active NYSE trading window, disarmed kill
  switch, clean reconciliation, hard micro-pilot notional/order ceilings, and
  per-order exact interactive confirmation phrase all pass.
- ``engage-kill-switch``: persists the durable kill switch in
  ``SupervisedExecutionStore`` with zero broker calls.
- ``cancel-open-bot-orders``: cancels only tracked bot orders via
  ``SupervisedExecutionCoordinator`` (requires ``--owner-live-consent``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Final
from uuid import UUID, uuid5

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.live_shadow_capture import (
    LiveShadowCaptureError,
    load_market_quotes_from_capture_json,
)
from trading_bot.portfolio_manager.models import AccountBinding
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
from trading_bot.portfolio_manager.risk import RiskDisposition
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
    TradingWindowError,
    TradingWindowEvaluator,
)

PILOT_HARD_MAX_ORDER_NOTIONAL: Final[Decimal] = Decimal("250.00")
PILOT_HARD_MAX_SESSION_NOTIONAL: Final[Decimal] = Decimal("500.00")
PILOT_HARD_MAX_ORDERS_PER_SESSION: Final[int] = 4

DEFAULT_MAX_ORDER_NOTIONAL: Final[Decimal] = Decimal("50.00")
DEFAULT_MAX_SESSION_NOTIONAL: Final[Decimal] = Decimal("100.00")
DEFAULT_MAX_ORDERS_PER_SESSION: Final[int] = 2
DEFAULT_OPEN_BUFFER_MINUTES: Final[int] = 5
DEFAULT_CLOSE_BUFFER_MINUTES: Final[int] = 5
DEFAULT_REDIRECT_URI: Final[str] = "http://127.0.0.1:8765/robinhood/callback"

VALID_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        "review-only",
        "execute-live",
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


def build_pilot_intents_from_preview(
    preview: ShadowRiskPreview,
    *,
    account_fingerprint: str,
    allow_fractional_shares: bool = True,
    max_order_notional: Decimal = DEFAULT_MAX_ORDER_NOTIONAL,
    limit_price_collar_bps: int = 25,
) -> tuple[SupervisedOrderIntent, ...]:
    """Convert PREVIEW_APPROVED evaluations into deterministic supervised intents."""
    if not isinstance(preview, ShadowRiskPreview):
        raise SupervisedPilotCliError("INVALID_SHADOW_RISK_PREVIEW")
    fingerprint = _require_hex64(account_fingerprint, "account_fingerprint")
    if type(allow_fractional_shares) is not bool:
        raise SupervisedPilotCliError("INVALID_ALLOW_FRACTIONAL_SHARES")
    cap = _validate_positive_decimal(
        max_order_notional,
        "max_order_notional",
        hard_max=PILOT_HARD_MAX_ORDER_NOTIONAL,
    )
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

    intents: list[SupervisedOrderIntent] = []
    for evaluation in preview.evaluations:
        if evaluation.disposition is not RiskDisposition.PREVIEW_APPROVED:
            continue
        if evaluation.order_side is None or evaluation.order_quantity <= _ZERO:
            continue
        raw_side = evaluation.order_side
        side = raw_side.value if hasattr(raw_side, "value") else str(raw_side)
        if side not in {"BUY", "SELL"}:
            raise SupervisedPilotCliError("UNSUPPORTED_ORDER_SIDE")

        if allow_fractional_shares:
            dollar_amount = evaluation.estimated_gross_notional.quantize(
                _CENT, rounding=ROUND_DOWN
            )
            if dollar_amount < _MIN_FRACTIONAL_DOLLAR:
                continue
            if dollar_amount > cap or dollar_amount > PILOT_HARD_MAX_ORDER_NOTIONAL:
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
            intents.append(
                SupervisedOrderIntent(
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
            )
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
            if notional > cap or notional > PILOT_HARD_MAX_ORDER_NOTIONAL:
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
            intents.append(
                SupervisedOrderIntent(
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
            )

    return tuple(intents)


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
    max_observation_age: timedelta = timedelta(minutes=5),
    max_packet_age_sessions: int = 1,
    max_equity_drift_usd: Decimal = Decimal("1.00"),
) -> dict[str, object]:
    """Execute one bounded, fail-closed supervised live-pilot operator action."""
    if action not in VALID_ACTIONS:
        raise SupervisedPilotCliError(f"UNSUPPORTED_ACTION:{action}")
    if strategy not in VALID_STRATEGIES:
        raise SupervisedPilotCliError(f"UNSUPPORTED_STRATEGY:{strategy}")

    order_cap = _validate_positive_decimal(
        max_order_notional,
        "max_order_notional",
        hard_max=PILOT_HARD_MAX_ORDER_NOTIONAL,
    )
    session_cap = _validate_positive_decimal(
        max_session_notional,
        "max_session_notional",
        hard_max=PILOT_HARD_MAX_SESSION_NOTIONAL,
    )
    if (
        type(max_orders_per_session) is not int
        or max_orders_per_session < 1
        or max_orders_per_session > PILOT_HARD_MAX_ORDERS_PER_SESSION
    ):
        raise SupervisedPilotCliError("MAX_ORDERS_EXCEEDS_PILOT_HARD_CAP")

    active_attestation = (
        q6_accepted_account_scope_attestation() if attestation is None else attestation
    )
    account_binding = AccountBinding(active_attestation.account_fingerprint)
    store = SupervisedExecutionStore(state_root, account_binding.fingerprint)
    now = datetime.now(UTC) if now_utc is None else normalize_utc(now_utc, "now_utc")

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

    obs_path = Path(observation_file)
    try:
        observation = load_shadow_observation_from_json(
            obs_path,
            account_binding=account_binding,
            attestation=active_attestation,
        )
        shadow_snapshot = adopt_shadow_observation(
            observation,
            account_binding,
            attestation=active_attestation,
            as_of=now,
            maximum_observation_age=max_observation_age,
        )
    except ShadowPreviewError as exc:
        raise SupervisedPilotCliError(f"OBSERVATION_LOAD_FAILED:{exc}") from None

    packet_universe = tuple(series.symbol for series in packet.signal_bars)

    market_quotes = None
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
                policy=low_turn_dual_trend_risk_policy(),
                limit_price_collar_bps=limit_price_collar_bps,
                allow_fractional_shares=allow_fractional_shares,
                market_quotes=market_quotes,
            )
            preview, _lineage = pipeline.preview(shadow_snapshot, decision_at=now)
        elif strategy == "strategy_k":
            pipeline_k = StrategyKShadowStrategyPipeline(
                packet,
                admission,
                policy=strategy_k_risk_policy(),
                limit_price_collar_bps=limit_price_collar_bps,
                allow_fractional_shares=allow_fractional_shares,
                market_quotes=market_quotes,
            )
            preview, _lineage = pipeline_k.preview(shadow_snapshot, decision_at=now)
        else:
            pipeline_b = BalancedTop3ShadowStrategyPipeline(
                packet,
                admission,
                limit_price_collar_bps=limit_price_collar_bps,
                allow_fractional_shares=allow_fractional_shares,
                market_quotes=market_quotes,
            )
            preview, _lineage = pipeline_b.preview(shadow_snapshot, decision_at=now)
    except (ShadowStrategyError, ShadowPreviewError) as exc:
        raise SupervisedPilotCliError(f"STRATEGY_PREVIEW_FAILED:{exc}") from None

    intents = build_pilot_intents_from_preview(
        preview,
        account_fingerprint=account_binding.fingerprint,
        allow_fractional_shares=allow_fractional_shares,
        max_order_notional=order_cap,
        limit_price_collar_bps=limit_price_collar_bps,
    )

    if len(intents) > max_orders_per_session:
        raise SupervisedPilotCliError("ORDER_COUNT_EXCEEDS_SESSION_CAP")
    total_session_notional = sum(
        (intent.order_notional for intent in intents), start=_ZERO
    )
    if total_session_notional > session_cap:
        raise SupervisedPilotCliError("SESSION_NOTIONAL_EXCEEDS_PILOT_CAP")

    approved_symbols = frozenset(Symbol(sym) for sym in packet_universe)
    exec_policy = SupervisedExecutionPolicy(
        live_order_dispatch_enabled=(
            action == "execute-live" and live_order_dispatch_enabled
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
    reconciliation = coordinator.reconcile_broker_state(observation, as_of=now)

    if action == "review-only":
        broker_reviews: list[dict[str, object]] = []
        if broker_review:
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
        return {
            "ok": True,
            "action": "review-only",
            "account_fingerprint": account_binding.fingerprint,
            "strategy": strategy,
            "evaluated_at_utc": now.isoformat(),
            "trading_window_open": window.is_within_trading_window,
            "trading_window_state": window.state.value,
            "kill_switch_engaged": ks_state.engaged,
            "reconciliation_clean": reconciliation.clean,
            "reconciliation_blockers": list(reconciliation.blockers),
            "intents": [_intent_summary_dict(intent) for intent in intents],
            "broker_reviews": broker_reviews,
            "orders_placed": 0,
            "live_order_dispatch_enabled": False,
        }

    # action == "execute-live"
    assert transport is not None
    confirmer = (
        _default_interactive_confirm if confirm_order_fn is None else confirm_order_fn
    )
    dispatch_results: list[dict[str, object]] = []
    orders_placed = 0
    for intent in intents:
        review_payload = _call_broker_review(
            transport, account_binding.fingerprint, intent
        )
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
            break

        result = coordinator.dispatch_order(
            approval,
            observation,
            now_utc=now,
            now_monotonic_ns=now_monotonic_ns_fn(),
        )
        if result.status == "SUBMITTED":
            orders_placed += 1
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

    return {
        "ok": True,
        "action": "execute-live",
        "account_fingerprint": account_binding.fingerprint,
        "strategy": strategy,
        "evaluated_at_utc": now.isoformat(),
        "trading_window_open": window.is_within_trading_window,
        "trading_window_state": window.state.value,
        "kill_switch_engaged": ks_state.engaged,
        "reconciliation_clean": reconciliation.clean,
        "reconciliation_blockers": list(reconciliation.blockers),
        "intents": [_intent_summary_dict(intent) for intent in intents],
        "dispatch_results": dispatch_results,
        "orders_placed": orders_placed,
        "live_order_dispatch_enabled": True,
    }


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
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    transport_factory: Callable[[], BrokerExecutionTransport] | None = None,
    confirm_order_fn: (
        Callable[[SupervisedOrderIntent, Mapping[str, object] | None], str] | None
    ) = None,
    now_utc: datetime | None = None,
) -> int:
    """CLI entrypoint for supervised live-pilot operations."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    needs_transport = (
        args.action == "execute-live"
        or args.action == "cancel-open-bot-orders"
        or (args.action == "review-only" and args.broker_review)
    )
    try:
        max_order_notional = Decimal(args.max_order_notional)
        max_session_notional = Decimal(args.max_session_notional)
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
                payload = json.loads(obs_path.read_text(encoding="utf-8"))
                acct_payload = payload.get("account_payload", {})
                raw = acct_payload.get("account_number")
                if not isinstance(raw, str) or not raw.strip():
                    data = acct_payload.get("data", {})
                    accounts = (
                        data.get("accounts", []) if isinstance(data, dict) else []
                    )
                    if accounts and isinstance(accounts[0], dict):
                        raw = accounts[0].get("account_number")
                if not isinstance(raw, str) or not raw.strip():
                    raise SupervisedPilotCliError("ACCOUNT_NUMBER_RESOLVER_UNAVAILABLE")
                if hashlib.sha256(raw.encode("utf-8")).hexdigest() != fingerprint:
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
    "DEFAULT_OPEN_BUFFER_MINUTES",
    "DEFAULT_REDIRECT_URI",
    "PILOT_HARD_MAX_ORDERS_PER_SESSION",
    "PILOT_HARD_MAX_ORDER_NOTIONAL",
    "PILOT_HARD_MAX_SESSION_NOTIONAL",
    "VALID_ACTIONS",
    "VALID_STRATEGIES",
    "SupervisedPilotCliError",
    "build_pilot_intents_from_preview",
    "expected_confirmation_phrase",
    "main",
    "run_supervised_pilot",
]

if __name__ == "__main__":
    raise SystemExit(main())
