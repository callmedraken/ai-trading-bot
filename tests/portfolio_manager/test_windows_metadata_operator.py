from __future__ import annotations

import asyncio
import hashlib
import importlib
import io
import json
import sys
import sysconfig
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from trading_bot.portfolio_manager import (
    metadata_observation as metadata,
)
from trading_bot.portfolio_manager import (
    qualification_attempt as custody,
)
from trading_bot.portfolio_manager import (
    windows_metadata_native as native,
)
from trading_bot.portfolio_manager import (
    windows_metadata_operator as op,
)
from trading_bot.portfolio_manager import (
    windows_metadata_transport as transport,
)
from trading_bot.portfolio_manager import (
    windows_metadata_worker as worker_contract,
)
from trading_bot.portfolio_manager import (
    windows_metadata_worker_entry as worker_entry,
)
from trading_bot.robinhood_mcp.current_read_schema_qualification import (
    SchemaQualificationStatus,
    qualify_current_read_schemas,
)
from trading_bot.robinhood_mcp.current_read_transport import READ_TOOLS
from trading_bot.robinhood_mcp.windows_oauth import (
    CLIENT_INFO_TARGET,
    TOKEN_TARGET,
    WindowsOAuthStorage,
)

_HEAD = "a" * 40
_TREE = "b" * 40
_ATTEMPT_ID = "d" * 32
_SOURCE_RUN_ID = 47582896927


