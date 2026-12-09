from __future__ import annotations

import decimal
import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest

from trading_bot.domain import Symbol
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationCoverage,
    ObservationProvenance,
    OrderCoverage,
    OrderObservation,
    OrderOwnership,
    PortfolioObservation,
    PositionObservation,
)
from trading_bot.portfolio_manager.state_maintenance import (
    SUPERVISED_EXECUTION_STATE_ROOT,
)
from trading_bot.portfolio_manager.supervised_execution import (
    ReconciliationGateReport,
    SupervisedApproval,
    SupervisedExecutionCoordinator,
    SupervisedExecutionError,
    SupervisedExecutionPolicy,
    SupervisedExecutionStore,
    SupervisedOrderIntent,
)
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowEvaluator,
    TradingWindowState,
)

_ACCOUNT = hashlib.sha256(b"supervised-exec-test-account/v1").hexdigest()
_OTHER_ACCOUNT = hashlib.sha256(b"supervised-exec-other-account/v1").hexdigest()
_NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
_SNAPSHOT_ID = uuid5(NAMESPACE_URL, "snapshot:supervised-exec:1")


class FakeExecutionTransport:
    def __init__(
        self,
        *,
        place_response: Mapping[str, object] | None = None,
        place_error: BaseException | None = None,
        review_response: Mapping[str, object] | None = None,
        review_error: BaseException | None = None,
        cancel_error: BaseException | None = None,
    ) -> None:
        self.place_response: Mapping[str, object] = (
            {"order_id": "rh-order-001"} if place_response is None else place_response
        )
        self.place_error = place_error
        self.review_response: Mapping[str, object] = (
            {"ok": True} if review_response is None else review_response
        )
        self.review_error = review_error
        self.cancel_error = cancel_error
        self.place_calls: list[dict[str, object]] = []
        self.review_calls: list[dict[str, object]] = []
        self.cancel_calls: list[dict[str, object]] = []

    def review_equity_order(
        self,
        *,
        account_fingerprint: str,
        symbol: str,
        side: str,
        quantity: int | None = None,
        limit_price: Decimal | None = None,
        time_in_force: str,
        market_hours: str,
        order_type: str = "limit",
        dollar_amount: Decimal | None = None,
    ) -> Mapping[str, object]:
        payload: dict[str, object] = {
            "account_fingerprint": account_fingerprint,
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "limit_price": limit_price,
            "time_in_force": time_in_force,
            "market_hours": market_hours,
            "order_type": order_type,
            "dollar_amount": dollar_amount,
        }
        self.review_calls.append(payload)
        if self.review_error is not None:
            raise self.review_error
        return self.review_response

    def place_equity_order(
        self,
        *,
        account_fingerprint: str,
        symbol: str,
        side: str,
        quantity: int | None = None,
        limit_price: Decimal | None = None,
        time_in_force: str,
        market_hours: str,
        ref_id: str,
        order_type: str = "limit",
        dollar_amount: Decimal | None = None,
    ) -> Mapping[str, object]:
        payload: dict[str, object] = {
            "account_fingerprint": account_fingerprint,
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "limit_price": limit_price,
            "time_in_force": time_in_force,
            "market_hours": market_hours,
            "ref_id": ref_id,
            "order_type": order_type,
            "dollar_amount": dollar_amount,
        }
        self.place_calls.append(payload)
        if self.place_error is not None:
            raise self.place_error
        return self.place_response

    def cancel_equity_order(
        self,
        *,
        account_fingerprint: str,
        provider_order_id: str,
    ) -> Mapping[str, object]:
        payload: dict[str, object] = {
            "account_fingerprint": account_fingerprint,
            "provider_order_id": provider_order_id,
        }
        self.cancel_calls.append(payload)
        if self.cancel_error is not None:
            raise self.cancel_error
        return {"cancelled": True}


_SPY = Symbol("SPY")
_TLT = Symbol("TLT")


def _policy(
    *,
    live_order_dispatch_enabled: bool = True,
    max_order_notional_usd: Decimal = Decimal("1500"),
    max_equity_drift_usd: Decimal = Decimal("0"),
    approval_ttl_ns: int = 30_000_000_000,
    approved_symbols: frozenset[Symbol] = frozenset({_SPY, _TLT}),
) -> SupervisedExecutionPolicy:
    return SupervisedExecutionPolicy(
        live_order_dispatch_enabled=live_order_dispatch_enabled,
        max_order_notional_usd=max_order_notional_usd,
        max_equity_drift_usd=max_equity_drift_usd,
        approval_ttl_ns=approval_ttl_ns,
        approved_symbols=approved_symbols,
    )


def _intent(
    *,
    label: str = "1",
    leg_id: str = "leg-1",
    account_fingerprint: str = _ACCOUNT,
    symbol: Symbol = _SPY,
    side: str = "BUY",
    quantity: int = 2,
    limit_price: Decimal = Decimal("500.25"),
    observation_snapshot_id: UUID | None = None,
) -> SupervisedOrderIntent:
    snapshot_id = (
        _observation(account_fingerprint=account_fingerprint).snapshot_id
        if observation_snapshot_id is None
        else observation_snapshot_id
    )
    return SupervisedOrderIntent(
        intent_id=str(uuid5(NAMESPACE_URL, f"intent:{label}")),
        leg_id=leg_id,
        account_fingerprint=account_fingerprint,
        symbol=symbol,
        side=side,
        quantity=quantity,
        limit_price=limit_price,
        preview_digest=hashlib.sha256(f"preview:{label}:{leg_id}".encode()).hexdigest(),
        observation_snapshot_id=snapshot_id,
    )


def _observation(
    *,
    account_fingerprint: str = _ACCOUNT,
    observed_account_fingerprint: str | None = None,
    cash: Decimal | None = Decimal("4000"),
    unleveraged_buying_power: Decimal | None = Decimal("4000"),
    broker_reported_equity: Decimal | None = Decimal("6500"),
    positions: tuple[PositionObservation, ...] | None = None,
    orders: tuple[OrderObservation, ...] = (),
) -> PortfolioObservation:
    if positions is None:
        positions = (
            PositionObservation(
                symbol=Symbol("SPY"),
                quantity=Decimal("5"),
                available_to_sell=Decimal("5"),
                average_cost=Decimal("480"),
                current_price=Decimal("500"),
                price_observed_at=_NOW,
                supported=True,
            ),
        )
    return PortfolioObservation(
        observed_at=_NOW,
        account_fingerprint=account_fingerprint,
        observed_account_fingerprint=(
            observed_account_fingerprint or account_fingerprint
        ),
        broker_reported_equity=broker_reported_equity,
        cash=cash,
        buying_power=unleveraged_buying_power,
        unleveraged_buying_power=unleveraged_buying_power,
        positions=positions,
        orders=orders,
        coverage=ObservationCoverage(
            account_bound=True,
            portfolio_complete=True,
            positions_complete=True,
            quotes_complete=True,
            pagination_complete=True,
            order_scope=OrderCoverage.SYNTHETIC_COMPLETE,
        ),
        provenance=ObservationProvenance.SYNTHETIC,
    )


