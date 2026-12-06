from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

import pytest

from trading_bot.portfolio_manager.windows_metadata_transport import (
    METADATA_LIST_ATTEMPTS,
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
