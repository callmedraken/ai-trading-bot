from __future__ import annotations

import asyncio
import decimal
import hashlib
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import pytest

from trading_bot.domain import Symbol
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationCoverage,
    ObservationProvenance,
    OrderCoverage,
    PortfolioObservation,
    PositionObservation,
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
    LIMIT_ORDER_REQUIRED_PROPERTIES,
    RobinhoodLimitOrderExecutionAdapter,
    RobinhoodLimitOrderLiveTransport,
    validate_limit_order_schemas,
)
from trading_bot.robinhood_mcp.current_live_transport import (
    LIVE_TOOL_SURFACE,
    AdvertisedTool,
    CurrentLiveTransportError,
    RobinhoodCurrentLiveTransport,
)

OPERATIONAL_UNIVERSE: tuple[str, ...] = (
    "SPY",
    "QQQ",
    "IWM",
    "EFA",
    "EEM",
    "TLT",
    "GLD",
    "PDBC",
)
_APPROVED_SYMBOLS: frozenset[Symbol] = frozenset(
    Symbol(ticker) for ticker in OPERATIONAL_UNIVERSE
)

_RAW_ACCOUNT_NUMBER = "RH-SANDBOX-ACCT-998877"
_ACCOUNT_FINGERPRINT = hashlib.sha256(_RAW_ACCOUNT_NUMBER.encode("utf-8")).hexdigest()
_WRONG_ACCOUNT_NUMBER = "RH-WRONG-ACCT-000000"
_OTHER_FINGERPRINT = hashlib.sha256(_WRONG_ACCOUNT_NUMBER.encode("utf-8")).hexdigest()
_NOW = datetime(2026, 12, 8, 15, 30, tzinfo=UTC)
_SNAPSHOT_ID = uuid5(NAMESPACE_URL, "snapshot:supervised-rh-adapter:1")


def _mcp_tool_schemas(
    *,
    omit_review_props: frozenset[str] = frozenset(),
    omit_place_props: frozenset[str] = frozenset(),
    omit_cancel_props: frozenset[str] = frozenset(),
    omit_tools: frozenset[str] = frozenset(),
    extra_required: Mapping[str, Sequence[str]] | None = None,
) -> list[SimpleNamespace]:
    entries: list[SimpleNamespace] = []
    for name in LIVE_TOOL_SURFACE:
        if name in omit_tools:
            continue
        properties: dict[str, dict[str, object]] = {"account_number": {}}
        required: list[str] = []
        if name == "review_equity_order":
            properties.update(
                {
                    "symbol": {},
                    "side": {},
                    "type": {},
                    "market_hours": {},
                    "time_in_force": {},
                    "quantity": {},
                    "limit_price": {},
                    "dollar_amount": {},
                }
            )
            for prop in omit_review_props:
                properties.pop(prop, None)
            required = ["account_number", "symbol", "side", "type"]
        elif name == "place_equity_order":
            properties.update(
                {
                    "symbol": {},
                    "side": {},
                    "type": {},
                    "market_hours": {},
                    "time_in_force": {},
                    "quantity": {},
                    "limit_price": {},
                    "dollar_amount": {},
                    "ref_id": {},
                }
            )
            for prop in omit_place_props:
                properties.pop(prop, None)
            required = ["account_number", "symbol", "side", "type"]
        elif name == "cancel_equity_order":
            properties["order_id"] = {}
            for prop in omit_cancel_props:
                properties.pop(prop, None)
            required = [
                prop
                for prop in ("account_number", "order_id")
                if prop not in omit_cancel_props
            ]
        if extra_required and name in extra_required:
            required = [*required, *extra_required[name]]
        entries.append(
            SimpleNamespace(
                name=name,
                input_schema={"properties": properties, "required": required},
            )
        )
    return entries


class _FakeMcpSession:
    def __init__(
        self,
        schemas: list[SimpleNamespace] | None = None,
        *,
        tool_responses: Mapping[str, list[Mapping[str, object]]] | None = None,
        tool_errors: Mapping[str, BaseException] | None = None,
        discovery_error: BaseException | None = None,
    ) -> None:
        self._schemas = _mcp_tool_schemas() if schemas is None else schemas
        self._tool_responses: dict[str, list[Mapping[str, object]]] = {
            name: list(items) for name, items in (tool_responses or {}).items()
        }
        self._tool_errors = dict(tool_errors or {})
        self._discovery_error = discovery_error
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.list_calls = 0
        self.enter_count = 0
        self.client = SimpleNamespace(
            list_tools=self._list_tools,
            call_tool=self._call_tool,
        )

    async def __aenter__(self) -> SimpleNamespace:
        self.enter_count += 1
        return self.client

    async def __aexit__(self, *args: object) -> None:
        return None

    async def _list_tools(self, cursor: object = None) -> SimpleNamespace:
        del cursor
        self.list_calls += 1
        if self._discovery_error is not None:
            raise self._discovery_error
        return SimpleNamespace(tools=self._schemas, next_cursor=None)

    async def _call_tool(
        self, name: str, arguments: dict[str, object]
    ) -> SimpleNamespace:
        self.calls.append((name, dict(arguments)))
        if name in self._tool_errors:
            raise self._tool_errors[name]
        queue = self._tool_responses.get(name)
        if queue:
            payload = dict(queue.pop(0))
        else:
            payload = {"ok": True, "account_number": arguments.get("account_number")}
        return SimpleNamespace(is_error=False, structured_content=payload)


def _advertised_tools_from_schemas(
    schemas: list[SimpleNamespace],
) -> tuple[AdvertisedTool, ...]:
    return tuple(
        AdvertisedTool(
            name=entry.name,
            properties=frozenset(entry.input_schema["properties"]),
            required=frozenset(entry.input_schema["required"]),
        )
        for entry in schemas
    )