class _FakeHttpRequest:
    def __init__(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.method = method
        self.url = url
        self.headers = dict(headers or {})
        self.extensions: dict[str, object] = {}
        self.content = (
            json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        )

    def read(self) -> bytes:
        return self.content

    async def aread(self) -> bytes:
        return self.content


class _FakeHttpResponse:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


def _source() -> custody._SourceIdentity:
    proof = json.dumps(
        {
            "schema": "arch152-pm-par7-retained-source-proof/v1",
            "repository": "callmedraken/ai-trading-bot",
            "repository_id": 1317968317,
            "branch": "feature/robinhood-portfolio-manager-current",
            "run_id": _SOURCE_RUN_ID,
            "run_attempt": 1,
            "artifact_id": 15455437586,
            "checkpoint": "arch152-pm-parallel-portfolio-manager-completion",
            "profile": "full",
            "certified_head": _HEAD,
            "certified_tree": _TREE,
            "publication_range": {
                "base": "f" * 40,
                "head": _HEAD,
                "tree": _TREE,
                "branch": "feature/robinhood-portfolio-manager-current",
                "source": "GITHUB_PUSH",
                "changed_paths": ["src/trading_bot/portfolio_manager/models.py"],
            },
            "current_head": _HEAD,
            "current_tree": _TREE,
            "docs_only_descendants": [],
            "docs_only_path_digest": hashlib.sha256(b"[]").hexdigest(),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return custody._SourceIdentity(
        repository=str(Path(__file__).resolve().parents[2]),
        branch="feature/robinhood-portfolio-manager-current",
        head=_HEAD,
        tree=_TREE,
        origin="https://github.com/callmedraken/ai-trading-bot.git",
        remote_feature_head=_HEAD,
        remote_develop_head="c" * 40,
        feature_authority="PASS",
        prospective_develop_authority="PASS",
        source_certification_run_id=_SOURCE_RUN_ID,
        retained_source_proof_json=proof,
    )


def _runtime(tmp_path: Path) -> native.WindowsPythonRuntimeIdentity:
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    return native.WindowsPythonRuntimeIdentity(
        direct_executable=str(Path(sys.executable).resolve(strict=True)),
        launcher_executable=str(Path(sys.executable).resolve(strict=True)),
        executable_sha256="1" * 64,
        python_version="3.14.3",
        source_root=str(tmp_path.resolve(strict=True)),
        trusted_import_roots=(str(src.resolve(strict=True)),),
    )


def _closed_object(properties: dict[str, object]) -> dict[str, object]:
    return {
        "type": "object",
        "properties": properties,
        "required": [],
        "additionalProperties": False,
    }


def _complete_read_tools() -> list[object]:
    tools: list[object] = []
    for name in READ_TOOLS:
        input_properties: dict[str, object] = {}
        required: list[str] = []
        output_data: dict[str, object] = {}
        if name in {"get_portfolio", "get_equity_positions", "get_equity_orders"}:
            input_properties["account_number"] = {"type": "string"}
            required.append("account_number")
        if name in {"get_equity_positions", "get_equity_orders"}:
            input_properties["cursor"] = {"type": "string"}
        if name == "get_equity_orders":
            input_properties["placed_agent"] = {"type": "string"}
            input_properties["created_at_gte"] = {"type": "string"}
        if name == "get_equity_quotes":
            input_properties["symbols"] = {
                "type": "array",
                "items": {"type": "string"},
            }
            required.append("symbols")
        if name == "get_accounts":
            output_data["accounts"] = {
                "type": "array",
                "items": _closed_object({"account_number": {"type": "string"}}),
            }
        elif name == "get_portfolio":
            output_data["equity"] = {"type": "string"}
        elif name == "get_equity_positions":
            output_data["positions"] = {
                "type": "array",
                "items": _closed_object({"symbol": {"type": "string"}}),
            }
            output_data["next"] = {"type": ["string", "null"]}
        elif name == "get_equity_orders":
            output_data["orders"] = {
                "type": "array",
                "items": _closed_object({"id": {"type": "string"}}),
            }
            output_data["next"] = {"type": ["string", "null"]}
        elif name == "get_equity_quotes":
            output_data["quotes"] = {"type": "array", "items": _closed_object({})}
        tools.append(
            SimpleNamespace(
                name=name,
                description="synthetic metadata only",
                input_schema={
                    "type": "object",
                    "properties": input_properties,
                    "required": required,
                    "additionalProperties": False,
                },
                output_schema={
                    "type": "object",
                    "properties": {"data": _closed_object(output_data)},
                    "required": ["data"],
                    "additionalProperties": False,
                },
            )
        )
    return tools


def _scope_object(
    properties: dict[str, object], required: tuple[str, ...] = ()
) -> dict[str, object]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _scope_array(item: dict[str, object]) -> dict[str, object]:
    return {"type": "array", "items": item}


def _account_scope_tools() -> list[dict[str, object]]:
    string = {"type": "string"}
    nullable_string = {"type": ["string", "null"]}
    boolean = {"type": "boolean"}
    position = _scope_object(
        {
            "symbol": string,
            "quantity": string,
            "shares_available_for_sells": string,
            "average_buy_price": nullable_string,
            "type": string,
            "asset_type": string,
            "account_number": nullable_string,
        },
        (
            "symbol",
            "quantity",
            "shares_available_for_sells",
            "type",
        ),
    )
    execution = _scope_object(
        {
            "id": string,
            "fees": string,
            "price": string,
            "quantity": string,
            "timestamp": string,
        },
        ("id", "fees", "price", "quantity", "timestamp"),
    )
    dollar_amount = _scope_object(
        {"amount": string, "currency_code": string},
        ("amount", "currency_code"),
    )
    order = _scope_object(
        {
            "id": string,
            "symbol": string,
            "side": string,
            "state": string,
            "placed_agent": string,
            "created_at": string,
            "market_hours": string,
            "time_in_force": string,
            "type": string,
            "trigger": string,
            "cumulative_quantity": string,
            "fees": string,
            "instrument_id": string,
            "agent_initiated": {"type": ["boolean", "null"]},
            "last_transaction_at": nullable_string,
            "quantity": nullable_string,
            "average_price": nullable_string,
            "price": nullable_string,
            "stop_price": nullable_string,
            "ref_id": nullable_string,
            "reject_reason": nullable_string,
            "dollar_based_amount": {
                "type": ["object", "null"],
                "properties": dollar_amount["properties"],
                "required": dollar_amount["required"],
                "additionalProperties": False,
            },
            "executions": {
                "type": ["array", "null"],
                "items": execution,
            },
            "account_number": nullable_string,
        },
        (
            "id",
            "symbol",
            "side",
            "state",
            "placed_agent",
            "created_at",
            "market_hours",
            "time_in_force",
            "type",
            "trigger",
            "cumulative_quantity",
            "fees",
            "instrument_id",
            "quantity",
            "dollar_based_amount",
            "executions",
        ),
    )
    quote = _scope_object(
        {
            "symbol": string,
            "has_traded": boolean,
            "adjusted_previous_close": string,
            "ask_price": string,
            "bid_price": string,
            "last_trade_price": string,
            "previous_close": string,
            "state": string,
            "venue_ask_time": string,
            "venue_bid_time": string,
            "venue_last_trade_time": string,
            "last_non_reg_trade_price": nullable_string,
            "previous_close_date": nullable_string,
            "venue_last_non_reg_trade_time": nullable_string,
        },
        (
            "symbol",
            "has_traded",
            "adjusted_previous_close",
            "ask_price",
            "bid_price",
            "last_trade_price",
            "previous_close",
            "state",
            "venue_ask_time",
            "venue_bid_time",
            "venue_last_trade_time",
        ),
    )
    output_data: dict[str, dict[str, object]] = {
        "get_accounts": _scope_object(
            {
                "accounts": _scope_array(
                    _scope_object(
                        {
                            "account_number": string,
                            "agentic_allowed": boolean,
                        },
                        ("account_number", "agentic_allowed"),
                    )
                )
            },
            ("accounts",),
        ),
        "get_portfolio": _scope_object(
            {
                "account_number": nullable_string,
                "currency": string,
                "total_value": nullable_string,
                "cash": nullable_string,
                "equity_value": nullable_string,
                "buying_power": _scope_object(
                    {
                        "display_currency": nullable_string,
                        "buying_power": nullable_string,
                        "unleveraged_buying_power": nullable_string,
                    }
                ),
            }
        ),
        "get_equity_positions": _scope_object(
            {
                "positions": _scope_array(position),
                "next": {"type": ["string", "null"]},
                "account_number": nullable_string,
            },
            ("positions",),
        ),
        "get_equity_orders": _scope_object(
            {
                "orders": _scope_array(order),
                "next": {"type": ["string", "null"]},
                "account_number": nullable_string,
            },
            ("orders",),
        ),
        "get_equity_quotes": _scope_object(
            {"results": _scope_array(_scope_object({"quote": quote}, ("quote",)))},
            ("results",),
        ),
    }
    input_properties: dict[str, dict[str, object]] = {
        "get_accounts": {},
        "get_portfolio": {"account_number": string},
        "get_equity_positions": {
            "account_number": string,
            "cursor": string,
        },
        "get_equity_orders": {
            "account_number": string,
            "cursor": string,
        },
        "get_equity_quotes": {
            "symbols": {
                "type": "array",
                "items": string,
                "minItems": 1,
                "maxItems": 20,
            }
        },
    }
    required = {
        "get_accounts": (),
        "get_portfolio": ("account_number",),
        "get_equity_positions": ("account_number",),
        "get_equity_orders": ("account_number",),
        "get_equity_quotes": ("symbols",),
    }
    return [
        {
            "name": name,
            "description": "synthetic scope schema",
            "inputSchema": _scope_object(input_properties[name], required[name]),
            "outputSchema": _scope_object({"data": output_data[name]}, ("data",)),
        }
        for name in READ_TOOLS
    ]


def test_stage2_token_only_auth_httpx2_subclass_and_freshness_fail_closed() -> None:
    """5F: httpx2.Auth compatibility, expiration checks, and 401/403 fail-closed."""

    class _FakeStorage:
        def __init__(self, tokens) -> None:
            self._tokens = tokens

        async def get_tokens(self):
            return self._tokens

    now = datetime(2026, 12, 5, 18, 0, 0, tzinfo=UTC)
    fresh_written = now - timedelta(seconds=60)
    expired_written = now - timedelta(seconds=3600)

    # 1. Attaches Bearer token when fresh; when httpx2 is installed, also verify
    #    direct httpx2.Auth subclassing and httpx2.AsyncClient(auth=...) acceptance.
    auth_ok = transport.Stage2TokenOnlyAuth(
        _FakeStorage(
            SimpleNamespace(
                access_token="tok-fresh", token_type="Bearer", expires_in=3600
            )
        ),
        last_written_reader=lambda _t: fresh_written,
        now_utc=lambda: now,
    )
    if importlib.util.find_spec("httpx2") is not None:
        httpx2_mod = importlib.import_module("httpx2")
        assert isinstance(auth_ok, httpx2_mod.Auth)
        client = httpx2_mod.AsyncClient(auth=auth_ok)
        assert client.auth is auth_ok

    async def _drive(auth, status: int) -> _FakeHttpRequest:
        req = _FakeHttpRequest("POST", "https://agent.robinhood.com/mcp/trading")
        flow = auth.async_auth_flow(req)
        sent = await flow.__anext__()
        try:
            await flow.asend(_FakeHttpResponse(status))
        except StopAsyncIteration:
            return sent
        return sent

    sent = asyncio.run(_drive(auth_ok, 200))
    assert sent.headers["Authorization"] == "Bearer tok-fresh"

    # 2. HTTP 401 and 403 fail closed with zero refresh.
    with pytest.raises(
        transport.MetadataTransportRejected, match="refresh is disabled"
    ):
        asyncio.run(_drive(auth_ok, 401))
    with pytest.raises(
        transport.MetadataTransportRejected, match="refresh is disabled"
    ):
        asyncio.run(_drive(auth_ok, 403))

    # 3. Missing token fails closed.
    auth_missing = transport.Stage2TokenOnlyAuth(
        _FakeStorage(None),
        last_written_reader=lambda _t: fresh_written,
        now_utc=lambda: now,
    )
    with pytest.raises(transport.MetadataTransportRejected, match="missing or invalid"):
        asyncio.run(_drive(auth_missing, 200))

    # 4. Expired token (LastWritten + expires_in <= now) fails closed.
    auth_expired = transport.Stage2TokenOnlyAuth(
        _FakeStorage(
            SimpleNamespace(
                access_token="tok-old", token_type="Bearer", expires_in=3600
            )
        ),
        last_written_reader=lambda _t: expired_written,
        now_utc=lambda: now,
    )
    with pytest.raises(transport.MetadataTransportRejected, match="expired"):
        asyncio.run(_drive(auth_expired, 200))

    # 5. Non-positive expires_in fails closed.
    auth_zero = transport.Stage2TokenOnlyAuth(
        _FakeStorage(
            SimpleNamespace(access_token="tok-zero", token_type="Bearer", expires_in=0)
        ),
        last_written_reader=lambda _t: fresh_written,
        now_utc=lambda: now,
    )
    with pytest.raises(transport.MetadataTransportRejected, match="non-positive"):
        asyncio.run(_drive(auth_zero, 200))

    # 6. Missing LastWritten timestamp with expires_in fails closed by default.
    auth_no_ts = transport.Stage2TokenOnlyAuth(
        _FakeStorage(
            SimpleNamespace(
                access_token="tok-nots", token_type="Bearer", expires_in=3600
            )
        ),
        last_written_reader=lambda _t: None,
        now_utc=lambda: now,
    )
    with pytest.raises(transport.MetadataTransportRejected, match="timestamp"):
        asyncio.run(_drive(auth_no_ts, 200))

    # 7. Future LastWritten timestamp fails closed (shared Stage 1/2 policy).
    auth_future = transport.Stage2TokenOnlyAuth(
        _FakeStorage(
            SimpleNamespace(
                access_token="tok-future", token_type="Bearer", expires_in=3600
            )
        ),
        last_written_reader=lambda _t: now + timedelta(seconds=300),
        now_utc=lambda: now,
    )
    with pytest.raises(transport.MetadataTransportRejected, match="future"):
        asyncio.run(_drive(auth_future, 200))


_REAL_SDK_SCENARIOS = (
    (
        ("real-sdk", "SCHEMAS_CAPTURED_FOR_REVIEW_ONLY"),
        ("real-sdk-sse", "SCHEMAS_CAPTURED_FOR_REVIEW_ONLY"),
        (401, "METADATA_HTTP_AUTHORIZATION_REJECTED"),
        (403, "METADATA_HTTP_AUTHORIZATION_REJECTED"),
        ("expired", "METADATA_CREDENTIAL_REJECTED"),
        ("read-error", "METADATA_HTTP_TRANSPORT_FAILED"),
        ("redirect", "METADATA_WIRE_POLICY_REJECTED"),
        ("protocol", "METADATA_MCP_INITIALIZE_FAILED"),
        ("list-error", "METADATA_PAGINATION_FAILED"),
    )
    # The hosted FULL verifier requires every collected active test to run.
    if all(importlib.util.find_spec(name) for name in ("httpx2", "mcp"))
    else ()
)


@pytest.mark.parametrize(
    ("scenario", "expected_reason"),
    [("injected", "SCHEMAS_CAPTURED_FOR_REVIEW_ONLY"), *_REAL_SDK_SCENARIOS],
)
def test_stage2_worker_entry_main_end_to_end_callback_free_and_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario, expected_reason: str
) -> None:
    """Run callback-free worker entry with synthetic storage and external I/O."""
    if scenario != "injected":
        httpx2 = importlib.import_module("httpx2")
    monkeypatch.setattr(
        custody, "_resolve_attempt_root", lambda: tmp_path.resolve(strict=True)
    )
    monkeypatch.setattr(
        custody, "_capture_source_identity", lambda _profile, **_kw: _source()
    )
    monkeypatch.setattr(
        custody, "_valid_retained_source_proof", lambda *_a, **_kw: True
    )
    prepared = custody.prepare_pm2a_metadata_attempt(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )
    assert prepared.reservation is not None
    reservation = prepared.reservation

    source_root = Path(__file__).resolve().parents[2]
    stdlib = str(Path(sysconfig.get_path("stdlib")).resolve(strict=True))
    real_sp = Path(sysconfig.get_path("purelib")).resolve(strict=True)
    if (real_sp / "win32" / "lib").is_dir() and (real_sp / "pywin32_system32").is_dir():
        site_packages = str(real_sp)
    else:
        fake_sp = tmp_path / "site-packages"
        (fake_sp / "win32" / "lib").mkdir(parents=True, exist_ok=True)
        (fake_sp / "pywin32_system32").mkdir(parents=True, exist_ok=True)
        site_packages = str(fake_sp.resolve(strict=True))
    dlls_path = Path(sys.base_prefix, "DLLs")
    dlls = str(dlls_path.resolve(strict=True)) if dlls_path.is_dir() else None
    roots = native.stage2_metadata_trusted_import_roots(
        source_root=str(source_root),
        stdlib_dir=stdlib,
        site_packages_dir=site_packages,
        dlls_dir=dlls,
    )
    if str(real_sp) not in roots:
        roots = (*roots, str(real_sp))
    runtime = native.WindowsPythonRuntimeIdentity.from_current_process(
        source_root=str(source_root), trusted_import_roots=roots
    )
    entry_path = (
        source_root
        / "src"
        / "trading_bot"
        / "portfolio_manager"
        / "windows_metadata_worker_entry.py"
    )
    entry_sha256 = hashlib.sha256(entry_path.read_bytes()).hexdigest()
    deadline_ns = time.monotonic_ns() + 60_000_000_000
    request = worker_contract.MetadataWorkerRequest(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        attempt_record_sha256=reservation.attempt_record_sha256,
        deadline_monotonic_ns=deadline_ns,
        loopback_redirect_uri=None,
    )
    encoded_request = worker_contract.encode_metadata_worker_request(request)
    captured_reply: list[bytes] = []

    class _FakeStorage:
        async def get_tokens(self):
            return SimpleNamespace(
                access_token="tok-worker-e2e", token_type="Bearer", expires_in=3600
            )

    seen_auth_types: list[type] = []
    dispatches: list[tuple[str, str | None]] = []
    seen_protocol_headers: list[str] = []

    class _SyntheticCredentialApi:
        def read_generic(self, target: str) -> bytearray:
            material = {
                TOKEN_TARGET: {
                    "access_token": "synthetic-stage2",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "refresh_token": "synthetic-unused-refresh",
                },
                CLIENT_INFO_TARGET: {"client_id": "synthetic-client"},
            }
            return bytearray(json.dumps(material[target]).encode())

        def write_generic(self, _target: str, _blob: bytearray) -> None:
            pytest.fail("Stage 2 attempted a credential write")

    if scenario != "injected":
        sse_started = asyncio.Event()

        class _HeldEventStream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                sse_started.set()
                yield b": synthetic keepalive\n\n"
                await asyncio.Future()

        async def _respond(_transport, request):
            assert str(request.url) == "https://agent.robinhood.com/mcp/trading"
            assert request.headers["Authorization"] == "Bearer synthetic-stage2"
            if request.method == "GET":
                assert scenario == "real-sdk-sse"
                assert "last-event-id" not in request.headers
                dispatches.append(("GET", None))
                return httpx2.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    stream=_HeldEventStream(),
                )
            assert request.method == "POST"
            message = json.loads(request.content)
            method = message["method"]
            cursor = message.get("params", {}).get("cursor")
            dispatches.append((method, cursor))
            headers: dict[str, str] = {}
            if method == "initialize":
                if scenario in (401, 403):
                    return httpx2.Response(scenario, content=b"synthetic-private-body")
                if scenario == "read-error":
                    raise httpx2.ReadError("synthetic-private-transport-message")
                if scenario == "redirect":
                    return httpx2.Response(307, headers={"Location": "/mcp/other"})
                if scenario == "real-sdk-sse":
                    headers["Mcp-Session-Id"] = "synthetic-session"
                result = {
                    "protocolVersion": "unsupported"
                    if scenario == "protocol"
                    else "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "synthetic", "version": "1"},
                }
            elif method == "notifications/initialized":
                return httpx2.Response(202)
            else:
                assert method == "tools/list"
                seen_protocol_headers.append(request.headers["MCP-Protocol-Version"])
                if scenario == "real-sdk-sse":
                    await sse_started.wait()
                if scenario == "list-error":
                    return httpx2.Response(
                        200,
                        json={
                            "jsonrpc": "2.0",
                            "id": message["id"],
                            "error": {
                                "code": -32603,
                                "message": "synthetic-private-rpc",
                            },
                        },
                    )
                assert cursor in {None, "page-two"}
                tools = [
                    {
                        "name": tool.name,
                        "inputSchema": tool.input_schema,
                        "outputSchema": tool.output_schema,
                    }
                    for tool in _complete_read_tools()
                ]
                result = (
                    {"tools": tools[2:]}
                    if cursor
                    else {
                        "tools": tools[:2],
                        "nextCursor": "page-two",
                    }
                )
            return httpx2.Response(
                200,
                headers=headers,
                json={"jsonrpc": "2.0", "id": message["id"], "result": result},
            )

        monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", _respond)

    @asynccontextmanager
    async def _fake_session_opener(oauth_auth, guard):
        seen_auth_types.append(type(oauth_auth))
        assert isinstance(oauth_auth, transport.Stage2TokenOnlyAuth)
        guard.begin_session()

        async def _send_wire(payload: dict[str, object]) -> None:
            req = _FakeHttpRequest(
                "POST",
                "https://agent.robinhood.com/mcp/trading",
                json_body=payload,
                headers={"Accept": "application/json, text/event-stream"},
            )
            flow = oauth_auth.async_auth_flow(req)
            authed = await flow.__anext__()
            assert authed.headers["Authorization"] == "Bearer tok-worker-e2e"
            await guard.before_http_request(authed)
            try:
                await flow.asend(_FakeHttpResponse(200))
            except StopAsyncIteration:
                pass

        await _send_wire(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        )
        await _send_wire({"jsonrpc": "2.0", "method": "notifications/initialized"})

        class _FakeClient:
            async def list_tools(self, *, cursor=None, params=None):
                del cursor, params
                await _send_wire(
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
                )
                return SimpleNamespace(tools=_complete_read_tools(), nextCursor=None)

        try:
            yield _FakeClient()
        finally:
            guard.close_session()

    # Patch only external I/O boundaries (pipe read/write, storage, MCP wire)
    # while running the real worker_entry.main -> guard -> _run_worker ->
    # build_stage2_metadata_worker_operation -> run_pm2a_metadata_worker_operation.
    _real_builder = worker_entry.build_stage2_metadata_worker_operation
    monkeypatch.setattr(sys, "executable", runtime.direct_executable)
    monkeypatch.setattr(
        worker_entry, "_read_single_frame", lambda _h, _m, _d: encoded_request
    )
    monkeypatch.setattr(
        worker_entry,
        "_write_one_frame",
        lambda _h, payload, _m, _d: captured_reply.append(payload),
    )
    monkeypatch.setattr(
        worker_entry,
        "build_stage2_metadata_worker_operation",
        lambda: _real_builder(
            storage_factory=(
                _FakeStorage
                if scenario == "injected"
                else lambda: WindowsOAuthStorage(native_api=_SyntheticCredentialApi())
            ),
            session_opener=_fake_session_opener if scenario == "injected" else None,
            last_written_reader=lambda _t: datetime(
                2026, 12, 5, 16 if scenario == "expired" else 18, 0, 0, tzinfo=UTC
            ),
            now_utc=lambda: datetime(2026, 12, 5, 18, 1, 0, tzinfo=UTC),
            monotonic_ns=time.monotonic_ns,
        ),
    )

    argv = [
        "--request-handle",
        "101",
        "--reply-handle",
        "102",
        "--source-root",
        runtime.source_root,
        "--entry-sha256",
        entry_sha256,
        "--executable-sha256",
        runtime.executable_sha256,
        "--runtime-fingerprint",
        runtime.fingerprint,
        "--launcher-executable",
        runtime.launcher_executable,
        "--python-version",
        runtime.python_version,
        "--deadline-monotonic-ns",
        str(deadline_ns),
        "--no-loopback-listener",
        "--stage2-metadata-operation",
    ]
    for root in roots:
        argv.extend(["--trusted-import-root", root])

    saved_path = list(sys.path)
    saved_meta_path = list(sys.meta_path)
    try:
        # 1. Without --stage2-metadata-operation, worker_entry.main stays inert.
        inert_argv = [a for a in argv if a != "--stage2-metadata-operation"]
        assert worker_entry.main(inert_argv) == 2

        # 2. With --stage2-metadata-operation, real composition executes cleanly.
        assert worker_entry.main(argv) == 0
        # Verify closure guard was actually installed on sys.meta_path.
        assert any(
            type(finder).__name__ == "_Stage2ClosureGuard" for finder in sys.meta_path
        )
        # Verify unallowlisted module is blocked by installed guard.
        with pytest.raises(ModuleNotFoundError):
            __import__("pip")
    finally:
        sys.path[:] = saved_path
        sys.meta_path[:] = saved_meta_path

    assert seen_auth_types == (
        [transport.Stage2TokenOnlyAuth] if scenario == "injected" else []
    )
    assert len(captured_reply) == 1
    assert b"synthetic-private" not in captured_reply[0]
    assert b"synthetic-stage2" not in captured_reply[0]
    reply = worker_contract.decode_metadata_worker_reply(captured_reply[0])
    assert reply.attempt_id == _ATTEMPT_ID
    assert reply.outcome.reason == expected_reason
    if expected_reason == "SCHEMAS_CAPTURED_FOR_REVIEW_ONLY":
        assert reply.outcome.status == "CAPTURED_FOR_REVIEW"
        assert reply.outcome.provider_attempts_complete
        if scenario != "injected":
            assert [call for call in dispatches if call[0] != "GET"] == [
                ("initialize", None),
                ("notifications/initialized", None),
                ("tools/list", None),
                ("tools/list", "page-two"),
            ]
            assert dispatches.count(("GET", None)) == (scenario == "real-sdk-sse")
            assert seen_protocol_headers == ["2025-03-26", "2025-03-26"]
            assert reply.outcome.tools_list_call_attempts == 2
            assert reply.outcome.tools_list_pages_received == 2
    else:
        assert reply.outcome.status == "AMBIGUOUS"
        assert not reply.outcome.provider_attempts_complete
        assert reply.outcome.tools_list_pages_received == 0
        assert reply.outcome.session_contexts_opened == (scenario == "list-error")
        if scenario != "list-error":
            assert dispatches == (
                [] if scenario == "expired" else [("initialize", None)]
            )


def test_account_scope_raw_schema_aliases_and_terminal_constraints() -> None:
    tools = {item["name"]: item for item in _account_scope_tools()}
    assert worker_entry._account_scope_raw_schema_facts(tools)

    positions_next = tools["get_equity_positions"]["outputSchema"]["properties"][
        "data"
    ]["properties"]["next"]
    positions_next["type"] = "string"
    positions_next["minLength"] = 1
    assert not worker_entry._account_scope_raw_schema_facts(tools)

    tools = {item["name"]: item for item in _account_scope_tools()}
    tools["get_equity_quotes"]["inputSchema"]["properties"]["symbols"]["minItems"] = 0
    assert worker_entry._account_scope_raw_schema_facts(tools)

    tools = {item["name"]: item for item in _account_scope_tools()}
    tools["get_equity_quotes"]["inputSchema"]["properties"]["symbols"]["minItems"] = 2
    assert not worker_entry._account_scope_raw_schema_facts(tools)

    tools = {item["name"]: item for item in _account_scope_tools()}
    order_properties = tools["get_equity_orders"]["outputSchema"]["properties"]["data"][
        "properties"
    ]["orders"]["items"]["properties"]
    del order_properties["executions"]
    assert not worker_entry._account_scope_raw_schema_facts(tools)


def test_account_scope_cursor_terminal_value_must_match_exact_schema_type() -> None:
    tool = _account_scope_tools()[2]
    assert worker_entry._account_scope_cursor_value_allowed(tool, "opaque-cursor")
    assert worker_entry._account_scope_cursor_value_allowed(tool, None)
    schema = tool["outputSchema"]["properties"]["data"]["properties"]["next"]
    schema["type"] = "string"
    schema["minLength"] = 0
    assert worker_entry._account_scope_cursor_value_allowed(tool, "")
    assert not worker_entry._account_scope_cursor_value_allowed(tool, None)
    schema["minLength"] = 1
    assert not worker_entry._account_scope_cursor_value_allowed(tool, "")

    schema["minLength"] = 0
    schema["pattern"] = "^.+$"
    assert not worker_entry._account_scope_cursor_value_allowed(tool, "")
    assert not worker_entry._account_scope_raw_schema_facts(
        {item["name"]: item for item in _account_scope_tools()} | {tool["name"]: tool}
    )

    # Optional non-nullable string `next` in a closed schema allows key omission
    # (_MISSING_ACCOUNT_SCOPE_VALUE) while still rejecting explicit JSON null.
    omittable_tool = _account_scope_tools()[2]
    data_schema = omittable_tool["outputSchema"]["properties"]["data"]
    data_schema["properties"]["next"] = {"type": "string"}
    data_schema.pop("required", None)
    assert worker_entry._account_scope_cursor_omission_allowed(omittable_tool)
    assert worker_entry._account_scope_cursor_value_allowed(
        omittable_tool, worker_entry._MISSING_ACCOUNT_SCOPE_VALUE
    )
    assert not worker_entry._account_scope_cursor_value_allowed(omittable_tool, None)

    # Required `next` or open `additionalProperties` rejects key omission.
    data_schema["required"] = ["positions", "next"]
    assert not worker_entry._account_scope_cursor_omission_allowed(omittable_tool)
    assert not worker_entry._account_scope_cursor_value_allowed(
        omittable_tool, worker_entry._MISSING_ACCOUNT_SCOPE_VALUE
    )
    data_schema.pop("required", None)
    data_schema["additionalProperties"] = True
    assert not worker_entry._account_scope_cursor_omission_allowed(omittable_tool)


def test_account_scope_worker_requires_issued_on_time_source_witness_before_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source()
    reservation = custody.PMAccountScopeAttemptReservation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        selected_account_fingerprint="e" * 64,
        source=source,
        attempt_directory=tmp_path,
        attempt_record_sha256="f" * 64,
    )
    storage_constructions: list[int] = []
    operation = worker_entry.build_account_scope_worker_operation(
        storage_factory=lambda: storage_constructions.append(1),
        monotonic_ns=lambda: 500,
    )

    bypass_witness = SimpleNamespace(deadline_monotonic_ns=600)
    bypassed = operation(reservation, 600, bypass_witness)
    assert bypassed.reason == "WORKER_RESULT_INVALID"
    assert storage_constructions == []

    monkeypatch.setattr(
        worker_contract,
        "_valid_account_scope_reservation",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        worker_contract,
        "_pm_account_scope_worker_claim_sha256_from_parent_witness",
        lambda _reservation: "1" * 64,
    )
    late_witness = worker_contract._AccountScopeWorkerSourceWitness(
        attempt_id=reservation.attempt_id,
        expected_source_head=reservation.expected_source_head,
        expected_source_tree=reservation.expected_source_tree,
        source_certification_run_id=_SOURCE_RUN_ID,
        selected_account_fingerprint=reservation.selected_account_fingerprint,
        attempt_record_sha256=reservation.attempt_record_sha256,
        worker_claim_sha256="1" * 64,
        deadline_monotonic_ns=500,
        source_root=source.repository,
        runtime_fingerprint="2" * 64,
        entry_sha256="3" * 64,
        executable_sha256="4" * 64,
        parent_source_verified=True,
        _issuer=worker_contract._WORKER_WITNESS_ISSUER,
    )
    late = operation(reservation, 500, late_witness)
    assert late.reason == "ACCOUNT_SCOPE_DEADLINE_EXCEEDED"
    assert storage_constructions == []