def _coordinator(
    tmp_path: Path,
    *,
    policy: SupervisedExecutionPolicy | None = None,
    transport: FakeExecutionTransport | None = None,
) -> tuple[
    SupervisedExecutionCoordinator,
    SupervisedExecutionStore,
    FakeExecutionTransport,
]:
    store = SupervisedExecutionStore(tmp_path / "exec-state", _ACCOUNT)
    fake_transport = transport or FakeExecutionTransport()
    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT),
        policy=policy or _policy(),
        store=store,
        transport=fake_transport,
    )
    return coordinator, store, fake_transport


def test_state_root_constant_and_store_namespace(tmp_path: Path) -> None:
    assert SUPERVISED_EXECUTION_STATE_ROOT == Path(
        r"F:\AI\portfolio-manager-state\supervised-execution"
    )
    store = SupervisedExecutionStore(tmp_path / "exec-state", _ACCOUNT)
    assert store.path == (
        tmp_path / "exec-state" / _ACCOUNT / "supervised-execution.sqlite3"
    )
    assert not store.path.exists()


def test_default_policy_is_disarmed_and_rejects_dispatch_with_zero_transport_calls(
    tmp_path: Path,
) -> None:
    disarmed_policy = SupervisedExecutionPolicy(
        max_order_notional_usd=Decimal("1500"),
        approved_symbols=frozenset({Symbol("SPY")}),
    )
    assert disarmed_policy.live_order_dispatch_enabled is False

    coordinator, store, transport = _coordinator(tmp_path, policy=disarmed_policy)
    intent = _intent()
    approval = coordinator.authorize_order(
        intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    result = coordinator.dispatch_order(
        approval,
        _observation(),
        now_utc=_NOW + timedelta(seconds=1),
        now_monotonic_ns=2_000,
    )

    assert result.status == "REJECTED"
    assert result.reason == "LIVE_ORDER_DISPATCH_DISABLED"
    assert result.dispatched is False
    assert result.ambiguous_hold_latched is False
    assert result.provider_order_id is None
    assert transport.place_calls == []
    assert store.list_intents() == ()


def test_policy_and_intent_validation_and_ambient_decimal_independence() -> None:
    with pytest.raises(ValueError, match="whole_shares_only"):
        SupervisedExecutionPolicy(
            max_order_notional_usd=Decimal("500"),
            approved_symbols=frozenset({Symbol("SPY")}),
            whole_shares_only=False,
        )
    with pytest.raises(ValueError, match="limit_orders_only"):
        SupervisedExecutionPolicy(
            max_order_notional_usd=Decimal("500"),
            approved_symbols=frozenset({Symbol("SPY")}),
            limit_orders_only=False,
        )
    with pytest.raises(ValueError, match="nonempty"):
        SupervisedExecutionPolicy(
            max_order_notional_usd=Decimal("500"),
            approved_symbols=frozenset(),
        )
    too_many = frozenset(Symbol(f"SYM{i}") for i in range(21))
    with pytest.raises(ValueError, match="20"):
        SupervisedExecutionPolicy(
            max_order_notional_usd=Decimal("500"),
            approved_symbols=too_many,
        )

    for bad_qty in (0, -1, True, Decimal("1.5"), 1.5):
        with pytest.raises((TypeError, ValueError)):
            _intent(quantity=bad_qty)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="order_type"):
        SupervisedOrderIntent(
            intent_id=str(uuid5(NAMESPACE_URL, "intent:stop")),
            leg_id="leg-1",
            account_fingerprint=_ACCOUNT,
            symbol=Symbol("SPY"),
            side="BUY",
            quantity=1,
            limit_price=Decimal("100"),
            preview_digest=hashlib.sha256(b"p").hexdigest(),
            observation_snapshot_id=_SNAPSHOT_ID,
            order_type="stop",
        )
    with pytest.raises(ValueError, match="time_in_force"):
        SupervisedOrderIntent(
            intent_id=str(uuid5(NAMESPACE_URL, "intent:gtc")),
            leg_id="leg-1",
            account_fingerprint=_ACCOUNT,
            symbol=Symbol("SPY"),
            side="BUY",
            quantity=1,
            limit_price=Decimal("100"),
            preview_digest=hashlib.sha256(b"p").hexdigest(),
            observation_snapshot_id=_SNAPSHOT_ID,
            time_in_force="gtc",
        )
    with pytest.raises(ValueError, match="market_hours"):
        SupervisedOrderIntent(
            intent_id=str(uuid5(NAMESPACE_URL, "intent:ext")),
            leg_id="leg-1",
            account_fingerprint=_ACCOUNT,
            symbol=Symbol("SPY"),
            side="BUY",
            quantity=1,
            limit_price=Decimal("100"),
            preview_digest=hashlib.sha256(b"p").hexdigest(),
            observation_snapshot_id=_SNAPSHOT_ID,
            market_hours="extended_hours",
        )

    intent = _intent(quantity=3, limit_price=Decimal("123.4567"))
    with decimal.localcontext() as ctx:
        ctx.prec = 2
        notional = intent.order_notional
        ref_a = intent.ref_id
    with decimal.localcontext() as ctx:
        ctx.prec = 28
        ref_b = intent.ref_id
    assert notional == Decimal("370.3701")
    assert ref_a == ref_b
    assert UUID(ref_a).version == 5


