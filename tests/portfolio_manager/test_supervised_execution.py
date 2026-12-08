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
    ) -> None:
        self.place_response: Mapping[str, object] = (
            {"order_id": "rh-order-001"} if place_response is None else place_response
        )
        self.place_error = place_error
        self.place_calls: list[dict[str, object]] = []
        self.review_calls: list[dict[str, object]] = []
        self.cancel_calls: list[dict[str, object]] = []

    def review_equity_order(
        self,
        *,
        account_fingerprint: str,
        symbol: str,
        side: str,
        quantity: int,
        limit_price: Decimal,
        time_in_force: str,
        market_hours: str,
    ) -> Mapping[str, object]:
        payload: dict[str, object] = {
            "account_fingerprint": account_fingerprint,
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "limit_price": limit_price,
            "time_in_force": time_in_force,
            "market_hours": market_hours,
        }
        self.review_calls.append(payload)
        return {"ok": True}

    def place_equity_order(
        self,
        *,
        account_fingerprint: str,
        symbol: str,
        side: str,
        quantity: int,
        limit_price: Decimal,
        time_in_force: str,
        market_hours: str,
        ref_id: str,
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
) -> SupervisedOrderIntent:
    return SupervisedOrderIntent(
        intent_id=str(uuid5(NAMESPACE_URL, f"intent:{label}")),
        leg_id=leg_id,
        account_fingerprint=account_fingerprint,
        symbol=symbol,
        side=side,
        quantity=quantity,
        limit_price=limit_price,
        preview_digest=hashlib.sha256(f"preview:{label}:{leg_id}".encode()).hexdigest(),
        observation_snapshot_id=_SNAPSHOT_ID,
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
            intent_id=str(uuid5(NAMESPACE_URL, "intent:mkt")),
            leg_id="leg-1",
            account_fingerprint=_ACCOUNT,
            symbol=Symbol("SPY"),
            side="BUY",
            quantity=1,
            limit_price=Decimal("100"),
            preview_digest=hashlib.sha256(b"p").hexdigest(),
            observation_snapshot_id=_SNAPSHOT_ID,
            order_type="market",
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
    expensive_buy = _intent(label="buy-bp", quantity=3, limit_price=Decimal("400"))
    buy_approval = coordinator.authorize_order(
        expensive_buy,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    bp_rejected = coordinator.dispatch_order(
        buy_approval,
        _observation(
            cash=Decimal("1000"),
            unleveraged_buying_power=Decimal("1000"),
            broker_reported_equity=Decimal("3500"),
        ),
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
