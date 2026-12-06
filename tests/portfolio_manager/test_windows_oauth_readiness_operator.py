from __future__ import annotations

import asyncio
import importlib
import io
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from trading_bot.portfolio_manager import (
    qualification_attempt as custody,
)
from trading_bot.portfolio_manager import (
    windows_oauth_readiness_operator as op,
)
from trading_bot.portfolio_manager.windows_metadata_native import (
    WindowsPythonRuntimeIdentity,
)
from trading_bot.portfolio_manager.windows_metadata_transport import (
    LoopbackEndpoint,
    MetadataTransportRejected,
)
from trading_bot.robinhood_mcp import sdk_transport as real_sdk_transport
from trading_bot.robinhood_mcp import windows_oauth as real_windows_oauth

_HEAD = "a" * 40
_TREE = "b" * 40
_ATTEMPT_ID = "e" * 32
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
        self.content = (
            json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        )


class _FakeHttpResponse:
    def __init__(
        self,
        status_code: int,
        *,
        json_body: dict[str, object] | None = None,
        text: str | None = None,
    ) -> None:
        self.status_code = status_code
        if json_body is not None:
            self.text = json.dumps(json_body)
            self.content = self.text.encode("utf-8")
        else:
            self.text = text or ""
            self.content = self.text.encode("utf-8")


def _runtime(tmp_path: Path) -> WindowsPythonRuntimeIdentity:
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    return WindowsPythonRuntimeIdentity(
        direct_executable=str(Path(sys.executable).resolve(strict=True)),
        launcher_executable=str(Path(sys.executable).resolve(strict=True)),
        executable_sha256="1" * 64,
        python_version="3.14.3",
        source_root=str(tmp_path.resolve(strict=True)),
        trusted_import_roots=(str(src.resolve(strict=True)),),
    )


def _ready_cold(**_kwargs):
    return SimpleNamespace(
        status=custody.PM2AMetadataPreparationStatus.READY,
        reason="READY",
        session=object(),
    )


class _FakeOAuthStorage:
    def __init__(self, *, tokens=None, client_info=None) -> None:
        self._tokens = tokens
        self._client_info = client_info

    async def get_tokens(self):
        return self._tokens

    async def set_tokens(self, tokens) -> None:
        self._tokens = tokens

    async def get_client_info(self):
        return self._client_info

    async def set_client_info(self, client_info) -> None:
        self._client_info = client_info