def test_authorization_and_dispatch_policy_guards_and_ttl(tmp_path: Path) -> None:
    coordinator, _, transport = _coordinator(
        tmp_path,
        policy=_policy(
            max_order_notional_usd=Decimal("1000"),
            approval_ttl_ns=10_000,
            approved_symbols=frozenset({Symbol("SPY")}),
        ),
    )

    with pytest.raises(SupervisedExecutionError, match="SYMBOL_NOT_APPROVED"):
        coordinator.authorize_order(
            _intent(symbol=Symbol("QQQ"), quantity=1, limit_price=Decimal("100")),
            approved_by="operator",
            approved_at=_NOW,
            approved_monotonic_ns=1_000,
        )

    with pytest.raises(SupervisedExecutionError, match="ORDER_NOTIONAL_EXCEEDS_CAP"):
        coordinator.authorize_order(
            _intent(quantity=3, limit_price=Decimal("500")),
            approved_by="operator",
            approved_at=_NOW,
            approved_monotonic_ns=1_000,
        )

    with pytest.raises(SupervisedExecutionError, match="ACCOUNT_FINGERPRINT_MISMATCH"):
        coordinator.authorize_order(
            _intent(account_fingerprint=_OTHER_ACCOUNT),
            approved_by="operator",
            approved_at=_NOW,
            approved_monotonic_ns=1_000,
        )

    valid_intent = _intent(quantity=1, limit_price=Decimal("500"))
    approval = coordinator.authorize_order(
        valid_intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=5_000,
    )

    expired = coordinator.dispatch_order(
        approval,
        _observation(),
        now_utc=_NOW + timedelta(seconds=1),
        now_monotonic_ns=15_001,
    )
    assert expired.status == "REJECTED"
    assert expired.reason == "APPROVAL_EXPIRED"
    assert expired.dispatched is False

    regressed = coordinator.dispatch_order(
        approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=4_999,
    )
    assert regressed.status == "REJECTED"
    assert regressed.reason == "APPROVAL_EXPIRED"
    assert regressed.dispatched is False
    assert transport.place_calls == []


def test_durable_kill_switch_blocks_and_requires_clean_reconciliation_to_reset(
    tmp_path: Path,
) -> None:
    coordinator, _, transport = _coordinator(tmp_path)
    intent = _intent()
    approval = coordinator.authorize_order(
        intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )

    engaged = coordinator.engage_kill_switch(
        "manual safety halt", actor="operator", at=_NOW
    )
    assert engaged.engaged is True

    # Reload from fresh store & coordinator to verify durability across restarts.
    restarted_store = SupervisedExecutionStore(tmp_path / "exec-state", _ACCOUNT)
    restarted_coord = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT),
        policy=_policy(),
        store=restarted_store,
        transport=transport,
    )
    assert restarted_store.kill_switch_state().engaged is True

    with pytest.raises(SupervisedExecutionError, match="KILL_SWITCH_ENGAGED"):
        restarted_coord.authorize_order(
            intent,
            approved_by="operator",
            approved_at=_NOW,
            approved_monotonic_ns=2_000,
        )

    blocked = restarted_coord.dispatch_order(
        approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=2_000,
    )
    assert blocked.status == "REJECTED"
    assert blocked.reason == "KILL_SWITCH_ENGAGED"
    assert blocked.dispatched is False
    assert transport.place_calls == []

    dirty_obs = _observation(
        orders=(
            OrderObservation(
                order_id="manual-1",
                symbol=Symbol("SPY"),
                side="buy",
                state="open",
                quantity=Decimal("1"),
                filled_quantity=Decimal("0"),
                created_at=_NOW,
                ownership=OrderOwnership.EXTERNAL,
            ),
        )
    )
    dirty_report = restarted_coord.reconcile_broker_state(dirty_obs, as_of=_NOW)
    assert dirty_report.clean is False

    with pytest.raises(SupervisedExecutionError, match="RECONCILIATION_NOT_CLEAN"):
        restarted_coord.reset_kill_switch(
            actor="operator", at=_NOW, reconciliation_report=dirty_report
        )

    clean_report = restarted_coord.reconcile_broker_state(_observation(), as_of=_NOW)
    assert clean_report.clean is True
    reset_state = restarted_coord.reset_kill_switch(
        actor="operator", at=_NOW, reconciliation_report=clean_report
    )
    assert reset_state.engaged is False
    assert reset_state.reason is None


def test_reconciliation_gate_detects_all_required_blockers(tmp_path: Path) -> None:
    coordinator, store, _ = _coordinator(
        tmp_path, policy=_policy(max_equity_drift_usd=Decimal("1.00"))
    )

    # Known bot order is allowed; unknown/manual/partial/unsettled/drift block.
    known_intent = _intent(label="known")
    store.reserve_intent(known_intent, at=_NOW)
    store.mark_submitted(
        known_intent.intent_id,
        known_intent.leg_id,
        provider_order_id="bot-known-1",
        at=_NOW,
    )

    clean_with_known = coordinator.reconcile_broker_state(
        _observation(
            broker_reported_equity=Decimal("6500.50"),
            orders=(
                OrderObservation(
                    order_id="bot-known-1",
                    symbol=Symbol("SPY"),
                    side="buy",
                    state="confirmed",
                    quantity=Decimal("2"),
                    filled_quantity=Decimal("0"),
                    created_at=_NOW,
                    ownership=OrderOwnership.BOT,
                ),
            ),
        ),
        as_of=_NOW,
    )
    assert clean_with_known.clean is True
    assert clean_with_known.equity_drift_usd == Decimal("0.50")

    dirty_obs = _observation(
        cash=Decimal("4000"),
        unleveraged_buying_power=Decimal("3200"),
        broker_reported_equity=Decimal("6505"),
        orders=(
            OrderObservation(
                order_id="manual-external-1",
                symbol=Symbol("SPY"),
                side="buy",
                state="open",
                quantity=Decimal("1"),
                filled_quantity=Decimal("0"),
                created_at=_NOW,
                ownership=OrderOwnership.EXTERNAL,
            ),
            OrderObservation(
                order_id="unknown-bot-id",
                symbol=Symbol("SPY"),
                side="buy",
                state="open",
                quantity=Decimal("1"),
                filled_quantity=Decimal("0"),
                created_at=_NOW,
                ownership=OrderOwnership.BOT,
            ),
            OrderObservation(
                order_id="bot-known-1",
                symbol=Symbol("SPY"),
                side="buy",
                state="partially_filled",
                quantity=Decimal("2"),
                filled_quantity=Decimal("1"),
                created_at=_NOW,
                ownership=OrderOwnership.BOT,
            ),
        ),
    )
    report = coordinator.reconcile_broker_state(dirty_obs, as_of=_NOW)
    assert report.clean is False
    assert report.out_of_band_order_ids == ("manual-external-1", "unknown-bot-id")
    assert report.working_partial_order_ids == ("bot-known-1",)
    assert report.unsettled_sell_proceeds_blocked is True
    assert report.equity_drift_usd == Decimal("5")
    assert "OUT_OF_BAND_OR_UNKNOWN_ORDERS" in report.blockers
    assert "WORKING_PARTIAL_FILLS" in report.blockers
    assert "UNSETTLED_SELL_PROCEEDS_RISK" in report.blockers
    assert "EQUITY_DRIFT_EXCEEDED" in report.blockers