def _observation(
    *,
    cash: Decimal = Decimal("4000"),
    unleveraged_buying_power: Decimal = Decimal("4000"),
    broker_reported_equity: Decimal = Decimal("6500"),
) -> PortfolioObservation:
    return PortfolioObservation(
        observed_at=_NOW,
        account_fingerprint=_ACCOUNT_FINGERPRINT,
        observed_account_fingerprint=_ACCOUNT_FINGERPRINT,
        broker_reported_equity=broker_reported_equity,
        cash=cash,
        buying_power=unleveraged_buying_power,
        unleveraged_buying_power=unleveraged_buying_power,
        positions=(
            PositionObservation(
                symbol=Symbol("SPY"),
                quantity=Decimal("5"),
                available_to_sell=Decimal("5"),
                average_cost=Decimal("480"),
                current_price=Decimal("500"),
                price_observed_at=_NOW,
                supported=True,
            ),
        ),
        orders=(),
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


def _intent(
    *,
    label: str,
    symbol: str,
    quantity: int,
    limit_price: Decimal,
    side: str = "BUY",
) -> SupervisedOrderIntent:
    return SupervisedOrderIntent(
        intent_id=str(uuid5(NAMESPACE_URL, f"intent:rh:{label}")),
        leg_id=f"leg-{label}",
        account_fingerprint=_ACCOUNT_FINGERPRINT,
        symbol=Symbol(symbol),
        side=side,
        quantity=quantity,
        limit_price=limit_price,
        preview_digest=hashlib.sha256(f"preview:rh:{label}".encode()).hexdigest(),
        observation_snapshot_id=_observation().snapshot_id,
    )


def _adapter(
    session: _FakeMcpSession,
    *,
    resolver_calls: list[str] | None = None,
    resolved_value: str = _RAW_ACCOUNT_NUMBER,
) -> RobinhoodLimitOrderExecutionAdapter:
    transport = RobinhoodCurrentLiveTransport.for_test(lambda: session)

    def _resolve(fingerprint: str) -> str:
        if resolver_calls is not None:
            resolver_calls.append(fingerprint)
        return resolved_value

    return RobinhoodLimitOrderExecutionAdapter(
        transport=transport,
        account_binding=AccountBinding(_ACCOUNT_FINGERPRINT),
        account_number_resolver=_resolve,
    )


def test_validate_limit_order_schemas_passes_and_fails_closed() -> None:
    full_tools = _advertised_tools_from_schemas(_mcp_tool_schemas())
    validate_limit_order_schemas(full_tools)

    assert (
        frozenset(
            {
                "account_number",
                "symbol",
                "side",
                "type",
                "market_hours",
                "time_in_force",
                "quantity",
                "limit_price",
            }
        )
        == LIMIT_ORDER_REQUIRED_PROPERTIES
    )

    for omitted in ("quantity", "limit_price"):
        missing_review = _advertised_tools_from_schemas(
            _mcp_tool_schemas(omit_review_props=frozenset({omitted}))
        )
        with pytest.raises(
            SupervisedExecutionError, match="LIMIT_ORDER_SCHEMA_MISSING"
        ):
            validate_limit_order_schemas(missing_review)

        missing_place = _advertised_tools_from_schemas(
            _mcp_tool_schemas(omit_place_props=frozenset({omitted}))
        )
        with pytest.raises(
            SupervisedExecutionError, match="LIMIT_ORDER_SCHEMA_MISSING"
        ):
            validate_limit_order_schemas(missing_place)

    missing_ref_id = _advertised_tools_from_schemas(
        _mcp_tool_schemas(omit_place_props=frozenset({"ref_id"}))
    )
    with pytest.raises(SupervisedExecutionError, match="LIMIT_ORDER_SCHEMA_MISSING"):
        validate_limit_order_schemas(missing_ref_id)

    missing_cancel_order_id = _advertised_tools_from_schemas(
        _mcp_tool_schemas(omit_cancel_props=frozenset({"order_id"}))
    )
    with pytest.raises(SupervisedExecutionError, match="LIMIT_ORDER_SCHEMA_MISSING"):
        validate_limit_order_schemas(missing_cancel_order_id)

    missing_place_tool = _advertised_tools_from_schemas(
        _mcp_tool_schemas(omit_tools=frozenset({"place_equity_order"}))
    )
    with pytest.raises(SupervisedExecutionError, match="LIMIT_ORDER_SCHEMA_MISSING"):
        validate_limit_order_schemas(missing_place_tool)

    unsupported_req = _advertised_tools_from_schemas(
        _mcp_tool_schemas(extra_required={"place_equity_order": ["dollar_amount"]})
    )
    with pytest.raises(
        SupervisedExecutionError, match="LIMIT_ORDER_SCHEMA_UNSUPPORTED_REQUIRED"
    ):
        validate_limit_order_schemas(unsupported_req)


def test_adapter_init_is_lazy_and_never_stores_raw_account_number() -> None:
    session = _FakeMcpSession()
    resolver_calls: list[str] = []
    adapter: BrokerExecutionTransport = _adapter(session, resolver_calls=resolver_calls)
    for method_name in (
        "review_equity_order",
        "place_equity_order",
        "cancel_equity_order",
    ):
        assert callable(getattr(adapter, method_name))
    assert resolver_calls == []
    assert session.list_calls == 0
    assert session.calls == []
    for slot_name in getattr(adapter, "__slots__", ()):
        value = getattr(adapter, slot_name)
        assert _RAW_ACCOUNT_NUMBER not in repr(value)


def test_account_fingerprint_and_raw_account_fail_closed_without_leaks() -> None:
    session = _FakeMcpSession()
    resolver_calls: list[str] = []
    adapter = _adapter(session, resolver_calls=resolver_calls)

    with pytest.raises(SupervisedExecutionError, match="ACCOUNT_FINGERPRINT_MISMATCH"):
        adapter.review_equity_order(
            account_fingerprint=_OTHER_FINGERPRINT,
            symbol="PDBC",
            side="BUY",
            quantity=1,
            limit_price=Decimal("13.50"),
            time_in_force="gfd",
            market_hours="regular_hours",
        )
    assert resolver_calls == []
    assert session.calls == []

    bad_adapter = _adapter(
        session,
        resolver_calls=resolver_calls,
        resolved_value=_WRONG_ACCOUNT_NUMBER,
    )
    with pytest.raises(
        SupervisedExecutionError, match="ACCOUNT_NUMBER_FINGERPRINT_MISMATCH"
    ) as exc_info:
        bad_adapter.place_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            symbol="EEM",
            side="BUY",
            quantity=2,
            limit_price=Decimal("42.25"),
            time_in_force="gfd",
            market_hours="regular_hours",
            ref_id=str(uuid5(NAMESPACE_URL, "ref:mismatch")),
        )
    assert _WRONG_ACCOUNT_NUMBER not in str(exc_info.value)
    assert _RAW_ACCOUNT_NUMBER not in str(exc_info.value)
    assert session.calls == []

    blank_adapter = _adapter(session, resolved_value="   ")
    with pytest.raises(
        SupervisedExecutionError, match="ACCOUNT_NUMBER_FINGERPRINT_MISMATCH"
    ):
        blank_adapter.cancel_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            provider_order_id="rh-ord-1",
        )
    assert session.calls == []