def _test_account_scope_offline_real_sdk_json_session_uses_all_five_shapes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise the installed SDK against intercepted JSON-only HTTP responses."""
    httpx2 = importlib.import_module("httpx2")
    selected = "SYNTHETIC-ACCOUNT-0001"
    other = "SYNTHETIC-ACCOUNT-0002"
    fingerprint = hashlib.sha256(selected.encode()).hexdigest()
    now = datetime(2026, 12, 6, 23, 0, 0, tzinfo=UTC)
    session_id = "synthetic-account-scope-session"
    dispatches: list[tuple[str, object]] = []
    calls: list[tuple[str, dict[str, object]]] = []
    tool_specs = _account_scope_tools()
    quote_stamp = now.isoformat()
    payloads = {
        "get_accounts": {
            "data": {
                "accounts": [
                    {"account_number": selected, "agentic_allowed": True},
                    {"account_number": other, "agentic_allowed": True},
                ]
            }
        },
        "get_portfolio": {
            "data": {
                "currency": "USD",
                "total_value": "5000.00",
                "cash": "3000.00",
                "equity_value": "2000.00",
                "buying_power": {
                    "display_currency": "USD",
                    "buying_power": "3000.00",
                    "unleveraged_buying_power": "3000.00",
                },
            }
        },
        "get_equity_positions": {
            "data": {
                "positions": [
                    {
                        "symbol": "SPY",
                        "quantity": "2",
                        "shares_available_for_sells": "1",
                        "average_buy_price": "100.25",
                        "type": "long",
                        "asset_type": "equity",
                    }
                ],
                "next": None,
            }
        },
        "get_equity_orders": {"data": {"orders": [], "next": None}},
        "get_equity_quotes": {
            "data": {
                "results": [
                    {
                        "quote": {
                            "symbol": "SPY",
                            "state": "active",
                            "has_traded": True,
                            "adjusted_previous_close": "100.00",
                            "previous_close": "100.00",
                            "ask_price": "101.00",
                            "bid_price": "99.00",
                            "last_trade_price": "100.00",
                            "last_non_reg_trade_price": None,
                            "venue_ask_time": quote_stamp,
                            "venue_bid_time": quote_stamp,
                            "venue_last_trade_time": quote_stamp,
                            "venue_last_non_reg_trade_time": None,
                        }
                    }
                ]
            }
        },
    }

    async def dispatch(_transport, request):
        assert str(request.url) == "https://agent.robinhood.com/mcp/trading"
        assert request.headers["Authorization"] == "Bearer synthetic-account-token"
        assert request.headers["Accept-Encoding"] == "identity"
        assert request.method == "POST"
        message = json.loads(request.content)
        method = message["method"]
        if method == "initialize":
            headers = {"Mcp-Session-Id": session_id}
            result = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "synthetic", "version": "1"},
            }
        elif method == "notifications/initialized":
            dispatches.append((method, None))
            return httpx2.Response(202, headers={"Mcp-Session-Id": session_id})
        elif method == "tools/list":
            dispatches.append((method, message.get("params", {}).get("cursor")))
            result = {"tools": tool_specs}
            headers = {"Mcp-Session-Id": session_id}
        else:
            assert method == "tools/call"
            name = message["params"]["name"]
            assert message["params"].get("_meta") == {}
            arguments = message["params"]["arguments"]
            dispatches.append((name, dict(arguments)))
            calls.append((name, dict(arguments)))
            result = {
                "content": [{"type": "text", "text": "synthetic"}],
                "structuredContent": payloads[name],
            }
            headers = {"Mcp-Session-Id": session_id}
        return httpx2.Response(
            200,
            headers=headers,
            json={"jsonrpc": "2.0", "id": message["id"], "result": result},
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", dispatch)

    fixture_baseline = tuple(
        (
            tool["name"],
            hashlib.sha256(
                json.dumps(
                    tool["inputSchema"],
                    ensure_ascii=True,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode()
            ).hexdigest(),
            hashlib.sha256(
                json.dumps(
                    tool["outputSchema"],
                    ensure_ascii=True,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode()
            ).hexdigest(),
        )
        for tool in tool_specs
    )

    def fixture_fingerprint_match(result) -> bool:
        return custody.account_scope_schema_fingerprints_match(
            result,
            approved_baseline=fixture_baseline,
        )

    class _Storage:
        async def get_tokens(self):
            return SimpleNamespace(
                access_token="synthetic-account-token",
                token_type="Bearer",
                expires_in=3600,
            )

    oauth = transport.Stage2TokenOnlyAuth(
        _Storage(),
        last_written_reader=lambda _target: now - timedelta(seconds=30),
        now_utc=lambda: now,
    )
    guard = transport.AccountScopeWireGuard(
        deadline_monotonic_ns=time.monotonic_ns() + 30_000_000_000,
        monotonic_ns=time.monotonic_ns,
    )
    account_summary = [0, 0]
    outcome = asyncio.run(
        worker_entry._observe_account_scope_session(
            oauth,
            transport.open_account_scope_robinhood_client,
            guard,
            fingerprint,
            guard._deadline_ns,
            time.monotonic_ns,
            lambda: now,
            SchemaQualificationStatus,
            qualify_current_read_schemas,
            fixture_fingerprint_match,
            custody.account_scope_schema_facts_compatible,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).observe_account_scope,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).AccountScopeObservationError,
            transport.AccountScopeTransportRejected,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).select_account,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).account_scope_next_cursor,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).position_page_symbols,
            custody.PMAccountScopeAttemptOutcome,
            account_summary,
        )
    )

    assert outcome.status == "CAPTURED_FOR_REVIEW", (
        outcome.reason,
        guard.failure_reason,
        calls,
        dispatches,
    )
    assert outcome.schema_status == "MATCHED"
    assert outcome.schema_counts_exact is True
    assert outcome.account_selection_bound is True
    assert outcome.raw_response_correlation_status == "VERIFIED_FOR_RECEIVED_RESPONSES"
    assert outcome.account_call_attempts == outcome.account_responses == 1
    assert outcome.portfolio_call_attempts == outcome.portfolio_responses == 1
    assert outcome.position_call_attempts == outcome.position_responses == 1
    assert outcome.order_call_attempts == outcome.order_responses == 1
    assert outcome.quote_call_attempts == outcome.quote_responses == 1
    assert [name for name, _ in calls] == [
        "get_accounts",
        "get_portfolio",
        "get_equity_positions",
        "get_equity_orders",
        "get_equity_quotes",
    ]
    assert calls[0] == ("get_accounts", {})
    assert all(
        arguments.get("account_number") == selected
        for name, arguments in calls
        if name in {"get_portfolio", "get_equity_positions", "get_equity_orders"}
    )
    assert calls[-1] == ("get_equity_quotes", {"symbols": ["SPY"]})
    assert all(method != "GET" for method, _ in dispatches)
    assert guard._server_session_id == session_id
    assert guard._session_closed is True
    assert selected not in repr(outcome)
    assert outcome.transport_diagnostics.session_response_validated is True
    assert outcome.transport_diagnostics.json_responses_validated == 7
    assert outcome.transport_diagnostics.sse_responses_validated == 0
    assert outcome.transport_diagnostics.validation_stage == "COMPLETE"


def _sse_envelope(
    payload: dict[str, object],
    *,
    sse_id: str = "sse-opaque-id",
    multiline: bool = False,
) -> bytes:
    raw = json.dumps(
        payload,
        indent=2 if multiline else None,
        separators=None if multiline else (",", ":"),
    ).encode("utf-8")
    data_lines = b"\r\n".join(b"data: " + line for line in raw.splitlines())
    return (
        b": keepalive\r\n"
        b"id: prime-0\r\n"
        b"retry: 2000\r\n\r\n"
        b"event: message\r\n"
        + f"id: {sse_id}\r\n".encode("ascii")
        + data_lines
        + b"\r\n\r\n"
    )


@pytest.mark.parametrize("mode", ["all_sse", "mixed_json_sse"])
def _test_account_scope_offline_real_sdk_sse_and_mixed_session(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real installed MCP SDK + httpx2 over intercepted POST SSE and mixed responses."""
    import httpx2

    from trading_bot.robinhood_mcp.current_read_schema_qualification import (
        SchemaQualificationStatus,
        qualify_current_read_schemas,
    )

    now = datetime(2026, 12, 6, 18, 0, 0, tzinfo=UTC)
    selected = "SYNTHETIC-ACCOUNT-SSE-001"
    fingerprint = hashlib.sha256(selected.encode("ascii")).hexdigest()
    session_id = "synthetic-sse-session-id"
    tool_specs = _account_scope_tools()
    payloads = {
        "get_accounts": {
            "data": {
                "accounts": [
                    {"account_number": selected, "agentic_allowed": True},
                ]
            }
        },
        "get_portfolio": {
            "data": {
                "account_number": None,
                "currency": "USD",
                "total_value": "1000.00",
                "cash": "250.00",
                "equity_value": "750.00",
                "buying_power": {
                    "display_currency": "USD",
                    "buying_power": "250.00",
                    "unleveraged_buying_power": "250.00",
                },
            }
        },
        "get_equity_positions": {
            "data": {
                "positions": [
                    {
                        "symbol": "SPY",
                        "quantity": "1",
                        "shares_available_for_sells": "1",
                        "type": "stock",
                        "average_buy_price": "500.00",
                    }
                ],
                "next": None,
            }
        },
        "get_equity_orders": {"data": {"orders": [], "next": None}},
        "get_equity_quotes": {
            "data": {
                "results": [
                    {
                        "quote": {
                            "symbol": "SPY",
                            "has_traded": True,
                            "adjusted_previous_close": "499.00",
                            "ask_price": "501.00",
                            "bid_price": "500.00",
                            "last_trade_price": "500.50",
                            "previous_close": "499.00",
                            "state": "active",
                            "venue_ask_time": "2026-12-06T17:59:00Z",
                            "venue_bid_time": "2026-12-06T17:59:00Z",
                            "venue_last_trade_time": "2026-12-06T17:59:00Z",
                        }
                    }
                ]
            }
        },
    }
    dispatches: list[tuple[str, object]] = []
    calls: list[tuple[str, dict[str, object]]] = []

    async def dispatch(self, request):
        assert request.method == "POST"
        assert "last-event-id" not in {k.casefold() for k in request.headers}
        assert str(request.url) == transport.ROBINHOOD_TRADING_MCP_URL
        body = json.loads((await request.aread()).decode("utf-8"))
        method = body["method"]
        if method == "initialize":
            dispatches.append((method, None))
            result = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "synthetic-sse", "version": "1.0"},
            }
            use_sse = True
        elif method == "notifications/initialized":
            dispatches.append((method, None))
            return httpx2.Response(202, headers={"Mcp-Session-Id": session_id})
        elif method == "tools/list":
            dispatches.append((method, body.get("params", {}).get("cursor")))
            result = {"tools": tool_specs}
            use_sse = mode == "all_sse"
        else:
            assert method == "tools/call"
            name = body["params"]["name"]
            arguments = body["params"]["arguments"]
            dispatches.append((name, dict(arguments)))
            calls.append((name, dict(arguments)))
            result = {
                "content": [{"type": "text", "text": "synthetic"}],
                "structuredContent": payloads[name],
            }
            use_sse = mode == "all_sse" or name in {
                "get_accounts",
                "get_equity_positions",
                "get_equity_quotes",
            }
        rpc_response = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        if use_sse:
            return httpx2.Response(
                200,
                headers={
                    "Content-Type": "text/event-stream; charset=utf-8",
                    "Mcp-Session-Id": session_id,
                },
                content=_sse_envelope(
                    rpc_response,
                    sse_id=f"sse-evt-{len(dispatches)}",
                    multiline=len(dispatches) % 2 == 1,
                ),
            )
        return httpx2.Response(
            200,
            headers={"Mcp-Session-Id": session_id},
            json=rpc_response,
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", dispatch)
    fixture_baseline = tuple(
        (
            tool["name"],
            hashlib.sha256(
                json.dumps(
                    tool["inputSchema"],
                    ensure_ascii=True,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode()
            ).hexdigest(),
            hashlib.sha256(
                json.dumps(
                    tool["outputSchema"],
                    ensure_ascii=True,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode()
            ).hexdigest(),
        )
        for tool in tool_specs
    )

    class _Storage:
        async def get_tokens(self):
            return SimpleNamespace(
                access_token="synthetic-account-token",
                token_type="Bearer",
                expires_in=3600,
            )

    oauth = transport.Stage2TokenOnlyAuth(
        _Storage(),
        last_written_reader=lambda _target: now - timedelta(seconds=30),
        now_utc=lambda: now,
    )
    guard = transport.AccountScopeWireGuard(
        deadline_monotonic_ns=time.monotonic_ns() + 30_000_000_000,
        monotonic_ns=time.monotonic_ns,
    )
    account_summary = [0, 0]
    outcome = asyncio.run(
        worker_entry._observe_account_scope_session(
            oauth,
            transport.open_account_scope_robinhood_client,
            guard,
            fingerprint,
            guard._deadline_ns,
            time.monotonic_ns,
            lambda: now,
            SchemaQualificationStatus,
            qualify_current_read_schemas,
            lambda res: custody.account_scope_schema_fingerprints_match(
                res, approved_baseline=fixture_baseline
            ),
            custody.account_scope_schema_facts_compatible,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).observe_account_scope,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).AccountScopeObservationError,
            transport.AccountScopeTransportRejected,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).select_account,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).account_scope_next_cursor,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).position_page_symbols,
            custody.PMAccountScopeAttemptOutcome,
            account_summary,
        )
    )

    assert outcome.status == "CAPTURED_FOR_REVIEW", (
        outcome.reason,
        outcome.transport_diagnostics,
    )
    assert outcome.schema_status == "MATCHED"
    assert outcome.raw_response_correlation_status == "VERIFIED_FOR_RECEIVED_RESPONSES"
    assert [name for name, _ in calls] == [
        "get_accounts",
        "get_portfolio",
        "get_equity_positions",
        "get_equity_orders",
        "get_equity_quotes",
    ]
    diag = outcome.transport_diagnostics
    assert diag.session_response_validated is True
    assert diag.validation_stage == "COMPLETE"
    assert diag.rejection_detail == "NONE"
    if mode == "all_sse":
        assert diag.sse_responses_validated == 7
        assert diag.json_responses_validated == 0
    else:
        assert diag.sse_responses_validated == 4
        assert diag.json_responses_validated == 3
    assert selected not in repr(outcome)
    assert session_id not in repr(outcome)
    assert "sse-evt-" not in repr(outcome)


