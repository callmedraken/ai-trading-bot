from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import subprocess
import sys
import sysconfig
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from trading_bot.portfolio_manager.windows_metadata_transport import (
    ACCOUNT_SCOPE_MAX_QUOTE_SYMBOLS,
    ACCOUNT_SCOPE_MAX_RESPONSE_BYTES,
    ACCOUNT_SCOPE_MAX_SSE_EVENTS,
    ACCOUNT_SCOPE_MAX_SSE_LINES,
    ACCOUNT_SCOPE_WIRE_POLICY_VERSION,
    METADATA_LIST_ATTEMPTS,
    AccountScopeTransportRejected,
    AccountScopeWireGuard,
    LoopbackEndpoint,
    MetadataTransportRejected,
    MetadataWireGuard,
    open_guarded_robinhood_client,
)
from trading_bot.portfolio_manager.windows_metadata_worker_entry import (
    _STAGE2_ALLOWED_THIRD_PARTY,
    install_stage2_import_closure_guard,
)
from trading_bot.robinhood_mcp.sdk_transport import ROBINHOOD_TRADING_MCP_URL


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000

    def __call__(self) -> int:
        return self.now


def _body(method: str, request_id: int | None = None, params=None) -> bytes:
    material = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        material["id"] = request_id
    if params is not None or method == "tools/list":
        material["params"] = {} if params is None else params
    return json.dumps(material, sort_keys=True, separators=(",", ":")).encode()


def _ready_guard() -> tuple[MetadataWireGuard, _Clock]:
    clock = _Clock()
    guard = MetadataWireGuard(
        deadline_monotonic_ns=20_000_000_000,
        monotonic_ns=clock,
    )
    guard.begin_session()
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        _body(
            "initialize",
            1,
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "PM metadata observer", "version": "1"},
            },
        ),
    )
    guard.validate_wire_request(
        "POST", ROBINHOOD_TRADING_MCP_URL, _body("notifications/initialized")
    )
    return guard, clock


def test_loopback_endpoint_requires_exact_parent_resolved_ipv4_uri() -> None:
    endpoint = LoopbackEndpoint.from_redirect_uri(
        "http://127.0.0.1:48765/robinhood/callback"
    )

    assert endpoint.redirect_uri == "http://127.0.0.1:48765/robinhood/callback"
    for rejected in (
        "https://127.0.0.1:48765/robinhood/callback",
        "http://127.0.0.1:48765/robinhood/callback?next=https://evil.invalid",
        "http://localhost:48765/robinhood/callback",
        "http://127.0.0.1:48765/other",
    ):
        with pytest.raises(ValueError):
            LoopbackEndpoint.from_redirect_uri(rejected)


def test_caller_reservation_and_wire_list_dispatch_count_once() -> None:
    guard, _clock = _ready_guard()

    timeout = guard.bounded_list_call(None)
    guard.validate_wire_request(
        "POST", ROBINHOOD_TRADING_MCP_URL, _body("tools/list", 2, {})
    )

    assert 0 < timeout <= 10
    assert guard.tools_list_attempts == 1
    with pytest.raises(MetadataTransportRejected):
        guard.bounded_list_call(None)
    assert guard.tools_list_attempts == 1


def test_list_retry_and_unreserved_wire_dispatch_fail_closed() -> None:
    guard, _clock = _ready_guard()
    guard.bounded_list_call(None)
    guard.validate_wire_request(
        "POST", ROBINHOOD_TRADING_MCP_URL, _body("tools/list", 2, {})
    )
    guard.bounded_list_call("next")

    with pytest.raises(MetadataTransportRejected):
        guard.validate_wire_request(
            "POST", ROBINHOOD_TRADING_MCP_URL, _body("tools/list", 3, {})
        )

    assert guard.tools_list_attempts == 1
    assert guard.failed


def test_alternate_mcp_target_and_tools_call_are_rejected() -> None:
    for url in (
        "https://evil.invalid/mcp/trading",
        "https://agent.robinhood.com/mcp/other",
        "https://agent.robinhood.com/mcp/trading?redirect=https://evil.invalid",
    ):
        guard = MetadataWireGuard(
            deadline_monotonic_ns=20_000_000_000,
            monotonic_ns=_Clock(),
        )
        guard.begin_session()
        with pytest.raises(MetadataTransportRejected):
            guard.validate_wire_request("POST", url, _body("tools/call", 1, {}))
        assert guard.failed

    guard, _clock = _ready_guard()
    with pytest.raises(MetadataTransportRejected):
        guard.validate_wire_request(
            "POST",
            ROBINHOOD_TRADING_MCP_URL,
            _body("tools/call", 2, {"name": "get_equity_quotes"}),
        )
    assert guard.tools_list_attempts == 0
    assert guard.failed


def test_single_sse_get_is_allowed_without_resume_header() -> None:
    guard = MetadataWireGuard(
        deadline_monotonic_ns=20_000_000_000,
        monotonic_ns=_Clock(),
    )
    guard.begin_session()
    guard.validate_wire_request("GET", ROBINHOOD_TRADING_MCP_URL, b"")

    with pytest.raises(MetadataTransportRejected):
        guard.validate_wire_request("GET", ROBINHOOD_TRADING_MCP_URL, b"")
    assert guard.failed

    resumed = MetadataWireGuard(
        deadline_monotonic_ns=20_000_000_000,
        monotonic_ns=_Clock(),
    )
    resumed.begin_session()
    with pytest.raises(MetadataTransportRejected):
        resumed.validate_wire_request(
            "GET",
            ROBINHOOD_TRADING_MCP_URL,
            b"",
            headers={"Last-Event-ID": "cursor"},
        )


@pytest.mark.parametrize("metadata", [{"unexpected": True}, None, [], ""])
def test_initialize_rejects_any_nonempty_or_nonobject_sdk_metadata(metadata) -> None:
    guard = MetadataWireGuard(
        deadline_monotonic_ns=20_000_000_000, monotonic_ns=_Clock()
    )
    guard.begin_session()

    with pytest.raises(MetadataTransportRejected):
        guard.validate_wire_request(
            "POST",
            ROBINHOOD_TRADING_MCP_URL,
            _body("initialize", 1, {"_meta": metadata}),
        )
    assert guard.failure_reason == "METADATA_WIRE_POLICY_REJECTED"


@pytest.mark.parametrize(
    ("http_method", "url", "rpc_method"),
    [
        ("POST", "https://other.invalid/mcp/trading", "initialize"),
        ("POST", "https://agent.robinhood.com/mcp/other", "initialize"),
        ("DELETE", ROBINHOOD_TRADING_MCP_URL, "initialize"),
        ("POST", ROBINHOOD_TRADING_MCP_URL, "server/discover"),
        ("POST", ROBINHOOD_TRADING_MCP_URL, "notifications/cancelled"),
    ],
)
def test_alternate_request_is_rejected_before_any_initialize(
    http_method: str, url: str, rpc_method: str
) -> None:
    guard = MetadataWireGuard(
        deadline_monotonic_ns=20_000_000_000, monotonic_ns=_Clock()
    )
    guard.begin_session()
    with pytest.raises(MetadataTransportRejected):
        guard.validate_wire_request(http_method, url, _body(rpc_method, 1, {}))
    assert guard.failure_reason == "METADATA_WIRE_POLICY_REJECTED"