def test_adapter_validation_rejects_fractional_non_limit_or_invalid_inputs() -> None:
    session = _FakeMcpSession()
    adapter = _adapter(session)
    ref_id = str(uuid5(NAMESPACE_URL, "ref:validation"))

    for bad_qty in (0, -1, 1.5, True):
        with pytest.raises(ValueError):
            adapter.place_equity_order(
                account_fingerprint=_ACCOUNT_FINGERPRINT,
                symbol="QQQ",
                side="BUY",
                quantity=bad_qty,  # type: ignore[arg-type]
                limit_price=Decimal("500.00"),
                time_in_force="gfd",
                market_hours="regular_hours",
                ref_id=ref_id,
            )

    for bad_price in (Decimal("0"), Decimal("-1.25"), Decimal("NaN"), Decimal("Inf")):
        with pytest.raises(ValueError):
            adapter.review_equity_order(
                account_fingerprint=_ACCOUNT_FINGERPRINT,
                symbol="QQQ",
                side="BUY",
                quantity=1,
                limit_price=bad_price,
                time_in_force="gfd",
                market_hours="regular_hours",
            )

    with pytest.raises(ValueError):
        adapter.review_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            symbol="QQQ",
            side="HOLD",
            quantity=1,
            limit_price=Decimal("500.00"),
            time_in_force="gfd",
            market_hours="regular_hours",
        )
    with pytest.raises(ValueError):
        adapter.place_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            symbol="QQQ",
            side="BUY",
            quantity=1,
            limit_price=Decimal("500.00"),
            time_in_force="gtc",
            market_hours="regular_hours",
            ref_id=ref_id,
        )
    with pytest.raises(ValueError):
        adapter.place_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            symbol="QQQ",
            side="BUY",
            quantity=1,
            limit_price=Decimal("500.00"),
            time_in_force="gfd",
            market_hours="extended_hours",
            ref_id=ref_id,
        )
    with pytest.raises(ValueError):
        adapter.place_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            symbol="QQQ",
            side="BUY",
            quantity=1,
            limit_price=Decimal("500.00"),
            time_in_force="gfd",
            market_hours="regular_hours",
            ref_id="   ",
        )
    assert session.calls == []


def test_disarmed_coordinator_rejects_dispatch_with_zero_mcp_calls(
    tmp_path: Path,
) -> None:
    session = _FakeMcpSession()
    resolver_calls: list[str] = []
    adapter = _adapter(session, resolver_calls=resolver_calls)
    store = SupervisedExecutionStore(tmp_path / "exec-state", _ACCOUNT_FINGERPRINT)
    policy = SupervisedExecutionPolicy(
        max_order_notional_usd=Decimal("600"),
        approved_symbols=_APPROVED_SYMBOLS,
    )
    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT_FINGERPRINT),
        policy=policy,
        store=store,
        transport=adapter,
    )

    intent = _intent(
        label="disarmed-pdbc",
        symbol="PDBC",
        quantity=3,
        limit_price=Decimal("13.25"),
    )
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
    assert result.reason == "LIVE_ORDER_DISPATCH_DISABLED"
    assert result.dispatched is False
    assert session.list_calls == 0
    assert session.calls == []
    assert resolver_calls == []


