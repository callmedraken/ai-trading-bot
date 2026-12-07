"""One-session wire guard for the private PM metadata worker.

Only the pinned MCP origin and path are admitted.  One initial SSE GET may
support the SDK session; all other dispatches must be the initialize handshake
or caller-reserved, bounded ``tools/list`` requests.  OAuth/setup destinations
are not needed by this already-configured metadata observer and remain closed.
"""

from __future__ import annotations

import asyncio
import codecs
import ipaddress
import json
import logging
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from urllib.parse import urlsplit

from trading_bot.portfolio_manager.qualification_attempt import (
    PMAccountScopeTransportDiagnostics,
)
from trading_bot.robinhood_mcp.sdk_transport import ROBINHOOD_TRADING_MCP_URL
from trading_bot.robinhood_mcp.windows_oauth import WindowsOAuthStorageError

METADATA_LIST_ATTEMPTS: Final = 20
METADATA_REQUEST_SECONDS: Final = 10.0
_MAX_CURSOR_BYTES: Final = 2048
ACCOUNT_SCOPE_WIRE_POLICY_VERSION: Final = "account-scope-streamable-http/v2"
ACCOUNT_SCOPE_READ_TOOL_CALLS: Final = 58
ACCOUNT_SCOPE_MAX_QUOTE_CALLS: Final = 50
ACCOUNT_SCOPE_MAX_QUOTE_SYMBOLS: Final = 20
ACCOUNT_SCOPE_MAX_RESPONSE_BYTES: Final = 2_097_152
ACCOUNT_SCOPE_MAX_REQUEST_BYTES: Final = 16_384
ACCOUNT_SCOPE_MAX_SSE_EVENTS: Final = 64
ACCOUNT_SCOPE_MAX_SSE_LINES: Final = 4_096
ACCOUNT_SCOPE_MAX_SSE_MESSAGES: Final = 1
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
    """One-session account-scope Streamable HTTP wire guard with raw response checks.

    Supports both ``application/json`` and bounded POST ``text/event-stream``
    responses per MCP 2025-03-26 Streamable HTTP while prohibiting standalone
    GET streams, Last-Event-ID resumption, reconnects, retries, and redirects.
    Every response is validated against the original wire JSON-RPC ID before
    SDK consumption so SDK ID normalization cannot mask correlation mismatches.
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
        "_diag_phase",
        "_diag_session_response_validated",
        "_diag_http_status_class",
        "_diag_media_type_class",
        "_diag_content_encoding_class",
        "_diag_validation_stage",
        "_diag_rejection_detail",
        "_diag_observed_response_bytes",
        "_diag_observed_sse_events",
        "_diag_observed_sse_messages",
        "_diag_json_responses_validated",
        "_diag_sse_responses_validated",
        "_diag_counts_saturated",
        "_diag_frozen",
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
        self._diag_phase = "NONE"
        self._diag_session_response_validated = False
        self._diag_http_status_class = "NONE"
        self._diag_media_type_class = "NONE"
        self._diag_content_encoding_class = "NONE"
        self._diag_validation_stage = "NONE"
        self._diag_rejection_detail = "NONE"
        self._diag_observed_response_bytes = 0
        self._diag_observed_sse_events = 0
        self._diag_observed_sse_messages = 0
        self._diag_json_responses_validated = 0
        self._diag_sse_responses_validated = 0
        self._diag_counts_saturated = False
        self._diag_frozen = False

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

    @property
    def transport_diagnostics(self) -> PMAccountScopeTransportDiagnostics:
        return PMAccountScopeTransportDiagnostics(
            phase=self._diag_phase,
            session_response_validated=self._diag_session_response_validated,
            http_status_class=self._diag_http_status_class,
            media_type_class=self._diag_media_type_class,
            content_encoding_class=self._diag_content_encoding_class,
            validation_stage=self._diag_validation_stage,
            rejection_detail=self._diag_rejection_detail,
            count_basis=(
                "LOWER_BOUND_SATURATED_LOCAL_OBSERVED"
                if self._diag_counts_saturated
                else "EXACT_LOCAL_OBSERVED"
            ),
            observed_response_bytes=min(
                self._diag_observed_response_bytes,
                ACCOUNT_SCOPE_MAX_RESPONSE_BYTES + 1,
            ),
            observed_sse_events=min(
                self._diag_observed_sse_events,
                ACCOUNT_SCOPE_MAX_SSE_EVENTS + 1,
            ),
            observed_sse_messages=min(
                self._diag_observed_sse_messages,
                ACCOUNT_SCOPE_MAX_SSE_MESSAGES + 1,
            ),
            json_responses_validated=self._diag_json_responses_validated,
            sse_responses_validated=self._diag_sse_responses_validated,
        )

    def begin_session(self) -> None:
        if self._session_started or self._session_closed or self._failed:
            self._reject()
        self._session_started = True

    def close_session(self) -> None:
        self._session_closed = True

    def fail(
        self,
        reason: str = "ACCOUNT_SCOPE_SESSION_FAILED",
        *,
        stage: str | None = None,
        detail: str | None = None,
    ) -> None:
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
        if not self._diag_frozen:
            if stage is not None:
                self._diag_validation_stage = stage
            elif self._diag_validation_stage in {"NONE", "COMPLETE"}:
                self._diag_validation_stage = "PRE_REQUEST"
            if detail is not None:
                self._diag_rejection_detail = detail
            elif self._diag_rejection_detail == "NONE":
                self._diag_rejection_detail = _default_rejection_detail(
                    self._failure_reason
                )
            self._diag_frozen = True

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

    async def validate_http_response(self, response: object) -> object:
        pending = self._pending
        if pending is None or self._failed:
            self._reject()
        self._begin_response_diagnostics(pending)
        try:
            status = response.status_code
            headers = response.headers
        except Exception:
            self._fail_with(
                "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                stage="RESPONSE_STATUS",
                detail="UNEXPECTED_HTTP_STATUS",
            )
        self._diag_http_status_class = _classify_http_status(status)
        if status in {401, 403}:
            self._fail_with(
                "ACCOUNT_SCOPE_HTTP_AUTHORIZATION_REJECTED",
                stage="RESPONSE_STATUS",
                detail="HTTP_AUTHORIZATION_REJECTED",
            )
        content_encoding = _header(headers, "content-encoding")
        self._diag_content_encoding_class = _classify_content_encoding(content_encoding)
        if pending.method == "notifications/initialized":
            if status not in {202, 204}:
                self._fail_with(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="RESPONSE_STATUS",
                    detail="UNEXPECTED_HTTP_STATUS",
                )
            if self._diag_content_encoding_class != "IDENTITY":
                self._fail_with(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="RESPONSE_HEADERS",
                    detail="UNSUPPORTED_CONTENT_ENCODING",
                )
            session_id = _header(headers, "mcp-session-id")
            if session_id is not None and session_id != self._server_session_id:
                self._fail_with(
                    "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                    stage="SESSION_HEADER",
                    detail="SESSION_ID_MISMATCH",
                )
            if not self._check_content_length_header(headers, maximum_bytes=0):
                await _close_response(response)
                self._fail_with(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="RESPONSE_HEADERS",
                    detail=self._diag_rejection_detail,
                )
            raw = await self._read_bounded_bytes(response, 0, notification_ack=True)
            if raw:
                self._fail_with(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="RESPONSE_BODY_READ",
                    detail="NOTIFICATION_NONEMPTY_BODY",
                )
            self._diag_validation_stage = "COMPLETE"
            self._pending = None
            return response
        if status != 200:
            self._fail_with(
                "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                stage="RESPONSE_STATUS",
                detail="UNEXPECTED_HTTP_STATUS",
            )
        content_type = _header(headers, "content-type")
        media_class = _classify_media_type(content_type)
        self._diag_media_type_class = media_class
        if media_class == "MISSING":
            self._fail_with(
                "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                stage="RESPONSE_HEADERS",
                detail="MISSING_CONTENT_TYPE",
            )
        if media_class not in {"JSON", "SSE"}:
            self._fail_with(
                "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                stage="RESPONSE_HEADERS",
                detail="UNSUPPORTED_MEDIA_TYPE",
            )
        if self._diag_content_encoding_class != "IDENTITY":
            self._fail_with(
                "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                stage="RESPONSE_HEADERS",
                detail="UNSUPPORTED_CONTENT_ENCODING",
            )
        if not self._check_content_length_header(
            headers, maximum_bytes=ACCOUNT_SCOPE_MAX_RESPONSE_BYTES
        ):
            await _close_response(response)
            reason = (
                "ACCOUNT_SCOPE_RESPONSE_TOO_LARGE"
                if self._diag_rejection_detail == "DECLARED_CONTENT_LENGTH_EXCEEDED"
                else "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
            )
            self._fail_with(
                reason,
                stage="RESPONSE_HEADERS",
                detail=self._diag_rejection_detail,
            )
        if media_class == "JSON":
            raw = await self._read_bounded_bytes(
                response, ACCOUNT_SCOPE_MAX_RESPONSE_BYTES
            )
            self._validate_jsonrpc_response_payload(raw, pending, headers)
            self._diag_json_responses_validated += 1
            self._diag_validation_stage = "COMPLETE"
            return response
        payload_bytes = await self._read_bounded_sse_response(
            response, pending, headers
        )
        self._diag_sse_responses_validated += 1
        self._diag_validation_stage = "COMPLETE"
        return _normalize_sse_response(response, payload_bytes)

    def _begin_request_diagnostics(self, phase: str) -> None:
        if self._diag_frozen:
            return
        self._diag_phase = phase
        self._diag_http_status_class = "NONE"
        self._diag_media_type_class = "NONE"
        self._diag_content_encoding_class = "NONE"
        self._diag_validation_stage = "HTTP_TRANSPORT"
        self._diag_rejection_detail = "NONE"
        self._diag_observed_response_bytes = 0
        self._diag_observed_sse_events = 0
        self._diag_observed_sse_messages = 0
        self._diag_counts_saturated = False

    def _begin_response_diagnostics(self, pending: _AccountScopePendingRequest) -> None:
        if self._diag_frozen:
            return
        self._diag_phase = _diagnostic_phase(pending.method, pending.tool_name)
        self._diag_http_status_class = "NONE"
        self._diag_media_type_class = "NONE"
        self._diag_content_encoding_class = "NONE"
        self._diag_validation_stage = "RESPONSE_STATUS"
        self._diag_rejection_detail = "NONE"
        self._diag_observed_response_bytes = 0
        self._diag_observed_sse_events = 0
        self._diag_observed_sse_messages = 0
        self._diag_counts_saturated = False

    def _check_content_length_header(
        self, headers: object, *, maximum_bytes: int
    ) -> bool:
        values = _header_values(headers, "content-length")
        if not values:
            return True
        if len(values) != 1:
            self._diag_rejection_detail = "CONTENT_LENGTH_INVALID"
            return False
        raw_length = values[0]
        if not raw_length or not raw_length.isascii() or not raw_length.isdecimal():
            self._diag_rejection_detail = "CONTENT_LENGTH_INVALID"
            return False
        if int(raw_length) > maximum_bytes:
            self._diag_rejection_detail = (
                "NOTIFICATION_NONEMPTY_BODY"
                if maximum_bytes == 0
                else "DECLARED_CONTENT_LENGTH_EXCEEDED"
            )
            return False
        return True

    async def _read_bounded_bytes(
        self,
        response: object,
        maximum_bytes: int,
        *,
        notification_ack: bool = False,
    ) -> bytes:
        self._diag_validation_stage = "RESPONSE_BODY_READ"
        timeout_seconds = self.request_timeout_seconds()
        try:
            async with asyncio.timeout(timeout_seconds):
                raw = await _read_bounded_response(
                    response,
                    maximum_bytes,
                    remaining_check=self._remaining_seconds,
                    on_bytes=self._record_observed_bytes,
                    check_content_length=False,
                )
        except TimeoutError:
            await _close_response(response)
            self._fail_with(
                "ACCOUNT_SCOPE_SESSION_FAILED",
                stage="RESPONSE_BODY_READ",
                detail="RESPONSE_TIMEOUT",
            )
        except AccountScopeTransportRejected as exc:
            if notification_ack and exc.reason == "ACCOUNT_SCOPE_RESPONSE_TOO_LARGE":
                self._fail_with(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="RESPONSE_BODY_READ",
                    detail="NOTIFICATION_NONEMPTY_BODY",
                )
            detail = (
                "RESPONSE_BYTES_EXCEEDED"
                if exc.reason == "ACCOUNT_SCOPE_RESPONSE_TOO_LARGE"
                else "RESPONSE_STREAM_ERROR"
            )
            self._fail_with(
                exc.reason,
                stage="RESPONSE_BODY_READ",
                detail=detail,
            )
        return raw

    def _record_observed_bytes(self, total: int) -> None:
        if not self._diag_frozen:
            if total > ACCOUNT_SCOPE_MAX_RESPONSE_BYTES:
                self._diag_counts_saturated = True
                self._diag_observed_response_bytes = (
                    ACCOUNT_SCOPE_MAX_RESPONSE_BYTES + 1
                )
            else:
                self._diag_observed_response_bytes = total

    async def _read_bounded_sse_response(
        self,
        response: object,
        pending: _AccountScopePendingRequest,
        headers: object,
    ) -> bytes:
        """Stream, frame, and validate a single bounded POST SSE response.

        Closes the underlying POST response stream immediately after the single
        correlated JSON-RPC response event is validated rather than waiting for
        EOF. Rejects unsupported event types, unknown fields, server requests,
        unrelated notifications, duplicate/conflicting events in the same chunk,
        truncation, and any byte/line/event/deadline overrun.
        """
        self._diag_validation_stage = "RESPONSE_BODY_READ"
        iterator_factory = getattr(response, "aiter_bytes", None)
        if not callable(iterator_factory):
            await _close_response(response)
            self._fail_with(
                "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                stage="RESPONSE_BODY_READ",
                detail="RESPONSE_STREAM_ERROR",
            )

        timeout_seconds = self.request_timeout_seconds()
        decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
        first_text = True
        pending_cr = False
        line_parts: list[str] = []
        bytes_read = 0
        lines_seen = 0
        events_seen = 0
        messages_seen = 0
        has_event_fields = False
        event_type: str | None = None
        data_lines: list[str] = []
        validated_payload: bytes | None = None

        def _dispatch_event() -> None:
            nonlocal events_seen, messages_seen, has_event_fields, event_type
            nonlocal data_lines, validated_payload
            if not has_event_fields:
                return
            has_event_fields = False
            dispatched_type = event_type
            dispatched_data = data_lines
            event_type = None
            data_lines = []
            events_seen += 1
            if not self._diag_frozen:
                if events_seen > ACCOUNT_SCOPE_MAX_SSE_EVENTS:
                    self._diag_counts_saturated = True
                    self._diag_observed_sse_events = ACCOUNT_SCOPE_MAX_SSE_EVENTS + 1
                else:
                    self._diag_observed_sse_events = events_seen
            if events_seen > ACCOUNT_SCOPE_MAX_SSE_EVENTS:
                self._fail_with(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="SSE_FRAMING",
                    detail="SSE_EVENT_LIMIT_EXCEEDED",
                )
            effective_type = (
                "message" if dispatched_type in (None, "") else dispatched_type
            )
            if effective_type != "message":
                self._fail_with(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="SSE_FRAMING",
                    detail="SSE_UNSUPPORTED_EVENT_TYPE",
                )
            if not dispatched_data:
                return
            data_str = "\n".join(dispatched_data)
            if not data_str:
                return
            messages_seen += 1
            if not self._diag_frozen:
                if messages_seen > ACCOUNT_SCOPE_MAX_SSE_MESSAGES:
                    self._diag_counts_saturated = True
                    self._diag_observed_sse_messages = (
                        ACCOUNT_SCOPE_MAX_SSE_MESSAGES + 1
                    )
                else:
                    self._diag_observed_sse_messages = messages_seen
            if messages_seen > ACCOUNT_SCOPE_MAX_SSE_MESSAGES:
                self._fail_with(
                    "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                    stage="JSONRPC_CORRELATION",
                    detail="JSONRPC_DUPLICATE_OR_CONFLICTING_RESPONSE",
                )
            payload_bytes = data_str.encode("utf-8")
            self._validate_jsonrpc_response_payload(payload_bytes, pending, headers)
            validated_payload = payload_bytes

        def _process_line(line: str) -> None:
            nonlocal lines_seen, has_event_fields, event_type
            lines_seen += 1
            if lines_seen > ACCOUNT_SCOPE_MAX_SSE_LINES:
                self._fail_with(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="SSE_FRAMING",
                    detail="SSE_LINE_LIMIT_EXCEEDED",
                )
            if line == "":
                _dispatch_event()
                return
            if line.startswith(":"):
                return
            has_event_fields = True
            if ":" in line:
                field_name, field_value = line.split(":", 1)
                if field_value.startswith(" "):
                    field_value = field_value[1:]
            else:
                field_name, field_value = line, ""
            if field_name == "event":
                event_type = field_value
            elif field_name == "data":
                data_lines.append(field_value)
            elif field_name == "id":
                if "\x00" in field_value:
                    self._fail_with(
                        "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                        stage="SSE_FRAMING",
                        detail="SSE_UNSUPPORTED_FIELD",
                    )
            elif field_name == "retry":
                if (
                    not field_value
                    or not field_value.isascii()
                    or not field_value.isdecimal()
                ):
                    self._fail_with(
                        "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                        stage="SSE_FRAMING",
                        detail="SSE_UNSUPPORTED_FIELD",
                    )
            else:
                self._fail_with(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="SSE_FRAMING",
                    detail="SSE_UNSUPPORTED_FIELD",
                )

        try:
            async with asyncio.timeout(timeout_seconds):
                async for chunk in iterator_factory():
                    self._remaining_seconds()
                    if type(chunk) is not bytes:
                        self._fail_with(
                            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                            stage="RESPONSE_BODY_READ",
                            detail="RESPONSE_STREAM_ERROR",
                        )
                    if not chunk:
                        continue
                    bytes_read += len(chunk)
                    self._record_observed_bytes(bytes_read)
                    if bytes_read > ACCOUNT_SCOPE_MAX_RESPONSE_BYTES:
                        self._fail_with(
                            "ACCOUNT_SCOPE_RESPONSE_TOO_LARGE",
                            stage="RESPONSE_BODY_READ",
                            detail="RESPONSE_BYTES_EXCEEDED",
                        )
                    self._diag_validation_stage = "SSE_DECODE"
                    try:
                        text = decoder.decode(chunk, final=False)
                    except UnicodeDecodeError:
                        self._fail_with(
                            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                            stage="SSE_DECODE",
                            detail="SSE_INVALID_UTF8",
                        )
                    if first_text and text:
                        first_text = False
                        if text.startswith("\ufeff"):
                            text = text[1:]
                    if not text:
                        continue
                    self._diag_validation_stage = "SSE_FRAMING"
                    index = 0
                    length = len(text)
                    while index < length:
                        if pending_cr:
                            pending_cr = False
                            if text[index] == "\n":
                                index += 1
                                continue
                        nl = text.find("\n", index)
                        cr = text.find("\r", index)
                        if nl == -1 and cr == -1:
                            line_parts.append(text[index:])
                            break
                        if nl != -1 and (cr == -1 or nl < cr):
                            line_parts.append(text[index:nl])
                            _process_line("".join(line_parts))
                            line_parts.clear()
                            index = nl + 1
                        else:
                            line_parts.append(text[index:cr])
                            _process_line("".join(line_parts))
                            line_parts.clear()
                            if cr + 1 < length and text[cr + 1] == "\n":
                                index = cr + 2
                            else:
                                pending_cr = True
                                index = cr + 1
                    if validated_payload is not None:
                        break
        except TimeoutError:
            self._fail_with(
                "ACCOUNT_SCOPE_SESSION_FAILED",
                stage="RESPONSE_BODY_READ",
                detail="RESPONSE_TIMEOUT",
            )
        except AccountScopeTransportRejected:
            raise
        except Exception:
            self._fail_with(
                "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                stage="RESPONSE_BODY_READ",
                detail="RESPONSE_STREAM_ERROR",
            )
        finally:
            await _close_response(response)

        if validated_payload is None:
            try:
                decoder.decode(b"", final=True)
            except UnicodeDecodeError:
                self._fail_with(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="SSE_DECODE",
                    detail="SSE_INVALID_UTF8",
                )
            self._fail_with(
                "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                stage="SSE_FRAMING",
                detail="SSE_TRUNCATED_OR_NO_RESPONSE",
            )
        return validated_payload

    def _validate_jsonrpc_response_payload(
        self,
        raw: bytes,
        pending: _AccountScopePendingRequest,
        headers: object,
    ) -> None:
        """Shared raw JSON-RPC validation for both JSON and POST SSE responses."""
        self._diag_validation_stage = "JSON_PARSE"
        try:
            message = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_json_constant,
            )
        except (UnicodeDecodeError, ValueError, TypeError):
            self._fail_with(
                "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                stage="JSON_PARSE",
                detail="JSON_PARSE_ERROR",
            )
        self._diag_validation_stage = "JSONRPC_CORRELATION"
        if type(message) is not dict:
            self._fail_with(
                "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                stage="JSONRPC_CORRELATION",
                detail="JSONRPC_MALFORMED_ENVELOPE",
            )
        if "method" in message:
            detail = (
                "JSONRPC_UNSUPPORTED_SERVER_REQUEST"
                if "id" in message
                else "JSONRPC_UNSUPPORTED_NOTIFICATION"
            )
            self._fail_with(
                "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                stage="JSONRPC_CORRELATION",
                detail=detail,
            )
        if (
            set(message)
            not in (
                {"jsonrpc", "id", "result"},
                {"jsonrpc", "id", "error"},
            )
            or message.get("jsonrpc") != "2.0"
            or ("result" in message and type(message["result"]) is not dict)
        ):
            self._fail_with(
                "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                stage="JSONRPC_CORRELATION",
                detail="JSONRPC_MALFORMED_ENVELOPE",
            )
        try:
            actual_id = _account_scope_request_id(message.get("id"))
        except AccountScopeTransportRejected:
            self._fail_with(
                "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                stage="JSONRPC_CORRELATION",
                detail="JSONRPC_ID_MISMATCH",
            )
        if actual_id != pending.request_id:
            self._fail_with(
                "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                stage="JSONRPC_CORRELATION",
                detail="JSONRPC_ID_MISMATCH",
            )
        if pending.method == "tools/call":
            self._response_count += 1
            if pending.tool_name in self._tool_response_counts:
                self._tool_response_counts[pending.tool_name] += 1
        if "error" in message:
            self._fail_with(
                "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                stage="PAYLOAD_VALIDATION",
                detail="JSONRPC_ERROR_RESPONSE",
            )
        self._diag_validation_stage = "SESSION_HEADER"
        session_id = _header(headers, "mcp-session-id")
        if pending.method == "initialize":
            if session_id is not None and not _valid_session_id(session_id):
                self._fail_with(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="SESSION_HEADER",
                    detail="SESSION_ID_INVALID",
                )
            self._server_session_id = session_id
            self._diag_session_response_validated = True
        elif session_id is not None and session_id != self._server_session_id:
            self._fail_with(
                "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                stage="SESSION_HEADER",
                detail="SESSION_ID_MISMATCH",
            )
        self._diag_validation_stage = "PAYLOAD_VALIDATION"
        if pending.method == "tools/list":
            result = message["result"]
            if "nextCursor" in result and "next_cursor" in result:
                self._fail_with(
                    "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                    stage="PAYLOAD_VALIDATION",
                    detail="TOOLS_LIST_CURSOR_INVALID",
                )
            next_cursor = result.get("nextCursor", result.get("next_cursor"))
            try:
                self._validate_cursor(next_cursor)
            except AccountScopeTransportRejected:
                self._fail_with(
                    "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                    stage="PAYLOAD_VALIDATION",
                    detail="TOOLS_LIST_CURSOR_INVALID",
                )
            if next_cursor is not None and next_cursor in self._list_cursors_seen:
                self._fail_with(
                    "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
                    stage="PAYLOAD_VALIDATION",
                    detail="TOOLS_LIST_CURSOR_INVALID",
                )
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
                self._fail_with(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="PAYLOAD_VALIDATION",
                    detail="TOOL_RESULT_INVALID",
                )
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
        if _has_header(headers, "last-event-id"):
            self._fail_with(
                "ACCOUNT_SCOPE_WIRE_POLICY_REJECTED",
                stage="REQUEST_POLICY",
                detail="WIRE_POLICY_REJECTED",
            )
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
            self._begin_request_diagnostics("INITIALIZE")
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
            self._begin_request_diagnostics("INITIALIZED_NOTIFICATION")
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
            self._begin_request_diagnostics("TOOLS_LIST")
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
        self._begin_request_diagnostics(_diagnostic_phase("tools/call", tool_name))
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
            self._fail_with(
                "ACCOUNT_SCOPE_SESSION_FAILED",
                stage=(
                    self._diag_validation_stage
                    if self._diag_validation_stage not in {"NONE", "COMPLETE"}
                    else "PRE_REQUEST"
                ),
                detail="DEADLINE_EXCEEDED",
            )
        return (self._deadline_ns - now) / 1_000_000_000

    @staticmethod
    def _validate_cursor(cursor: str | None) -> None:
        if cursor is not None and (
            type(cursor) is not str or not cursor or len(cursor.encode("utf-8")) > 4096
        ):
            raise AccountScopeTransportRejected("ACCOUNT_SCOPE_WIRE_POLICY_REJECTED")

    def _fail_with(
        self,
        reason: str,
        *,
        stage: str | None = None,
        detail: str | None = None,
    ) -> None:
        self.fail(reason, stage=stage, detail=detail)
        raise AccountScopeTransportRejected(reason)

    def _reject(self) -> None:
        self._fail_with(
            "ACCOUNT_SCOPE_WIRE_POLICY_REJECTED",
            stage="REQUEST_POLICY",
            detail="WIRE_POLICY_REJECTED",
        )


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
    """Open one Streamable HTTP MCP session for the separate account-scope profile.

    Accepts ``application/json`` and bounded POST ``text/event-stream`` responses.
    HTTP status, decoded byte/event/line/message bounds, framing, JSON shape,
    and original wire JSON-RPC ID correlation are checked before SDK consumption.
    Standalone GET streams, Last-Event-ID resumption, reconnects, retries, and
    redirect-based endpoint expansion remain prohibited.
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
        guard.fail(
            "ACCOUNT_SCOPE_SESSION_FAILED",
            stage="PRE_REQUEST",
            detail="SESSION_FAILED",
        )
        guard.close_session()
        raise AccountScopeTransportRejected("ACCOUNT_SCOPE_SESSION_FAILED") from None

    class _AccountScopeAsyncClient(httpx2.AsyncClient):
        async def send(self, request, **kwargs):
            response = None
            try:
                kwargs["stream"] = True
                response = await super().send(request, **kwargs)
            except MetadataCredentialRejected:
                guard.fail(
                    "ACCOUNT_SCOPE_CREDENTIAL_REJECTED",
                    stage="PRE_REQUEST",
                    detail="CREDENTIAL_REJECTED",
                )
                raise AccountScopeTransportRejected(
                    "ACCOUNT_SCOPE_CREDENTIAL_REJECTED"
                ) from None
            except MetadataHttpAuthorizationRejected:
                guard.fail(
                    "ACCOUNT_SCOPE_HTTP_AUTHORIZATION_REJECTED",
                    stage="RESPONSE_STATUS",
                    detail="HTTP_AUTHORIZATION_REJECTED",
                )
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
                guard.fail(
                    "ACCOUNT_SCOPE_SESSION_FAILED",
                    stage="HTTP_TRANSPORT",
                    detail="HTTP_TRANSPORT_ERROR",
                )
                raise AccountScopeTransportRejected(
                    "ACCOUNT_SCOPE_SESSION_FAILED"
                ) from None
            except BaseException:
                if response is not None:
                    await _close_response(response)
                guard.fail(
                    "ACCOUNT_SCOPE_SESSION_FAILED",
                    stage="HTTP_TRANSPORT",
                    detail="HTTP_TRANSPORT_ERROR",
                )
                raise
            try:
                validated = await guard.validate_http_response(response)
            except AccountScopeTransportRejected:
                await _close_response(response)
                raise
            except Exception:
                await _close_response(response)
                guard.fail(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="RESPONSE_BODY_READ",
                    detail="RESPONSE_STREAM_ERROR",
                )
                raise AccountScopeTransportRejected(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
                ) from None
            except BaseException:
                await _close_response(response)
                guard.fail(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
                    stage="RESPONSE_BODY_READ",
                    detail="RESPONSE_STREAM_ERROR",
                )
                raise
            return validated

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