def test_happy_path_reservation_no_resend_and_buying_power_sell_guards(
    tmp_path: Path,
) -> None:
    coordinator, store, transport = _coordinator(tmp_path)

    # Insufficient unleveraged buying power for BUY
    low_bp_obs = _observation(
        cash=Decimal("1000"),
        unleveraged_buying_power=Decimal("1000"),
        broker_reported_equity=Decimal("3500"),
    )
    expensive_buy = _intent(
        label="buy-bp",
        quantity=3,
        limit_price=Decimal("400"),
        observation_snapshot_id=low_bp_obs.snapshot_id,
    )
    buy_approval = coordinator.authorize_order(
        expensive_buy,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    bp_rejected = coordinator.dispatch_order(
        buy_approval,
        low_bp_obs,
        now_utc=_NOW,
        now_monotonic_ns=2_000,
    )
    assert bp_rejected.status == "REJECTED"
    assert bp_rejected.reason == "INSUFFICIENT_UNLEVERAGED_BUYING_POWER"
    assert bp_rejected.dispatched is False
    assert transport.place_calls == []

    # Insufficient available_to_sell for SELL
    oversell = _intent(
        label="sell-qty", side="SELL", quantity=6, limit_price=Decimal("100")
    )
    sell_approval = coordinator.authorize_order(
        oversell,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    sell_rejected = coordinator.dispatch_order(
        sell_approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=2_000,
    )
    assert sell_rejected.status == "REJECTED"
    assert sell_rejected.reason == "INSUFFICIENT_AVAILABLE_TO_SELL"
    assert sell_rejected.dispatched is False
    assert transport.place_calls == []

    # Happy-path BUY dispatch
    buy_intent = _intent(label="happy", quantity=2, limit_price=Decimal("500"))
    approval = coordinator.authorize_order(
        buy_intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    submitted = coordinator.dispatch_order(
        approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=2_000,
    )
    assert submitted.status == "SUBMITTED"
    assert submitted.provider_order_id == "rh-order-001"
    assert submitted.dispatched is True
    assert submitted.ambiguous_hold_latched is False
    assert len(transport.place_calls) == 1
    assert transport.place_calls[0]["ref_id"] == buy_intent.ref_id

    # Duplicate dispatch fails closed with 0 extra transport calls after restart.
    restarted_store = SupervisedExecutionStore(tmp_path / "exec-state", _ACCOUNT)
    restarted_coord = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT),
        policy=_policy(),
        store=restarted_store,
        transport=transport,
    )
    duplicate = restarted_coord.dispatch_order(
        approval,
        _observation(),
        now_utc=_NOW + timedelta(seconds=1),
        now_monotonic_ns=3_000,
    )
    assert duplicate.status == "REJECTED"
    assert duplicate.reason == "DUPLICATE_ORDER_INTENT"
    assert duplicate.dispatched is False
    assert len(transport.place_calls) == 1

    # Monotonic partial-fill tracking
    partial = restarted_store.record_fill_progress(
        buy_intent.intent_id,
        buy_intent.leg_id,
        filled_quantity=1,
        status="PARTIALLY_FILLED",
        at=_NOW + timedelta(seconds=2),
    )
    assert partial.filled_quantity == 1
    assert partial.status == "PARTIALLY_FILLED"

    with pytest.raises(SupervisedExecutionError, match="FILL_PROGRESS_NON_MONOTONIC"):
        restarted_store.record_fill_progress(
            buy_intent.intent_id,
            buy_intent.leg_id,
            filled_quantity=0,
            status="PARTIALLY_FILLED",
            at=_NOW + timedelta(seconds=3),
        )
    with pytest.raises(
        SupervisedExecutionError, match="FILL_QUANTITY_EXCEEDS_REQUESTED"
    ):
        restarted_store.record_fill_progress(
            buy_intent.intent_id,
            buy_intent.leg_id,
            filled_quantity=3,
            status="FILLED",
            at=_NOW + timedelta(seconds=3),
        )

    filled = restarted_store.record_fill_progress(
        buy_intent.intent_id,
        buy_intent.leg_id,
        filled_quantity=2,
        status="FILLED",
        at=_NOW + timedelta(seconds=4),
    )
    assert filled.filled_quantity == 2
    assert filled.status == "FILLED"
    provider_ids, ref_ids = restarted_store.known_order_identities()
    assert provider_ids == frozenset({"rh-order-001"})
    assert buy_intent.ref_id in ref_ids
    assert restarted_store.get_intent(buy_intent.intent_id, buy_intent.leg_id) == filled

    # Happy-path SELL dispatch within available_to_sell
    sell_intent = _intent(
        label="happy-sell", side="SELL", quantity=2, limit_price=Decimal("500")
    )
    sell_ok_approval = restarted_coord.authorize_order(
        sell_intent,
        approved_by="operator",
        approved_at=_NOW + timedelta(seconds=5),
        approved_monotonic_ns=4_000,
    )
    sell_submitted = restarted_coord.dispatch_order(
        sell_ok_approval,
        _observation(),
        now_utc=_NOW + timedelta(seconds=5),
        now_monotonic_ns=5_000,
    )
    assert sell_submitted.status == "SUBMITTED"
    assert sell_submitted.dispatched is True
    assert len(transport.place_calls) == 2


@pytest.mark.parametrize(
    "transport_factory",
    [
        lambda: FakeExecutionTransport(place_error=TimeoutError("broker timeout")),
        lambda: FakeExecutionTransport(place_response={"status": "ok"}),
        lambda: FakeExecutionTransport(place_response={"order_id": "   "}),
    ],
)
def test_ambiguous_hold_latches_across_restarts_never_retries_and_clears_explicitly(
    tmp_path: Path, transport_factory
) -> None:
    transport = transport_factory()
    coordinator, _, _ = _coordinator(tmp_path, transport=transport)
    first_intent = _intent(label="ambig-1")
    first_approval = coordinator.authorize_order(
        first_intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )

    result = coordinator.dispatch_order(
        first_approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=2_000,
    )
    assert result.status == "AMBIGUOUS_HOLD"
    assert result.dispatched is True
    assert result.ambiguous_hold_latched is True
    assert result.provider_order_id is None
    assert len(transport.place_calls) == 1

    # Fresh store & coordinator after restart still see the durable ambiguous hold
    restarted_store = SupervisedExecutionStore(tmp_path / "exec-state", _ACCOUNT)
    restarted_coord = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT),
        policy=_policy(),
        store=restarted_store,
        transport=transport,
    )
    assert restarted_store.has_ambiguous_hold() is True

    second_intent = _intent(label="ambig-2")
    with pytest.raises(SupervisedExecutionError, match="AMBIGUOUS_HOLD_ACTIVE"):
        restarted_coord.authorize_order(
            second_intent,
            approved_by="operator",
            approved_at=_NOW,
            approved_monotonic_ns=3_000,
        )

    second_approval = SupervisedApproval(
        intent=second_intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=3_000,
        ttl_ns=30_000_000_000,
    )
    blocked = restarted_coord.dispatch_order(
        second_approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=4_000,
    )
    assert blocked.status == "REJECTED"
    assert blocked.reason == "AMBIGUOUS_HOLD_ACTIVE"
    assert blocked.dispatched is False
    assert len(transport.place_calls) == 1

    # Kill switch reset is refused while ambiguous hold is active.
    restarted_coord.engage_kill_switch("ambiguous halt", actor="operator", at=_NOW)
    clean_report = ReconciliationGateReport(
        clean=True,
        blockers=(),
        out_of_band_order_ids=(),
        working_partial_order_ids=(),
        unsettled_sell_proceeds_blocked=False,
        equity_drift_usd=Decimal("0"),
        checked_at=_NOW,
    )
    with pytest.raises(SupervisedExecutionError, match="RECONCILIATION_NOT_CLEAN"):
        restarted_coord.reset_kill_switch(
            actor="operator", at=_NOW, reconciliation_report=clean_report
        )

    # Explicit hold clearance unlatches hold and allows kill switch reset.
    cleared = restarted_store.clear_ambiguous_hold(
        first_intent.intent_id,
        first_intent.leg_id,
        actor="operator",
        resolution_note="verified no broker order created",
        at=_NOW + timedelta(seconds=10),
    )
    assert cleared.ambiguous_hold is False
    assert restarted_store.has_ambiguous_hold() is False

    reset = restarted_coord.reset_kill_switch(
        actor="operator",
        at=_NOW + timedelta(seconds=11),
        reconciliation_report=clean_report,
    )
    assert reset.engaged is False

    # Original ambiguous intent still cannot be re-dispatched (single-use reservation)
    assert (
        restarted_coord.dispatch_order(
            first_approval,
            _observation(),
            now_utc=_NOW + timedelta(seconds=12),
            now_monotonic_ns=5_000,
        ).reason
        == "DUPLICATE_ORDER_INTENT"
    )
    assert len(transport.place_calls) == 1


