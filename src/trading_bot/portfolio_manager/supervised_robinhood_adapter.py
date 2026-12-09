"""Robinhood MCP whole-share limit-order adapter for supervised execution."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from decimal import Decimal
from hashlib import sha256
from types import TracebackType
from typing import Final, Self, cast

from trading_bot.portfolio_manager.models import AccountBinding
from trading_bot.portfolio_manager.supervised_execution import (
    BrokerExecutionTransport,
    SupervisedExecutionError,
)
from trading_bot.robinhood_mcp._current_session import (
    _RobinhoodSession,
    _RobinhoodSessionCleanupError,
    _RobinhoodSessionError,
    _RobinhoodSessionEventLoopError,
    _RobinhoodSessionScopeError,
    _RobinhoodSessionThreadError,
)
from trading_bot.robinhood_mcp.current_live_transport import (
    AdvertisedTool,
    CurrentLiveTransportError,
    RobinhoodCurrentLiveTransport,
    open_robinhood_client,
)

LIMIT_ORDER_REQUIRED_PROPERTIES: Final[frozenset[str]] = frozenset(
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
_CANCEL_REQUIRED_PROPERTIES: Final[frozenset[str]] = frozenset(
    {"account_number", "order_id"}
)
_SENSITIVE_ACCOUNT_KEYS: Final[frozenset[str]] = frozenset(
    {"account_number", "account", "account_id"}
)
_LIMIT_ORDER_TRANSPORT_TOOLS: Final[tuple[str, ...]] = (
    "review_equity_order",
    "place_equity_order",
    "cancel_equity_order",
)
_MAX_DISCOVERY_PAGES: Final[int] = 20


def validate_limit_order_schemas(advertised_tools: Sequence[AdvertisedTool]) -> None:
    """Verify advertised Robinhood MCP tools support whole-share GFD limit orders."""
    if isinstance(advertised_tools, (str, bytes)) or not isinstance(
        advertised_tools, Sequence
    ):
        raise TypeError("advertised_tools must be a Sequence[AdvertisedTool]")
    by_name: dict[str, AdvertisedTool] = {}
    for tool in advertised_tools:
        if not isinstance(tool, AdvertisedTool):
            raise TypeError("advertised_tools items must be AdvertisedTool")
        by_name[tool.name] = tool

    review = by_name.get("review_equity_order")
    place = by_name.get("place_equity_order")
    cancel = by_name.get("cancel_equity_order")
    if (
        review is None
        or place is None
        or cancel is None
        or not LIMIT_ORDER_REQUIRED_PROPERTIES <= review.properties
        or not LIMIT_ORDER_REQUIRED_PROPERTIES <= place.properties
        or "ref_id" not in place.properties
        or not _CANCEL_REQUIRED_PROPERTIES <= cancel.properties
    ):
        raise SupervisedExecutionError("LIMIT_ORDER_SCHEMA_MISSING")
    if (
        not review.required <= LIMIT_ORDER_REQUIRED_PROPERTIES
        or not place.required <= (LIMIT_ORDER_REQUIRED_PROPERTIES | {"ref_id"})
        or not cancel.required <= _CANCEL_REQUIRED_PROPERTIES
    ):
        raise SupervisedExecutionError("LIMIT_ORDER_SCHEMA_UNSUPPORTED_REQUIRED")


def _require_nonblank_str(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a nonblank string")
    return value


def _validate_order_inputs(
    *,
    symbol: str,
    side: str,
    quantity: int | None,
    limit_price: Decimal | None,
    time_in_force: str,
    market_hours: str,
    order_type: str = "limit",
    dollar_amount: Decimal | None = None,
) -> None:
    _require_nonblank_str(symbol, "symbol")
    if side not in {"BUY", "SELL"}:
        raise ValueError("side must be 'BUY' or 'SELL'")
    if time_in_force != "gfd":
        raise ValueError("time_in_force must be 'gfd'")
    if market_hours != "regular_hours":
        raise ValueError("market_hours must be 'regular_hours'")
    if order_type not in {"limit", "market"}:
        raise ValueError("order_type must be 'limit' or 'market'")
    if order_type == "limit":
        if dollar_amount is not None:
            raise ValueError("dollar_amount must be None for limit orders")
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("quantity must be a positive int")
        if (
            not isinstance(limit_price, Decimal)
            or not limit_price.is_finite()
            or limit_price <= Decimal("0")
        ):
            raise ValueError("limit_price must be a positive finite Decimal")
    else:
        if quantity is not None:
            raise ValueError("quantity must be None for market orders")
        if limit_price is not None:
            raise ValueError("limit_price must be None for market orders")
        if (
            not isinstance(dollar_amount, Decimal)
            or not dollar_amount.is_finite()
            or dollar_amount < Decimal("1.00")
        ):
            raise ValueError("dollar_amount must be a finite Decimal >= 1.00")
        exp = dollar_amount.as_tuple().exponent
        if isinstance(exp, int) and exp < -2:
            raise ValueError("dollar_amount must have at most 2 decimal places")


def _extract_nonblank_str(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            return stripped
    return None


def _sanitize_value(value: object, *, raw_account_number: str) -> object:
    if isinstance(value, str):
        if raw_account_number in value:
            return value.replace(raw_account_number, "[REDACTED]")
        return value
    if isinstance(value, Mapping):
        sanitized: dict[str, object] = {}
        for key, item in value.items():
            key_str = str(key)
            if (
                key_str.casefold() in _SENSITIVE_ACCOUNT_KEYS
                or raw_account_number in key_str
            ):
                continue
            sanitized[key_str] = _sanitize_value(
                item, raw_account_number=raw_account_number
            )
        return sanitized
    if isinstance(value, list):
        return [
            _sanitize_value(item, raw_account_number=raw_account_number)
            for item in value
        ]
    if isinstance(value, tuple):
        return tuple(
            _sanitize_value(item, raw_account_number=raw_account_number)
            for item in value
        )
    return value


def _normalize_place_response(
    payload: Mapping[str, object], *, raw_account_number: str
) -> dict[str, object]:
    data = payload.get("data")
    nested = data if isinstance(data, Mapping) else None
    order_obj = nested.get("order") if nested is not None else None
    nested_order = order_obj if isinstance(order_obj, Mapping) else None

    order_id = _extract_nonblank_str(payload.get("order_id"))
    if order_id is None:
        order_id = _extract_nonblank_str(payload.get("id"))
    if order_id is None and nested_order is not None:
        order_id = _extract_nonblank_str(nested_order.get("id"))
    if order_id is None and nested_order is not None:
        order_id = _extract_nonblank_str(nested_order.get("order_id"))
    if order_id is None and nested is not None:
        order_id = _extract_nonblank_str(nested.get("id"))
    if order_id is None and nested is not None:
        order_id = _extract_nonblank_str(nested.get("order_id"))
    if order_id is not None and raw_account_number in order_id:
        order_id = None

    status = _extract_nonblank_str(payload.get("status"))
    if status is None:
        status = _extract_nonblank_str(payload.get("state"))
    if status is None and nested_order is not None:
        status = _extract_nonblank_str(nested_order.get("status"))
    if status is None and nested_order is not None:
        status = _extract_nonblank_str(nested_order.get("state"))
    if status is None and nested is not None:
        status = _extract_nonblank_str(nested.get("status"))
    if status is None and nested is not None:
        status = _extract_nonblank_str(nested.get("state"))
    if status is not None and raw_account_number in status:
        status = status.replace(raw_account_number, "[REDACTED]")

    return {"order_id": order_id, "status": status}


def _advertised_tool(entry: object) -> AdvertisedTool:
    name = getattr(entry, "name", None)
    schema = getattr(entry, "inputSchema", None)
    if schema is None:
        schema = getattr(entry, "input_schema", None)
    if not isinstance(name, str) or not name or not isinstance(schema, Mapping):
        raise CurrentLiveTransportError("LIVE_DISCOVERY_INVALID")
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    if not isinstance(properties, Mapping) or not isinstance(required, list):
        raise CurrentLiveTransportError("LIVE_SCHEMA_INVALID")
    if any(not isinstance(value, str) for value in required) or any(
        not isinstance(value, str) for value in properties
    ):
        raise CurrentLiveTransportError("LIVE_SCHEMA_INVALID")
    return AdvertisedTool(name, frozenset(properties), frozenset(required))


class RobinhoodLimitOrderLiveTransport:
    """Current-product Robinhood MCP transport for whole-share limit orders."""

    __slots__ = (
        "_oauth_factory",
        "_session_factory",
        "_session",
        "_session_discovered",
        "_schemas",
        "_counts",
    )

    def __init__(self, oauth_factory: Callable[[], object]) -> None:
        if not callable(oauth_factory):
            raise TypeError("OAuth factory must be callable")
        self._oauth_factory = oauth_factory
        self._session_factory: Callable[[], object] | None = None
        self._session = _RobinhoodSession(
            self._new_session,
            on_stop=self._reset_session_state,
        )
        self._session_discovered = False
        self._schemas: tuple[AdvertisedTool, ...] = ()
        self._counts: dict[str, int] = dict.fromkeys(_LIMIT_ORDER_TRANSPORT_TOOLS, 0)

    def _reset_session_state(self) -> None:
        self._session_discovered = False
        self._schemas = ()

    @classmethod
    def for_test(
        cls, session_factory: Callable[[], object]
    ) -> RobinhoodLimitOrderLiveTransport:
        if not callable(session_factory):
            raise TypeError("session_factory must be callable")
        instance = cls(lambda: None)
        instance._session_factory = session_factory
        return instance

    def call_counts(self) -> tuple[tuple[str, int], ...]:
        """Return tool invocation attempt counts, including failed calls."""
        return tuple(self._counts.items())

    def _new_session(self) -> AbstractAsyncContextManager[object]:
        if self._session_factory is not None:
            return cast(AbstractAsyncContextManager[object], self._session_factory())
        return open_robinhood_client(self._oauth_factory)

    def __enter__(self) -> Self:
        try:
            self._session.start()
        except _RobinhoodSessionEventLoopError:
            raise CurrentLiveTransportError("LIVE_EVENT_LOOP_REJECTED") from None
        except (_RobinhoodSessionScopeError, _RobinhoodSessionThreadError):
            raise CurrentLiveTransportError("LIVE_SESSION_REENTRY_REJECTED") from None
        self._reset_session_state()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        del exc, traceback
        if not self._session.in_scope:
            self._reset_session_state()
            return False
        try:
            self._session.stop()
        except (_RobinhoodSessionCleanupError, _RobinhoodSessionError):
            if exc_type is None:
                raise CurrentLiveTransportError("LIVE_SESSION_CLEANUP_FAILED") from None
        return False

    def discover_required_capabilities(self) -> tuple[AdvertisedTool, ...]:
        """Discover and validate limit-order tool schemas for this session."""
        result = self._run_operation(self._discover_client, "LIVE_DISCOVERY_FAILED")
        if not isinstance(result, tuple) or any(
            not isinstance(item, AdvertisedTool) for item in result
        ):
            raise CurrentLiveTransportError("LIVE_DISCOVERY_FAILED")
        return result

    def review_equity_order(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        return self._invoke("review_equity_order", arguments)

    def place_equity_order(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        return self._invoke("place_equity_order", arguments)

    def cancel_equity_order(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        return self._invoke("cancel_equity_order", arguments)

    def _invoke(
        self, name: str, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        if name not in _LIMIT_ORDER_TRANSPORT_TOOLS or not isinstance(
            arguments, Mapping
        ):
            raise CurrentLiveTransportError("LIVE_METHOD_REJECTED")
        result = self._run_operation(
            lambda client: self._call(client, name, dict(arguments)),
            "LIVE_REQUEST_FAILED",
        )
        if not isinstance(result, Mapping):
            raise CurrentLiveTransportError("LIVE_REQUEST_FAILED")
        return result

    def _run_operation(
        self,
        operation: Callable[[object], Awaitable[object]],
        failure_code: str,
    ) -> object:
        if self._session.in_scope:
            return self._run_in_session(operation, failure_code)
        with self:
            return self._run_in_session(operation, failure_code)

    def _run_in_session(
        self,
        operation: Callable[[object], Awaitable[object]],
        failure_code: str,
    ) -> object:
        try:
            return self._session.run(operation)
        except (CurrentLiveTransportError, SupervisedExecutionError):
            raise
        except _RobinhoodSessionEventLoopError:
            raise CurrentLiveTransportError("LIVE_EVENT_LOOP_REJECTED") from None
        except _RobinhoodSessionError:
            raise CurrentLiveTransportError("LIVE_SESSION_FAILED") from None
        except Exception:
            raise CurrentLiveTransportError(failure_code) from None

    async def _discover_client(self, client: object) -> tuple[AdvertisedTool, ...]:
        await self._ensure_discovered(client)
        return self._schemas

    async def _ensure_discovered(self, client: object) -> None:
        if self._session_discovered:
            return
        tools = await self._discover_from_client(client)
        validate_limit_order_schemas(tools)
        self._schemas = tools
        self._session_discovered = True

    async def _discover_from_client(self, client: object) -> tuple[AdvertisedTool, ...]:
        cursor: object = None
        seen: set[str] = set()
        found: dict[str, AdvertisedTool] = {}
        for _ in range(_MAX_DISCOVERY_PAGES):
            listing = await client.list_tools(cursor=cursor)  # type: ignore[attr-defined]
            entries = getattr(listing, "tools", None)
            if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
                raise CurrentLiveTransportError("LIVE_DISCOVERY_INVALID")
            for entry in entries:
                tool = _advertised_tool(entry)
                found[tool.name] = tool
            cursor = getattr(listing, "next_cursor", None)
            if cursor is None:
                break
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise CurrentLiveTransportError("LIVE_DISCOVERY_CURSOR_INVALID")
            seen.add(cursor)
        else:
            raise CurrentLiveTransportError("LIVE_DISCOVERY_BOUND_EXCEEDED")
        return tuple(found.values())

    async def _call(
        self, client: object, name: str, arguments: dict[str, object]
    ) -> Mapping[str, object]:
        await self._ensure_discovered(client)
        self._counts[name] += 1
        result = await client.call_tool(name, arguments)  # type: ignore[attr-defined]
        payload = getattr(result, "structured_content", None)
        if getattr(result, "is_error", None) is not False or not isinstance(
            payload, Mapping
        ):
            raise CurrentLiveTransportError("LIVE_RESULT_INVALID")
        return dict(payload)


class RobinhoodLimitOrderExecutionAdapter(BrokerExecutionTransport):
    """Whole-share regular-hours GFD limit-order adapter over Robinhood MCP."""

    __slots__ = ("_transport", "_account_binding", "_account_number_resolver")

    def __init__(
        self,
        *,
        transport: RobinhoodCurrentLiveTransport | RobinhoodLimitOrderLiveTransport,
        account_binding: AccountBinding,
        account_number_resolver: Callable[[str], str],
    ) -> None:
        if not isinstance(
            transport,
            (RobinhoodCurrentLiveTransport, RobinhoodLimitOrderLiveTransport),
        ):
            raise TypeError(
                "transport must be a RobinhoodCurrentLiveTransport "
                "or RobinhoodLimitOrderLiveTransport"
            )
        if not isinstance(account_binding, AccountBinding):
            raise TypeError("account_binding must be an AccountBinding")
        if not callable(account_number_resolver):
            raise TypeError("account_number_resolver must be callable")
        self._transport = transport
        self._account_binding = account_binding
        self._account_number_resolver = account_number_resolver

    def _resolve_bound_account_number(self, account_fingerprint: str) -> str:
        if (
            not isinstance(account_fingerprint, str)
            or account_fingerprint != self._account_binding.fingerprint
        ):
            raise SupervisedExecutionError("ACCOUNT_FINGERPRINT_MISMATCH")
        try:
            raw = self._account_number_resolver(account_fingerprint)
        except Exception:
            raise SupervisedExecutionError(
                "ACCOUNT_NUMBER_FINGERPRINT_MISMATCH"
            ) from None
        if not isinstance(raw, str) or not raw.strip():
            raise SupervisedExecutionError("ACCOUNT_NUMBER_FINGERPRINT_MISMATCH")
        if sha256(raw.encode("utf-8")).hexdigest() != self._account_binding.fingerprint:
            raise SupervisedExecutionError("ACCOUNT_NUMBER_FINGERPRINT_MISMATCH")
        return raw

    def _ensure_order_schemas(self, *, order_type: str = "limit") -> None:
        try:
            tools = self._transport.discover_required_capabilities()
        except CurrentLiveTransportError:
            raise SupervisedExecutionError("TRANSPORT_DISCOVERY_FAILED") from None
        validate_limit_order_schemas(tools)
        if order_type == "market":
            by_name = {tool.name: tool for tool in tools}
            review = by_name.get("review_equity_order")
            place = by_name.get("place_equity_order")
            if (
                review is None
                or place is None
                or "dollar_amount" not in review.properties
                or "dollar_amount" not in place.properties
            ):
                raise SupervisedExecutionError("MARKET_ORDER_SCHEMA_MISSING")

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
        _validate_order_inputs(
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            market_hours=market_hours,
            order_type=order_type,
            dollar_amount=dollar_amount,
        )
        acct = self._resolve_bound_account_number(account_fingerprint)
        arguments: dict[str, object] = {
            "account_number": acct,
            "symbol": symbol,
            "side": side.lower(),
            "type": order_type,
            "time_in_force": time_in_force,
            "market_hours": market_hours,
        }
        if order_type == "limit":
            assert quantity is not None and limit_price is not None
            arguments["quantity"] = str(quantity)
            arguments["limit_price"] = format(limit_price, "f")
        else:
            assert dollar_amount is not None
            arguments["dollar_amount"] = format(dollar_amount, "f")
        try:
            with self._transport:
                self._ensure_order_schemas(order_type=order_type)
                try:
                    payload = self._transport.review_equity_order(arguments)
                except CurrentLiveTransportError:
                    raise SupervisedExecutionError(
                        "REVIEW_EQUITY_ORDER_FAILED"
                    ) from None
        except CurrentLiveTransportError:
            raise SupervisedExecutionError("REVIEW_EQUITY_ORDER_FAILED") from None
        sanitized = _sanitize_value(payload, raw_account_number=acct)
        if not isinstance(sanitized, Mapping):
            raise SupervisedExecutionError("REVIEW_EQUITY_ORDER_FAILED")
        return dict(sanitized)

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
        _validate_order_inputs(
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            market_hours=market_hours,
            order_type=order_type,
            dollar_amount=dollar_amount,
        )
        _require_nonblank_str(ref_id, "ref_id")
        acct = self._resolve_bound_account_number(account_fingerprint)
        arguments: dict[str, object] = {
            "account_number": acct,
            "symbol": symbol,
            "side": side.lower(),
            "type": order_type,
            "time_in_force": time_in_force,
            "market_hours": market_hours,
            "ref_id": ref_id,
        }
        if order_type == "limit":
            assert quantity is not None and limit_price is not None
            arguments["quantity"] = str(quantity)
            arguments["limit_price"] = format(limit_price, "f")
        else:
            assert dollar_amount is not None
            arguments["dollar_amount"] = format(dollar_amount, "f")
        try:
            with self._transport:
                self._ensure_order_schemas(order_type=order_type)
                try:
                    payload = self._transport.place_equity_order(arguments)
                except CurrentLiveTransportError:
                    raise SupervisedExecutionError(
                        "PLACE_EQUITY_ORDER_FAILED"
                    ) from None
        except CurrentLiveTransportError:
            raise SupervisedExecutionError("PLACE_EQUITY_ORDER_FAILED") from None
        return _normalize_place_response(payload, raw_account_number=acct)

    def cancel_equity_order(
        self,
        *,
        account_fingerprint: str,
        provider_order_id: str,
    ) -> Mapping[str, object]:
        _require_nonblank_str(provider_order_id, "provider_order_id")
        acct = self._resolve_bound_account_number(account_fingerprint)
        try:
            with self._transport:
                self._ensure_order_schemas()
                try:
                    payload = self._transport.cancel_equity_order(
                        {
                            "account_number": acct,
                            "order_id": provider_order_id,
                        }
                    )
                except CurrentLiveTransportError:
                    raise SupervisedExecutionError(
                        "CANCEL_EQUITY_ORDER_FAILED"
                    ) from None
        except CurrentLiveTransportError:
            raise SupervisedExecutionError("CANCEL_EQUITY_ORDER_FAILED") from None
        sanitized = _sanitize_value(payload, raw_account_number=acct)
        if not isinstance(sanitized, Mapping):
            raise SupervisedExecutionError("CANCEL_EQUITY_ORDER_FAILED")
        return dict(sanitized)


__all__ = [
    "LIMIT_ORDER_REQUIRED_PROPERTIES",
    "RobinhoodLimitOrderExecutionAdapter",
    "RobinhoodLimitOrderLiveTransport",
    "validate_limit_order_schemas",
]
