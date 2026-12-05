"""Fake-only tests for Stage 2 contained PM2A metadata operator & token-only auth."""

from __future__ import annotations

import asyncio
import io
import sys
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
    windows_metadata_operator as stage2,
)
from trading_bot.portfolio_manager import (
    windows_metadata_worker_entry as worker_entry,
)
from trading_bot.portfolio_manager.windows_metadata_transport import (
    MetadataTransportRejected,
    Stage2TokenOnlyAuth,
)

_ATTEMPT = "e" * 32
_HEAD = "a" * 40
_TREE = "b" * 40
_DIGEST = "d" * 64


def _runtime(tmp_path: Path) -> native.WindowsPythonRuntimeIdentity:
    return native.WindowsPythonRuntimeIdentity(
        direct_executable=r"C:\Python314\python.exe",
        launcher_executable=r"C:\venv\Scripts\python.exe",
        executable_sha256=_DIGEST,
        python_version="3.14.3",
        source_root=str(tmp_path),
        trusted_import_roots=(str(tmp_path / "src"),),
    )


def test_stage2_token_only_auth_attaches_bearer_and_rejects_missing_or_401() -> None:
    class _FakeStorage:
        def __init__(self, tokens) -> None:
            self._tokens = tokens

        async def get_tokens(self):
            return self._tokens

    async def _drive(storage, status_code: int) -> dict[str, str]:
        auth = Stage2TokenOnlyAuth(storage)
        req = SimpleNamespace(headers={})
        flow = auth.async_auth_flow(req)
        sent = await flow.__anext__()
        try:
            await flow.asend(SimpleNamespace(status_code=status_code))
        except StopAsyncIteration:
            return sent.headers
        raise AssertionError("auth flow must yield exactly one request")

    headers = asyncio.run(
        _drive(
            _FakeStorage(SimpleNamespace(access_token="tok-123", token_type="Bearer")),
            200,
        )
    )
    assert headers == {"Authorization": "Bearer tok-123"}

    with pytest.raises(MetadataTransportRejected, match="missing or invalid"):
        asyncio.run(_drive(_FakeStorage(None), 200))

    with pytest.raises(MetadataTransportRejected, match="refresh is disabled"):
        asyncio.run(
            _drive(
                _FakeStorage(
                    SimpleNamespace(access_token="tok-expired", token_type="Bearer")
                ),
                401,
            )
        )


def test_stage2_callback_free_mode_returns_not_required_only_when_zero_worker_tcp_rows(
    tmp_path: Path,
) -> None:
    res = custody.PM2AMetadataAttemptReservation(
        attempt_id=_ATTEMPT,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source=SimpleNamespace(source_certification_run_id=42),  # type: ignore[arg-type]
        attempt_directory=tmp_path,
        attempt_record_sha256=_DIGEST,
    )

    class _FakeWin32:
        def __init__(self, rows) -> None:
            self.rows = rows

        def tcp_table_ipv4(self):
            return self.rows

    api = native.WindowsMetadataNativeApi(
        reservation=res,
        runtime_identity=_runtime(tmp_path),
        loopback_endpoint=None,
        callback_listener_expected=False,
        monotonic_ns=lambda: 100,
        win32=_FakeWin32(()),  # type: ignore[arg-type]
        worker_mode="metadata",
    )
    worker = native._Worker(
        process=native.NativeProcess(500, 10, 11),
        job=native._Job(1, configured=True),
        request_writer=None,
        reply_reader=None,
        reservation=res,
        process_signaled=True,
        exit_code=0,
        baseline_rows=(),
    )
    api._worker = worker
    assert (
        api.verify_loopback_cleanup(worker, deadline_monotonic_ns=1_000)
        is custody.PM2AMetadataLoopbackCleanupStatus.NOT_REQUIRED
    )

    # If worker still owns any TCP row, fail closed as UNRESOLVED.
    api._win32 = _FakeWin32((native.NativeTcpRow("127.0.0.1", 8765, 500, 2),))
    assert (
        api.verify_loopback_cleanup(worker, deadline_monotonic_ns=1_000)
        is custody.PM2AMetadataLoopbackCleanupStatus.UNRESOLVED
    )


def test_stage2_operator_holds_unresolved_ownership_and_is_inert_without_flag(
    tmp_path: Path,
) -> None:
    with pytest.raises(SystemExit) as exc:
        stage2.main(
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

    out = io.StringIO()
    unresolved = 1
    reconcile_calls = 0

    def _reconcile() -> int:
        nonlocal unresolved, reconcile_calls
        reconcile_calls += 1
        unresolved = 0
        return 0

    ambiguous = metadata.MetadataObservationResult(
        status=metadata.MetadataObservationStatus.AMBIGUOUS,
        reason="PARENT_HANDLE_CLEANUP_UNRESOLVED",
        evidence_file=None,
        evidence_sha256=None,
    )
    code = stage2.run_operator(
        attempt_id=_ATTEMPT,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=42,
        runtime=_runtime(tmp_path),
        cold_source_check=lambda **_kw: SimpleNamespace(
            status=custody.PM2AMetadataPreparationStatus.READY,
            reason="READY",
            session=object(),
        ),
        supervisor=lambda **_kw: ambiguous,
        unresolved_count=lambda: unresolved,
        reconcile_unresolved=_reconcile,
        monotonic_ns=lambda: 1_000,
        sleep_fn=lambda _s: None,
        stream=out,
    )
    assert code == 2
    assert reconcile_calls == 1
    assert "UNRESOLVED_NATIVE_OWNERSHIP_HOLD" in out.getvalue()
    assert "UNRESOLVED_NATIVE_OWNERSHIP_CLEARED" in out.getvalue()


def test_stage2_import_closure_guard_blocks_unallowlisted_site_package(
    tmp_path: Path,
) -> None:
    sp = tmp_path / "site-packages"
    sp.mkdir()
    (sp / "evil_unallowlisted_pkg.py").write_text("X = 1\n", encoding="ascii")
    guard = worker_entry.install_stage2_import_closure_guard((str(sp),))
    try:
        with pytest.raises(ImportError, match="blocked non-allowlisted"):
            guard.find_spec("evil_unallowlisted_pkg", None)
        assert guard.find_spec("httpx2", None) is None
        assert guard.find_spec("trading_bot.portfolio_manager", None) is None
    finally:
        if guard in sys.meta_path:
            sys.meta_path.remove(guard)