def test_coordinator_and_adapter_eight_etf_small_money_limit_orders_and_no_resend(
    tmp_path: Path,
) -> None:
    session = _FakeMcpSession(
        tool_responses={
            "review_equity_order": [
                {
                    "ok": True,
                    "account_number": _RAW_ACCOUNT_NUMBER,
                    "estimated_cost": "39.75",
                    "echo": f"acct={_RAW_ACCOUNT_NUMBER}",
                },
                {"ok": True, "estimated_cost": "84.50"},
                {"ok": True, "estimated_cost": "512.34"},
            ],
            "place_equity_order": [
                {"data": {"order": {"id": "rh-pdbc-001", "state": "queued"}}},
                {"order_id": "rh-eem-002", "status": "submitted"},
                {"id": "rh-qqq-003", "status": "confirmed"},
            ],
        }
    )
    adapter = _adapter(session)
    store = SupervisedExecutionStore(tmp_path / "exec-state", _ACCOUNT_FINGERPRINT)
    policy = SupervisedExecutionPolicy(
        live_order_dispatch_enabled=True,
        max_order_notional_usd=Decimal("600"),
        approved_symbols=_APPROVED_SYMBOLS,
    )
    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT_FINGERPRINT),
        policy=policy,
        store=store,
        transport=adapter,
    )

    orders = (
        ("pdbc", "PDBC", 3, Decimal("13.25"), "rh-pdbc-001", "queued"),
        ("eem", "EEM", 2, Decimal("42.25"), "rh-eem-002", "submitted"),
        ("qqq", "QQQ", 1, Decimal("512.34"), "rh-qqq-003", "confirmed"),
    )

    with decimal.localcontext() as ctx:
        ctx.prec = 2
        for idx, (label, symbol, qty, price, expected_id, _) in enumerate(orders):
            review = adapter.review_equity_order(
                account_fingerprint=_ACCOUNT_FINGERPRINT,
                symbol=symbol,
                side="BUY",
                quantity=qty,
                limit_price=price,
                time_in_force="gfd",
                market_hours="regular_hours",
            )
            assert _RAW_ACCOUNT_NUMBER not in repr(review)
            assert "account_number" not in review

            intent = _intent(
                label=label,
                symbol=symbol,
                quantity=qty,
                limit_price=price,
            )
            approval = coordinator.authorize_order(
                intent,
                approved_by="operator",
                approved_at=_NOW,
                approved_monotonic_ns=1_000 + idx * 100,
            )
            dispatch = coordinator.dispatch_order(
                approval,
                _observation(),
                now_utc=_NOW,
                now_monotonic_ns=1_500 + idx * 100,
            )
            assert dispatch.status == "SUBMITTED"
            assert dispatch.provider_order_id == expected_id
            assert dispatch.dispatched is True
            assert dispatch.ambiguous_hold_latched is False

    assert len(session.calls) == 9
    assert session.enter_count == 9
    place_calls = [args for name, args in session.calls if name == "place_equity_order"]
    assert len(place_calls) == 3

    for call_args, (label, symbol, qty, price, _, _) in zip(
        place_calls, orders, strict=True
    ):
        expected_intent = _intent(
            label=label, symbol=symbol, quantity=qty, limit_price=price
        )
        assert call_args == {
            "account_number": _RAW_ACCOUNT_NUMBER,
            "symbol": symbol,
            "side": "buy",
            "type": "limit",
            "quantity": str(qty),
            "limit_price": format(price, "f"),
            "time_in_force": "gfd",
            "market_hours": "regular_hours",
            "ref_id": expected_intent.ref_id,
        }

    # Duplicate dispatch for already-submitted PDBC intent must be rejected cleanly.
    duplicate_intent = _intent(
        label="pdbc",
        symbol="PDBC",
        quantity=3,
        limit_price=Decimal("13.25"),
    )
    duplicate_approval = coordinator.authorize_order(
        duplicate_intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=5_000,
    )
    duplicate_result = coordinator.dispatch_order(
        duplicate_approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=5_500,
    )
    assert duplicate_result.status == "REJECTED"
    assert duplicate_result.reason == "DUPLICATE_ORDER_INTENT"
    assert duplicate_result.dispatched is False
    assert len(session.calls) == 9


def test_transport_error_latches_durable_ambiguous_hold_across_restart(
    tmp_path: Path,
) -> None:
    failing_session = _FakeMcpSession(
        tool_errors={
            "place_equity_order": RuntimeError(f"timeout for {_RAW_ACCOUNT_NUMBER}")
        }
    )
    adapter = _adapter(failing_session)
    state_root = tmp_path / "exec-state"
    store = SupervisedExecutionStore(state_root, _ACCOUNT_FINGERPRINT)
    policy = SupervisedExecutionPolicy(
        live_order_dispatch_enabled=True,
        max_order_notional_usd=Decimal("600"),
        approved_symbols=_APPROVED_SYMBOLS,
    )
    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT_FINGERPRINT),
        policy=policy,
        store=store,
        transport=adapter,
    )

    intent = _intent(
        label="eem-fail",
        symbol="EEM",
        quantity=2,
        limit_price=Decimal("42.10"),
    )
    approval = coordinator.authorize_order(
        intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    failed = coordinator.dispatch_order(
        approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=2_000,
    )
    assert failed.status == "AMBIGUOUS_HOLD"
    assert failed.ambiguous_hold_latched is True
    assert failed.dispatched is True
    assert failed.reason == "TRANSPORT_ERROR:SupervisedExecutionError"
    assert _RAW_ACCOUNT_NUMBER not in failed.reason

    # Restart store + coordinator from disk and verify durable hold blocks orders.
    restarted_session = _FakeMcpSession()
    restarted_adapter = _adapter(restarted_session)
    restarted_store = SupervisedExecutionStore(state_root, _ACCOUNT_FINGERPRINT)
    restarted_coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT_FINGERPRINT),
        policy=policy,
        store=restarted_store,
        transport=restarted_adapter,
    )

    assert restarted_store.has_ambiguous_hold() is True
    persisted = restarted_store.get_intent(intent.intent_id, intent.leg_id)
    assert persisted is not None
    assert persisted.status == "AMBIGUOUS_HOLD"
    assert persisted.ambiguous_hold is True

    next_intent = _intent(
        label="pdbc-after-hold",
        symbol="PDBC",
        quantity=1,
        limit_price=Decimal("13.25"),
    )
    with pytest.raises(SupervisedExecutionError, match="AMBIGUOUS_HOLD_ACTIVE"):
        restarted_coordinator.authorize_order(
            next_intent,
            approved_by="operator",
            approved_at=_NOW,
            approved_monotonic_ns=3_000,
        )
    assert restarted_session.calls == []


