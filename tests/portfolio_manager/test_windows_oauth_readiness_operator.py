"""Fake-only tests for Stage 1 explicit owner OAuth readiness contract."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from trading_bot.portfolio_manager import (
    qualification_attempt as custody,
)
from trading_bot.portfolio_manager import (
    windows_oauth_readiness_operator as stage1,
)
from trading_bot.portfolio_manager.windows_metadata_native import (
    WindowsPythonRuntimeIdentity,
)
from trading_bot.portfolio_manager.windows_metadata_transport import LoopbackEndpoint

_ATTEMPT = "a" * 32
_HEAD = "b" * 40
_TREE = "c" * 40
_DIGEST = "d" * 64


def _runtime(tmp_path: Path) -> WindowsPythonRuntimeIdentity:
    return WindowsPythonRuntimeIdentity(
        direct_executable=r"C:\Python314\python.exe",
        launcher_executable=r"C:\venv\Scripts\python.exe",
        executable_sha256=_DIGEST,
        python_version="3.14.3",
        source_root=str(tmp_path),
        trusted_import_roots=(str(tmp_path / "src"),),
    )


def _ready_cold(**_kwargs):
    return SimpleNamespace(
        status=custody.PM2AMetadataPreparationStatus.READY,
        reason="READY",
        session=object(),
    )


def test_stage1_requires_explicit_owner_consent_and_blocks_source_authority(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    res = stage1.run_oauth_readiness(
        attempt_id=_ATTEMPT,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=42,
        runtime=_runtime(tmp_path),
        loopback_endpoint=LoopbackEndpoint(
            address="127.0.0.1", port=8765, path="/robinhood/callback"
        ),
        owner_consent=False,
        cold_source_check=lambda **_kw: (calls.append("cold"), _ready_cold())[1],
        oauth_challenge_runner=lambda **_kw: (calls.append("oauth"), True)[1],
        monotonic_ns=lambda: 1_000,
    )
    assert res.status is stage1.OAuthReadinessStatus.CONSENT_REQUIRED
    assert res.browser_termination == "NOT_CLAIMED"
    assert res.tools_list_calls == 0 and res.tools_call_attempts == 0
    assert calls == []

    res_blocked = stage1.run_oauth_readiness(
        attempt_id=_ATTEMPT,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=42,
        runtime=_runtime(tmp_path),
        loopback_endpoint=LoopbackEndpoint(
            address="127.0.0.1", port=8765, path="/robinhood/callback"
        ),
        owner_consent=True,
        cold_source_check=lambda **_kw: SimpleNamespace(
            status=custody.PM2AMetadataPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            reason="REVIEWED_SOURCE_MISMATCH",
            session=None,
        ),
        oauth_challenge_runner=lambda **_kw: (calls.append("oauth"), True)[1],
        monotonic_ns=lambda: 1_000,
    )
    assert res_blocked.status is stage1.OAuthReadinessStatus.SOURCE_AUTHORITY_BLOCKED
    assert res_blocked.reason == "REVIEWED_SOURCE_MISMATCH"
    assert calls == []


def test_stage1_fake_oauth_success_and_closed_failure_outcomes(tmp_path: Path) -> None:
    out = io.StringIO()
    code = stage1.run_operator(
        attempt_id=_ATTEMPT,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=42,
        runtime=_runtime(tmp_path),
        loopback_endpoint=LoopbackEndpoint(
            address="127.0.0.1", port=8765, path="/robinhood/callback"
        ),
        owner_consent=True,
        readiness_runner=lambda **kw: stage1.run_oauth_readiness(
            **kw,
            cold_source_check=_ready_cold,
            oauth_challenge_runner=lambda **_inner: True,
            monotonic_ns=lambda: 1_000,
        ),
        stream=out,
    )
    assert code == 0
    payload = json.loads(out.getvalue().strip())
    assert payload["status"] == "READY"
    assert payload["token_stored"] is True
    assert payload["browser_termination"] == "NOT_CLAIMED"
    assert payload["effects"] == {
        "challenge_attempts": 1,
        "tools_list_calls": 0,
        "tools_call_attempts": 0,
    }

    class _CredentialStorageError(RuntimeError):
        pass

    for exc, expected in [
        (KeyboardInterrupt(), stage1.OAuthReadinessStatus.OAUTH_CANCELLED),
        (TimeoutError(), stage1.OAuthReadinessStatus.DEADLINE_EXCEEDED),
        (
            _CredentialStorageError(),
            stage1.OAuthReadinessStatus.CREDENTIAL_STORAGE_FAILED,
        ),
        (RuntimeError("boom"), stage1.OAuthReadinessStatus.OAUTH_FAILED),
    ]:

        def _raise(*_a, _exc=exc, **_kw):
            raise _exc

        res = stage1.run_oauth_readiness(
            attempt_id=_ATTEMPT,
            expected_source_head=_HEAD,
            expected_source_tree=_TREE,
            source_certification_run_id=42,
            runtime=_runtime(tmp_path),
            loopback_endpoint=LoopbackEndpoint(
                address="127.0.0.1", port=8765, path="/robinhood/callback"
            ),
            owner_consent=True,
            cold_source_check=_ready_cold,
            oauth_challenge_runner=_raise,
            monotonic_ns=lambda: 1_000,
        )
        assert res.status is expected
        assert res.token_stored is False
        assert res.browser_termination == "NOT_CLAIMED"


def test_stage1_cli_is_inert_without_execute_flag() -> None:
    with pytest.raises(SystemExit) as exc:
        stage1.main(
            [
                "--attempt-id",
                _ATTEMPT,
                "--expected-source-head",
                _HEAD,
                "--expected-source-tree",
                _TREE,
                "--source-certification-run-id",
                "42",
            ]
        )
    assert exc.value.code == 2
