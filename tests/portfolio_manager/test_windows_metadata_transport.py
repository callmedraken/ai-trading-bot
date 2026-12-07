from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

import pytest

from trading_bot.portfolio_manager.windows_metadata_transport import (
    ACCOUNT_SCOPE_MAX_QUOTE_SYMBOLS,
    METADATA_LIST_ATTEMPTS,
    AccountScopeTransportRejected,
    AccountScopeWireGuard,
    LoopbackEndpoint,
    MetadataTransportRejected,
    MetadataWireGuard,
    open_guarded_robinhood_client,
)
from trading_bot.portfolio_manager.windows_metadata_worker_entry import (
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