def test_cancel_equity_order_forwards_exact_order_id_and_rejects_blank_ids() -> None:
    session = _FakeMcpSession(
        tool_responses={
            "cancel_equity_order": [
                {
                    "cancelled": True,
                    "order_id": "rh-qqq-003",
                    "account_number": _RAW_ACCOUNT_NUMBER,
                }
            ]
        }
    )
    adapter = _adapter(session)

    for bad_id in ("", "   "):
        with pytest.raises(ValueError):
            adapter.cancel_equity_order(
                account_fingerprint=_ACCOUNT_FINGERPRINT,
                provider_order_id=bad_id,
            )
    assert session.calls == []

    result = adapter.cancel_equity_order(
        account_fingerprint=_ACCOUNT_FINGERPRINT,
        provider_order_id="rh-qqq-003",
    )
    assert result["cancelled"] is True
    assert result["order_id"] == "rh-qqq-003"
    assert "account_number" not in result
    assert _RAW_ACCOUNT_NUMBER not in repr(result)
    assert session.calls == [
        (
            "cancel_equity_order",
            {
                "account_number": _RAW_ACCOUNT_NUMBER,
                "order_id": "rh-qqq-003",
            },
        )
    ]


def test_discovery_and_missing_order_id_and_transport_error_wrappers(
    tmp_path: Path,
) -> None:
    # 1) Discovery failure -> TRANSPORT_DISCOVERY_FAILED
    discovery_fail_session = _FakeMcpSession(
        discovery_error=RuntimeError(f"boom {_RAW_ACCOUNT_NUMBER}")
    )
    adapter_disc = _adapter(discovery_fail_session)
    with pytest.raises(
        SupervisedExecutionError, match="TRANSPORT_DISCOVERY_FAILED"
    ) as exc_disc:
        adapter_disc.review_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            symbol="GLD",
            side="BUY",
            quantity=1,
            limit_price=Decimal("240.00"),
            time_in_force="gfd",
            market_hours="regular_hours",
        )
    assert _RAW_ACCOUNT_NUMBER not in str(exc_disc.value)

    # 2) Advertised schema missing limit_price -> LIMIT_ORDER_SCHEMA_MISSING
    bad_schema_session = _FakeMcpSession(
        schemas=_mcp_tool_schemas(omit_place_props=frozenset({"limit_price"}))
    )
    adapter_bad_schema = _adapter(bad_schema_session)
    with pytest.raises(SupervisedExecutionError, match="LIMIT_ORDER_SCHEMA_MISSING"):
        adapter_bad_schema.place_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            symbol="GLD",
            side="BUY",
            quantity=1,
            limit_price=Decimal("240.00"),
            time_in_force="gfd",
            market_hours="regular_hours",
            ref_id=str(uuid5(NAMESPACE_URL, "ref:bad-schema")),
        )
    assert bad_schema_session.calls == []

    # 3) Missing order_id in place response latches AMBIGUOUS_HOLD in coordinator
    missing_id_session = _FakeMcpSession(
        tool_responses={"place_equity_order": [{"data": {"state": "unknown"}}]}
    )
    adapter_missing_id = _adapter(missing_id_session)
    store = SupervisedExecutionStore(tmp_path / "exec-missing-id", _ACCOUNT_FINGERPRINT)
    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT_FINGERPRINT),
        policy=SupervisedExecutionPolicy(
            live_order_dispatch_enabled=True,
            max_order_notional_usd=Decimal("600"),
            approved_symbols=_APPROVED_SYMBOLS,
        ),
        store=store,
        transport=adapter_missing_id,
    )
    intent = _intent(
        label="missing-id",
        symbol="TLT",
        quantity=1,
        limit_price=Decimal("90.00"),
    )
    approval = coordinator.authorize_order(
        intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=10_000,
    )
    result = coordinator.dispatch_order(
        approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=11_000,
    )
    assert result.status == "AMBIGUOUS_HOLD"
    assert result.reason == "MALFORMED_TRANSPORT_RESPONSE:missing_order_id"
    assert store.has_ambiguous_hold() is True

    # 4) Cancel transport error -> CANCEL_EQUITY_ORDER_FAILED
    cancel_fail_session = _FakeMcpSession(
        tool_errors={"cancel_equity_order": RuntimeError(f"fail {_RAW_ACCOUNT_NUMBER}")}
    )
    adapter_cancel_fail = _adapter(cancel_fail_session)
    with pytest.raises(
        SupervisedExecutionError, match="CANCEL_EQUITY_ORDER_FAILED"
    ) as exc_cancel:
        adapter_cancel_fail.cancel_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            provider_order_id="rh-ord-99",
        )
    assert _RAW_ACCOUNT_NUMBER not in str(exc_cancel.value)
    assert isinstance(CurrentLiveTransportError("x"), CurrentLiveTransportError)


def _live_style_robinhood_tool_schemas(
    *,
    omit_place_props: frozenset[str] = frozenset(),
    extra_required: Mapping[str, Sequence[str]] | None = None,
) -> list[SimpleNamespace]:
    """Exact live Robinhood MCP schemas: account_number in properties, not required."""
    review_props: dict[str, dict[str, object]] = {
        "account_number": {},
        "symbol": {},
        "side": {},
        "type": {},
        "market_hours": {},
        "time_in_force": {},
        "quantity": {},
        "limit_price": {},
        "dollar_amount": {},
    }
    place_props: dict[str, dict[str, object]] = {
        **review_props,
        "ref_id": {},
    }
    for prop in omit_place_props:
        place_props.pop(prop, None)

    cancel_props: dict[str, dict[str, object]] = {
        "account_number": {},
        "order_id": {},
    }
    review_req = ["side", "symbol", "type"]
    place_req = ["side", "symbol", "type"]
    cancel_req = ["order_id"]
    if extra_required:
        review_req = [*review_req, *extra_required.get("review_equity_order", ())]
        place_req = [*place_req, *extra_required.get("place_equity_order", ())]
        cancel_req = [*cancel_req, *extra_required.get("cancel_equity_order", ())]

    return [
        SimpleNamespace(
            name="review_equity_order",
            inputSchema={"properties": review_props, "required": review_req},
        ),
        SimpleNamespace(
            name="place_equity_order",
            inputSchema={"properties": place_props, "required": place_req},
        ),
        SimpleNamespace(
            name="cancel_equity_order",
            inputSchema={"properties": cancel_props, "required": cancel_req},
        ),
    ]