def test_reserved_intent_counts_as_ambiguous_hold_until_cleared(
    tmp_path: Path,
) -> None:
    coordinator, store, transport = _coordinator(tmp_path)
    stranded = _intent(label="stranded-reserved")
    store.reserve_intent(stranded, at=_NOW)

    assert store.has_ambiguous_hold() is True

    next_intent = _intent(label="after-stranded")
    with pytest.raises(SupervisedExecutionError, match="AMBIGUOUS_HOLD_ACTIVE"):
        coordinator.authorize_order(
            next_intent,
            approved_by="operator",
            approved_at=_NOW,
            approved_monotonic_ns=1_000,
        )

    coordinator.engage_kill_switch("crash halt", actor="operator", at=_NOW)
    clean_report = coordinator.reconcile_broker_state(_observation(), as_of=_NOW)
    assert clean_report.clean is True
    with pytest.raises(SupervisedExecutionError, match="RECONCILIATION_NOT_CLEAN"):
        coordinator.reset_kill_switch(
            actor="operator", at=_NOW, reconciliation_report=clean_report
        )

    cleared = store.clear_ambiguous_hold(
        stranded.intent_id,
        stranded.leg_id,
        actor="operator",
        resolution_note="confirmed absent at broker",
        at=_NOW + timedelta(seconds=5),
    )
    assert cleared.status == "RESOLVED"
    assert store.has_ambiguous_hold() is False
    assert transport.place_calls == []


