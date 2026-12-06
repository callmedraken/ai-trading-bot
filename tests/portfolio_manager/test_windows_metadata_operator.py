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