def _test_account_scope_offline_real_sdk_sse_wrong_id_and_schema_drift_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wrong raw SSE ID fails before SDK rewrite; schema drift stays distinct."""
    import httpx2

    from trading_bot.robinhood_mcp.current_read_schema_qualification import (
        SchemaQualificationStatus,
        qualify_current_read_schemas,
    )

    now = datetime(2026, 12, 6, 18, 0, 0, tzinfo=UTC)
    fingerprint = "b" * 64
    session_id = "synthetic-diag-session"

    class _Storage:
        async def get_tokens(self):
            return SimpleNamespace(
                access_token="synthetic-account-token",
                token_type="Bearer",
                expires_in=3600,
            )

    def _run_case(dispatch_fn, baseline_matcher):
        monkeypatch.setattr(
            httpx2.AsyncHTTPTransport, "handle_async_request", dispatch_fn
        )
        oauth = transport.Stage2TokenOnlyAuth(
            _Storage(),
            last_written_reader=lambda _target: now - timedelta(seconds=30),
            now_utc=lambda: now,
        )
        guard = transport.AccountScopeWireGuard(
            deadline_monotonic_ns=time.monotonic_ns() + 30_000_000_000,
            monotonic_ns=time.monotonic_ns,
        )
        return asyncio.run(
            worker_entry._observe_account_scope_session(
                oauth,
                transport.open_account_scope_robinhood_client,
                guard,
                fingerprint,
                guard._deadline_ns,
                time.monotonic_ns,
                lambda: now,
                SchemaQualificationStatus,
                qualify_current_read_schemas,
                baseline_matcher,
                custody.account_scope_schema_facts_compatible,
                importlib.import_module(
                    "trading_bot.portfolio_manager.account_scope_observation"
                ).observe_account_scope,
                importlib.import_module(
                    "trading_bot.portfolio_manager.account_scope_observation"
                ).AccountScopeObservationError,
                transport.AccountScopeTransportRejected,
                importlib.import_module(
                    "trading_bot.portfolio_manager.account_scope_observation"
                ).select_account,
                importlib.import_module(
                    "trading_bot.portfolio_manager.account_scope_observation"
                ).account_scope_next_cursor,
                importlib.import_module(
                    "trading_bot.portfolio_manager.account_scope_observation"
                ).position_page_symbols,
                custody.PMAccountScopeAttemptOutcome,
                [0, 0],
            )
        )

    async def wrong_sse_id_dispatch(self, request):
        body = json.loads((await request.aread()).decode("utf-8"))
        assert body["method"] == "initialize"
        # Raw JSON-RPC id is wrong ("forged-id"), even though SSE id matches request id.
        return httpx2.Response(
            200,
            headers={
                "Content-Type": "text/event-stream",
                "Mcp-Session-Id": session_id,
            },
            content=_sse_envelope(
                {
                    "jsonrpc": "2.0",
                    "id": "forged-id",
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "synthetic", "version": "1.0"},
                    },
                },
                sse_id=str(body["id"]),
            ),
        )

    wrong_id_outcome = _run_case(wrong_sse_id_dispatch, lambda _res: True)
    assert wrong_id_outcome.status == "AMBIGUOUS"
    assert wrong_id_outcome.reason == "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED"
    assert wrong_id_outcome.schema_status == "NOT_ATTEMPTED"
    assert wrong_id_outcome.tools_list_call_attempts == 0
    assert wrong_id_outcome.read_tool_call_count == 0
    assert wrong_id_outcome.transport_diagnostics.phase == "INITIALIZE"
    assert wrong_id_outcome.transport_diagnostics.session_response_validated is False
    assert wrong_id_outcome.transport_diagnostics.media_type_class == "SSE"
    assert (
        wrong_id_outcome.transport_diagnostics.rejection_detail == "JSONRPC_ID_MISMATCH"
    )

    tool_specs = _account_scope_tools()

    async def schema_drift_dispatch(self, request):
        body = json.loads((await request.aread()).decode("utf-8"))
        method = body["method"]
        if method == "initialize":
            return httpx2.Response(
                200,
                headers={
                    "Content-Type": "text/event-stream",
                    "Mcp-Session-Id": session_id,
                },
                content=_sse_envelope(
                    {
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "result": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "synthetic", "version": "1.0"},
                        },
                    }
                ),
            )
        if method == "notifications/initialized":
            return httpx2.Response(202, headers={"Mcp-Session-Id": session_id})
        assert method == "tools/list"
        return httpx2.Response(
            200,
            headers={
                "Content-Type": "text/event-stream",
                "Mcp-Session-Id": session_id,
            },
            content=_sse_envelope(
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"tools": tool_specs},
                }
            ),
        )

    drift_outcome = _run_case(schema_drift_dispatch, lambda _res: False)
    assert drift_outcome.status == "SCHEMA_MISMATCH"
    assert drift_outcome.reason == "APPROVED_SCHEMA_FINGERPRINT_MISMATCH"
    assert drift_outcome.read_tool_call_count == 0
    assert drift_outcome.transport_diagnostics.phase == "TOOLS_LIST"
    assert drift_outcome.transport_diagnostics.session_response_validated is True
    assert drift_outcome.transport_diagnostics.media_type_class == "SSE"
    assert drift_outcome.transport_diagnostics.validation_stage == "COMPLETE"
    assert drift_outcome.transport_diagnostics.rejection_detail == "NONE"


def _test_account_scope_offline_real_sdk_transport_failure_resets_prior_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transport error on a new request does not retain prior response diagnostics."""
    import httpx2

    from trading_bot.robinhood_mcp.current_read_schema_qualification import (
        SchemaQualificationStatus,
        qualify_current_read_schemas,
    )

    now = datetime(2026, 12, 6, 18, 0, 0, tzinfo=UTC)
    session_id = "synthetic-reset-session"

    async def dispatch(self, request):
        body = json.loads((await request.aread()).decode("utf-8"))
        method = body["method"]
        if method == "initialize":
            return httpx2.Response(
                200,
                headers={
                    "Content-Type": "text/event-stream; charset=utf-8",
                    "Mcp-Session-Id": session_id,
                },
                content=_sse_envelope(
                    {
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "result": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "synthetic", "version": "1.0"},
                        },
                    }
                ),
            )
        if method == "notifications/initialized":
            return httpx2.Response(202, headers={"Mcp-Session-Id": session_id})
        assert method == "tools/list"
        raise httpx2.ConnectError("secret-provider-reset-text")

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", dispatch)

    class _Storage:
        async def get_tokens(self):
            return SimpleNamespace(
                access_token="synthetic-account-token",
                token_type="Bearer",
                expires_in=3600,
            )

    oauth = transport.Stage2TokenOnlyAuth(
        _Storage(),
        last_written_reader=lambda _target: now - timedelta(seconds=30),
        now_utc=lambda: now,
    )
    guard = transport.AccountScopeWireGuard(
        deadline_monotonic_ns=time.monotonic_ns() + 30_000_000_000,
        monotonic_ns=time.monotonic_ns,
    )
    outcome = asyncio.run(
        worker_entry._observe_account_scope_session(
            oauth,
            transport.open_account_scope_robinhood_client,
            guard,
            "b" * 64,
            guard._deadline_ns,
            time.monotonic_ns,
            lambda: now,
            SchemaQualificationStatus,
            qualify_current_read_schemas,
            lambda _res: True,
            custody.account_scope_schema_facts_compatible,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).observe_account_scope,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).AccountScopeObservationError,
            transport.AccountScopeTransportRejected,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).select_account,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).account_scope_next_cursor,
            importlib.import_module(
                "trading_bot.portfolio_manager.account_scope_observation"
            ).position_page_symbols,
            custody.PMAccountScopeAttemptOutcome,
            [0, 0],
        )
    )
    assert outcome.status == "AMBIGUOUS"
    assert outcome.reason == "ACCOUNT_SCOPE_SESSION_FAILED"
    diag = outcome.transport_diagnostics
    assert diag.phase == "TOOLS_LIST"
    assert diag.session_response_validated is True
    assert diag.sse_responses_validated == 1
    assert diag.json_responses_validated == 0
    assert diag.http_status_class == "NONE"
    assert diag.media_type_class == "NONE"
    assert diag.content_encoding_class == "NONE"
    assert diag.observed_response_bytes == 0
    assert diag.observed_sse_events == 0
    assert diag.observed_sse_messages == 0
    assert diag.validation_stage == "HTTP_TRANSPORT"
    assert diag.rejection_detail == "HTTP_TRANSPORT_ERROR"
    assert diag.count_basis == "EXACT_LOCAL_OBSERVED"
    assert "secret-provider-reset-text" not in repr(outcome)