async def _read_bounded_response(
    response: object,
    maximum_bytes: int,
    *,
    remaining_check: Callable[[], float] | None = None,
    on_bytes: Callable[[int], None] | None = None,
    check_content_length: bool = True,
) -> bytes:
    """Consume decoded HTTP bytes under a strict cap before the SDK sees them."""
    try:
        if check_content_length:
            headers = response.headers
            length = _header(headers, "content-length")
            if length is not None:
                if (
                    not length.isascii()
                    or not length.isdecimal()
                    or int(length) > maximum_bytes
                ):
                    raise AccountScopeTransportRejected(
                        "ACCOUNT_SCOPE_RESPONSE_TOO_LARGE"
                    )
        iterator_factory = getattr(response, "aiter_bytes", None)
        if not callable(iterator_factory):
            raise AccountScopeTransportRejected("ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED")
        chunks: list[bytes] = []
        total = 0
        async for chunk in iterator_factory():
            if remaining_check is not None:
                remaining_check()
            if type(chunk) is not bytes:
                raise AccountScopeTransportRejected(
                    "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
                )
            total += len(chunk)
            if on_bytes is not None:
                on_bytes(total)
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


def _normalize_sse_response(response: object, payload_bytes: bytes) -> object:
    """Wrap a validated SSE response payload as an in-memory JSON response.

    Preserves the exact original correlated JSON-RPC payload bytes, status code,
    and session header without fabricating or replacing the JSON-RPC ID or
    altering the payload content.
    """
    try:
        import httpx2
    except ImportError:
        httpx2 = None
    if httpx2 is not None and isinstance(response, httpx2.Response):
        filtered_headers = [
            (key, value)
            for key, value in response.headers.multi_items()
            if key.casefold()
            not in {
                "content-type",
                "content-length",
                "content-encoding",
                "transfer-encoding",
            }
        ]
        filtered_headers.append(("content-type", "application/json; charset=utf-8"))
        filtered_headers.append(("content-length", str(len(payload_bytes))))
        return httpx2.Response(
            status_code=response.status_code,
            headers=filtered_headers,
            content=payload_bytes,
            request=getattr(response, "request", None),
        )
    response._content = payload_bytes
    response._stream_consumed = True
    return response


