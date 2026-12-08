"""Robinhood MCP whole-share limit-order adapter for supervised execution."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from hashlib import sha256
from typing import Final

from trading_bot.portfolio_manager.models import AccountBinding
from trading_bot.portfolio_manager.supervised_execution import (
    BrokerExecutionTransport,
    SupervisedExecutionError,
)
from trading_bot.robinhood_mcp.current_live_transport import (
    AdvertisedTool,
    CurrentLiveTransportError,
    RobinhoodCurrentLiveTransport,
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


def _validate_limit_order_inputs(
    *,
    symbol: str,
    side: str,
    quantity: int,
    limit_price: Decimal,
    time_in_force: str,
    market_hours: str,
) -> None:
    _require_nonblank_str(symbol, "symbol")
    if side not in {"BUY", "SELL"}:
        raise ValueError("side must be 'BUY' or 'SELL'")
    if type(quantity) is not int or quantity <= 0:
        raise ValueError("quantity must be a positive int")
    if (
        not isinstance(limit_price, Decimal)
        or not limit_price.is_finite()
        or limit_price <= Decimal("0")
    ):
        raise ValueError("limit_price must be a positive finite Decimal")
    if time_in_force != "gfd":
        raise ValueError("time_in_force must be 'gfd'")
    if market_hours != "regular_hours":
        raise ValueError("market_hours must be 'regular_hours'")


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


class RobinhoodLimitOrderExecutionAdapter(BrokerExecutionTransport):
    """Whole-share regular-hours GFD limit-order adapter over Robinhood MCP."""

    __slots__ = ("_transport", "_account_binding", "_account_number_resolver")

    def __init__(
        self,
        *,
        transport: RobinhoodCurrentLiveTransport,
        account_binding: AccountBinding,
        account_number_resolver: Callable[[str], str],
    ) -> None:
        if not isinstance(transport, RobinhoodCurrentLiveTransport):
            raise TypeError("transport must be a RobinhoodCurrentLiveTransport")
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

    def _ensure_limit_schemas(self) -> None:
        try:
            tools = self._transport.discover_required_capabilities()
        except CurrentLiveTransportError:
            raise SupervisedExecutionError("TRANSPORT_DISCOVERY_FAILED") from None
        validate_limit_order_schemas(tools)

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
        _validate_limit_order_inputs(
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            market_hours=market_hours,
        )
        acct = self._resolve_bound_account_number(account_fingerprint)
        try:
            with self._transport:
                self._ensure_limit_schemas()
                try:
                    payload = self._transport.review_equity_order(
                        {
                            "account_number": acct,
                            "symbol": symbol,
                            "side": side.lower(),
                            "type": "limit",
                            "quantity": str(quantity),
                            "limit_price": format(limit_price, "f"),
                            "time_in_force": time_in_force,
                            "market_hours": market_hours,
                        }
                    )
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
        quantity: int,
        limit_price: Decimal,
        time_in_force: str,
        market_hours: str,
        ref_id: str,
    ) -> Mapping[str, object]:
        _validate_limit_order_inputs(
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            market_hours=market_hours,
        )
        _require_nonblank_str(ref_id, "ref_id")
        acct = self._resolve_bound_account_number(account_fingerprint)
        try:
            with self._transport:
                self._ensure_limit_schemas()
                try:
                    payload = self._transport.place_equity_order(
                        {
                            "account_number": acct,
                            "symbol": symbol,
                            "side": side.lower(),
                            "type": "limit",
                            "quantity": str(quantity),
                            "limit_price": format(limit_price, "f"),
                            "time_in_force": time_in_force,
                            "market_hours": market_hours,
                            "ref_id": ref_id,
                        }
                    )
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
                self._ensure_limit_schemas()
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
    "validate_limit_order_schemas",
]
