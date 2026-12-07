"""One-session wire guard for the private PM metadata worker.

Only the pinned MCP origin and path are admitted.  One initial SSE GET may
support the SDK session; all other dispatches must be the initialize handshake
or caller-reserved, bounded ``tools/list`` requests.  OAuth/setup destinations
are not needed by this already-configured metadata observer and remain closed.
"""

from __future__ import annotations

import ipaddress
import json
import logging
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from urllib.parse import urlsplit

from trading_bot.robinhood_mcp.sdk_transport import ROBINHOOD_TRADING_MCP_URL
from trading_bot.robinhood_mcp.windows_oauth import WindowsOAuthStorageError

METADATA_LIST_ATTEMPTS: Final = 20
METADATA_REQUEST_SECONDS: Final = 10.0
_MAX_CURSOR_BYTES: Final = 2048
ACCOUNT_SCOPE_READ_TOOL_CALLS: Final = 58
ACCOUNT_SCOPE_MAX_QUOTE_CALLS: Final = 50
ACCOUNT_SCOPE_MAX_QUOTE_SYMBOLS: Final = 20
ACCOUNT_SCOPE_MAX_RESPONSE_BYTES: Final = 2_097_152
ACCOUNT_SCOPE_MAX_REQUEST_BYTES: Final = 16_384
_MCP_ENDPOINT = urlsplit(ROBINHOOD_TRADING_MCP_URL)


class MetadataTransportRejected(RuntimeError):
    """A PM metadata MCP request crossed the one-shot wire policy."""


class MetadataCredentialRejected(MetadataTransportRejected):
    """A token could not be loaded or failed the Stage 2 freshness policy."""


class MetadataHttpAuthorizationRejected(MetadataTransportRejected):
    """The provider returned HTTP 401 or 403."""


class AccountScopeTransportRejected(MetadataTransportRejected):
    """A selected-account request or raw HTTP response failed its closed policy."""

    def __init__(self, reason: str) -> None:
        if reason not in {
            "ACCOUNT_SCOPE_WIRE_POLICY_REJECTED",
            "ACCOUNT_SCOPE_CREDENTIAL_REJECTED",
            "ACCOUNT_SCOPE_HTTP_AUTHORIZATION_REJECTED",
            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
            "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
            "ACCOUNT_SCOPE_RESPONSE_TOO_LARGE",
            "ACCOUNT_SCOPE_SESSION_FAILED",
        }:
            reason = "ACCOUNT_SCOPE_WIRE_POLICY_REJECTED"
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class _AccountScopePendingRequest:
    request_id: tuple[type, object] | None
    method: str
    tool_name: str | None = None
    arguments_json: str | None = None