class _PaginatedLiveSession(_FakeMcpSession):
    def __init__(
        self,
        pages: Sequence[tuple[list[SimpleNamespace], str | None]],
        *,
        tool_responses: Mapping[str, list[Mapping[str, object]]] | None = None,
        tool_errors: Mapping[str, BaseException] | None = None,
        enter_error: BaseException | None = None,
        exit_error: BaseException | None = None,
    ) -> None:
        super().__init__(
            schemas=[],
            tool_responses=tool_responses,
            tool_errors=tool_errors,
        )
        self._pages = list(pages)
        self._page_idx = 0
        self._enter_error = enter_error
        self._exit_error = exit_error
        self.exit_count = 0
        self._enter_task: asyncio.Task[object] | None = None
        self.observed_tasks: list[tuple[str, asyncio.Task[object] | None]] = []

    async def __aenter__(self) -> SimpleNamespace:
        self.enter_count += 1
        self._enter_task = asyncio.current_task()
        self.observed_tasks.append(("enter", self._enter_task))
        if self._enter_error is not None:
            raise self._enter_error
        return self.client

    async def __aexit__(self, *args: object) -> None:
        self.exit_count += 1
        exit_task = asyncio.current_task()
        self.observed_tasks.append(("exit", exit_task))
        if exit_task is not self._enter_task:
            raise RuntimeError(
                "Attempted to exit cancel scope in a different task "
                "than it was entered in"
            )
        if self._exit_error is not None:
            raise self._exit_error
        return None

    async def _list_tools(self, cursor: object = None) -> SimpleNamespace:
        del cursor
        self.list_calls += 1
        self.observed_tasks.append(("list_tools", asyncio.current_task()))
        tools, next_cursor = self._pages[self._page_idx]
        if self._page_idx + 1 < len(self._pages):
            self._page_idx += 1
        return SimpleNamespace(tools=tools, next_cursor=next_cursor)

    async def _call_tool(
        self, name: str, arguments: dict[str, object]
    ) -> SimpleNamespace:
        self.observed_tasks.append(("call_tool", asyncio.current_task()))
        return await super()._call_tool(name, arguments)


def test_limit_order_live_transport_accepts_exact_live_schemas_and_paginates() -> None:
    live_schemas = _live_style_robinhood_tool_schemas()
    session = _PaginatedLiveSession(
        pages=[
            ([live_schemas[0]], "cursor-page-2"),
            ([live_schemas[1], live_schemas[2]], None),
        ],
        tool_responses={
            "review_equity_order": [{"ok": True, "estimated_cost": "100.00"}],
            "place_equity_order": [{"order_id": "rh-live-001", "status": "queued"}],
            "cancel_equity_order": [{"cancelled": True, "order_id": "rh-live-001"}],
        },
    )
    transport = RobinhoodLimitOrderLiveTransport.for_test(lambda: session)

    with transport:
        discovered = transport.discover_required_capabilities()
        assert len(discovered) == 3
        by_name = {tool.name: tool for tool in discovered}
        assert "account_number" in by_name["review_equity_order"].properties
        assert by_name["review_equity_order"].required == frozenset(
            {"side", "symbol", "type"}
        )
        assert by_name["cancel_equity_order"].required == frozenset({"order_id"})

        # Second discovery in the same session reuses cached schemas.
        discovered_again = transport.discover_required_capabilities()
        assert discovered_again == discovered
        assert session.list_calls == 2

        review = transport.review_equity_order({"symbol": "SPY"})
        place = transport.place_equity_order({"symbol": "SPY", "ref_id": "r1"})
        cancel = transport.cancel_equity_order({"order_id": "rh-live-001"})

    assert review == {"ok": True, "estimated_cost": "100.00"}
    assert place == {"order_id": "rh-live-001", "status": "queued"}
    assert cancel == {"cancelled": True, "order_id": "rh-live-001"}
    assert transport.call_counts() == (
        ("review_equity_order", 1),
        ("place_equity_order", 1),
        ("cancel_equity_order", 1),
    )
    assert session.enter_count == 1
    assert session.exit_count == 1


def test_limit_order_live_transport_end_to_end_through_adapter_and_coordinator(
    tmp_path: Path,
) -> None:
    live_schemas = _live_style_robinhood_tool_schemas()
    session = _PaginatedLiveSession(
        pages=[(live_schemas, None)],
        tool_responses={
            "review_equity_order": [
                {
                    "ok": True,
                    "account_number": _RAW_ACCOUNT_NUMBER,
                    "estimated_cost": "39.75",
                }
            ],
            "place_equity_order": [
                {"data": {"order": {"id": "rh-live-pdbc-1", "state": "queued"}}}
            ],
            "cancel_equity_order": [
                {
                    "cancelled": True,
                    "order_id": "rh-live-pdbc-1",
                    "account_number": _RAW_ACCOUNT_NUMBER,
                }
            ],
        },
    )
    transport = RobinhoodLimitOrderLiveTransport.for_test(lambda: session)
    adapter = RobinhoodLimitOrderExecutionAdapter(
        transport=transport,
        account_binding=AccountBinding(_ACCOUNT_FINGERPRINT),
        account_number_resolver=lambda _fp: _RAW_ACCOUNT_NUMBER,
    )
    store = SupervisedExecutionStore(
        tmp_path / "exec-live-transport", _ACCOUNT_FINGERPRINT
    )
    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT_FINGERPRINT),
        policy=SupervisedExecutionPolicy(
            live_order_dispatch_enabled=True,
            max_order_notional_usd=Decimal("600"),
            approved_symbols=_APPROVED_SYMBOLS,
        ),
        store=store,
        transport=adapter,
    )

    intent = _intent(
        label="live-transport-pdbc",
        symbol="PDBC",
        quantity=3,
        limit_price=Decimal("13.25"),
    )
    approval = coordinator.authorize_order(
        intent,
        approved_by="operator",
        approved_at=_NOW,
        approved_monotonic_ns=1_000,
    )
    dispatch = coordinator.dispatch_order(
        approval,
        _observation(),
        now_utc=_NOW,
        now_monotonic_ns=2_000,
    )
    assert dispatch.status == "SUBMITTED"
    assert dispatch.provider_order_id == "rh-live-pdbc-1"

    cancelled = adapter.cancel_equity_order(
        account_fingerprint=_ACCOUNT_FINGERPRINT,
        provider_order_id="rh-live-pdbc-1",
    )
    assert cancelled == {"cancelled": True, "order_id": "rh-live-pdbc-1"}
    assert _RAW_ACCOUNT_NUMBER not in repr(cancelled)
    assert transport.call_counts() == (
        ("review_equity_order", 1),
        ("place_equity_order", 1),
        ("cancel_equity_order", 1),
    )