def test_wire_policy_rejects_a_page_beyond_the_ceiling() -> None:
    guard, _clock = _ready_guard()
    for index in range(METADATA_LIST_ATTEMPTS):
        cursor = f"page-{index}" if index else None
        guard.bounded_list_call(cursor)
        guard.validate_wire_request(
            "POST",
            ROBINHOOD_TRADING_MCP_URL,
            _body("tools/list", index + 2, {"cursor": cursor}),
        )
    with pytest.raises(MetadataTransportRejected):
        guard.bounded_list_call("one-too-many")
    assert guard.tools_list_attempts == METADATA_LIST_ATTEMPTS


@pytest.mark.parametrize("dependency", ["httpx2", "mcp"])
def test_missing_sdk_dependency_is_classified_without_opening_session(
    dependency: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, dependency, None)
    guard = MetadataWireGuard(
        deadline_monotonic_ns=20_000_000_000, monotonic_ns=_Clock()
    )

    async def exercise() -> None:
        with pytest.raises(RuntimeError, match="dependencies are unavailable"):
            async with open_guarded_robinhood_client(object(), guard):
                pytest.fail("a session opened without its SDK")

    asyncio.run(exercise())
    assert guard.failure_reason == "METADATA_DEPENDENCY_IMPORT_FAILED"
    assert guard._session_closed
    assert guard.tools_list_attempts == 0


def test_allowed_dependency_name_cannot_load_from_an_untrusted_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trusted = tmp_path / "site-packages"
    trusted.mkdir()
    untrusted = tmp_path / "outside"
    untrusted.mkdir()
    (untrusted / "httpx2.py").write_text("raise AssertionError\n", encoding="utf-8")
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    finder = install_stage2_import_closure_guard((str(trusted),))

    with pytest.raises(ImportError, match="outside trusted Stage 2 roots"):
        finder.find_spec("httpx2", [str(untrusted)])
    assert "httpx2" not in finder.verified_origins


def test_sdk_session_disables_terminal_delete_and_installs_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: dict[str, object] = {}

    class _AsyncClient:
        def __init__(self, **kwargs) -> None:
            observed["client_kwargs"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

    class _McpClient:
        def __init__(self, stream) -> None:
            observed["stream"] = stream

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

    def _streamable(url, **kwargs):
        observed["url"] = url
        observed["stream_kwargs"] = kwargs
        return object()

    httpx_module = types.ModuleType("httpx2")
    httpx_module.AsyncClient = _AsyncClient
    mcp_module = types.ModuleType("mcp")
    mcp_module.Client = _McpClient
    client_module = types.ModuleType("mcp.client")
    stream_module = types.ModuleType("mcp.client.streamable_http")
    stream_module.streamable_http_client = _streamable
    monkeypatch.setitem(sys.modules, "httpx2", httpx_module)
    monkeypatch.setitem(sys.modules, "mcp", mcp_module)
    monkeypatch.setitem(sys.modules, "mcp.client", client_module)
    monkeypatch.setitem(sys.modules, "mcp.client.streamable_http", stream_module)
    guard = MetadataWireGuard(
        deadline_monotonic_ns=20_000_000_000,
        monotonic_ns=_Clock(),
    )

    async def exercise() -> None:
        async with open_guarded_robinhood_client(object(), guard):
            pass

    asyncio.run(exercise())

    assert observed["url"] == ROBINHOOD_TRADING_MCP_URL
    assert observed["stream_kwargs"]["terminate_on_close"] is False
    assert observed["client_kwargs"]["event_hooks"]["request"] == [
        guard.before_http_request
    ]
    assert guard._session_closed


class _JsonResponse:
    def __init__(self, payload: dict[str, object] | None, *, session_id=None) -> None:
        self.status_code = 202 if payload is None else 200
        self.headers = (
            {}
            if payload is None
            else {
                "Content-Type": "application/json",
                "Content-Length": str(
                    len(json.dumps(payload, separators=(",", ":")).encode())
                ),
            }
        )
        if session_id is not None:
            self.headers["Mcp-Session-Id"] = session_id
        self._body = (
            b""
            if payload is None
            else json.dumps(payload, separators=(",", ":")).encode()
        )
        self.closed = False

    async def aiter_bytes(self):
        if self._body:
            yield self._body

    async def aclose(self):
        self.closed = True


def _account_scope_guard() -> tuple[AccountScopeWireGuard, _Clock, str]:
    clock = _Clock()
    session_id = "synthetic-session"
    guard = AccountScopeWireGuard(
        deadline_monotonic_ns=20_000_000_000,
        monotonic_ns=clock,
    )
    guard.begin_session()
    initialize = {
        "jsonrpc": "2.0",
        "method": "initialize",
        "id": 1,
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(initialize, separators=(",", ":")).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
        },
    )
    asyncio.run(
        guard.validate_http_response(
            _JsonResponse(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "synthetic", "version": "1"},
                    },
                },
                session_id=session_id,
            )
        )
    )
    notification = {
        "jsonrpc": "2.0",
        "method": "notifications/initialized",
    }
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(notification, separators=(",", ":")).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
            "Mcp-Session-Id": session_id,
        },
    )
    asyncio.run(guard.validate_http_response(_JsonResponse(None)))
    return guard, clock, session_id


def _account_scope_tool_wire(
    guard: AccountScopeWireGuard,
    *,
    request_id: int,
    name: str,
    arguments: dict[str, object],
    payload: dict[str, object],
    session_id: str,
) -> None:
    guard.reserve_tool_call(name, arguments)
    request = {
        "jsonrpc": "2.0",
        "method": "tools/call",
        "id": request_id,
        "params": {"name": name, "arguments": arguments},
    }
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(request, separators=(",", ":")).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
            "Mcp-Session-Id": session_id,
        },
    )
    asyncio.run(
        guard.validate_http_response(
            _JsonResponse(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {"structuredContent": payload},
                },
                session_id=session_id,
            )
        )
    )
    guard.complete_tool_call(name, arguments, payload)


def _account_scope_list_terminal(guard: AccountScopeWireGuard, session_id: str) -> None:
    guard.bounded_list_call(None)
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(
            {"jsonrpc": "2.0", "method": "tools/list", "id": 2, "params": {}},
            separators=(",", ":"),
        ).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
            "Mcp-Session-Id": session_id,
        },
    )
    asyncio.run(
        guard.validate_http_response(
            _JsonResponse(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {"tools": []},
                },
                session_id=session_id,
            )
        )
    )


