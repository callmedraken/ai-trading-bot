from __future__ import annotations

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