def _diagnostic_phase(method: str, tool_name: str | None) -> str:
    if method == "initialize":
        return "INITIALIZE"
    if method == "notifications/initialized":
        return "INITIALIZED_NOTIFICATION"
    if method == "tools/list":
        return "TOOLS_LIST"
    if method == "tools/call" and tool_name is not None:
        return {
            "get_accounts": "GET_ACCOUNTS",
            "get_portfolio": "GET_PORTFOLIO",
            "get_equity_positions": "GET_EQUITY_POSITIONS",
            "get_equity_orders": "GET_EQUITY_ORDERS",
            "get_equity_quotes": "GET_EQUITY_QUOTES",
        }.get(tool_name, "NONE")
    return "NONE"


def _classify_http_status(status: object) -> str:
    if type(status) is not int:
        return "UNKNOWN"
    exact = {
        200: "HTTP_200",
        202: "HTTP_202",
        204: "HTTP_204",
        400: "HTTP_400",
        401: "HTTP_401",
        403: "HTTP_403",
        404: "HTTP_404",
        405: "HTTP_405",
        406: "HTTP_406",
        415: "HTTP_415",
        429: "HTTP_429",
    }
    if status in exact:
        return exact[status]
    if 200 <= status <= 299:
        return "HTTP_2XX_OTHER"
    if 300 <= status <= 399:
        return "HTTP_3XX"
    if 400 <= status <= 499:
        return "HTTP_4XX_OTHER"
    if 500 <= status <= 599:
        return "HTTP_5XX"
    return "UNKNOWN"