def test_base_exception_latches_and_reraises_and_mark_submitted_failure_latches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = FakeExecutionTransport(place_error=KeyboardInterrupt("sigint"))
    coordinator, store, _ = _coordinator(tmp_path / "kbi", transport=transport)
    intent = _intent(label="kbi-1")
    approval = coordinator.authorize_order(
        intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    with pytest.raises(KeyboardInterrupt, match="sigint"):
        coordinator.dispatch_order(
            approval,
            _observation(),
            now_utc=_NOW,
            now_monotonic_ns=2_000,
        )
    assert store.has_ambiguous_hold() is True
    persisted = store.get_intent(intent.intent_id, intent.leg_id)
    assert persisted is not None
    assert persisted.status == "AMBIGUOUS_HOLD"

    # mark_submitted failure after broker placement latches AMBIGUOUS_HOLD
    coord2, store2, _ = _coordinator(tmp_path / "store-fail")
    intent2 = _intent(label="store-fail-1")
    approval2 = coord2.authorize_order(
        intent2,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )

    def _boom(*args: object, **kwargs: object) -> object:
        raise SupervisedExecutionError("disk full")

    monkeypatch.setattr(store2, "mark_submitted", _boom)
    res2 = coord2.dispatch_order(
        approval2,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=2_000,
    )
    assert res2.status == "AMBIGUOUS_HOLD"
    assert res2.ambiguous_hold_latched is True
    assert res2.dispatched is True
    assert res2.provider_order_id == "rh-order-001"
    assert store2.has_ambiguous_hold() is True


@pytest.mark.parametrize("broker_status", ["rejected", "FAILED"])
def test_broker_rejected_or_failed_response_marks_rejected_not_submitted(
    tmp_path: Path, broker_status: str
) -> None:
    transport = FakeExecutionTransport(
        place_response={"order_id": "rh-rej-1", "status": broker_status}
    )
    coordinator, store, _ = _coordinator(tmp_path, transport=transport)
    intent = _intent(label=f"rej-{broker_status}")
    approval = coordinator.authorize_order(
        intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    result = coordinator.dispatch_order(
        approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=2_000,
    )
    assert result.status == "REJECTED"
    assert result.dispatched is True
    assert result.ambiguous_hold_latched is False
    assert result.provider_order_id == "rh-rej-1"
    assert store.has_ambiguous_hold() is False
    stored = store.get_intent(intent.intent_id, intent.leg_id)
    assert stored is not None
    assert stored.status == "REJECTED"


def test_freshness_snapshot_binding_and_coverage_completeness(
    tmp_path: Path,
) -> None:
    coordinator, _, transport = _coordinator(tmp_path)

    # Stale observation (> 5 minutes)
    stale_report = coordinator.reconcile_broker_state(
        _observation(), as_of=_NOW + timedelta(minutes=5, seconds=1)
    )
    assert stale_report.clean is False
    assert "OBSERVATION_STALE" in stale_report.blockers

    # Incomplete coverage & unavailable order scope
    incomplete_obs = PortfolioObservation(
        observed_at=_NOW,
        account_fingerprint=_ACCOUNT,
        observed_account_fingerprint=_ACCOUNT,
        broker_reported_equity=Decimal("6500"),
        cash=Decimal("4000"),
        buying_power=Decimal("4000"),
        unleveraged_buying_power=Decimal("4000"),
        positions=_observation().positions,
        orders=(),
        coverage=ObservationCoverage(
            account_bound=True,
            portfolio_complete=True,
            positions_complete=True,
            quotes_complete=True,
            pagination_complete=False,
            order_scope=OrderCoverage.UNKNOWN,
        ),
        provenance=ObservationProvenance.SYNTHETIC,
    )
    cov_report = coordinator.reconcile_broker_state(incomplete_obs, as_of=_NOW)
    assert cov_report.clean is False
    assert "INCOMPLETE_OBSERVATION_COVERAGE" in cov_report.blockers
    assert "ORDER_COVERAGE_UNAVAILABLE" in cov_report.blockers

    # Snapshot mismatch rejected before transport
    mismatched_intent = _intent(
        label="snap-mismatch", observation_snapshot_id=_SNAPSHOT_ID
    )
    approval = coordinator.authorize_order(
        mismatched_intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    res = coordinator.dispatch_order(
        approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=2_000,
    )
    assert res.status == "REJECTED"
    assert res.reason == "OBSERVATION_SNAPSHOT_MISMATCH"
    assert transport.review_calls == []
    assert transport.place_calls == []


def test_sequential_dispatches_deduct_open_commitments_for_buy_and_sell(
    tmp_path: Path,
) -> None:
    coordinator, _, transport = _coordinator(
        tmp_path, policy=_policy(max_order_notional_usd=Decimal("3000"))
    )
    obs = _observation(
        cash=Decimal("1500"),
        unleveraged_buying_power=Decimal("1500"),
        broker_reported_equity=Decimal("4000"),
    )
    buy1 = _intent(
        label="seq-buy-1",
        quantity=2,
        limit_price=Decimal("500"),
        observation_snapshot_id=obs.snapshot_id,
    )
    a1 = coordinator.authorize_order(
        buy1, approved_by="operator", approved_at=_NOW, approved_monotonic_ns=1_000
    )
    r1 = coordinator.dispatch_order(a1, obs, now_utc=_NOW, now_monotonic_ns=2_000)
    assert r1.status == "SUBMITTED"

    # Second BUY of $1000 exceeds remaining $500 unleveraged buying power
    buy2 = _intent(
        label="seq-buy-2",
        quantity=2,
        limit_price=Decimal("500"),
        observation_snapshot_id=obs.snapshot_id,
    )
    a2 = coordinator.authorize_order(
        buy2, approved_by="operator", approved_at=_NOW, approved_monotonic_ns=3_000
    )
    r2 = coordinator.dispatch_order(a2, obs, now_utc=_NOW, now_monotonic_ns=4_000)
    assert r2.status == "REJECTED"
    assert r2.reason == "INSUFFICIENT_UNLEVERAGED_BUYING_POWER"

    # Sequential SELL: 5 shares available, sell 3 then sell 3 more -> rejected
    sell1 = _intent(
        label="seq-sell-1",
        side="SELL",
        quantity=3,
        limit_price=Decimal("500"),
        observation_snapshot_id=obs.snapshot_id,
    )
    sa1 = coordinator.authorize_order(
        sell1, approved_by="operator", approved_at=_NOW, approved_monotonic_ns=5_000
    )
    sr1 = coordinator.dispatch_order(sa1, obs, now_utc=_NOW, now_monotonic_ns=6_000)
    assert sr1.status == "SUBMITTED"

    sell2 = _intent(
        label="seq-sell-2",
        side="SELL",
        quantity=3,
        limit_price=Decimal("500"),
        observation_snapshot_id=obs.snapshot_id,
    )
    sa2 = coordinator.authorize_order(
        sell2, approved_by="operator", approved_at=_NOW, approved_monotonic_ns=7_000
    )
    sr2 = coordinator.dispatch_order(sa2, obs, now_utc=_NOW, now_monotonic_ns=8_000)
    assert sr2.status == "REJECTED"
    assert sr2.reason == "INSUFFICIENT_AVAILABLE_TO_SELL"
    assert len(transport.place_calls) == 2


def test_review_gate_and_cancel_open_bot_orders_and_readonly_store(
    tmp_path: Path,
) -> None:
    # 1) Read-only methods do not create DB file when absent
    ro_store = SupervisedExecutionStore(tmp_path / "ro-only", _ACCOUNT)
    assert ro_store.kill_switch_state().engaged is False
    assert ro_store.has_ambiguous_hold() is False
    assert ro_store.list_intents() == ()
    assert ro_store.known_order_identities() == (frozenset(), frozenset())
    assert not ro_store.path.exists()

    # 2) Blocking review response rejects without reserving or placing
    bad_review_transport = FakeExecutionTransport(
        review_response={"data": {"order_checks": [{"name": "bp", "status": "failed"}]}}
    )
    coord_bad_rev, store_bad_rev, _ = _coordinator(
        tmp_path / "bad-rev", transport=bad_review_transport
    )
    rev_intent = _intent(label="bad-rev")
    rev_approval = coord_bad_rev.authorize_order(
        rev_intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    rev_res = coord_bad_rev.dispatch_order(
        rev_approval, _observation(), now_utc=_NOW, now_monotonic_ns=2_000
    )
    assert rev_res.status == "REJECTED"
    assert rev_res.reason == "ORDER_REVIEW_REJECTED"
    assert len(bad_review_transport.review_calls) == 1
    assert bad_review_transport.place_calls == []
    assert store_bad_rev.list_intents() == ()

    # 3) cancel_open_bot_orders cancels open SUBMITTED intents
    coord_cancel, store_cancel, cancel_transport = _coordinator(tmp_path / "cancel")
    open_intent = _intent(label="to-cancel")
    open_approval = coord_cancel.authorize_order(
        open_intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    submitted = coord_cancel.dispatch_order(
        open_approval, _observation(), now_utc=_NOW, now_monotonic_ns=2_000
    )
    assert submitted.status == "SUBMITTED"

    cancelled = coord_cancel.cancel_open_bot_orders(
        actor="operator", at=_NOW + timedelta(seconds=5)
    )
    assert len(cancelled) == 1
    assert cancelled[0].status == "CANCELLED"
    assert len(cancel_transport.cancel_calls) == 1
    assert cancel_transport.cancel_calls[0]["provider_order_id"] == "rh-order-001"
    assert store_cancel.has_ambiguous_hold() is False


def test_trading_window_init_validation_and_evaluate_helper(tmp_path: Path) -> None:
    store = SupervisedExecutionStore(tmp_path / "tw-init", _ACCOUNT)
    transport = FakeExecutionTransport()
    with pytest.raises(TypeError, match="enforce_trading_window"):
        SupervisedExecutionCoordinator(
            account_binding=AccountBinding(_ACCOUNT),
            policy=_policy(),
            store=store,
            transport=transport,
            enforce_trading_window=1,  # type: ignore[arg-type]
        )
    with pytest.raises(TypeError, match="trading_window_evaluator"):
        SupervisedExecutionCoordinator(
            account_binding=AccountBinding(_ACCOUNT),
            policy=_policy(),
            store=store,
            transport=transport,
            trading_window_evaluator="not-an-evaluator",  # type: ignore[arg-type]
        )

    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT),
        policy=_policy(),
        store=store,
        transport=transport,
        enforce_trading_window=True,
        trading_window_evaluator=TradingWindowEvaluator(),
    )
    open_assessment = coordinator.evaluate_trading_window(
        datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
    )
    assert open_assessment.is_within_trading_window is True
    assert open_assessment.state is TradingWindowState.OPEN_TRADING_WINDOW

    after_hours = coordinator.evaluate_trading_window(
        datetime(2026, 12, 8, 22, 0, tzinfo=UTC)
    )
    assert after_hours.is_within_trading_window is False
    assert after_hours.state is TradingWindowState.AFTER_HOURS

    weekend = coordinator.evaluate_trading_window(
        datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
    )
    assert weekend.is_within_trading_window is False
    assert weekend.state is TradingWindowState.CLOSED_WEEKEND_OR_HOLIDAY

    holiday = coordinator.evaluate_trading_window(
        datetime(2026, 12, 25, 15, 0, tzinfo=UTC)
    )
    assert holiday.is_within_trading_window is False
    assert holiday.state is TradingWindowState.CLOSED_WEEKEND_OR_HOLIDAY


@pytest.mark.parametrize(
    ("label", "blocked_time"),
    [
        ("after-hours", datetime(2026, 12, 8, 22, 0, tzinfo=UTC)),
        ("weekend", datetime(2026, 12, 6, 15, 0, tzinfo=UTC)),
        ("christmas", datetime(2026, 12, 25, 15, 0, tzinfo=UTC)),
    ],
)
def test_trading_window_gate_blocks_outside_hours_with_zero_transport_calls(
    tmp_path: Path,
    label: str,
    blocked_time: datetime,
) -> None:
    store = SupervisedExecutionStore(tmp_path / f"tw-block-{label}", _ACCOUNT)
    transport = FakeExecutionTransport()
    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT),
        policy=_policy(),
        store=store,
        transport=transport,
        enforce_trading_window=True,
    )
    intent = _intent(label=f"tw-{label}")
    approval = coordinator.authorize_order(
        intent,
        approved_by="operator",
        approved_at=blocked_time,
        approved_monotonic_ns=1_000,
    )
    result = coordinator.dispatch_order(
        approval,
        _observation(),
        now_utc=blocked_time,
        now_monotonic_ns=2_000,
    )

    assert result.status == "REJECTED"
    assert result.reason == "OUTSIDE_TRADING_WINDOW"
    assert result.dispatched is False
    assert result.ambiguous_hold_latched is False
    assert result.provider_order_id is None
    assert transport.review_calls == []
    assert transport.place_calls == []
    assert transport.cancel_calls == []
    assert store.list_intents() == ()


def test_trading_window_gate_allows_regular_nyse_hours_and_fails_closed_on_error(
    tmp_path: Path,
) -> None:
    store = SupervisedExecutionStore(tmp_path / "tw-open", _ACCOUNT)
    transport = FakeExecutionTransport()
    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT),
        policy=_policy(),
        store=store,
        transport=transport,
        enforce_trading_window=True,
    )
    intent = _intent(label="tw-open")
    approval = coordinator.authorize_order(
        intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    submitted = coordinator.dispatch_order(
        approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=2_000,
    )
    assert submitted.status == "SUBMITTED"
    assert submitted.dispatched is True
    assert len(transport.review_calls) == 1
    assert len(transport.place_calls) == 1

    # Out-of-range calendar year raises TradingWindowError and must fail closed.
    out_of_range = datetime(1990, 1, 2, 15, 0, tzinfo=UTC)
    err_store = SupervisedExecutionStore(tmp_path / "tw-err", _ACCOUNT)
    err_transport = FakeExecutionTransport()
    err_coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT),
        policy=_policy(),
        store=err_store,
        transport=err_transport,
        enforce_trading_window=True,
    )
    err_intent = _intent(label="tw-err")
    err_approval = err_coordinator.authorize_order(
        err_intent,
        approved_by="operator",
        approved_at=out_of_range,
        approved_monotonic_ns=1_000,
    )
    err_result = err_coordinator.dispatch_order(
        err_approval,
        _observation(),
        now_utc=out_of_range,
        now_monotonic_ns=2_000,
    )
    assert err_result.status == "REJECTED"
    assert err_result.reason == "OUTSIDE_TRADING_WINDOW"
    assert err_result.dispatched is False
    assert err_transport.review_calls == []
    assert err_transport.place_calls == []
    assert err_store.list_intents() == ()