class AccountScopeWireGuard:
    """One-session account-scope JSON wire authority with raw response checks.

    The account-scope profile deliberately disallows GET/SSE.  The MCP SDK
    rewrites SSE event IDs before returning them to its caller, so only a raw
    JSON response at the HTTP boundary can prove request/response correlation.
    """

    __slots__ = (
        "_deadline_ns",
        "_monotonic_ns",
        "_session_started",
        "_session_closed",
        "_failed",
        "_failure_reason",
        "_initialized",
        "_ready",
        "_schema_ready",
        "_list_page_count",
        "_list_cursor_available",
        "_list_cursor_terminal",
        "_list_cursors_seen",
        "_server_session_id",
        "_quote_batch_size",
        "_request_ids",
        "_reserved_list_cursors",
        "_wire_list_cursors",
        "_list_count",
        "_call_reservation",
        "_pending",
        "_completed_call",
        "_account_number",
        "_call_count",
        "_response_count",
        "_account_bound_call_count",
        "_position_count",
        "_order_count",
        "_quote_call_count",
        "_tool_call_counts",
        "_tool_response_counts",
        "_page_counts",
        "_next_cursors",
        "_seen_cursors",
        "_position_symbols",
        "_quoted_symbols",
        "_position_feed_complete",
        "_order_feed_complete",
    )

    def __init__(self, *, deadline_monotonic_ns: int, monotonic_ns) -> None:
        if (
            type(deadline_monotonic_ns) is not int
            or deadline_monotonic_ns <= 0
            or not callable(monotonic_ns)
        ):
            raise TypeError("account-scope wire guard dependencies rejected")
        self._deadline_ns = deadline_monotonic_ns
        self._monotonic_ns = monotonic_ns
        self._session_started = False
        self._session_closed = False
        self._failed = False
        self._failure_reason: str | None = None
        self._initialized = False
        self._ready = False
        self._schema_ready = False
        self._list_page_count = 0
        self._list_cursor_available: str | None = None
        self._list_cursor_terminal = False
        self._list_cursors_seen: set[str] = set()
        self._server_session_id: str | None = None
        self._quote_batch_size = ACCOUNT_SCOPE_MAX_QUOTE_SYMBOLS
        self._request_ids: set[tuple[type, object]] = set()
        self._reserved_list_cursors: set[str | None] = set()
        self._wire_list_cursors: set[str | None] = set()
        self._list_count = 0
        self._call_reservation: tuple[str, str] | None = None
        self._pending: _AccountScopePendingRequest | None = None
        self._completed_call: tuple[str, str, str] | None = None
        self._account_number: str | None = None
        self._call_count = 0
        self._response_count = 0
        self._account_bound_call_count = 0
        self._position_count = 0
        self._order_count = 0
        self._quote_call_count = 0
        self._tool_call_counts = dict.fromkeys(
            (
                "get_accounts",
                "get_portfolio",
                "get_equity_positions",
                "get_equity_orders",
                "get_equity_quotes",
            ),
            0,
        )
        self._tool_response_counts = dict.fromkeys(self._tool_call_counts, 0)
        self._page_counts = {"get_equity_positions": 0, "get_equity_orders": 0}
        self._next_cursors: dict[str, str | None] = {
            "get_equity_positions": None,
            "get_equity_orders": None,
        }
        self._seen_cursors: dict[str, set[str]] = {
            "get_equity_positions": set(),
            "get_equity_orders": set(),
        }
        self._position_symbols: set[str] = set()
        self._quoted_symbols: set[str] = set()
        self._position_feed_complete = False
        self._order_feed_complete = False

    @property
    def tools_list_attempts(self) -> int:
        return self._list_count

    @property
    def read_tool_call_count(self) -> int:
        return self._call_count

    @property
    def quote_call_count(self) -> int:
        return self._quote_call_count

    @property
    def read_tool_response_count(self) -> int:
        return sum(self._tool_response_counts.values())

    @property
    def account_bound_call_count(self) -> int:
        return self._account_bound_call_count

    @property
    def position_pages(self) -> int:
        return self._page_counts["get_equity_positions"]

    @property
    def order_pages(self) -> int:
        return self._page_counts["get_equity_orders"]

    @property
    def position_count(self) -> int:
        return self._position_count

    @property
    def order_count(self) -> int:
        return self._order_count

    @property
    def position_feed_complete(self) -> bool:
        return self._position_feed_complete

    @property
    def order_feed_complete(self) -> bool:
        return self._order_feed_complete

    @property
    def account_selection_bound(self) -> bool:
        return self._account_number is not None

    @property
    def raw_response_correlation_status(self) -> str:
        if self._failure_reason == "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED":
            return "REJECTED"
        if (
            self.read_tool_response_count > 0
            and self._response_count == self.read_tool_response_count
        ):
            return "VERIFIED_FOR_RECEIVED_RESPONSES"
        if self._response_count > 0:
            return "NOT_ESTABLISHED"
        return "NOT_ESTABLISHED"

    def tool_call_attempts(self, name: str) -> int:
        return self._tool_call_counts.get(name, 0)

    def tool_responses(self, name: str) -> int:
        return self._tool_response_counts.get(name, 0)

    @property
    def failed(self) -> bool:
        return self._failed

    @property
    def failure_reason(self) -> str | None:
        return self._failure_reason

    def begin_session(self) -> None:
        if self._session_started or self._session_closed or self._failed:
            self._reject()
        self._session_started = True

    def close_session(self) -> None:
        self._session_closed = True

    def fail(self, reason: str = "ACCOUNT_SCOPE_SESSION_FAILED") -> None:
        self._failed = True
        if self._failure_reason is None:
            self._failure_reason = (
                reason
                if reason
                in {
                    "ACCOUNT_SCOPE_WIRE_POLICY_REJECTED",
                    "ACCOUNT_SCOPE_CREDENTIAL_REJECTED",
                    "ACCOUNT_SCOPE_HTTP_AUTHORIZATION_REJECTED",
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                    "ACCOUNT_SCOPE_RESPONSE_TOO_LARGE",
                    "ACCOUNT_SCOPE_SESSION_FAILED",
                }
                else "ACCOUNT_SCOPE_SESSION_FAILED"
            )

    def request_timeout_seconds(self) -> float:
        return min(METADATA_REQUEST_SECONDS, self._remaining_seconds())

    def enable_read_tools(
        self, *, quote_batch_size: int = ACCOUNT_SCOPE_MAX_QUOTE_SYMBOLS
    ) -> None:
        if (
            not self._session_started
            or self._session_closed
            or self._failed
            or not self._ready
            or self._list_count < 1
            or self._pending is not None
            or self._schema_ready
            or type(quote_batch_size) is not int
            or not 1 <= quote_batch_size <= ACCOUNT_SCOPE_MAX_QUOTE_SYMBOLS
            or not self._list_cursor_terminal
        ):
            self._reject()
        self._quote_batch_size = quote_batch_size
        self._schema_ready = True

    def bind_selected_account(self, account_number: str) -> None:
        if (
            not self._schema_ready
            or self._tool_call_counts["get_accounts"] != 1
            or self._account_number is not None
            or type(account_number) is not str
            or not account_number
            or len(account_number.encode("utf-8")) > 256
            or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in account_number)
        ):
            self._reject()
        self._account_number = account_number

    def bounded_list_call(self, cursor: str | None) -> float:
        if (
            not self._session_started
            or self._session_closed
            or self._failed
            or self._pending is not None
            or self._call_reservation is not None
            or self._completed_call is not None
            or len(self._reserved_list_cursors) >= METADATA_LIST_ATTEMPTS
            or cursor in self._reserved_list_cursors
            or self._schema_ready
            or (self._list_page_count == 0 and cursor is not None)
            or (
                self._list_page_count > 0
                and (
                    self._list_cursor_terminal or cursor != self._list_cursor_available
                )
            )
        ):
            self._reject()
        self._validate_cursor(cursor)
        self._reserved_list_cursors.add(cursor)
        return self.request_timeout_seconds()

    def reserve_tool_call(self, name: str, arguments: Mapping[str, object]) -> float:
        if (
            not self._schema_ready
            or self._pending is not None
            or self._call_reservation is not None
            or self._completed_call is not None
            or not isinstance(arguments, Mapping)
            or self._call_count >= ACCOUNT_SCOPE_READ_TOOL_CALLS
        ):
            self._reject()
        try:
            argument_value = dict(arguments)
            encoded = _canonical_json(argument_value)
            self._validate_tool_call(name, argument_value)
        except (TypeError, ValueError, UnicodeError):
            self._reject()
        if (
            name == "get_equity_quotes"
            and self._quote_call_count >= ACCOUNT_SCOPE_MAX_QUOTE_CALLS
        ):
            self._reject()
        self._call_reservation = (name, encoded)
        return self.request_timeout_seconds()

    def complete_tool_call(
        self,
        name: str,
        arguments: Mapping[str, object],
        payload: Mapping[str, object],
        *,
        next_cursor: str | None = None,
        position_symbols: tuple[str, ...] = (),
        record_count: int = 0,
    ) -> None:
        if (
            self._completed_call is None
            or not isinstance(payload, Mapping)
            or self._completed_call[:2] != (name, _canonical_json(dict(arguments)))
            or self._completed_call[2] != _canonical_json(dict(payload))
            or self._pending is not None
            or not isinstance(position_symbols, tuple)
            or any(type(item) is not str or not item for item in position_symbols)
            or type(record_count) is not int
            or record_count < 0
        ):
            self._reject()
        if name in {"get_equity_positions", "get_equity_orders"}:
            self._validate_cursor(next_cursor)
            if next_cursor in self._seen_cursors[name]:
                self._reject()
            self._next_cursors[name] = next_cursor
            self._page_counts[name] += 1
            page_limit = 3 if name == "get_equity_positions" else 3
            if self._page_counts[name] > page_limit:
                self._reject()
            if name == "get_equity_positions":
                if (
                    len(set(position_symbols)) != len(position_symbols)
                    or len(position_symbols) != record_count
                ):
                    self._reject()
                if set(position_symbols) & self._position_symbols:
                    self._reject()
                self._position_symbols.update(position_symbols)
                self._position_count += record_count
                self._position_feed_complete = next_cursor is None
            else:
                self._order_count += record_count
                self._order_feed_complete = next_cursor is None
        elif record_count != 0 or position_symbols:
            self._reject()
        self._completed_call = None

    async def before_http_request(self, request: object) -> None:
        if not self._session_started or self._session_closed or self._failed:
            self._reject()
        try:
            request.headers["Accept-Encoding"] = "identity"
            method = request.method
            url = str(request.url)
            headers = request.headers
            body = await request.aread()
        except Exception:
            self.fail()
            raise AccountScopeTransportRejected(
                "ACCOUNT_SCOPE_WIRE_POLICY_REJECTED"
            ) from None
        try:
            self._validate_request(method, url, body, headers)
        except AccountScopeTransportRejected as exc:
            self.fail(exc.reason)
            raise
        extensions = getattr(request, "extensions", None)
        if isinstance(extensions, dict):
            remaining = self.request_timeout_seconds()
            extensions["timeout"] = {
                "connect": remaining,
                "read": remaining,
                "write": remaining,
                "pool": remaining,
            }

    def validate_wire_request(
        self,
        method: str,
        url: str,
        body: bytes,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        if not self._session_started or self._session_closed or self._failed:
            self._reject()
        try:
            self._validate_request(
                method, url, body, {} if headers is None else headers
            )
        except AccountScopeTransportRejected as exc:
            self.fail(exc.reason)
            raise

    async def validate_http_response(self, response: object) -> None:
        pending = self._pending
        if pending is None or self._failed:
            self._reject()
        try:
            status = response.status_code
            headers = response.headers
        except Exception:
            self._fail_with("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
        if status in {401, 403}:
            self._fail_with("ACCOUNT_SCOPE_HTTP_AUTHORIZATION_REJECTED")
        if pending.method == "notifications/initialized":
            if status not in {202, 204}:
                self._fail_with("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
            raw = await _read_bounded_response(response, 0)
            if raw:
                self._fail_with("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
            self._pending = None
            return
        if status != 200:
            self._fail_with("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
        content_type = _header(headers, "content-type")
        if (
            content_type is None
            or content_type.split(";", 1)[0].strip().casefold() != "application/json"
        ):
            self._fail_with("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
        content_encoding = _header(headers, "content-encoding")
        if content_encoding is not None and content_encoding.casefold() not in {
            "",
            "identity",
        }:
            self._fail_with("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
        raw = await _read_bounded_response(response, ACCOUNT_SCOPE_MAX_RESPONSE_BYTES)
        try:
            message = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_json_constant,
            )
            expected_id = pending.request_id
            actual_id = (
                _account_scope_request_id(message.get("id"))
                if type(message) is dict
                else None
            )
        except (UnicodeDecodeError, ValueError, TypeError):
            self._fail_with("ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED")
        if (
            type(message) is not dict
            or set(message)
            not in (
                {"jsonrpc", "id", "result"},
                {"jsonrpc", "id", "error"},
            )
            or message.get("jsonrpc") != "2.0"
            or actual_id != expected_id
            or ("result" in message and type(message["result"]) is not dict)
        ):
            self._fail_with("ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED")
        if pending.method == "tools/call":
            self._response_count += 1
            if pending.tool_name in self._tool_response_counts:
                self._tool_response_counts[pending.tool_name] += 1
        if "error" in message:
            self._fail_with("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
        session_id = _header(headers, "mcp-session-id")
        if pending.method == "initialize":
            if session_id is not None and not _valid_session_id(session_id):
                self._fail_with("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
            self._server_session_id = session_id
        elif session_id is not None and session_id != self._server_session_id:
            self._fail_with("ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED")
        if pending.method == "tools/list":
            result = message["result"]
            if "nextCursor" in result and "next_cursor" in result:
                self._fail_with("ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED")
            next_cursor = result.get("nextCursor", result.get("next_cursor"))
            try:
                self._validate_cursor(next_cursor)
            except AccountScopeTransportRejected:
                self._fail_with("ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED")
            if next_cursor is not None and next_cursor in self._list_cursors_seen:
                self._fail_with("ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED")
            if next_cursor is not None:
                self._list_cursors_seen.add(next_cursor)
            self._list_page_count += 1
            self._list_cursor_available = next_cursor
            self._list_cursor_terminal = next_cursor is None
        self._pending = None
        if pending.method == "tools/call":
            result = message["result"]
            if (
                result.get("isError") is True
                or type(result.get("structuredContent")) is not dict
            ):
                self._fail_with("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
            self._completed_call = (
                pending.tool_name or "",
                pending.arguments_json or "",
                _canonical_json(message["result"]["structuredContent"]),
            )

    def _validate_request(
        self, method: str, url: str, body: bytes, headers: object
    ) -> None:
        try:
            MetadataWireGuard._require_mcp_endpoint(url)
        except MetadataTransportRejected:
            self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
        if (
            type(method) is not str
            or method.upper() != "POST"
            or type(body) is not bytes
            or not body
            or len(body) > ACCOUNT_SCOPE_MAX_REQUEST_BYTES
        ):
            self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
        content_type = _header(headers, "content-type")
        if (
            content_type is None
            or content_type.split(";", 1)[0].strip().casefold() != "application/json"
        ):
            self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
        if _header(headers, "accept-encoding") != "identity":
            self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
        try:
            message = json.loads(
                body.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_json_constant,
            )
        except (UnicodeDecodeError, ValueError):
            self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
        if (
            type(message) is not dict
            or message.get("jsonrpc") != "2.0"
            or self._pending is not None
        ):
            self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
        name = message.get("method")
        sent_session_id = _header(headers, "mcp-session-id")
        if name == "initialize":
            if sent_session_id is not None:
                self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
        elif sent_session_id != self._server_session_id:
            self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
        if name == "initialize":
            if (
                self._initialized
                or self._ready
                or set(message) != {"jsonrpc", "method", "id", "params"}
            ):
                self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
            params = message.get("params")
            if (
                type(params) is not dict
                or set(params)
                - {"protocolVersion", "capabilities", "clientInfo", "_meta"}
                or ("_meta" in params and params["_meta"] != {})
            ):
                self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
            request_id = _account_scope_request_id(message.get("id"))
            self._remember_id(request_id)
            self._initialized = True
            self._pending = _AccountScopePendingRequest(request_id, "initialize")
            self._remaining_seconds()
            return
        if name == "notifications/initialized":
            if (
                set(message) != {"jsonrpc", "method"}
                or not self._initialized
                or self._ready
            ):
                self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
            self._ready = True
            self._pending = _AccountScopePendingRequest(None, name)
            self._remaining_seconds()
            return
        if name == "tools/list":
            if (
                self._schema_ready
                or not self._ready
                or set(message)
                not in (
                    {"jsonrpc", "method", "id"},
                    {"jsonrpc", "method", "id", "params"},
                )
            ):
                self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
            request_id = _account_scope_request_id(message.get("id"))
            self._remember_id(request_id)
            params = message.get("params", {})
            if (
                type(params) is not dict
                or set(params) - {"cursor", "_meta"}
                or ("_meta" in params and params["_meta"] != {})
            ):
                self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
            cursor = params.get("cursor")
            self._validate_cursor(cursor)
            if (
                self._list_count >= METADATA_LIST_ATTEMPTS
                or cursor not in self._reserved_list_cursors
                or cursor in self._wire_list_cursors
            ):
                self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
            self._wire_list_cursors.add(cursor)
            self._list_count += 1
            self._pending = _AccountScopePendingRequest(request_id, "tools/list")
            self._remaining_seconds()
            return
        if (
            name != "tools/call"
            or not self._ready
            or not self._schema_ready
            or set(message) != {"jsonrpc", "method", "id", "params"}
        ):
            self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
        request_id = _account_scope_request_id(message.get("id"))
        self._remember_id(request_id)
        params = message.get("params")
        if (
            type(params) is not dict
            or set(params)
            not in (
                {"name", "arguments"},
                {"name", "arguments", "_meta"},
            )
            or type(params.get("name")) is not str
            or type(params.get("arguments")) is not dict
            or ("_meta" in params and params["_meta"] != {})
        ):
            self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
        tool_name = params["name"]
        arguments = params["arguments"]
        encoded = _canonical_json(arguments)
        if self._call_reservation != (tool_name, encoded):
            self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")
        self._validate_tool_call(tool_name, arguments)
        self._call_reservation = None
        self._call_count += 1
        self._tool_call_counts[tool_name] += 1
        if tool_name == "get_equity_quotes":
            self._quote_call_count += 1
            self._quoted_symbols.update(arguments["symbols"])
        elif tool_name in {"get_equity_positions", "get_equity_orders"}:
            cursor = arguments.get("cursor")
            if cursor is not None:
                self._seen_cursors[tool_name].add(cursor)
                self._next_cursors[tool_name] = None
        if tool_name in {
            "get_portfolio",
            "get_equity_positions",
            "get_equity_orders",
        }:
            self._account_bound_call_count += 1
        self._pending = _AccountScopePendingRequest(
            request_id, "tools/call", tool_name, encoded
        )
        self._remaining_seconds()

    def _validate_tool_call(self, name: str, arguments: dict[str, object]) -> None:
        keys = set(arguments)
        if name not in self._tool_call_counts:
            self._reject()
        if name == "get_accounts":
            allowed = (
                self._call_count == 0
                and not self._tool_call_counts[name]
                and keys == set()
            )
        elif name == "get_portfolio":
            allowed = (
                self._tool_call_counts["get_accounts"] == 1
                and self._tool_call_counts[name] == 0
                and self._account_number is not None
                and keys == {"account_number"}
                and arguments.get("account_number") == self._account_number
            )
        elif name in {"get_equity_positions", "get_equity_orders"}:
            prior_ok = (
                name == "get_equity_positions"
                and self._tool_call_counts["get_portfolio"] == 1
                and not self._position_feed_complete
            ) or (
                name == "get_equity_orders"
                and self._position_feed_complete
                and not self._order_feed_complete
            )
            cursor = arguments.get("cursor")
            allowed = (
                prior_ok
                and self._account_number is not None
                and arguments.get("account_number") == self._account_number
                and keys in ({"account_number"}, {"account_number", "cursor"})
                and (
                    (
                        self._page_counts[name] == 0
                        and cursor is None
                        and keys == {"account_number"}
                    )
                    or (
                        self._page_counts[name] > 0
                        and keys == {"account_number", "cursor"}
                        and type(cursor) is str
                        and cursor == self._next_cursors[name]
                    )
                )
                and self._page_counts[name] < 3
            )
        elif name == "get_equity_quotes":
            symbols = arguments.get("symbols")
            allowed = (
                self._order_feed_complete
                and keys == {"symbols"}
                and type(symbols) is list
                and 1 <= len(symbols) <= self._quote_batch_size
                and all(type(item) is str and item for item in symbols)
                and len(set(symbols)) == len(symbols)
                and set(symbols).issubset(self._position_symbols)
                and not (set(symbols) & self._quoted_symbols)
            )
        else:
            allowed = False
        if not allowed:
            self._reject()

    def _remember_id(self, request_id: tuple[type, object]) -> None:
        if request_id in self._request_ids:
            self._reject()
        self._request_ids.add(request_id)

    def _remaining_seconds(self) -> float:
        try:
            now = self._monotonic_ns()
        except Exception:
            now = None
        if type(now) is not int or now < 0 or now >= self._deadline_ns:
            self._fail_with("ACCOUNT_SCOPE_SESSION_FAILED")
        return (self._deadline_ns - now) / 1_000_000_000

    @staticmethod
    def _validate_cursor(cursor: str | None) -> None:
        if cursor is not None and (
            type(cursor) is not str or not cursor or len(cursor.encode("utf-8")) > 4096
        ):
            raise AccountScopeTransportRejected("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")

    def _fail_with(self, reason: str) -> None:
        self.fail(reason)
        raise AccountScopeTransportRejected(reason)

    def _reject(self) -> None:
        self._fail_with("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")


@dataclass(frozen=True, slots=True)
class LoopbackEndpoint:
    """Parent-selected fixed IPv4 loopback callback endpoint."""

    address: str
    port: int
    path: str

    def __post_init__(self) -> None:
        try:
            parsed = ipaddress.IPv4Address(self.address)
        except ipaddress.AddressValueError:
            raise ValueError("loopback endpoint address rejected") from None
        if (
            not parsed.is_loopback
            or type(self.port) is not int
            or not 1024 <= self.port <= 65535
            or type(self.path) is not str
            or self.path != "/robinhood/callback"
        ):
            raise ValueError("loopback endpoint rejected")

    @property
    def redirect_uri(self) -> str:
        return f"http://{self.address}:{self.port}{self.path}"

    @classmethod
    def from_redirect_uri(cls, value: str) -> LoopbackEndpoint:
        if type(value) is not str or len(value) > 2048:
            raise ValueError("loopback redirect URI rejected")
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError:
            raise ValueError("loopback redirect URI rejected") from None
        if (
            parsed.scheme != "http"
            or parsed.hostname is None
            or port is None
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
            or value != f"http://{parsed.hostname}:{port}{parsed.path}"
        ):
            raise ValueError("loopback redirect URI rejected")
        return cls(parsed.hostname, port, parsed.path)


class MetadataWireGuard:
    """Reject duplicate/session-recovery or non-list MCP wire dispatches."""

    __slots__ = (
        "_deadline_ns",
        "_monotonic_ns",
        "_session_started",
        "_session_closed",
        "_failed",
        "_failure_reason",
        "_initialized",
        "_ready",
        "_request_ids",
        "_reserved_cursors",
        "_wire_cursors",
        "_sse_get_count",
        "_list_count",
    )

    def __init__(self, *, deadline_monotonic_ns: int, monotonic_ns) -> None:
        if (
            type(deadline_monotonic_ns) is not int
            or deadline_monotonic_ns <= 0
            or not callable(monotonic_ns)
        ):
            raise TypeError("metadata wire guard dependencies rejected")
        self._deadline_ns = deadline_monotonic_ns
        self._monotonic_ns = monotonic_ns
        self._session_started = False
        self._session_closed = False
        self._failed = False
        self._failure_reason: str | None = None
        self._initialized = False
        self._ready = False
        self._request_ids: set[tuple[type, object]] = set()
        self._reserved_cursors: set[str | None] = set()
        self._wire_cursors: set[str | None] = set()
        self._sse_get_count = 0
        self._list_count = 0

    @property
    def tools_list_attempts(self) -> int:
        return self._list_count

    @property
    def failed(self) -> bool:
        return self._failed

    @property
    def failure_reason(self) -> str | None:
        return self._failure_reason

    def begin_session(self) -> None:
        if self._session_started or self._session_closed or self._failed:
            self._reject()
        self._session_started = True

    def close_session(self) -> None:
        self._session_closed = True

    def fail(self, reason: str | None = None) -> None:
        self._failed = True
        if self._failure_reason is None:
            self._failure_reason = reason

    def request_timeout_seconds(self) -> float:
        remaining = self._remaining_seconds()
        return min(METADATA_REQUEST_SECONDS, remaining)

    async def before_http_request(self, request: object) -> None:
        """httpx2-compatible request hook; called before network dispatch."""
        if not self._session_started or self._session_closed or self._failed:
            self._reject()
        try:
            method = request.method
            url = str(request.url)
            headers = request.headers
            body = await request.aread()
        except Exception:
            self._reject()
        self._validate_request(method, url, body, headers)
        extensions = getattr(request, "extensions", None)
        if isinstance(extensions, dict):
            remaining = self.request_timeout_seconds()
            extensions["timeout"] = {
                "connect": remaining,
                "read": remaining,
                "write": remaining,
                "pool": remaining,
            }

    def validate_wire_request(
        self,
        method: str,
        url: str,
        body: bytes,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        """Pure seam used by fake-only tests before dispatch."""
        if not self._session_started or self._session_closed or self._failed:
            self._reject()
        self._validate_request(method, url, body, {} if headers is None else headers)

    def _validate_request(
        self, method: str, url: str, body: bytes, headers: object
    ) -> None:
        try:
            self._require_mcp_endpoint(url)
            self._accept_mcp_request(method, body, headers)
        except MetadataTransportRejected:
            self.fail("METADATA_WIRE_POLICY_REJECTED")
            raise

    def bounded_list_call(self, cursor: str | None) -> float:
        """Reserve one caller attempt and return its one-request timeout."""
        if (
            not self._session_started
            or self._session_closed
            or self._failed
            or len(self._reserved_cursors) >= METADATA_LIST_ATTEMPTS
            or cursor in self._reserved_cursors
        ):
            self._reject()
        try:
            self._validate_cursor(cursor)
        except MetadataTransportRejected:
            self.fail("METADATA_WIRE_POLICY_REJECTED")
            raise
        self._reserved_cursors.add(cursor)
        return self.request_timeout_seconds()

    def _accept_mcp_request(self, method: str, body: bytes, headers: object) -> None:
        if type(method) is not str:
            self._reject()
        if method.upper() == "GET":
            if (
                body
                or self._sse_get_count != 0
                or _contains_header(headers, "last-event-id")
            ):
                self._reject()
            self._sse_get_count += 1
            self._remaining_seconds()
            return
        if method.upper() != "POST":
            self._reject()
        if type(body) is not bytes or not body or len(body) > 16_384:
            self._reject()
        try:
            message = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
        except (UnicodeDecodeError, ValueError):
            self._reject()
        if type(message) is not dict or message.get("jsonrpc") != "2.0":
            self._reject()
        name = message.get("method")
        if name == "initialize":
            if set(message) != {"jsonrpc", "method", "id", "params"}:
                self._reject()
            params = message.get("params")
            # MCP 2.2 emits an empty _meta even in legacy handshake mode.
            if (
                type(params) is not dict
                or set(params)
                - {"protocolVersion", "capabilities", "clientInfo", "_meta"}
                or ("_meta" in params and params["_meta"] != {})
            ):
                self._reject()
            request_id = _request_id(message.get("id"))
            if self._initialized or self._ready:
                self._reject()
            self._remember_id(request_id)
            self._initialized = True
            return
        if name == "notifications/initialized":
            if (
                set(message) != {"jsonrpc", "method"}
                or not self._initialized
                or self._ready
            ):
                self._reject()
            self._ready = True
            return
        if name != "tools/list" or not self._ready:
            # This rejects tools/call, resume/reconnect methods, and all future
            # SDK methods before the HTTP request is sent.
            self._reject()
        request_id = _request_id(message.get("id"))
        if set(message) not in (
            {"jsonrpc", "method", "id"},
            {"jsonrpc", "method", "id", "params"},
        ):
            self._reject()
        self._remember_id(request_id)
        params = message.get("params", {})
        if type(params) is not dict or set(params) - {"cursor", "_meta"}:
            self._reject()
        cursor = params.get("cursor")
        self._validate_cursor(cursor)
        if (
            self._list_count >= METADATA_LIST_ATTEMPTS
            or cursor not in self._reserved_cursors
            or cursor in self._wire_cursors
        ):
            self._reject()
        self._wire_cursors.add(cursor)
        self._list_count += 1
        self._remaining_seconds()

    def _remember_id(self, request_id: tuple[type, object]) -> None:
        if request_id in self._request_ids:
            self._reject()
        self._request_ids.add(request_id)

    def _remaining_seconds(self) -> float:
        try:
            now = self._monotonic_ns()
        except Exception:
            now = None
        if type(now) is not int or now < 0 or now >= self._deadline_ns:
            self.fail("TOTAL_DEADLINE_EXCEEDED")
            raise MetadataTransportRejected("PM metadata deadline exceeded")
        return (self._deadline_ns - now) / 1_000_000_000

    @staticmethod
    def _validate_cursor(cursor: str | None) -> None:
        if cursor is not None and (
            type(cursor) is not str
            or not cursor
            or len(cursor.encode("utf-8")) > _MAX_CURSOR_BYTES
        ):
            raise MetadataTransportRejected("metadata cursor rejected")

    @staticmethod
    def _require_mcp_endpoint(value: str) -> None:
        try:
            parsed = urlsplit(value)
        except ValueError:
            raise MetadataTransportRejected("MCP endpoint rejected") from None
        if (
            parsed.scheme != _MCP_ENDPOINT.scheme
            or parsed.netloc != _MCP_ENDPOINT.netloc
            or parsed.path != _MCP_ENDPOINT.path
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise MetadataTransportRejected("MCP endpoint rejected")

    def _reject(self) -> None:
        self.fail("METADATA_WIRE_POLICY_REJECTED")
        raise MetadataTransportRejected("PM metadata wire request rejected")


def _request_id(value: object) -> tuple[type, object]:
    if type(value) not in {int, str} or (type(value) is str and not value):
        raise MetadataTransportRejected("MCP request identity rejected")
    return type(value), value


def _account_scope_request_id(value: object) -> tuple[type, object]:
    if type(value) not in {int, str} or (type(value) is str and not value):
        raise AccountScopeTransportRejected(
            "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED"
        )
    return type(value), value


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _contains_header(headers: object, name: str) -> bool:
    if not isinstance(headers, Mapping):
        return False
    return any(type(key) is str and key.casefold() == name for key in headers)


_REVIEWED_TOKEN_TARGET: Final = "AITradingBot/Brokerage/Robinhood/MCP/OAuthTokens/v1"
_TOKEN_EXPIRY_SKEW_SECONDS: Final = 30
_DEFAULT_MAX_UNKNOWN_EXPIRY_AGE_SECONDS: Final = 3600
_WINDOWS_FILETIME_EPOCH: Final = datetime(1601, 1, 1, tzinfo=UTC)


def read_windows_credential_last_written_utc(target: str) -> datetime | None:
    """Read only the LastWritten UTC timestamp of a Windows generic credential.

    Never returns, logs, or exposes the credential secret blob; immediately frees
    the native CREDENTIALW allocation via CredFree.
    """
    import os

    if os.name != "nt" or type(target) is not str or not target:
        return None
    import ctypes
    from ctypes import wintypes

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.c_void_p),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
    ]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None

    cred_ptr = ctypes.POINTER(_CREDENTIALW)()
    ok = advapi32.CredReadW(target, 1, 0, ctypes.byref(cred_ptr))
    if not ok or not cred_ptr:
        return None
    try:
        ft = cred_ptr.contents.LastWritten
        ticks = (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)
        if ticks <= 0:
            return None
        return _WINDOWS_FILETIME_EPOCH + timedelta(microseconds=ticks / 10)
    finally:
        advapi32.CredFree(cred_ptr)


try:
    import httpx2 as _httpx2_mod

    _Httpx2AuthBase: type = _httpx2_mod.Auth
except Exception:  # pragma: no cover - fallback when httpx2 is absent
    _Httpx2AuthBase = object


_TOKEN_FUTURE_SKEW_SECONDS: Final = 60


def evaluate_stage2_token_freshness(
    *,
    tokens: object,
    last_written_utc: datetime | None,
    now_utc: datetime,
    require_freshness_timestamp: bool = True,
    max_unknown_expiry_age_seconds: int = _DEFAULT_MAX_UNKNOWN_EXPIRY_AGE_SECONDS,
) -> tuple[int | None, str]:
    """Shared Stage 1 READY and Stage 2 Stage2TokenOnlyAuth freshness policy.

    Validates token text, Bearer type, expires_in bounds, non-future Windows
    Credential LastWritten timestamp, and non-expiration. Never invents expiry
    from an opaque token string. Raises MetadataTransportRejected on any breach.
    """
    access_token = getattr(tokens, "access_token", None) if tokens is not None else None
    token_type = getattr(tokens, "token_type", None) if tokens is not None else None
    if (
        type(access_token) is not str
        or not access_token.strip()
        or any(ch in access_token for ch in "\r\n\x00")
        or type(token_type) is not str
        or token_type.lower() != "bearer"
    ):
        raise MetadataCredentialRejected(
            "stage 2 pre-authorized bearer token missing or invalid"
        )
    if not isinstance(now_utc, datetime):
        raise MetadataCredentialRejected("stage 2 clock unavailable")
    now = (
        now_utc.replace(tzinfo=UTC)
        if now_utc.tzinfo is None
        else now_utc.astimezone(UTC)
    )

    written_utc: datetime | None = None
    if isinstance(last_written_utc, datetime):
        written_utc = (
            last_written_utc.replace(tzinfo=UTC)
            if last_written_utc.tzinfo is None
            else last_written_utc.astimezone(UTC)
        )
        if written_utc > now + timedelta(seconds=_TOKEN_FUTURE_SKEW_SECONDS):
            raise MetadataCredentialRejected(
                "stage 2 credential timestamp is in the future; refresh is disabled"
            )
    elif require_freshness_timestamp:
        raise MetadataCredentialRejected(
            "stage 2 token freshness timestamp unavailable; refresh is disabled"
        )

    expires_in = getattr(tokens, "expires_in", None)
    if expires_in is not None:
        if type(expires_in) is not int or expires_in <= 0:
            raise MetadataCredentialRejected(
                "stage 2 token expires_in is non-positive; refresh is disabled"
            )
        if written_utc is not None:
            skew = min(_TOKEN_EXPIRY_SKEW_SECONDS, max(0, expires_in // 10))
            expires_at = written_utc + timedelta(seconds=expires_in - skew)
            if now >= expires_at:
                raise MetadataCredentialRejected(
                    "stage 2 stored access token expired; run Stage 1 OAuth readiness"
                )
            return expires_in, "WINDOWS_CREDENTIAL_LAST_WRITTEN_PLUS_EXPIRES_IN"
        return expires_in, "RELATIVE_EXPIRES_IN_ONLY_NO_LAST_WRITTEN_TIMESTAMP"

    if written_utc is not None:
        if (now - written_utc).total_seconds() >= max_unknown_expiry_age_seconds:
            raise MetadataCredentialRejected(
                "stage 2 token without expires_in exceeded max age; run Stage 1"
            )
        return (
            None,
            "WINDOWS_CREDENTIAL_LAST_WRITTEN_MAX_AGE_SERVER_401_403_AUTHORITATIVE",
        )
    return None, "NO_EXPIRES_IN_REPORTED_SERVER_401_403_AUTHORITATIVE"


class Stage2TokenOnlyAuth(_Httpx2AuthBase):
    """Token-only, refresh-disabled httpx2.Auth for Stage 2 metadata workers.

    Subclasses httpx2.Auth so httpx2.AsyncClient(auth=...) accepts it directly.
    Reads a pre-authorized Bearer token from an injected TokenStorage, enforces
    the shared Stage 1/2 freshness policy against OAuthToken.expires_in +
    Windows Credential LastWritten metadata, and fails closed on missing,
    expired, future-timestamped, or malformed tokens or HTTP 401/403 with zero
    refresh, zero OAuth discovery, zero client registration, and zero browser
    or loopback activity.
    """

    def __init__(
        self,
        storage: object,
        *,
        token_target: str = _REVIEWED_TOKEN_TARGET,
        last_written_reader: Callable[[str], datetime | None] | None = None,
        now_utc: Callable[[], datetime] | None = None,
        require_freshness_timestamp: bool = True,
        max_unknown_expiry_age_seconds: int = _DEFAULT_MAX_UNKNOWN_EXPIRY_AGE_SECONDS,
    ) -> None:
        if not callable(getattr(storage, "get_tokens", None)):
            raise TypeError("token storage with async get_tokens() required")
        self._storage = storage
        self._token_target = token_target
        self._last_written_reader = (
            read_windows_credential_last_written_utc
            if last_written_reader is None
            else last_written_reader
        )
        self._now_utc = (lambda: datetime.now(UTC)) if now_utc is None else now_utc
        self._require_freshness_timestamp = bool(require_freshness_timestamp)
        self._max_unknown_expiry_age_seconds = int(max_unknown_expiry_age_seconds)

    def _validate_token_freshness(self, tokens: object) -> None:
        evaluate_stage2_token_freshness(
            tokens=tokens,
            last_written_utc=self._last_written_reader(self._token_target),
            now_utc=self._now_utc(),
            require_freshness_timestamp=self._require_freshness_timestamp,
            max_unknown_expiry_age_seconds=self._max_unknown_expiry_age_seconds,
        )

    async def async_auth_flow(self, request):
        try:
            tokens = await self._storage.get_tokens()
            self._validate_token_freshness(tokens)
            request.headers["Authorization"] = f"Bearer {tokens.access_token}"
        except (WindowsOAuthStorageError, OSError, UnicodeError):
            raise MetadataCredentialRejected("stage 2 credential rejected") from None
        response = yield request
        status = getattr(response, "status_code", None)
        if status in {401, 403}:
            raise MetadataHttpAuthorizationRejected(
                "stage 2 bearer token rejected; refresh is disabled"
            )


@asynccontextmanager
async def open_guarded_robinhood_client(oauth_auth: object, guard: MetadataWireGuard):
    """Open one standard MCP session with the PM wire guard installed."""
    guard.begin_session()
    try:
        import httpx2
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
    except ImportError:
        guard.fail("METADATA_DEPENDENCY_IMPORT_FAILED")
        guard.close_session()
        raise RuntimeError("reviewed MCP dependencies are unavailable") from None

    class _GuardedAsyncClient(httpx2.AsyncClient):
        async def send(self, request, **kwargs):
            # SDK background tasks may handle HTTP errors without re-raising
            # them at the session boundary. Record only fixed reason codes.
            try:
                return await super().send(request, **kwargs)
            except MetadataCredentialRejected:
                guard.fail("METADATA_CREDENTIAL_REJECTED")
                raise
            except MetadataHttpAuthorizationRejected:
                guard.fail("METADATA_HTTP_AUTHORIZATION_REJECTED")
                raise
            except httpx2.TransportError:
                guard.fail("METADATA_HTTP_TRANSPORT_FAILED")
                raise
            except ImportError:
                guard.fail("METADATA_DEPENDENCY_IMPORT_FAILED")
                raise

    phase = "METADATA_SDK_COMPOSITION_FAILED"
    try:
        async with _GuardedAsyncClient(
            auth=oauth_auth,
            event_hooks={"request": [guard.before_http_request]},
            trust_env=False,
        ) as http_client:
            stream = streamable_http_client(
                ROBINHOOD_TRADING_MCP_URL,
                http_client=http_client,
                terminate_on_close=False,
            )
            # mcp>=2.2 defaults Client.mode to "auto" (which probes server/discover
            # before initialize). Pin mode="legacy" when supported so only
            # initialize + notifications/initialized + tools/list cross
            # MetadataWireGuard.
            import inspect

            client_kwargs: dict[str, object] = {}
            if "mode" in inspect.signature(Client).parameters:
                client_kwargs["mode"] = "legacy"
            client_context = Client(stream, **client_kwargs)
            phase = "METADATA_MCP_INITIALIZE_FAILED"
            async with client_context as client:
                phase = "METADATA_PAGINATION_FAILED"
                yield client
    except ImportError:
        guard.fail("METADATA_DEPENDENCY_IMPORT_FAILED")
        raise
    except Exception as exc:
        if isinstance(exc, BaseExceptionGroup) and exc.subgroup(ImportError):
            phase = "METADATA_DEPENDENCY_IMPORT_FAILED"
        guard.fail(phase)
        raise
    except BaseException:
        guard.fail()
        raise
    finally:
        guard.close_session()


@asynccontextmanager
async def open_account_scope_robinhood_client(
    oauth_auth: object, guard: AccountScopeWireGuard
):
    """Open one JSON-only MCP session for the separate account-scope profile.

    HTTP response status, decoded byte bounds, JSON shape, and raw JSON-RPC ID
    correlation are checked before the SDK can parse or rewrite a response.
    This path has no SSE listener and no automatic retry or session recovery.
    """
    if type(guard) is not AccountScopeWireGuard:
        raise TypeError("account-scope wire guard required")
    guard.begin_session()
    try:
        import anyio
        import httpx2
        from mcp import Client
        from mcp.client.streamable_http import StreamableHTTPTransport
        from mcp.shared._compat import resync_tracer
        from mcp.shared._context_streams import create_context_streams
    except ImportError:
        guard.fail("ACCOUNT_SCOPE_SESSION_FAILED")
        guard.close_session()
        raise AccountScopeTransportRejected("ACCOUNT_SCOPE_SESSION_FAILED") from None

    class _AccountScopeAsyncClient(httpx2.AsyncClient):
        async def send(self, request, **kwargs):
            response = None
            try:
                kwargs["stream"] = True
                response = await super().send(request, **kwargs)
            except MetadataCredentialRejected:
                guard.fail("ACCOUNT_SCOPE_CREDENTIAL_REJECTED")
                raise AccountScopeTransportRejected(
                    "ACCOUNT_SCOPE_CREDENTIAL_REJECTED"
                ) from None
            except MetadataHttpAuthorizationRejected:
                guard.fail("ACCOUNT_SCOPE_HTTP_AUTHORIZATION_REJECTED")
                raise AccountScopeTransportRejected(
                    "ACCOUNT_SCOPE_HTTP_AUTHORIZATION_REJECTED"
                ) from None
            except AccountScopeTransportRejected as exc:
                if response is not None:
                    await _close_response(response)
                guard.fail(exc.reason)
                raise
            except Exception:
                if response is not None:
                    await _close_response(response)
                guard.fail("ACCOUNT_SCOPE_SESSION_FAILED")
                raise AccountScopeTransportRejected(
                    "ACCOUNT_SCOPE_SESSION_FAILED"
                ) from None
            except BaseException:
                if response is not None:
                    await _close_response(response)
                guard.fail("ACCOUNT_SCOPE_SESSION_FAILED")
                raise
            try:
                await guard.validate_http_response(response)
            except AccountScopeTransportRejected:
                await _close_response(response)
                raise
            except Exception:
                await _close_response(response)
                guard.fail("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
                raise AccountScopeTransportRejected(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
                ) from None
            except BaseException:
                await _close_response(response)
                guard.fail("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
                raise
            return response

    try:
        with _suppress_account_scope_sdk_logs():
            async with _AccountScopeAsyncClient(
                auth=oauth_auth,
                event_hooks={"request": [guard.before_http_request]},
                trust_env=False,
            ) as http_client:
                import inspect

                client_kwargs: dict[str, object] = {}
                if "mode" in inspect.signature(Client).parameters:
                    client_kwargs["mode"] = "legacy"
                streams = _account_scope_client_streams(
                    http_client,
                    StreamableHTTPTransport,
                    create_context_streams,
                    anyio,
                    resync_tracer,
                )
                async with Client(streams, **client_kwargs) as client:
                    yield client
    except AccountScopeTransportRejected:
        guard.fail(guard.failure_reason or "ACCOUNT_SCOPE_SESSION_FAILED")
        raise
    except Exception:
        guard.fail("ACCOUNT_SCOPE_SESSION_FAILED")
        raise AccountScopeTransportRejected(
            guard.failure_reason or "ACCOUNT_SCOPE_SESSION_FAILED"
        ) from None
    except BaseException:
        guard.fail("ACCOUNT_SCOPE_SESSION_FAILED")
        raise
    finally:
        guard.close_session()


@asynccontextmanager
async def _account_scope_client_streams(
    http_client: object,
    transport_type: type,
    create_streams: Callable[..., object],
    anyio_module: object,
    resync_tracer: Callable[[], object],
):
    """Use the SDK POST writer with its reconnecting GET task disabled.

    MCP's normal streamable HTTP helper starts a long-lived GET after
    initialization. The account-scope read profile consumes only bounded
    request responses, so it retains the negotiated session ID for POSTs and
    passes a no-op start callback. The SDK transport still owns POST parsing.
    """
    transport = transport_type(ROBINHOOD_TRADING_MCP_URL)
    read_stream_writer, read_stream = create_streams(0)
    write_stream, write_stream_reader = create_streams(0)
    async with (
        read_stream_writer,
        read_stream,
        write_stream,
        write_stream_reader,
        anyio_module.create_task_group() as task_group,
    ):
        task_group.start_soon(
            transport.post_writer,
            http_client,
            write_stream_reader,
            read_stream_writer,
            write_stream,
            lambda: None,
            task_group,
        )
        try:
            yield read_stream, write_stream
        finally:
            task_group.cancel_scope.cancel()
    await resync_tracer()


@contextmanager
def _suppress_account_scope_sdk_logs():
    previous_disable = logging.root.manager.disable
    saved: list[tuple[logging.Logger, bool, int]] = []
    for name, candidate in tuple(logging.Logger.manager.loggerDict.items()):
        if isinstance(candidate, logging.Logger) and (
            name == "mcp"
            or name.startswith("mcp.")
            or name == "httpx2"
            or name.startswith("httpx2.")
            or name == "httpcore2"
            or name.startswith("httpcore2.")
        ):
            saved.append((candidate, candidate.disabled, candidate.level))
            candidate.disabled = True
    try:
        # The private worker is single purpose. A global threshold also covers
        # child loggers created lazily after this context starts.
        logging.disable(logging.CRITICAL)
        yield
    finally:
        logging.disable(previous_disable)
        for logger, disabled, level in saved:
            logger.disabled = disabled
            logger.setLevel(level)


async def _read_bounded_response(response: object, maximum_bytes: int) -> bytes:
    """Consume decoded HTTP bytes under a strict cap before the SDK sees them."""
    try:
        headers = response.headers
        length = _header(headers, "content-length")
        if length is not None:
            if (
                not length.isascii()
                or not length.isdecimal()
                or int(length) > maximum_bytes
            ):
                raise AccountScopeTransportRejected("ACCOUNT_SCOPE_RESPONSE_TOO_LARGE")
        iterator_factory = getattr(response, "aiter_bytes", None)
        if not callable(iterator_factory):
            raise AccountScopeTransportRejected("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
        chunks: list[bytes] = []
        total = 0
        async for chunk in iterator_factory():
            if type(chunk) is not bytes:
                raise AccountScopeTransportRejected(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
                )
            total += len(chunk)
            if total > maximum_bytes:
                closer = getattr(response, "aclose", None)
                if callable(closer):
                    try:
                        await closer()
                    except Exception:
                        pass
                raise AccountScopeTransportRejected("ACCOUNT_SCOPE_RESPONSE_TOO_LARGE")
            chunks.append(chunk)
        raw = b"".join(chunks)
        # httpx2's Response.aread() returns `_content` after the stream has
        # been consumed. Set the same cache so the SDK parses these exact bytes.
        response._content = raw
        response._stream_consumed = True
        return raw
    except AccountScopeTransportRejected:
        raise
    except Exception:
        raise AccountScopeTransportRejected(
            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
        ) from None


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _header(headers: object, name: str) -> str | None:
    if not hasattr(headers, "items"):
        return None
    matches = [
        value
        for key, value in headers.items()
        if type(key) is str and key.casefold() == name
    ]
    if len(matches) != 1 or type(matches[0]) is not str:
        return None
    return matches[0]


def _reject_json_constant(value: str) -> object:
    del value
    raise ValueError("non-finite JSON number rejected")


def _valid_session_id(value: str) -> bool:
    return (
        bool(value)
        and len(value.encode("utf-8")) <= 512
        and not any(
            ord(character) < 0x21 or ord(character) == 0x7F for character in value
        )
    )


async def _close_response(response: object) -> None:
    closer = getattr(response, "aclose", None)
    if callable(closer):
        try:
            await closer()
        except Exception:
            return