def test_account_scope_requires_bound_nonempty_account_and_first_page_once() -> None:
    guard, _clock, session_id = _account_scope_guard()
    _account_scope_list_terminal(guard, session_id)
    guard.enable_read_tools()
    with pytest.raises(AccountScopeTransportRejected):
        guard.reserve_tool_call("get_portfolio", {"account_number": None})
    assert guard.failed

    guard, _clock, session_id = _account_scope_guard()
    _account_scope_list_terminal(guard, session_id)
    guard.enable_read_tools()
    _account_scope_tool_wire(
        guard,
        request_id=3,
        name="get_accounts",
        arguments={},
        payload={
            "data": {
                "accounts": [
                    {"account_number": "private-number", "agentic_allowed": True}
                ]
            }
        },
        session_id=session_id,
    )
    guard.bind_selected_account("private-number")
    _account_scope_tool_wire(
        guard,
        request_id=4,
        name="get_portfolio",
        arguments={"account_number": "private-number"},
        payload={"data": {"currency": "USD"}},
        session_id=session_id,
    )
    guard._page_counts["get_equity_positions"] = 1
    guard._next_cursors["get_equity_positions"] = "next-position"
    with pytest.raises(AccountScopeTransportRejected):
        guard.reserve_tool_call(
            "get_equity_positions", {"account_number": "private-number"}
        )
    assert guard.failed


def test_account_scope_list_cursor_is_derived_from_raw_preceding_response() -> None:
    guard, _clock, session_id = _account_scope_guard()
    guard.bounded_list_call(None)
    first = {
        "jsonrpc": "2.0",
        "method": "tools/list",
        "id": 2,
        "params": {},
    }
    headers = {
        "Content-Type": "application/json",
        "Accept-Encoding": "identity",
        "Mcp-Session-Id": session_id,
    }
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(first, separators=(",", ":")).encode(),
        headers=headers,
    )
    asyncio.run(
        guard.validate_http_response(
            _JsonResponse(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {"tools": [], "nextCursor": "raw-cursor"},
                },
                session_id=session_id,
            )
        )
    )
    with pytest.raises(AccountScopeTransportRejected):
        guard.bounded_list_call("forged-cursor")
    assert guard.failed

    guard, _clock, session_id = _account_scope_guard()
    guard.bounded_list_call(None)
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(
            {"jsonrpc": "2.0", "method": "tools/list", "id": 2, "params": {}},
            separators=(",", ":"),
        ).encode(),
        headers=headers,
    )
    asyncio.run(
        guard.validate_http_response(
            _JsonResponse(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {"tools": [], "nextCursor": "raw-cursor"},
                },
                session_id=session_id,
            )
        )
    )
    guard.bounded_list_call("raw-cursor")
    with pytest.raises(AccountScopeTransportRejected):
        guard.validate_wire_request(
            "POST",
            ROBINHOOD_TRADING_MCP_URL,
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "tools/list",
                    "id": 3,
                    "params": {"cursor": "forged-cursor"},
                },
                separators=(",", ":"),
            ).encode(),
            headers=headers,
        )


def test_account_scope_wire_rejects_nonempty_mcp_metadata_before_dispatch() -> None:
    guard, _clock, session_id = _account_scope_guard()
    _account_scope_list_terminal(guard, session_id)
    guard.enable_read_tools()
    guard.reserve_tool_call("get_accounts", {})
    message = {
        "jsonrpc": "2.0",
        "method": "tools/call",
        "id": 3,
        "params": {
            "name": "get_accounts",
            "arguments": {},
            "_meta": {"unreviewed": "extension"},
        },
    }

    with pytest.raises(AccountScopeTransportRejected):
        guard.validate_wire_request(
            "POST",
            ROBINHOOD_TRADING_MCP_URL,
            json.dumps(message, separators=(",", ":")).encode(),
            headers={
                "Content-Type": "application/json",
                "Accept-Encoding": "identity",
                "Mcp-Session-Id": session_id,
            },
        )

    assert guard.failure_reason == "ACCOUNT_SCOPE_WIRE_POLICY_REJECTED"


def test_account_scope_raw_response_id_compression_and_json_only_fail_closed() -> None:
    guard, _clock, session_id = _account_scope_guard()
    guard.bounded_list_call(None)
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(
            {"jsonrpc": "2.0", "method": "tools/list", "id": 2, "params": {}},
            separators=(",", ":"),
        ).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
            "Mcp-Session-Id": session_id,
        },
    )
    mismatch = _JsonResponse(
        {"jsonrpc": "2.0", "id": "replayed", "result": {"tools": []}},
        session_id=session_id,
    )
    with pytest.raises(AccountScopeTransportRejected):
        asyncio.run(guard.validate_http_response(mismatch))
    assert guard.failure_reason == "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED"

    guard, _clock, session_id = _account_scope_guard()
    guard.bounded_list_call(None)
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(
            {"jsonrpc": "2.0", "method": "tools/list", "id": 2, "params": {}},
            separators=(",", ":"),
        ).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
            "Mcp-Session-Id": session_id,
        },
    )
    compressed = _JsonResponse(
        {"jsonrpc": "2.0", "id": 2, "result": {"tools": []}},
        session_id=session_id,
    )
    compressed.headers["Content-Encoding"] = "gzip"
    with pytest.raises(AccountScopeTransportRejected):
        asyncio.run(guard.validate_http_response(compressed))
    assert guard.failure_reason == "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"

    guard, _clock, _session_id = _account_scope_guard()
    with pytest.raises(AccountScopeTransportRejected):
        guard.validate_wire_request("GET", ROBINHOOD_TRADING_MCP_URL, b"")
    assert guard.failed


def test_account_scope_quote_batch_limit_is_applied_by_guard() -> None:
    guard, _clock, session_id = _account_scope_guard()
    guard._schema_ready = True
    guard._account_number = "private-number"
    guard._tool_call_counts["get_accounts"] = 1
    guard._tool_call_counts["get_portfolio"] = 1
    guard._tool_call_counts["get_equity_positions"] = 1
    guard._position_feed_complete = True
    guard._tool_call_counts["get_equity_orders"] = 1
    guard._order_feed_complete = True
    guard._position_symbols.update(
        f"SYM{index}" for index in range(ACCOUNT_SCOPE_MAX_QUOTE_SYMBOLS + 1)
    )
    with pytest.raises(AccountScopeTransportRejected):
        guard.reserve_tool_call(
            "get_equity_quotes",
            {
                "symbols": [
                    f"SYM{index}"
                    for index in range(ACCOUNT_SCOPE_MAX_QUOTE_SYMBOLS + 1)
                ]
            },
        )
    assert guard.failed


class _SseResponse:
    def __init__(
        self,
        chunks: list[bytes],
        *,
        status_code: int = 200,
        session_id: str | None = None,
        content_type: str | None = "text/event-stream; charset=utf-8",
        extra_headers: dict[str, str] | None = None,
        hang_after_chunks: bool = False,
        error_after_chunks: Exception | None = None,
    ) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        if content_type is not None:
            self.headers["Content-Type"] = content_type
        if session_id is not None:
            self.headers["Mcp-Session-Id"] = session_id
        if extra_headers:
            self.headers.update(extra_headers)
        self._chunks = list(chunks)
        self._hang_after_chunks = hang_after_chunks
        self._error_after_chunks = error_after_chunks
        self.closed = False
        self.chunks_yielded = 0

    async def aiter_bytes(self):
        for chunk in self._chunks:
            self.chunks_yielded += 1
            yield chunk
        if self._error_after_chunks is not None:
            raise self._error_after_chunks
        if self._hang_after_chunks:
            await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