def test_fractional_dollar_amount_market_order_intent_validation_and_notional() -> None:
    snapshot_id = _observation().snapshot_id
    digest = hashlib.sha256(b"preview:frac:1").hexdigest()

    intent = SupervisedOrderIntent(
        intent_id=str(uuid5(NAMESPACE_URL, "intent:frac:45")),
        leg_id="leg-frac-1",
        account_fingerprint=_ACCOUNT,
        symbol=_SPY,
        side="BUY",
        preview_digest=digest,
        observation_snapshot_id=snapshot_id,
        order_type="market",
        dollar_amount=Decimal("45.00"),
    )
    assert intent.order_type == "market"
    assert intent.quantity is None
    assert intent.limit_price is None
    assert intent.dollar_amount == Decimal("45.00")
    with decimal.localcontext() as ctx:
        ctx.prec = 2
        assert intent.order_notional == Decimal("45.00")

    # Reject < $1.00, >2 decimal places, non-finite
    for bad_amount in (
        Decimal("0.99"),
        Decimal("0"),
        Decimal("-10.00"),
        Decimal("45.001"),
        Decimal("NaN"),
        Decimal("Inf"),
    ):
        with pytest.raises(ValueError):
            SupervisedOrderIntent(
                intent_id=str(uuid5(NAMESPACE_URL, "intent:frac:bad")),
                leg_id="leg-1",
                account_fingerprint=_ACCOUNT,
                symbol=_SPY,
                side="BUY",
                preview_digest=digest,
                observation_snapshot_id=snapshot_id,
                order_type="market",
                dollar_amount=bad_amount,
            )

    # Reject mixed/missing fields for market orders
    with pytest.raises(ValueError, match="quantity"):
        SupervisedOrderIntent(
            intent_id=str(uuid5(NAMESPACE_URL, "intent:frac:mix-qty")),
            leg_id="leg-1",
            account_fingerprint=_ACCOUNT,
            symbol=_SPY,
            side="BUY",
            quantity=1,
            preview_digest=digest,
            observation_snapshot_id=snapshot_id,
            order_type="market",
            dollar_amount=Decimal("45.00"),
        )
    with pytest.raises(ValueError, match="limit_price"):
        SupervisedOrderIntent(
            intent_id=str(uuid5(NAMESPACE_URL, "intent:frac:mix-price")),
            leg_id="leg-1",
            account_fingerprint=_ACCOUNT,
            symbol=_SPY,
            side="BUY",
            limit_price=Decimal("500.00"),
            preview_digest=digest,
            observation_snapshot_id=snapshot_id,
            order_type="market",
            dollar_amount=Decimal("45.00"),
        )
    with pytest.raises(ValueError, match="dollar_amount"):
        SupervisedOrderIntent(
            intent_id=str(uuid5(NAMESPACE_URL, "intent:frac:no-amt")),
            leg_id="leg-1",
            account_fingerprint=_ACCOUNT,
            symbol=_SPY,
            side="BUY",
            preview_digest=digest,
            observation_snapshot_id=snapshot_id,
            order_type="market",
        )

    # Reject mixed/missing fields for limit orders
    with pytest.raises(ValueError, match="dollar_amount"):
        SupervisedOrderIntent(
            intent_id=str(uuid5(NAMESPACE_URL, "intent:lim:mix-amt")),
            leg_id="leg-1",
            account_fingerprint=_ACCOUNT,
            symbol=_SPY,
            side="BUY",
            quantity=1,
            limit_price=Decimal("500.00"),
            preview_digest=digest,
            observation_snapshot_id=snapshot_id,
            order_type="limit",
            dollar_amount=Decimal("45.00"),
        )
    with pytest.raises(ValueError, match="quantity"):
        SupervisedOrderIntent(
            intent_id=str(uuid5(NAMESPACE_URL, "intent:lim:no-qty")),
            leg_id="leg-1",
            account_fingerprint=_ACCOUNT,
            symbol=_SPY,
            side="BUY",
            limit_price=Decimal("500.00"),
            preview_digest=digest,
            observation_snapshot_id=snapshot_id,
            order_type="limit",
        )