def test_stage1_default_composition_exercises_real_factory_and_storage_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5A: CLI/main -> run_oauth_readiness -> default challenge -> real factory."""
    monkeypatch.setattr(op, "_resolve_attempt_root", lambda: tmp_path)
    monkeypatch.setattr(op, "prepare_pm2a_metadata_cold_source", _ready_cold)

    # Preserve real create_windows_robinhood_oauth_factory signature; stub only
    # the lower-level SDK/storage/HTTP/browser boundaries inside windows_oauth.
    captured_factory_calls: list[dict[str, object]] = []
    fake_storage = _FakeOAuthStorage(
        tokens=SimpleNamespace(
            access_token="tok-stage1-secret-value",
            token_type="Bearer",
            expires_in=3600,
            refresh_token="ref-stage1-secret-value",
        ),
        client_info=SimpleNamespace(client_id="client-123"),
    )

    try:
        httpx2_mod = importlib.import_module("httpx2")
        auth_base: type = httpx2_mod.Auth
    except ModuleNotFoundError:
        httpx2_mod = ModuleType("httpx2")

        class _StubAuth:
            pass

        httpx2_mod.Auth = _StubAuth
        auth_base = _StubAuth
        monkeypatch.setitem(sys.modules, "httpx2", httpx2_mod)

    def _fake_sdk_factory(*, storage, redirect_handler, callback_handler, **_kw):
        captured_factory_calls.append(
            {
                "storage": storage,
                "redirect_handler": redirect_handler,
                "callback_handler": callback_handler,
            }
        )

        class _PassThroughAuth(auth_base):
            async def async_auth_flow(self, request):
                request.headers["Authorization"] = "Bearer tok-stage1-secret-value"
                yield request

        return lambda: _PassThroughAuth()

    monkeypatch.setattr(real_windows_oauth, "WindowsOAuthStorage", lambda: fake_storage)
    monkeypatch.setattr(
        real_sdk_transport,
        "create_robinhood_oauth_factory",
        _fake_sdk_factory,
    )
    monkeypatch.setattr(
        op,
        "read_windows_credential_last_written_utc",
        lambda _target: datetime.now(UTC),
    )

    seen_requests: list[tuple[str, str, dict[str, object]]] = []

    class _FakeAsyncClient:
        def __init__(self, *, auth, timeout, follow_redirects, event_hooks):
            assert isinstance(auth, auth_base)
            assert 0 < timeout <= op.OAUTH_CALLBACK_TIMEOUT_SECONDS
            assert follow_redirects is False
            self._hooks = event_hooks["request"]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def post(self, url, *, json: dict[str, object], headers: dict[str, str]):
            del headers
            req = _FakeHttpRequest("POST", url, json_body=json)
            for hook in self._hooks:
                await hook(req)
            seen_requests.append(("POST", url, json))
            return _FakeHttpResponse(
                200,
                json_body={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "serverInfo": {"name": "robinhood-mcp"},
                    },
                },
            )

    monkeypatch.setattr(httpx2_mod, "AsyncClient", _FakeAsyncClient, raising=False)

    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    monkeypatch.setattr(sys, "platform", "win32")

    code = op.main(
        [
            "--execute-oauth-readiness",
            "--owner-consent",
            "--attempt-id",
            _ATTEMPT_ID,
            "--expected-source-head",
            _HEAD,
            "--expected-source-tree",
            _TREE,
            "--source-certification-run-id",
            str(_SOURCE_RUN_ID),
            "--callback-port",
            "8765",
        ]
    )
    assert code == 0
    assert len(captured_factory_calls) == 1
    assert len(seen_requests) == 1
    assert seen_requests[0][1] == op.ROBINHOOD_MCP_ORIGIN
    assert seen_requests[0][2]["method"] == "initialize"

    raw_output = buf.getvalue()
    assert "tok-stage1-secret-value" not in raw_output
    assert "ref-stage1-secret-value" not in raw_output
    payload = json.loads(raw_output)
    assert payload["status"] == "READY"
    assert payload["initialize_protocol_verified"] is True
    assert payload["protocol_version"] == "2025-03-26"
    assert payload["token_stored"] is True
    assert payload["client_info_stored"] is True
    assert payload["token_expires_in_seconds"] == 3600
    assert payload["freshness_basis"] == (
        "WINDOWS_CREDENTIAL_LAST_WRITTEN_PLUS_EXPIRES_IN"
    )
    assert payload["destination_policy_scope"] == (
        "HTTPX_CLIENT_REQUEST_HOOK_AND_CALLBACK_URI_ONLY_"
        "EXTERNAL_BROWSER_NAVIGATION_UNCONSTRAINED"
    )
    assert payload["browser_termination"] == "NOT_CLAIMED"
    assert payload["effects"] == {
        "challenge_attempts": 1,
        "tools_list_calls": 0,
        "tools_call_attempts": 0,
    }
    assert Path(payload["attempt_file"]).is_file()
    assert Path(payload["evidence_file"]).is_file()

    # Create-once attempt custody: re-running same attempt_id is blocked.
    buf2 = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf2)
    code2 = op.main(
        [
            "--execute-oauth-readiness",
            "--owner-consent",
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
    assert code2 == 2
    assert json.loads(buf2.getvalue())["status"] == "ATTEMPT_ALREADY_CONSUMED"


def test_stage1_http_200_without_valid_initialize_json_is_rejected() -> None:
    bad_empty = _FakeHttpResponse(200, text="ok")
    assert op._parse_initialize_protocol_response(bad_empty) is None
    bad_error = _FakeHttpResponse(
        200, json_body={"jsonrpc": "2.0", "id": 1, "error": {"code": -32600}}
    )
    assert op._parse_initialize_protocol_response(bad_error) is None
    sse_body = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26"}}\n\n'
    )
    good_sse = _FakeHttpResponse(200, text=sse_body)
    assert op._parse_initialize_protocol_response(good_sse) == "2025-03-26"


def test_stage1_wire_hook_rejects_tools_list_and_unapproved_hosts() -> None:
    hook = op._stage1_initialize_only_request_hook(op.ROBINHOOD_MCP_ORIGIN)
    bad_method = _FakeHttpRequest(
        "POST",
        op.ROBINHOOD_MCP_ORIGIN,
        json_body={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    )
    with pytest.raises(MetadataTransportRejected):
        asyncio.run(hook(bad_method))

    bad_host = _FakeHttpRequest("GET", "https://evil.example.com/oauth")
    with pytest.raises(MetadataTransportRejected):
        asyncio.run(hook(bad_host))


def test_stage1_outcomes_distinguish_consent_cancellation_storage_and_ambiguity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(op, "_resolve_attempt_root", lambda: tmp_path)
    runtime = _runtime(tmp_path)
    ep = LoopbackEndpoint(address="127.0.0.1", port=8765, path="/robinhood/callback")

    # 1. Missing consent blocks before attempt reservation.
    res = op.run_oauth_readiness(
        attempt_id="1" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        runtime=runtime,
        loopback_endpoint=ep,
        owner_consent=False,
        cold_source_check=_ready_cold,
    )
    assert res.status is op.OAuthReadinessStatus.CONSENT_REQUIRED
    assert res.attempt_file is None

    # 2. Missing token after initialize -> AMBIGUOUS (partial write possible).
    res_ambig = op.run_oauth_readiness(
        attempt_id="2" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        runtime=runtime,
        loopback_endpoint=ep,
        owner_consent=True,
        cold_source_check=_ready_cold,
        oauth_challenge_runner=lambda **_kw: op.OAuthChallengeObservation(
            initialize_protocol_verified=True,
            protocol_version="2025-03-26",
            token_stored=False,
            client_info_stored=True,
            token_expires_in_seconds=None,
            credential_last_written_utc=None,
            freshness_basis="STORAGE_VERIFICATION_INCOMPLETE",
            refresh_token_present=False,
        ),
    )
    assert res_ambig.status is op.OAuthReadinessStatus.AMBIGUOUS
    assert res_ambig.partial_credential_write_possible is True
    assert res_ambig.ambiguous_effect_possible is True
    assert res_ambig.evidence_file is not None

    # 3. Owner cancellation -> OAUTH_CANCELLED with partial write possible.
    def _interrupt(**_kw):
        raise KeyboardInterrupt

    res_cancel = op.run_oauth_readiness(
        attempt_id="3" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        runtime=runtime,
        loopback_endpoint=ep,
        owner_consent=True,
        cold_source_check=_ready_cold,
        oauth_challenge_runner=_interrupt,
    )
    assert res_cancel.status is op.OAuthReadinessStatus.OAUTH_CANCELLED
    assert res_cancel.partial_credential_write_possible is True
    assert res_cancel.browser_termination == "NOT_CLAIMED"

    # 4. WindowsOAuthStorageError -> CREDENTIAL_STORAGE_FAILED.
    def _storage_err(**_kw):
        raise real_windows_oauth.WindowsOAuthStorageError("write failed")

    res_storage = op.run_oauth_readiness(
        attempt_id="4" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        runtime=runtime,
        loopback_endpoint=ep,
        owner_consent=True,
        cold_source_check=_ready_cold,
        oauth_challenge_runner=_storage_err,
    )
    assert res_storage.status is op.OAuthReadinessStatus.CREDENTIAL_STORAGE_FAILED
    assert res_storage.partial_credential_write_possible is True


def test_stage1_cli_inert_by_default_and_exact_owner_command_parses() -> None:
    parser = op.build_argument_parser()
    parsed = parser.parse_args(
        [
            "--execute-oauth-readiness",
            "--owner-consent",
            "--attempt-id",
            _ATTEMPT_ID,
            "--expected-source-head",
            _HEAD,
            "--expected-source-tree",
            _TREE,
            "--source-certification-run-id",
            str(_SOURCE_RUN_ID),
            "--callback-port",
            "8765",
        ]
    )
    assert parsed.execute_oauth_readiness is True
    assert parsed.owner_consent is True
    assert parsed.callback_port == 8765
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