def test_limit_order_live_transport_pagination_guards_and_schema_validation() -> None:
    live_schemas = _live_style_robinhood_tool_schemas()

    # Cycle guard rejects repeated cursor.
    cycle_session = _PaginatedLiveSession(
        pages=[
            ([live_schemas[0]], "dup-cursor"),
            ([live_schemas[1]], "dup-cursor"),
        ]
    )
    cycle_transport = RobinhoodLimitOrderLiveTransport.for_test(lambda: cycle_session)
    with pytest.raises(
        CurrentLiveTransportError, match="LIVE_DISCOVERY_CURSOR_INVALID"
    ):
        cycle_transport.discover_required_capabilities()

    # Max 20 pages guard rejects unbounded pagination.
    many_pages = [([live_schemas[0]], f"page-{idx}") for idx in range(25)]
    bounded_session = _PaginatedLiveSession(pages=many_pages)
    bounded_transport = RobinhoodLimitOrderLiveTransport.for_test(
        lambda: bounded_session
    )
    with pytest.raises(
        CurrentLiveTransportError, match="LIVE_DISCOVERY_BOUND_EXCEEDED"
    ):
        bounded_transport.discover_required_capabilities()

    # Missing limit_price raises SupervisedExecutionError (not P6 dollar-order error).
    missing_prop_session = _PaginatedLiveSession(
        pages=[
            (
                _live_style_robinhood_tool_schemas(
                    omit_place_props=frozenset({"limit_price"})
                ),
                None,
            )
        ]
    )
    missing_prop_transport = RobinhoodLimitOrderLiveTransport.for_test(
        lambda: missing_prop_session
    )
    with pytest.raises(SupervisedExecutionError, match="LIMIT_ORDER_SCHEMA_MISSING"):
        missing_prop_transport.discover_required_capabilities()


def test_limit_order_live_transport_preserves_errors_and_sanitizes() -> None:
    live_schemas = _live_style_robinhood_tool_schemas()
    secret_token = "rh-secret-bearer-token-12345"

    # 1) Active exception inside with-block is preserved even if __aexit__ fails.
    failing_exit_session = _PaginatedLiveSession(
        pages=[(live_schemas, None)],
        exit_error=RuntimeError(f"cleanup leaked {_RAW_ACCOUNT_NUMBER} {secret_token}"),
    )
    transport = RobinhoodLimitOrderLiveTransport.for_test(lambda: failing_exit_session)
    with pytest.raises(ValueError, match="caller_active_error"):
        with transport:
            transport.discover_required_capabilities()
            raise ValueError("caller_active_error")
    assert failing_exit_session.exit_count == 1

    # 2) Clean exit with __aexit__ failure raises sanitized LIVE_SESSION_CLEANUP_FAILED.
    clean_fail_exit = _PaginatedLiveSession(
        pages=[(live_schemas, None)],
        exit_error=RuntimeError(f"cleanup leaked {_RAW_ACCOUNT_NUMBER} {secret_token}"),
    )
    transport_cleanup = RobinhoodLimitOrderLiveTransport.for_test(
        lambda: clean_fail_exit
    )
    with pytest.raises(
        CurrentLiveTransportError, match="LIVE_SESSION_CLEANUP_FAILED"
    ) as exc_cleanup:
        with transport_cleanup:
            transport_cleanup.discover_required_capabilities()
    assert _RAW_ACCOUNT_NUMBER not in str(exc_cleanup.value)
    assert secret_token not in str(exc_cleanup.value)

    # 3) Tool call error is sanitized and never leaks raw account/token.
    tool_err_session = _PaginatedLiveSession(
        pages=[(live_schemas, None)],
        tool_errors={
            "place_equity_order": RuntimeError(
                f"upstream failed for {_RAW_ACCOUNT_NUMBER} token={secret_token}"
            )
        },
    )
    transport_err = RobinhoodLimitOrderLiveTransport.for_test(lambda: tool_err_session)
    with pytest.raises(
        CurrentLiveTransportError, match="LIVE_REQUEST_FAILED"
    ) as exc_req:
        transport_err.place_equity_order({"symbol": "SPY"})
    assert _RAW_ACCOUNT_NUMBER not in str(exc_req.value)
    assert secret_token not in str(exc_req.value)
    assert transport_err.call_counts() == (
        ("review_equity_order", 0),
        ("place_equity_order", 1),
        ("cancel_equity_order", 0),
    )