def test_fractional_market_order_coordinator_dispatch_store_and_restart(
    tmp_path: Path,
) -> None:
    coordinator, store, transport = _coordinator(tmp_path)
    obs = _observation()
    intent = SupervisedOrderIntent(
        intent_id=str(uuid5(NAMESPACE_URL, "intent:frac:buy45")),
        leg_id="leg-frac-buy",
        account_fingerprint=_ACCOUNT,
        symbol=_SPY,
        side="BUY",
        preview_digest=hashlib.sha256(b"preview:frac:buy45").hexdigest(),
        observation_snapshot_id=obs.snapshot_id,
        order_type="market",
        dollar_amount=Decimal("45.00"),
    )
    approval = coordinator.authorize_order(
        intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    result = coordinator.dispatch_order(
        approval,
        obs,
        now_utc=_NOW,
        now_monotonic_ns=2_000,
    )
    assert result.status == "SUBMITTED"
    assert result.provider_order_id == "rh-order-001"
    assert result.dispatched is True
    assert len(transport.review_calls) == 1
    assert transport.review_calls[0]["order_type"] == "market"
    assert transport.review_calls[0]["dollar_amount"] == Decimal("45.00")
    assert transport.review_calls[0]["quantity"] is None
    assert transport.review_calls[0]["limit_price"] is None
    assert len(transport.place_calls) == 1
    assert transport.place_calls[0]["order_type"] == "market"
    assert transport.place_calls[0]["dollar_amount"] == Decimal("45.00")
    assert transport.place_calls[0]["quantity"] is None
    assert transport.place_calls[0]["limit_price"] is None
    assert transport.place_calls[0]["ref_id"] == intent.ref_id

    restarted_store = SupervisedExecutionStore(tmp_path / "exec-state", _ACCOUNT)
    stored = restarted_store.get_intent(intent.intent_id, intent.leg_id)
    assert stored is not None
    assert stored.order_type == "market"
    assert stored.quantity is None
    assert stored.limit_price is None
    assert stored.dollar_amount == Decimal("45")
    assert stored.order_notional == Decimal("45")
    assert stored.status == "SUBMITTED"

    # Duplicate fractional dispatch fails closed
    restarted_coord = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT),
        policy=_policy(),
        store=restarted_store,
        transport=transport,
    )
    dup = restarted_coord.dispatch_order(
        approval,
        obs,
        now_utc=_NOW + timedelta(seconds=1),
        now_monotonic_ns=3_000,
    )
    assert dup.status == "REJECTED"
    assert dup.reason == "DUPLICATE_ORDER_INTENT"
    assert len(transport.place_calls) == 1