def _start_initialize_guard() -> tuple[AccountScopeWireGuard, _Clock]:
    clock = _Clock()
    guard = AccountScopeWireGuard(
        deadline_monotonic_ns=20_000_000_000,
        monotonic_ns=clock,
    )
    guard.begin_session()
    initialize = {
        "jsonrpc": "2.0",
        "method": "initialize",
        "id": 1,
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(initialize, separators=(",", ":")).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
        },
    )
    return guard, clock


def test_account_scope_sse_chunked_framing_comments_bom_multiline_and_early_close() -> (
    None
):
    guard, _clock = _start_initialize_guard()
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "protocolVersion": "2025-03-26",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "synthetic-\u00e9", "version": "1"},
        },
    }
    raw_json = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    data_lines = b"\r\n".join(b"data: " + line for line in raw_json.splitlines())
    stream_bytes = (
        b"\xef\xbb\xbf"
        b": keepalive comment\r\n"
        b"id: sse-priming-1\r"
        b"\nretry: 1500\r\n\r\n"
        b"event: message\r\n"
        b"id: sse-event-999\r\n" + data_lines + b"\r\n\r\n"
    )
    # Split into tiny 5-byte chunks so UTF-8, CRLF, and field boundaries all split.
    chunks = [stream_bytes[i : i + 5] for i in range(0, len(stream_bytes), 5)]
    response = _SseResponse(
        chunks,
        session_id="sess-sse-1",
        hang_after_chunks=True,
    )

    validated = asyncio.run(guard.validate_http_response(response))
    assert response.closed is True
    assert validated._content == b"\n".join(raw_json.splitlines())
    assert ACCOUNT_SCOPE_WIRE_POLICY_VERSION == "account-scope-streamable-http/v2"
    diag = guard.transport_diagnostics
    assert diag.phase == "INITIALIZE"
    assert diag.session_response_validated is True
    assert diag.http_status_class == "HTTP_200"
    assert diag.media_type_class == "SSE"
    assert diag.content_encoding_class == "IDENTITY"
    assert diag.validation_stage == "COMPLETE"
    assert diag.rejection_detail == "NONE"
    assert diag.sse_responses_validated == 1
    assert diag.json_responses_validated == 0
    assert diag.observed_sse_events == 2
    assert diag.observed_sse_messages == 1
    assert "sse-event-999" not in repr(diag)
    assert "sess-sse-1" not in repr(diag)


def test_account_scope_sse_rejects_wrong_id_even_when_sse_id_matches_request_id() -> (
    None
):
    guard, _clock = _start_initialize_guard()
    bad_payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 999,
            "result": {"protocolVersion": "2025-03-26"},
        },
        separators=(",", ":"),
    ).encode()
    response = _SseResponse(
        [b"event: message\nid: 1\ndata: " + bad_payload + b"\n\n"],
        session_id="sess-1",
    )
    with pytest.raises(
        AccountScopeTransportRejected,
        match="ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
    ):
        asyncio.run(guard.validate_http_response(response))
    assert response.closed is True
    diag = guard.transport_diagnostics
    assert diag.phase == "INITIALIZE"
    assert diag.session_response_validated is False
    assert diag.media_type_class == "SSE"
    assert diag.validation_stage == "JSONRPC_CORRELATION"
    assert diag.rejection_detail == "JSONRPC_ID_MISMATCH"


def test_account_scope_sse_rejects_duplicate_conflicting_events_in_same_chunk() -> None:
    guard, _clock = _start_initialize_guard()
    first = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"protocolVersion": "2025-03-26"},
        },
        separators=(",", ":"),
    ).encode()
    second = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"protocolVersion": "2025-03-26", "conflicting": True},
        },
        separators=(",", ":"),
    ).encode()
    response = _SseResponse(
        [b"data: " + first + b"\n\ndata: " + second + b"\n\n"],
        session_id="sess-1",
    )
    with pytest.raises(
        AccountScopeTransportRejected,
        match="ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
    ):
        asyncio.run(guard.validate_http_response(response))
    assert response.closed is True
    diag = guard.transport_diagnostics
    assert diag.rejection_detail == "JSONRPC_DUPLICATE_OR_CONFLICTING_RESPONSE"


@pytest.mark.parametrize(
    ("chunks", "expected_reason", "expected_detail"),
    [
        (
            [b"\xff\xfe\n\n"],
            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
            "SSE_INVALID_UTF8",
        ),
        (
            [b"event: custom\ndata: {}\n\n"],
            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
            "SSE_UNSUPPORTED_EVENT_TYPE",
        ),
        (
            [b"unknown-field: x\ndata: {}\n\n"],
            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
            "SSE_UNSUPPORTED_FIELD",
        ),
        (
            [b"retry: not-a-number\ndata: {}\n\n"],
            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
            "SSE_UNSUPPORTED_FIELD",
        ),
        (
            [b"id: bad\x00id\ndata: {}\n\n"],
            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
            "SSE_UNSUPPORTED_FIELD",
        ),
        (
            [b'data: {"jsonrpc":"2.0","id":1,"result":{}}'],
            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
            "SSE_TRUNCATED_OR_NO_RESPONSE",
        ),
        (
            [b": comment only\n\n"],
            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
            "SSE_TRUNCATED_OR_NO_RESPONSE",
        ),
        (
            [b"id: prime-only\nretry: 100\n\n"],
            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
            "SSE_TRUNCATED_OR_NO_RESPONSE",
        ),
        (
            [b'data: {"jsonrpc":"2.0","id":1,"method":"sampling/createMessage"}\n\n'],
            "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
            "JSONRPC_UNSUPPORTED_SERVER_REQUEST",
        ),
        (
            [
                b'data: {"jsonrpc":"2.0","method":"notifications/progress",'
                b'"params":{}}\n\n'
            ],
            "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
            "JSONRPC_UNSUPPORTED_NOTIFICATION",
        ),
        (
            [
                b'data: {"jsonrpc":"2.0","id":1,"error":'
                b'{"code":-32000,"message":"secret-err"}}\n\n'
            ],
            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
            "JSONRPC_ERROR_RESPONSE",
        ),
    ],
)
def test_account_scope_sse_malformed_and_unsupported_frames_fail_closed(
    chunks: list[bytes],
    expected_reason: str,
    expected_detail: str,
) -> None:
    guard, _clock = _start_initialize_guard()
    response = _SseResponse(chunks, session_id="sess-1")
    with pytest.raises(AccountScopeTransportRejected, match=expected_reason):
        asyncio.run(guard.validate_http_response(response))
    assert response.closed is True
    diag = guard.transport_diagnostics
    assert diag.rejection_detail == expected_detail
    assert "secret-err" not in repr(diag)