if all(importlib.util.find_spec(name) for name in ("httpx2", "mcp")):
    test_account_scope_offline_real_sdk_json_session_uses_all_five_shapes = (
        _test_account_scope_offline_real_sdk_json_session_uses_all_five_shapes
    )
    test_account_scope_offline_real_sdk_sse_and_mixed_session = (
        _test_account_scope_offline_real_sdk_sse_and_mixed_session
    )
    test_account_scope_offline_real_sdk_sse_wrong_id_and_schema_drift_diagnostics = (
        _test_account_scope_offline_real_sdk_sse_wrong_id_and_schema_drift_diagnostics
    )
    test_account_scope_offline_real_sdk_transport_failure_resets_prior_response = (
        _test_account_scope_offline_real_sdk_transport_failure_resets_prior_response
    )


@pytest.mark.parametrize("dependency", ["httpx2", "mcp"])
def test_account_scope_missing_sdk_dependency_fails_closed_without_session(
    dependency: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep dependency absence a closed, classified path in base test installs."""
    monkeypatch.setitem(sys.modules, dependency, None)
    guard = transport.AccountScopeWireGuard(
        deadline_monotonic_ns=time.monotonic_ns() + 30_000_000_000,
        monotonic_ns=time.monotonic_ns,
    )

    async def exercise() -> None:
        with pytest.raises(
            transport.AccountScopeTransportRejected,
            match="ACCOUNT_SCOPE_SESSION_FAILED",
        ):
            async with transport.open_account_scope_robinhood_client(object(), guard):
                pytest.fail("a session opened without its SDK")

    asyncio.run(exercise())
    assert guard.failure_reason == "ACCOUNT_SCOPE_SESSION_FAILED"
    assert guard.failed is True
    assert guard._session_closed is True
    assert guard.read_tool_call_count == 0
    assert guard.tools_list_attempts == 0


def test_stage2_operator_cli_supervisor_and_exact_owner_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5B & 5G: Stage 2 CLI/main -> supervisor factory + exact command parsing."""
    parser = op.build_argument_parser()
    parsed = parser.parse_args(
        [
            "--execute-pm2a-metadata",
            "--attempt-id",
            _ATTEMPT_ID,
            "--expected-source-head",
            _HEAD,
            "--expected-source-tree",
            _TREE,
            "--source-certification-run-id",
            str(_SOURCE_RUN_ID),
        ]
    )
    assert parsed.execute_pm2a_metadata is True
    assert parsed.attempt_id == _ATTEMPT_ID
    assert parsed.source_certification_run_id == _SOURCE_RUN_ID

    with pytest.raises(SystemExit):
        op.main(
            [
                "--attempt-id",
                _ATTEMPT_ID,
                "--expected-source-head",
                _HEAD,
                "--expected-source-tree",
                _TREE,
                "--source-certification-run-id",
                str(_SOURCE_RUN_ID),
            ]
        )

    runtime = _runtime(tmp_path)
    out = io.StringIO()
    seen: list[dict[str, object]] = []

    def _fake_supervise(**kwargs):
        seen.append(kwargs)
        return metadata.MetadataObservationResult(
            status=metadata.MetadataObservationStatus.SCHEMA_INCOMPLETE,
            reason="REQUIRED_READ_TOOL_MISSING",
            evidence_file=tmp_path / "evidence.json",
            evidence_sha256="2" * 64,
            completion_receipt_file=tmp_path / "receipt.json",
            completion_receipt_sha256="3" * 64,
        )

    code = op.run_operator(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        runtime=runtime,
        cold_source_check=lambda **_kw: SimpleNamespace(
            status=custody.PM2AMetadataPreparationStatus.READY,
            reason="READY",
            session=object(),
        ),
        supervisor=_fake_supervise,
        stream=out,
    )
    assert code == 2
    assert len(seen) == 1
    assert callable(seen[0]["native_api_factory"])
    payload = json.loads(out.getvalue())
    assert payload["status"] == "SCHEMA_INCOMPLETE"
    assert payload["reason"] == "REQUIRED_READ_TOOL_MISSING"


def test_account_scope_cli_requires_interactive_consent_before_operator_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(op.sys, "platform", "win32")
    runtime = _runtime(tmp_path)
    monkeypatch.setattr(
        op.WindowsPythonRuntimeIdentity,
        "from_current_process",
        lambda **_kwargs: runtime,
    )
    monkeypatch.setattr(op, "stage2_metadata_trusted_import_roots", lambda **_kw: ())
    operator_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        op,
        "run_account_scope_operator",
        lambda **kwargs: operator_calls.append(kwargs) or 0,
    )
    args = [
        "--execute-pm-account-scope",
        "--selected-account-fingerprint",
        "a" * 64,
        "--attempt-id",
        _ATTEMPT_ID,
        "--expected-source-head",
        _HEAD,
        "--expected-source-tree",
        _TREE,
        "--source-certification-run-id",
        str(_SOURCE_RUN_ID),
    ]

    noninteractive_out = io.StringIO()
    monkeypatch.setattr(op.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    monkeypatch.setattr(op.sys, "stdout", noninteractive_out)
    assert op.main(args) == 2
    assert json.loads(noninteractive_out.getvalue())["status"] == "CONSENT_REQUIRED"
    assert operator_calls == []

    declined_out = io.StringIO()
    monkeypatch.setattr(op.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(op.sys, "stdout", declined_out)
    monkeypatch.setattr("builtins.input", lambda _prompt: "decline")
    assert op.main(args) == 2
    assert json.loads(declined_out.getvalue())["status"] == "CONSENT_REQUIRED"
    assert operator_calls == []

    accepted_out = io.StringIO()
    monkeypatch.setattr(op.sys, "stdout", accepted_out)
    monkeypatch.setattr(
        "builtins.input", lambda _prompt: op._ACCOUNT_SCOPE_CONSENT_PHRASE
    )
    assert op.main(args) == 0
    assert operator_calls[0]["selected_account_fingerprint"] == "a" * 64
    assert operator_calls[0]["owner_consent"] is True


def test_account_scope_operator_emits_sanitized_transport_diagnostics(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    out = io.StringIO()
    diagnostics = custody.PMAccountScopeTransportDiagnostics(
        phase="INITIALIZE",
        session_response_validated=False,
        http_status_class="HTTP_200",
        media_type_class="UNSUPPORTED",
        content_encoding_class="IDENTITY",
        validation_stage="RESPONSE_HEADERS",
        rejection_detail="UNSUPPORTED_MEDIA_TYPE",
        count_basis="EXACT_LOCAL_OBSERVED",
        observed_response_bytes=0,
        observed_sse_events=0,
        observed_sse_messages=0,
        json_responses_validated=0,
        sse_responses_validated=0,
    )

    def _fake_supervise(**_kwargs):
        return custody.PMAccountScopeAttemptResult(
            status=custody.PMAccountScopeResultStatus.AMBIGUOUS,
            reason="ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
            evidence_file=tmp_path / "evidence.json",
            evidence_sha256="2" * 64,
            receipt_file=None,
            receipt_sha256=None,
            verified_receipt=None,
            transport_diagnostics=diagnostics,
        )

    code = op.run_account_scope_operator(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        selected_account_fingerprint="a" * 64,
        owner_consent=True,
        runtime=runtime,
        cold_source_check=lambda **_kw: SimpleNamespace(
            status=custody.PMAccountScopePreparationStatus.READY,
            reason="READY",
            session=object(),
        ),
        supervisor=_fake_supervise,
        stream=out,
    )
    assert code == 2
    emitted = json.loads(out.getvalue())
    assert emitted["status"] == "AMBIGUOUS"
    assert emitted["reason"] == "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
    assert emitted["transport_diagnostics"] == diagnostics.to_dict()