def _classify_media_type(content_type: str | None) -> str:
    if content_type is None:
        return "MISSING"
    media = content_type.split(";", 1)[0].strip().casefold()
    if not media:
        return "MISSING"
    if media == "application/json":
        return "JSON"
    if media == "text/event-stream":
        return "SSE"
    return "UNSUPPORTED"


def _classify_content_encoding(content_encoding: str | None) -> str:
    if content_encoding is None:
        return "IDENTITY"
    normalized = content_encoding.strip().casefold()
    if normalized in {"", "identity"}:
        return "IDENTITY"
    return "COMPRESSED_OR_UNSUPPORTED"


def _default_rejection_detail(reason: str | None) -> str:
    return {
        "ACCOUNT_SCOPE_WIRE_POLICY_REJECTED": "WIRE_POLICY_REJECTED",
        "ACCOUNT_SCOPE_CREDENTIAL_REJECTED": "CREDENTIAL_REJECTED",
        "ACCOUNT_SCOPE_HTTP_AUTHORIZATION_REJECTED": "HTTP_AUTHORIZATION_REJECTED",
        "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED": "RESPONSE_STREAM_ERROR",
        "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED": "JSONRPC_MALFORMED_ENVELOPE",
        "ACCOUNT_SCOPE_RESPONSE_TOO_LARGE": "RESPONSE_BYTES_EXCEEDED",
        "ACCOUNT_SCOPE_SESSION_FAILED": "SESSION_FAILED",
    }.get(reason or "", "SESSION_FAILED")


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _header(headers: object, name: str) -> str | None:
    matches = _header_values(headers, name)
    if len(matches) != 1:
        return None
    return matches[0]


def _header_values(headers: object, name: str) -> list[str]:
    if hasattr(headers, "multi_items"):
        pairs = headers.multi_items()
    elif hasattr(headers, "items"):
        pairs = headers.items()
    else:
        return []
    return [
        value
        for key, value in pairs
        if type(key) is str and key.casefold() == name and type(value) is str
    ]


def _has_header(headers: object, name: str) -> bool:
    if hasattr(headers, "multi_items"):
        return any(
            type(key) is str and key.casefold() == name
            for key, _ in headers.multi_items()
        )
    if hasattr(headers, "items"):
        return any(
            type(key) is str and key.casefold() == name for key, _ in headers.items()
        )
    if isinstance(headers, Mapping):
        return any(type(key) is str and key.casefold() == name for key in headers)
    return False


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