def test_account_scope_sse_limits_bytes_events_lines_and_stream_error_cleanup() -> None:
    # Excessive events
    guard, _clock = _start_initialize_guard()
    many_events = [b"id: p\n\n" * (ACCOUNT_SCOPE_MAX_SSE_EVENTS + 1)]
    resp_events = _SseResponse(many_events)
    with pytest.raises(
        AccountScopeTransportRejected, match="ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
    ):
        asyncio.run(guard.validate_http_response(resp_events))
    assert resp_events.closed is True
    assert guard.transport_diagnostics.rejection_detail == "SSE_EVENT_LIMIT_EXCEEDED"

    # Excessive lines
    guard, _clock = _start_initialize_guard()
    many_lines = [b": c\n" * (ACCOUNT_SCOPE_MAX_SSE_LINES + 1)]
    resp_lines = _SseResponse(many_lines)
    with pytest.raises(
        AccountScopeTransportRejected, match="ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
    ):
        asyncio.run(guard.validate_http_response(resp_lines))
    assert resp_lines.closed is True
    assert guard.transport_diagnostics.rejection_detail == "SSE_LINE_LIMIT_EXCEEDED"

    # Oversized bytes
    guard, _clock = _start_initialize_guard()
    oversized = _SseResponse([b"a" * (ACCOUNT_SCOPE_MAX_RESPONSE_BYTES + 1)])
    with pytest.raises(
        AccountScopeTransportRejected, match="ACCOUNT_SCOPE_RESPONSE_TOO_LARGE"
    ):
        asyncio.run(guard.validate_http_response(oversized))
    assert oversized.closed is True
    assert guard.transport_diagnostics.rejection_detail == "RESPONSE_BYTES_EXCEEDED"

    # Mid-stream error
    guard, _clock = _start_initialize_guard()
    broken = _SseResponse(
        [b": partial\n"],
        error_after_chunks=RuntimeError("provider-reset-text"),
    )
    with pytest.raises(
        AccountScopeTransportRejected, match="ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
    ):
        asyncio.run(guard.validate_http_response(broken))
    assert broken.closed is True
    assert guard.transport_diagnostics.rejection_detail == "RESPONSE_STREAM_ERROR"
    assert "provider-reset-text" not in repr(guard.transport_diagnostics)

    # Stalled SSE timeout against remaining acceptance deadline
    clock = _Clock()
    guard = AccountScopeWireGuard(
        deadline_monotonic_ns=clock.now + 50_000_000,  # 50 ms remaining
        monotonic_ns=clock,
    )
    guard.begin_session()
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "initialize",
                "id": 1,
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
            separators=(",", ":"),
        ).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
        },
    )
    stalled = _SseResponse([b": keepalive\n"], hang_after_chunks=True)
    with pytest.raises(
        AccountScopeTransportRejected, match="ACCOUNT_SCOPE_SESSION_FAILED"
    ):
        asyncio.run(guard.validate_http_response(stalled))
    assert stalled.closed is True
    assert guard.transport_diagnostics.rejection_detail == "RESPONSE_TIMEOUT"


def test_account_scope_notification_ack_and_unsupported_media_diagnostics() -> None:
    # 204 empty ack accepted; 202 with nonempty body rejected; session mismatch rejected
    guard, _clock = _start_initialize_guard()
    asyncio.run(
        guard.validate_http_response(
            _JsonResponse(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {"protocolVersion": "2025-03-26"},
                },
                session_id="sess-ack",
            )
        )
    )
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            separators=(",", ":"),
        ).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
            "Mcp-Session-Id": "sess-ack",
        },
    )
    ack_204 = _JsonResponse(None, session_id="sess-ack")
    ack_204.status_code = 204
    asyncio.run(guard.validate_http_response(ack_204))
    assert guard.transport_diagnostics.phase == "INITIALIZED_NOTIFICATION"
    assert guard.transport_diagnostics.http_status_class == "HTTP_204"
    assert guard.transport_diagnostics.validation_stage == "COMPLETE"

    # Unsupported media type on initialize gives sanitized diagnostics
    guard2, _clock2 = _start_initialize_guard()
    plain = _SseResponse([b"hello"], content_type="text/plain")
    with pytest.raises(
        AccountScopeTransportRejected, match="ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
    ):
        asyncio.run(guard2.validate_http_response(plain))
    diag = guard2.transport_diagnostics
    assert diag.phase == "INITIALIZE"
    assert diag.session_response_validated is False
    assert diag.http_status_class == "HTTP_200"
    assert diag.media_type_class == "UNSUPPORTED"
    assert diag.validation_stage == "RESPONSE_HEADERS"
    assert diag.rejection_detail == "UNSUPPORTED_MEDIA_TYPE"


@pytest.mark.parametrize(
    ("header_name", "header_value"),
    [
        ("Last-Event-ID", "evt-1"),
        ("last-event-id", "evt-2"),
        ("LaSt-EvEnT-iD", "evt-3"),
        ("Last-Event-ID", ""),
    ],
)
def test_account_scope_rejects_last_event_id_header_before_dispatch(
    header_name: str, header_value: str
) -> None:
    guard = AccountScopeWireGuard(
        deadline_monotonic_ns=20_000_000_000,
        monotonic_ns=_Clock(),
    )
    guard.begin_session()
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "initialize",
            "id": 1,
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        separators=(",", ":"),
    ).encode()
    with pytest.raises(
        AccountScopeTransportRejected, match="ACCOUNT_SCOPE_WIRE_POLICY_REJECTED"
    ):
        guard.validate_wire_request(
            "POST",
            ROBINHOOD_TRADING_MCP_URL,
            body,
            headers={
                "Content-Type": "application/json",
                "Accept-Encoding": "identity",
                header_name: header_value,
            },
        )
    assert guard.failed is True
    diag = guard.transport_diagnostics
    assert diag.validation_stage == "REQUEST_POLICY"
    assert diag.rejection_detail == "WIRE_POLICY_REJECTED"
    assert header_value == "" or header_value not in repr(diag)


def test_account_scope_resets_response_diagnostics_and_freezes_first_failure() -> None:
    guard, _clock = _start_initialize_guard()
    asyncio.run(
        guard.validate_http_response(
            _JsonResponse(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {"protocolVersion": "2025-03-26"},
                },
                session_id="sess-fresh",
            )
        )
    )
    assert guard.transport_diagnostics.http_status_class == "HTTP_200"
    assert guard.transport_diagnostics.observed_response_bytes > 0

    # Authorize next request; per-response diagnostics must reset immediately
    # while cumulative session/response counters are preserved.
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            separators=(",", ":"),
        ).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
            "Mcp-Session-Id": "sess-fresh",
        },
    )
    guard.fail(
        "ACCOUNT_SCOPE_SESSION_FAILED",
        stage="HTTP_TRANSPORT",
        detail="HTTP_TRANSPORT_ERROR",
    )
    # Later teardown fail() must not overwrite the frozen first failure.
    guard.fail(
        "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
        stage="PRE_REQUEST",
        detail="SESSION_FAILED",
    )
    diag = guard.transport_diagnostics
    assert diag.phase == "INITIALIZED_NOTIFICATION"
    assert diag.session_response_validated is True
    assert diag.json_responses_validated == 1
    assert diag.sse_responses_validated == 0
    assert diag.http_status_class == "NONE"
    assert diag.media_type_class == "NONE"
    assert diag.content_encoding_class == "NONE"
    assert diag.observed_response_bytes == 0
    assert diag.observed_sse_events == 0
    assert diag.observed_sse_messages == 0
    assert diag.validation_stage == "HTTP_TRANSPORT"
    assert diag.rejection_detail == "HTTP_TRANSPORT_ERROR"
    assert diag.count_basis == "EXACT_LOCAL_OBSERVED"


