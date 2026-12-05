"""One-session wire guard for the private PM metadata worker.

Only the pinned MCP origin and path are admitted.  One initial SSE GET may
support the SDK session; all other dispatches must be the initialize handshake
or caller-reserved, bounded ``tools/list`` requests.  OAuth/setup destinations
are not needed by this already-configured metadata observer and remain closed.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

from trading_bot.robinhood_mcp.sdk_transport import ROBINHOOD_TRADING_MCP_URL

METADATA_LIST_ATTEMPTS: Final = 20
METADATA_REQUEST_SECONDS: Final = 10.0
_MAX_CURSOR_BYTES: Final = 2048
_MCP_ENDPOINT = urlsplit(ROBINHOOD_TRADING_MCP_URL)


class MetadataTransportRejected(RuntimeError):
    """A PM metadata MCP request crossed the one-shot wire policy."""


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

    def begin_session(self) -> None:
        if self._session_started or self._session_closed or self._failed:
            self._reject()
        self._session_started = True

    def close_session(self) -> None:
        self._session_closed = True

    def fail(self) -> None:
        self._failed = True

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
            self._failed = True
            self._reject()
        try:
            self._require_mcp_endpoint(url)
        except MetadataTransportRejected:
            self._failed = True
            raise
        try:
            self._accept_mcp_request(method, body, headers)
        except MetadataTransportRejected:
            self._failed = True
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
        """Pure seam used by fake-only tests before dispatch."""
        if not self._session_started or self._session_closed or self._failed:
            self._reject()
        try:
            self._require_mcp_endpoint(url)
        except MetadataTransportRejected:
            self._failed = True
            raise
        try:
            self._accept_mcp_request(method, body, {} if headers is None else headers)
        except MetadataTransportRejected:
            self._failed = True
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
            self._failed = True
            self._reject()
        try:
            self._validate_cursor(cursor)
        except MetadataTransportRejected:
            self._failed = True
            raise
        self._reserved_cursors.add(cursor)
        return self.request_timeout_seconds()

    def _accept_mcp_request(self, method: str, body: bytes, headers: object) -> None:
        if type(method) is not str:
            self._failed = True
            self._reject()
        if method.upper() == "GET":
            if (
                body
                or self._sse_get_count != 0
                or _contains_header(headers, "last-event-id")
            ):
                self._failed = True
                self._reject()
            self._sse_get_count += 1
            self._remaining_seconds()
            return
        if type(method) is not str or method.upper() != "POST":
            self._failed = True
            self._reject()
        if type(body) is not bytes or not body or len(body) > 16_384:
            self._failed = True
            self._reject()
        try:
            message = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
        except (UnicodeDecodeError, ValueError):
            self._failed = True
            self._reject()
        if type(message) is not dict or message.get("jsonrpc") != "2.0":
            self._failed = True
            self._reject()
        name = message.get("method")
        if name == "initialize":
            if set(message) != {"jsonrpc", "method", "id", "params"}:
                self._failed = True
                self._reject()
            params = message.get("params")
            if type(params) is not dict or set(params) - {
                "protocolVersion",
                "capabilities",
                "clientInfo",
            }:
                self._failed = True
                self._reject()
            request_id = _request_id(message.get("id"))
            if self._initialized or self._ready:
                self._failed = True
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
                self._failed = True
                self._reject()
            self._ready = True
            return
        if name != "tools/list" or not self._ready:
            # This rejects tools/call, resume/reconnect methods, and all future
            # SDK methods before the HTTP request is sent.
            self._failed = True
            self._reject()
        request_id = _request_id(message.get("id"))
        if set(message) not in (
            {"jsonrpc", "method", "id"},
            {"jsonrpc", "method", "id", "params"},
        ):
            self._failed = True
            self._reject()
        self._remember_id(request_id)
        params = message.get("params", {})
        if type(params) is not dict or set(params) - {"cursor", "_meta"}:
            self._failed = True
            self._reject()
        cursor = params.get("cursor")
        self._validate_cursor(cursor)
        if (
            self._list_count >= METADATA_LIST_ATTEMPTS
            or cursor not in self._reserved_cursors
            or cursor in self._wire_cursors
        ):
            self._failed = True
            self._reject()
        self._wire_cursors.add(cursor)
        self._list_count += 1
        self._remaining_seconds()

    def _remember_id(self, request_id: tuple[type, object]) -> None:
        if request_id in self._request_ids:
            self._failed = True
            self._reject()
        self._request_ids.add(request_id)

    def _remaining_seconds(self) -> float:
        try:
            now = self._monotonic_ns()
        except Exception:
            self._failed = True
            self._reject()
        if type(now) is not int or now < 0 or now >= self._deadline_ns:
            self._failed = True
            self._reject()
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

    @staticmethod
    def _reject() -> None:
        raise MetadataTransportRejected("PM metadata wire request rejected")


def _request_id(value: object) -> tuple[type, object]:
    if type(value) not in {int, str} or (type(value) is str and not value):
        raise MetadataTransportRejected("MCP request identity rejected")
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


class Stage2TokenOnlyAuth:
    """Token-only, refresh-disabled httpx2 Auth for Stage 2 metadata workers.

    Reads a pre-authorized Bearer token once from an injected TokenStorage.
    Fails closed on missing/malformed tokens or HTTP 401/403 with zero refresh,
    zero OAuth discovery, zero client registration, and zero browser/loopback
    activity.
    """

    def __init__(self, storage: object) -> None:
        if not callable(getattr(storage, "get_tokens", None)):
            raise TypeError("token storage with async get_tokens() required")
        self._storage = storage

    async def async_auth_flow(self, request):
        tokens = await self._storage.get_tokens()
        access_token = (
            getattr(tokens, "access_token", None) if tokens is not None else None
        )
        token_type = getattr(tokens, "token_type", None) if tokens is not None else None
        if (
            type(access_token) is not str
            or not access_token.strip()
            or any(ch in access_token for ch in "\r\n\x00")
            or type(token_type) is not str
            or token_type.lower() != "bearer"
        ):
            raise MetadataTransportRejected(
                "stage 2 pre-authorized bearer token missing or invalid"
            )
        request.headers["Authorization"] = f"Bearer {access_token}"
        response = yield request
        status = getattr(response, "status_code", None)
        if status in {401, 403}:
            raise MetadataTransportRejected(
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
        guard.fail()
        raise RuntimeError("reviewed MCP dependencies are unavailable") from None

    try:
        async with httpx2.AsyncClient(
            auth=oauth_auth,
            event_hooks={"request": [guard.before_http_request]},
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
            async with Client(stream, **client_kwargs) as client:
                yield client
    except BaseException:
        guard.fail()
        raise
    finally:
        guard.close_session()