def test_limit_order_live_transport_runs_lifecycle_on_single_asyncio_task() -> None:
    live_schemas = _live_style_robinhood_tool_schemas()
    session = _PaginatedLiveSession(
        pages=[(live_schemas, None)],
        tool_responses={
            "review_equity_order": [{"ok": True, "estimated_cost": "50.00"}],
        },
    )
    transport = RobinhoodLimitOrderLiveTransport.for_test(lambda: session)

    with transport:
        transport.discover_required_capabilities()
        result = transport.review_equity_order({"symbol": "SPY"})

    assert result == {"ok": True, "estimated_cost": "50.00"}
    assert [step for step, _ in session.observed_tasks] == [
        "enter",
        "list_tools",
        "call_tool",
        "exit",
    ]
    tasks = [task for _, task in session.observed_tasks]
    assert tasks[0] is not None
    assert all(task is tasks[0] for task in tasks)


def test_adapter_fractional_dollar_amount_market_order_review_and_place(
    tmp_path: Path,
) -> None:
    session = _FakeMcpSession(
        tool_responses={
            "review_equity_order": [{"ok": True, "estimated_cost": "45.00"}],
            "place_equity_order": [{"order_id": "rh-frac-001", "status": "submitted"}],
        }
    )
    adapter = _adapter(session)
    store = SupervisedExecutionStore(tmp_path / "exec-state", _ACCOUNT_FINGERPRINT)
    policy = SupervisedExecutionPolicy(
        live_order_dispatch_enabled=True,
        max_order_notional_usd=Decimal("600"),
        approved_symbols=_APPROVED_SYMBOLS,
    )
    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_ACCOUNT_FINGERPRINT),
        policy=policy,
        store=store,
        transport=adapter,
    )

    obs = _observation()
    intent = SupervisedOrderIntent(
        intent_id=str(uuid5(NAMESPACE_URL, "intent:rh:frac-spy")),
        leg_id="leg-frac-spy",
        account_fingerprint=_ACCOUNT_FINGERPRINT,
        symbol=Symbol("SPY"),
        side="BUY",
        preview_digest=hashlib.sha256(b"preview:rh:frac-spy").hexdigest(),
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
        now_monotonic_ns=1_500,
    )
    assert result.status == "SUBMITTED"
    assert result.provider_order_id == "rh-frac-001"
    assert result.dispatched is True

    assert session.calls == [
        (
            "review_equity_order",
            {
                "account_number": _RAW_ACCOUNT_NUMBER,
                "symbol": "SPY",
                "side": "buy",
                "type": "market",
                "dollar_amount": "45.00",
                "time_in_force": "gfd",
                "market_hours": "regular_hours",
            },
        ),
        (
            "place_equity_order",
            {
                "account_number": _RAW_ACCOUNT_NUMBER,
                "symbol": "SPY",
                "side": "buy",
                "type": "market",
                "dollar_amount": "45.00",
                "time_in_force": "gfd",
                "market_hours": "regular_hours",
                "ref_id": intent.ref_id,
            },
        ),
    ]


def test_adapter_fractional_market_order_validation_and_schema_fail_closed() -> None:
    session = _FakeMcpSession()
    adapter = _adapter(session)
    ref_id = str(uuid5(NAMESPACE_URL, "ref:frac-val"))

    # < $1.00 or >2 decimal places rejected
    for bad_amount in (Decimal("0.99"), Decimal("0"), Decimal("45.001")):
        with pytest.raises(ValueError):
            adapter.place_equity_order(
                account_fingerprint=_ACCOUNT_FINGERPRINT,
                symbol="SPY",
                side="BUY",
                time_in_force="gfd",
                market_hours="regular_hours",
                ref_id=ref_id,
                order_type="market",
                dollar_amount=bad_amount,
            )

    # Mixed fields rejected
    with pytest.raises(ValueError):
        adapter.review_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            symbol="SPY",
            side="BUY",
            quantity=1,
            time_in_force="gfd",
            market_hours="regular_hours",
            order_type="market",
            dollar_amount=Decimal("45.00"),
        )
    with pytest.raises(ValueError):
        adapter.review_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            symbol="SPY",
            side="BUY",
            quantity=1,
            limit_price=Decimal("500.00"),
            time_in_force="gfd",
            market_hours="regular_hours",
            order_type="limit",
            dollar_amount=Decimal("45.00"),
        )
    assert session.calls == []

    # Missing dollar_amount in MCP schema fails closed for market orders
    # (current live transport rejects at discovery; limit transport rejects
    # at the market-order schema check).
    no_dollar_session = _FakeMcpSession(
        schemas=_mcp_tool_schemas(omit_place_props=frozenset({"dollar_amount"}))
    )
    no_dollar_adapter = _adapter(no_dollar_session)
    with pytest.raises(SupervisedExecutionError, match="TRANSPORT_DISCOVERY_FAILED"):
        no_dollar_adapter.place_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            symbol="SPY",
            side="BUY",
            time_in_force="gfd",
            market_hours="regular_hours",
            ref_id=ref_id,
            order_type="market",
            dollar_amount=Decimal("45.00"),
        )
    assert no_dollar_session.calls == []

    no_dollar_limit_transport = RobinhoodLimitOrderLiveTransport.for_test(
        lambda: no_dollar_session
    )
    no_dollar_limit_adapter = RobinhoodLimitOrderExecutionAdapter(
        transport=no_dollar_limit_transport,
        account_binding=AccountBinding(_ACCOUNT_FINGERPRINT),
        account_number_resolver=lambda _: _RAW_ACCOUNT_NUMBER,
    )
    with pytest.raises(SupervisedExecutionError, match="MARKET_ORDER_SCHEMA_MISSING"):
        no_dollar_limit_adapter.place_equity_order(
            account_fingerprint=_ACCOUNT_FINGERPRINT,
            symbol="SPY",
            side="BUY",
            time_in_force="gfd",
            market_hours="regular_hours",
            ref_id=ref_id,
            order_type="market",
            dollar_amount=Decimal("45.00"),
        )
    assert no_dollar_session.calls == []