@pytest.mark.parametrize("media", ["application/json", "text/event-stream"])
def test_account_scope_content_length_and_body_overflow_truthful_accounting(
    media: str,
) -> None:
    # 1. Header-only oversized Content-Length: 0 observed bytes, exact count basis.
    guard, _clock = _start_initialize_guard()
    oversized_hdr = _SseResponse(
        [b"unused"],
        content_type=media,
        extra_headers={"Content-Length": str(ACCOUNT_SCOPE_MAX_RESPONSE_BYTES + 500)},
    )
    with pytest.raises(
        AccountScopeTransportRejected, match="ACCOUNT_SCOPE_RESPONSE_TOO_LARGE"
    ):
        asyncio.run(guard.validate_http_response(oversized_hdr))
    assert oversized_hdr.closed is True
    assert oversized_hdr.chunks_yielded == 0
    diag = guard.transport_diagnostics
    assert diag.validation_stage == "RESPONSE_HEADERS"
    assert diag.rejection_detail == "DECLARED_CONTENT_LENGTH_EXCEEDED"
    assert diag.observed_response_bytes == 0
    assert diag.count_basis == "EXACT_LOCAL_OBSERVED"

    # 2. Header-only malformed Content-Length: 0 observed bytes, exact count basis.
    for bad_len in ("not-a-number", "-5", ""):
        guard_bad, _clock = _start_initialize_guard()
        malformed = _SseResponse(
            [b"unused"],
            content_type=media,
            extra_headers={"Content-Length": bad_len},
        )
        with pytest.raises(
            AccountScopeTransportRejected, match="ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
        ):
            asyncio.run(guard_bad.validate_http_response(malformed))
        assert malformed.closed is True
        assert malformed.chunks_yielded == 0
        d_bad = guard_bad.transport_diagnostics
        assert d_bad.validation_stage == "RESPONSE_HEADERS"
        assert d_bad.rejection_detail == "CONTENT_LENGTH_INVALID"
        assert d_bad.observed_response_bytes == 0
        assert d_bad.count_basis == "EXACT_LOCAL_OBSERVED"

    # 3. Actual observed body overflow: saturated lower-bound count basis.
    guard_over, _clock = _start_initialize_guard()
    big_body = _SseResponse(
        [b"x" * (ACCOUNT_SCOPE_MAX_RESPONSE_BYTES + 10)],
        content_type=media,
    )
    with pytest.raises(
        AccountScopeTransportRejected, match="ACCOUNT_SCOPE_RESPONSE_TOO_LARGE"
    ):
        asyncio.run(guard_over.validate_http_response(big_body))
    assert big_body.closed is True
    d_over = guard_over.transport_diagnostics
    assert d_over.validation_stage == "RESPONSE_BODY_READ"
    assert d_over.rejection_detail == "RESPONSE_BYTES_EXCEEDED"
    assert d_over.observed_response_bytes == ACCOUNT_SCOPE_MAX_RESPONSE_BYTES + 1
    assert d_over.count_basis == "LOWER_BOUND_SATURATED_LOCAL_OBSERVED"


def test_account_scope_notification_nonempty_body_header_and_stream() -> None:
    # Header-only declared nonempty body on 202 ack
    guard, _clock = _start_initialize_guard()
    asyncio.run(
        guard.validate_http_response(
            _JsonResponse(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {"protocolVersion": "2025-03-26"},
                },
                session_id="sess-n1",
            )
        )
    )
    guard.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            separators=(",", ":"),
        ).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
            "Mcp-Session-Id": "sess-n1",
        },
    )
    hdr_nonempty = _SseResponse(
        [b"abcde"],
        status_code=202,
        session_id="sess-n1",
        content_type=None,
        extra_headers={"Content-Length": "5"},
    )
    with pytest.raises(
        AccountScopeTransportRejected, match="ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
    ):
        asyncio.run(guard.validate_http_response(hdr_nonempty))
    assert hdr_nonempty.closed is True
    assert hdr_nonempty.chunks_yielded == 0
    d1 = guard.transport_diagnostics
    assert d1.phase == "INITIALIZED_NOTIFICATION"
    assert d1.validation_stage == "RESPONSE_HEADERS"
    assert d1.rejection_detail == "NOTIFICATION_NONEMPTY_BODY"
    assert d1.observed_response_bytes == 0
    assert d1.count_basis == "EXACT_LOCAL_OBSERVED"

    # Streamed nonempty body (no Content-Length) on 202 ack
    guard2, _clock = _start_initialize_guard()
    asyncio.run(
        guard2.validate_http_response(
            _JsonResponse(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {"protocolVersion": "2025-03-26"},
                },
                session_id="sess-n2",
            )
        )
    )
    guard2.validate_wire_request(
        "POST",
        ROBINHOOD_TRADING_MCP_URL,
        json.dumps(
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            separators=(",", ":"),
        ).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
            "Mcp-Session-Id": "sess-n2",
        },
    )
    body_nonempty = _SseResponse(
        [b"hello"],
        status_code=202,
        session_id="sess-n2",
        content_type=None,
    )
    with pytest.raises(
        AccountScopeTransportRejected, match="ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
    ):
        asyncio.run(guard2.validate_http_response(body_nonempty))
    assert body_nonempty.closed is True
    d2 = guard2.transport_diagnostics
    assert d2.phase == "INITIALIZED_NOTIFICATION"
    assert d2.validation_stage == "RESPONSE_BODY_READ"
    assert d2.rejection_detail == "NOTIFICATION_NONEMPTY_BODY"
    assert d2.observed_response_bytes == 5
    assert d2.count_basis == "EXACT_LOCAL_OBSERVED"


def test_stage2_import_closure_admits_attrs_for_jsonschema_and_blocks_unlisted_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for required_name in (
        "attr",
        "attrs",
        "jsonschema",
        "jsonschema_specifications",
        "referencing",
        "rpds",
    ):
        assert required_name in _STAGE2_ALLOWED_THIRD_PARTY

    trusted = tmp_path / "site-packages"
    trusted.mkdir()
    untrusted = tmp_path / "outside"
    untrusted.mkdir()
    for name in ("attr", "attrs"):
        (trusted / f"{name}.py").write_text("VALUE = 1\n", encoding="utf-8")
        (untrusted / f"{name}.py").write_text(
            "raise AssertionError\n", encoding="utf-8"
        )
    (trusted / "unlisted_third_party_pkg.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    finder = install_stage2_import_closure_guard((str(trusted),))

    for name in ("attr", "attrs"):
        spec = finder.find_spec(name, [str(trusted)])
        assert spec is not None
        assert name in finder.verified_origins
        with pytest.raises(ImportError, match="outside trusted Stage 2 roots"):
            finder.find_spec(name, [str(untrusted)])

    with pytest.raises(
        ModuleNotFoundError, match="blocked non-allowlisted third-party module"
    ):
        finder.find_spec("unlisted_third_party_pkg", [str(trusted)])


def _test_account_scope_isolated_worker_closure_validates_all_five_sse_tools(
    tmp_path: Path,
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    stdlib = str(Path(sysconfig.get_path("stdlib")).resolve(strict=True))
    site_packages = str(Path(sysconfig.get_path("purelib")).resolve(strict=True))
    dlls_path = Path(sys.base_prefix, "DLLs")
    dlls = str(dlls_path.resolve(strict=True)) if dlls_path.is_dir() else None
    roots = [str((repo_root / "src").resolve(strict=True)), stdlib]
    if dlls is not None:
        roots.append(dlls)
    roots.append(site_packages)
    for extra in ("win32", "win32/lib", "Pythonwin"):
        candidate = Path(site_packages) / extra
        if candidate.is_dir():
            roots.append(str(candidate.resolve(strict=True)))

    account = "SYNTHETIC-ACCOUNT-ISOLATED-CLOSURE"
    fingerprint = hashlib.sha256(account.encode("utf-8")).hexdigest()
    stamp = (
        (datetime.now(UTC) - timedelta(seconds=10)).isoformat().replace("+00:00", "Z")
    )
    tools_payload = [
        {
            "name": "get_accounts",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "outputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["data"],
                "properties": {
                    "data": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["accounts"],
                        "properties": {
                            "accounts": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["account_number", "agentic_allowed"],
                                    "properties": {
                                        "account_number": {"type": "string"},
                                        "agentic_allowed": {"type": "boolean"},
                                    },
                                },
                            }
                        },
                    }
                },
            },
        },
        {
            "name": "get_portfolio",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["account_number"],
                "properties": {"account_number": {"type": "string"}},
            },
            "outputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["data"],
                "properties": {
                    "data": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "currency": {"type": "string"},
                            "total_value": {"type": "string"},
                            "cash": {"type": "string"},
                            "equity_value": {"type": "string"},
                            "buying_power": {
                                "type": "object",
                                "additionalProperties": False,
                                "properties": {
                                    "display_currency": {"type": "string"},
                                    "buying_power": {"type": "string"},
                                    "unleveraged_buying_power": {"type": "string"},
                                },
                            },
                        },
                    }
                },
            },
        },
        {
            "name": "get_equity_positions",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["account_number"],
                "properties": {
                    "account_number": {"type": "string"},
                    "cursor": {"type": ["string", "null"]},
                },
            },
            "outputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["data"],
                "properties": {
                    "data": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "next": {"type": ["string", "null"]},
                            "positions": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "properties": {
                                        "symbol": {"type": "string"},
                                        "quantity": {"type": "string"},
                                        "shares_available_for_sells": {
                                            "type": "string"
                                        },
                                        "average_buy_price": {
                                            "type": ["string", "null"]
                                        },
                                        "type": {"type": "string"},
                                    },
                                },
                            },
                        },
                    }
                },
            },
        },
        {
            "name": "get_equity_orders",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["account_number"],
                "properties": {
                    "account_number": {"type": "string"},
                    "cursor": {"type": ["string", "null"]},
                },
            },
            "outputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["data"],
                "properties": {
                    "data": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "next": {"type": ["string", "null"]},
                            "orders": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "properties": {
                                        "id": {"type": "string"},
                                        "symbol": {"type": "string"},
                                        "side": {"type": "string"},
                                        "state": {"type": "string"},
                                        "placed_agent": {"type": "string"},
                                        "created_at": {"type": "string"},
                                        "market_hours": {"type": "string"},
                                        "time_in_force": {"type": "string"},
                                        "type": {"type": "string"},
                                        "trigger": {"type": "string"},
                                        "cumulative_quantity": {"type": "string"},
                                        "fees": {"type": "string"},
                                        "instrument_id": {"type": "string"},
                                        "quantity": {"type": ["string", "null"]},
                                        "executions": {
                                            "type": "array",
                                            "items": {
                                                "type": "object",
                                                "additionalProperties": False,
                                                "properties": {
                                                    "id": {"type": "string"},
                                                    "fees": {"type": "string"},
                                                    "price": {"type": "string"},
                                                    "quantity": {"type": "string"},
                                                    "timestamp": {"type": "string"},
                                                },
                                            },
                                        },
                                    },
                                },
                            },
                        },
                    }
                },
            },
        },
        {
            "name": "get_equity_quotes",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["symbols"],
                "properties": {
                    "symbols": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 20,
                        "minItems": 1,
                    }
                },
            },
            "outputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["data"],
                "properties": {
                    "data": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "results": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "properties": {
                                        "quote": {
                                            "type": "object",
                                            "additionalProperties": False,
                                            "properties": {
                                                "symbol": {"type": "string"},
                                                "has_traded": {"type": "boolean"},
                                                "adjusted_previous_close": {
                                                    "type": "string"
                                                },
                                                "ask_price": {"type": "string"},
                                                "bid_price": {"type": "string"},
                                                "last_trade_price": {"type": "string"},
                                                "previous_close": {"type": "string"},
                                                "state": {"type": "string"},
                                                "venue_ask_time": {"type": "string"},
                                                "venue_bid_time": {"type": "string"},
                                                "venue_last_trade_time": {
                                                    "type": "string"
                                                },
                                            },
                                        }
                                    },
                                },
                            }
                        },
                    }
                },
            },
        },
    ]
    tool_results_payload = {
        "get_accounts": {
            "data": {"accounts": [{"account_number": account, "agentic_allowed": True}]}
        },
        "get_portfolio": {
            "data": {
                "currency": "USD",
                "total_value": "10000.00",
                "cash": "5000.00",
                "equity_value": "5000.00",
                "buying_power": {
                    "display_currency": "USD",
                    "buying_power": "5000.00",
                    "unleveraged_buying_power": "5000.00",
                },
            }
        },
        "get_equity_positions": {
            "data": {
                "next": None,
                "positions": [
                    {
                        "symbol": "SPY",
                        "quantity": "10",
                        "shares_available_for_sells": "10",
                        "average_buy_price": "500.00",
                        "type": "long",
                    }
                ],
            }
        },
        "get_equity_orders": {"data": {"next": None, "orders": []}},
        "get_equity_quotes": {
            "data": {
                "results": [
                    {
                        "quote": {
                            "symbol": "SPY",
                            "has_traded": True,
                            "adjusted_previous_close": "500.00",
                            "ask_price": "501.00",
                            "bid_price": "499.00",
                            "last_trade_price": "500.50",
                            "previous_close": "500.00",
                            "state": "active",
                            "venue_ask_time": stamp,
                            "venue_bid_time": stamp,
                            "venue_last_trade_time": stamp,
                        }
                    }
                ]
            }
        },
    }
    config_file = tmp_path / "isolated_closure_config.json"
    config_file.write_text(
        json.dumps(
            {
                "roots": roots,
                "fingerprint": fingerprint,
                "tools": tools_payload,
                "tool_results": tool_results_payload,
            }
        ),
        encoding="utf-8",
    )
    script = tmp_path / "isolated_account_scope_closure_check.py"
    script.write_text(
        "\n".join(
            (
                "from __future__ import annotations",
                "import asyncio, json, sys, time",
                "from pathlib import Path",
                "cfg = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))",
                "roots = cfg['roots']",
                "sys.path[:] = roots",
                "from trading_bot.portfolio_manager import (",
                "    windows_metadata_worker_entry as entry,",
                ")",
                "entry.install_stage2_import_closure_guard(tuple(roots))",
                "import httpx2",
                "from trading_bot.portfolio_manager import (",
                "    account_scope_observation,",
                "    qualification_attempt,",
                "    windows_metadata_transport,",
                ")",
                "from trading_bot.robinhood_mcp import (",
                "    current_read_schema_qualification,",
                ")",
                "def _sse(obj):",
                "    encoded = json.dumps(obj, separators=(',', ':'))",
                "    return ('event: message\\ndata: ' + encoded + '\\n\\n').encode()",
                "class _FakeTransport(httpx2.AsyncBaseTransport):",
                "    async def handle_async_request(self, request):",
                "        body = json.loads(request.content.decode('utf-8'))",
                "        method = body['method']",
                "        hdrs = {'content-type': 'text/event-stream',",
                "                'mcp-session-id': 's1'}",
                "        if method == 'initialize':",
                "            res = {'protocolVersion': '2025-03-26',",
                "                   'capabilities': {'tools': {}},",
                "                   'serverInfo': {'name': 's', 'version': '1'}}",
                "            return httpx2.Response(200, headers=hdrs,",
                "                content=_sse({'jsonrpc': '2.0', 'id': body['id'],",
                "                              'result': res}), request=request)",
                "        if method == 'notifications/initialized':",
                "            return httpx2.Response(202,",
                "                headers={'mcp-session-id': 's1'},",
                "                content=b'', request=request)",
                "        if method == 'tools/list':",
                "            return httpx2.Response(200, headers=hdrs,",
                "                content=_sse({'jsonrpc': '2.0', 'id': body['id'],",
                "                              'result': {'tools': cfg['tools']}}),",
                "                request=request)",
                "        if method == 'tools/call':",
                "            sc = cfg['tool_results'][body['params']['name']]",
                "            res = {'content': [{'type': 'text',",
                "                                'text': json.dumps(sc)}],",
                "                   'structuredContent': sc, 'isError': False}",
                "            return httpx2.Response(200, headers=hdrs,",
                "                content=_sse({'jsonrpc': '2.0', 'id': body['id'],",
                "                              'result': res}), request=request)",
                "        raise AssertionError(method)",
                "orig_init = httpx2.AsyncClient.__init__",
                "def _patched_init(self, *args, **kwargs):",
                "    kwargs['transport'] = _FakeTransport()",
                "    return orig_init(self, *args, **kwargs)",
                "httpx2.AsyncClient.__init__ = _patched_init",
                "class _DummyAuth(httpx2.Auth):",
                "    async def async_auth_flow(self, request):",
                "        request.headers['Authorization'] = 'Bearer synthetic'",
                "        yield request",
                "deadline = time.monotonic_ns() + 30_000_000_000",
                "guard = windows_metadata_transport.AccountScopeWireGuard(",
                "    deadline_monotonic_ns=deadline, monotonic_ns=time.monotonic_ns)",
                "outcome = asyncio.run(entry._observe_account_scope_session(",
                "    _DummyAuth(),",
                "    windows_metadata_transport.open_account_scope_robinhood_client,",
                "    guard, cfg['fingerprint'], deadline, time.monotonic_ns, None,",
                "    current_read_schema_qualification.SchemaQualificationStatus,",
                "    current_read_schema_qualification.qualify_current_read_schemas,",
                "    lambda _s: True,",
                "    qualification_attempt.account_scope_schema_facts_compatible,",
                "    account_scope_observation.observe_account_scope,",
                "    account_scope_observation.AccountScopeObservationError,",
                "    windows_metadata_transport.AccountScopeTransportRejected,",
                "    account_scope_observation.select_account,",
                "    account_scope_observation.account_scope_next_cursor,",
                "    account_scope_observation.position_page_symbols,",
                "    qualification_attempt.PMAccountScopeAttemptOutcome, [0, 0]))",
                "print(json.dumps({",
                "    'status': outcome.status, 'reason': outcome.reason,",
                "    'schema_status': outcome.schema_status,",
                "    'calls': outcome.read_tool_call_count,",
                "    'responses': outcome.read_tool_response_count,",
                "    'bound': outcome.account_selection_bound,",
                "    'sse_validated': (",
                "        outcome.transport_diagnostics.sse_responses_validated",
                "    ),",
                "    'stage': outcome.transport_diagnostics.validation_stage,",
                "    'detail': outcome.transport_diagnostics.rejection_detail,",
                "}))",
            )
        )
        + "\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(script), str(config_file)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    result = json.loads(completed.stdout.strip())
    assert result == {
        "status": "CAPTURED_FOR_REVIEW",
        "reason": "ACCOUNT_SCOPE_OBSERVATION_COMPLETE",
        "schema_status": "MATCHED",
        "calls": 5,
        "responses": 5,
        "bound": True,
        "sse_validated": 7,
        "stage": "COMPLETE",
        "detail": "NONE",
    }

    # Also verify non-nullable optional `next` ("type": "string", not in required)
    # omitted on terminal get_equity_positions and get_equity_orders responses.
    omitted_tools = json.loads(json.dumps(tools_payload))
    for item in omitted_tools:
        if item["name"] in {"get_equity_positions", "get_equity_orders"}:
            item["outputSchema"]["properties"]["data"]["properties"]["next"] = {
                "type": "string"
            }
    omitted_results = json.loads(json.dumps(tool_results_payload))
    omitted_results["get_equity_positions"]["data"].pop("next")
    omitted_results["get_equity_orders"]["data"].pop("next")
    omitted_config = tmp_path / "isolated_closure_omitted_cursor_config.json"
    omitted_config.write_text(
        json.dumps(
            {
                "roots": roots,
                "fingerprint": fingerprint,
                "tools": omitted_tools,
                "tool_results": omitted_results,
            }
        ),
        encoding="utf-8",
    )
    completed_omitted = subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(script), str(omitted_config)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert json.loads(completed_omitted.stdout.strip()) == result


if all(
    importlib.util.find_spec(name) is not None
    for name in ("httpx2", "mcp", "jsonschema", "attrs")
):
    test_account_scope_isolated_worker_closure_validates_all_five_sse_tools = (
        _test_account_scope_isolated_worker_closure_validates_all_five_sse_tools
    )
