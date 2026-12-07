from __future__ import annotations

import ctypes
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from trading_bot.portfolio_manager import metadata_observation as metadata
from trading_bot.portfolio_manager import qualification_attempt as custody
from trading_bot.portfolio_manager import windows_metadata_native as native
from trading_bot.portfolio_manager import windows_metadata_worker as worker_contract
from trading_bot.portfolio_manager.windows_metadata_transport import LoopbackEndpoint

_HEAD = "a" * 40
_TREE = "b" * 40
_ATTEMPT_ID = "c" * 32
_RUN_ID = 46_582_202_505
_SOURCE_PROOF = json.dumps(
    {
        "schema": "arch152-pm-par7-retained-source-proof/v1",
        "repository": "callmedraken/ai-trading-bot",
        "repository_id": 1_317_968_317,
        "branch": "feature/robinhood-portfolio-manager-current",
        "run_id": _RUN_ID,
        "run_attempt": 1,
        "artifact_id": 15_455_437_586,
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


def _source() -> custody._SourceIdentity:
    return custody._SourceIdentity(
        repository=r"F:\AI\worktrees\ai-trading-bot-portfolio-manager-current",
        branch="feature/robinhood-portfolio-manager-current",
        head=_HEAD,
        tree=_TREE,
        origin="https://github.com/callmedraken/ai-trading-bot.git",
        remote_feature_head=_HEAD,
        remote_develop_head="d" * 40,
        feature_authority="PASS",
        prospective_develop_authority="PASS",
        source_certification_run_id=_RUN_ID,
        retained_source_proof_json=_SOURCE_PROOF,
    )


def _prepare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(custody, "_resolve_attempt_root", lambda: tmp_path)
    monkeypatch.setattr(
        custody, "_capture_source_identity", lambda *_args, **_kwargs: _source()
    )
    monkeypatch.setattr(custody, "pm2a_metadata_source_is_current", lambda _r: True)
    return custody.prepare_pm2a_metadata_attempt(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_RUN_ID,
    )


class _Clock:
    def __init__(self, now: int = 100) -> None:
        self.now = now

    def __call__(self) -> int:
        return self.now


class _FakeWin32:
    def __init__(self, *, fail_close: int | None = None) -> None:
        self.fail_close = fail_close
        self.close_attempts: list[int] = []
        self.created: dict[str, object] = {}
        self.resume_calls = 0
        self.terminate_calls: list[int] = []
        self.wait_result = True
        self.tcp_rows: tuple[native.NativeTcpRow, ...] = ()
        self.clock: _Clock | None = None
        self.tcp_advance_to: int | None = None

    def create_job(self) -> int:
        return 10

    def set_job_limits(self, job_handle: int, *, active_process_limit: int) -> None:
        self.created["job_limits"] = (job_handle, active_process_limit)

    def create_pipe_pair(self, *, direction: str, buffer_bytes: int):
        base = 200 if direction == "PARENT_WRITE_WORKER_READ" else 202
        self.created[f"pipe_{direction}"] = buffer_bytes
        return native.NativePipePair(base, base + 1)

    def set_handle_inheritable(self, handle: int, *, inheritable: bool) -> None:
        self.created.setdefault("inheritance", []).append((handle, inheritable))

    def create_suspended_process(
        self,
        *,
        application_name,
        arguments,
        environment,
        current_directory,
        inherited_handles,
    ):
        self.created["application"] = application_name
        self.created["arguments"] = arguments
        self.created["environment"] = dict(environment)
        self.created["current_directory"] = current_directory
        self.created["inherited_handles"] = inherited_handles
        return native.NativeProcess(500, 300, 301)

    def assign_process_to_job(self, job_handle: int, process_handle: int) -> bool:
        return True

    def write_overlapped(self, handle: int, payload: bytes, *, timeout_ms: int) -> int:
        self.created["request"] = (handle, payload, timeout_ms)
        return len(payload)

    def read_single_frame(self, handle, process_handle, *, max_bytes, timeout_ms):
        raise AssertionError("reply read is not part of this fake-only case")

    def resume_thread(self, thread_handle: int) -> int:
        self.resume_calls += 1
        return 1

    def terminate_process(self, process_handle: int) -> None:
        self.terminate_calls.append(process_handle)

    def terminate_job(self, job_handle: int) -> None:
        return None

    def wait_process(self, process_handle: int, *, timeout_ms: int) -> bool:
        return self.wait_result

    def get_exit_code(self, process_handle: int) -> int:
        return 0

    def tcp_table_ipv4(self):
        if self.tcp_advance_to is not None and self.clock is not None:
            self.clock.now = self.tcp_advance_to
        return self.tcp_rows

    def close_handle(self, handle: int) -> None:
        self.close_attempts.append(handle)
        if handle == self.fail_close:
            raise OSError("fake close failure")


def _runtime(reservation) -> native.WindowsPythonRuntimeIdentity:
    return native.WindowsPythonRuntimeIdentity(
        direct_executable=r"C:\Program Files\Python314\python.exe",
        launcher_executable=r"F:\AI\venv\Scripts\python.exe",
        executable_sha256="e" * 64,
        python_version="3.14.3",
        source_root=reservation.source.repository,
        trusted_import_roots=(
            reservation.source.repository + r"\src",
            r"C:\trusted\site-packages",
        ),
    )


def test_tcp_baseline_that_returns_at_deadline_never_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = _prepare(tmp_path, monkeypatch)
    reservation = prepared.reservation
    assert reservation is not None
    clock = _Clock()
    win32 = _FakeWin32()
    win32.clock = clock
    win32.tcp_advance_to = 1_000
    endpoint = LoopbackEndpoint("127.0.0.1", 48_765, "/robinhood/callback")
    api = native.WindowsMetadataNativeApi(
        reservation=reservation,
        runtime_identity=_runtime(reservation),
        loopback_endpoint=endpoint,
        monotonic_ns=clock,
        win32=win32,
    )
    job = native._Job(10, configured=True)
    process = native.NativeProcess(500, 300, 301)
    worker = native._Worker(
        process=process,
        job=job,
        request_writer=200,
        reply_reader=202,
        reservation=reservation,
        request_delivered=True,
        assigned=True,
    )
    api._job = job
    api._worker = worker

    with pytest.raises(native.WindowsMetadataNativeError):
        api.resume_thread(worker, deadline_monotonic_ns=1_000)

    assert win32.resume_calls == 0
    assert worker.resume_attempts == 0
    assert worker.baseline_rows is None


def test_create_process_arguments_use_direct_interpreter_and_controlled_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = _prepare(tmp_path, monkeypatch)
    reservation = prepared.reservation
    assert reservation is not None
    entry = tmp_path / "worker-entry.py"
    entry.write_text("pass\n", encoding="ascii")
    monkeypatch.setattr(native, "_private_entry_path", lambda _root: entry)
    monkeypatch.setattr(native, "pm2a_metadata_source_is_current", lambda _r: True)
    win32 = _FakeWin32()
    api = native.WindowsMetadataNativeApi(
        reservation=reservation,
        runtime_identity=_runtime(reservation),
        loopback_endpoint=LoopbackEndpoint("127.0.0.1", 48_765, "/robinhood/callback"),
        monotonic_ns=_Clock(),
        win32=win32,
    )

    job = api.create_job(deadline_monotonic_ns=1_000)
    assert api.set_job_limits(
        job,
        active_process_limit=1,
        kill_on_job_close=True,
        deadline_monotonic_ns=1_000,
    )
    worker = api.create_suspended_worker(deadline_monotonic_ns=1_000)

    assert worker is not None
    assert win32.created["application"] == _runtime(reservation).direct_executable
    assert native.CREATE_PROCESS_FLAGS & native.CREATE_SUSPENDED
    assert "-I" in win32.created["arguments"]
    assert "-S" in win32.created["arguments"]
    assert "-B" in win32.created["arguments"]
    assert "PATH" not in win32.created["environment"]
    assert "PYTHONPATH" not in win32.created["environment"]
    assert win32.created["inherited_handles"] == (201, 203)
    assert sorted(win32.close_attempts) == [201, 203]


def test_account_scope_native_worker_is_callback_free_and_profile_specific(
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
    entry = tmp_path / "windows-metadata-worker-entry.py"
    entry.write_text("pass\n", encoding="ascii")
    monkeypatch.setattr(native, "_private_entry_path", lambda _root: entry)
    monkeypatch.setattr(native, "pm_account_scope_source_is_current", lambda _r: True)
    win32 = _FakeWin32()
    api = native.WindowsMetadataNativeApi(
        reservation=reservation,
        runtime_identity=_runtime(reservation),
        loopback_endpoint=None,
        monotonic_ns=_Clock(),
        win32=win32,
        worker_mode="account-scope",
        callback_listener_expected=False,
    )

    job = api.create_job(deadline_monotonic_ns=1_000)
    assert api.set_job_limits(
        job,
        active_process_limit=1,
        kill_on_job_close=True,
        deadline_monotonic_ns=1_000,
    )
    worker = api.create_suspended_worker(deadline_monotonic_ns=1_000)

    assert worker is not None
    assert api.loopback_endpoint is None
    args = win32.created["arguments"]
    assert "--no-loopback-listener" in args
    assert "--account-scope-operation" in args
    assert "--stage2-metadata-operation" not in args
    assert "--loopback-redirect-uri" not in args


def test_partial_createprocess_cleanup_retains_failed_handle_close() -> None:
    calls = native._CtypesWin32Calls.__new__(native._CtypesWin32Calls)
    import ctypes.wintypes

    calls._w = ctypes.wintypes
    kernel = SimpleNamespace(
        TerminateProcess=lambda *_args: True,
        WaitForSingleObject=lambda *_args: 0,
    )
    calls._k32 = kernel
    closed: list[int] = []
    failed = 72

    def close(handle) -> bool:
        value = handle.value if hasattr(handle, "value") else handle
        closed.append(value)
        if value == failed:
            raise OSError("fake partial-process handle close failure")
        return True

    calls._k32.CloseHandle = close
    before = len(native._RETAINED_NATIVE_HANDLES)
    try:

        def get_exit_code(_handle, pointer):
            ctypes.cast(pointer, ctypes.POINTER(calls._w.DWORD)).contents.value = 0
            return True

        kernel.GetExitCodeProcess = get_exit_code
        assert not calls._cleanup_partial_createprocess_handles(71, failed, 5)
        assert closed == [71, failed]
        assert [
            (record.handle, record.kind, record.process.exit_confirmed)
            for record in native._RETAINED_NATIVE_HANDLES[before:]
        ] == [(failed, native._NativeResourceKind.PRIMARY_THREAD, True)]
    finally:
        del native._RETAINED_NATIVE_HANDLES[before:]


class _FakeKernel32:
    def __init__(self) -> None:
        self.pending = True
        self.completed_count = 0
        self.wait_signaled = False
        self.close_calls: list[int] = []

    @staticmethod
    def _value(value) -> int:
        return value.value if hasattr(value, "value") else value

    def GetOverlappedResult(self, _handle, transferred, _count, _wait) -> bool:
        if self.pending:
            ctypes.set_last_error(996)
            return False
        pointer = ctypes.cast(transferred, ctypes.POINTER(ctypes.wintypes.DWORD))
        pointer.contents.value = self.completed_count
        ctypes.set_last_error(0)
        return True

    def WaitForSingleObject(self, _event, _timeout) -> int:
        return 0 if self.wait_signaled else 258

    def CancelIoEx(self, _handle, _overlapped) -> bool:
        ctypes.set_last_error(1168)
        return False

    def CloseHandle(self, handle) -> bool:
        self.close_calls.append(self._value(handle))
        return True


def _low_level_calls():
    calls = native._CtypesWin32Calls.__new__(native._CtypesWin32Calls)
    import ctypes.wintypes

    calls._w = ctypes.wintypes
    calls._k32 = _FakeKernel32()
    return calls


class _PendingPipeConnectKernel32:
    def __init__(self) -> None:
        self.wait_signaled = False
        self.close_calls: list[int] = []

    def CreateNamedPipeW(self, *_args):
        return 41

    def CreateFileW(self, *_args):
        return 42

    def CreateEventW(self, *_args):
        return 43

    def ConnectNamedPipe(self, *_args):
        ctypes.set_last_error(997)
        return False

    def WaitForSingleObject(self, _event, _timeout) -> int:
        return 0 if self.wait_signaled else 258

    def CancelIoEx(self, _handle, _overlapped) -> bool:
        return True

    def GetOverlappedResult(self, *_args) -> bool:
        return False

    def CloseHandle(self, handle) -> bool:
        value = handle.value if hasattr(handle, "value") else handle
        self.close_calls.append(value)
        return True


def test_pending_named_pipe_connect_retains_overlapped_until_settled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = native._CtypesWin32Calls.__new__(native._CtypesWin32Calls)
    import ctypes.wintypes

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", ctypes.wintypes.DWORD),
            ("OffsetHigh", ctypes.wintypes.DWORD),
            ("hEvent", ctypes.wintypes.HANDLE),
        ]

    calls._w = ctypes.wintypes
    calls._overlapped = OVERLAPPED
    calls._k32 = _PendingPipeConnectKernel32()
    calls._advapi32 = SimpleNamespace(
        ConvertStringSecurityDescriptorToSecurityDescriptorW=lambda *_args: True
    )
    calls._k32.LocalFree = lambda *_args: 0
    monkeypatch.setattr(native.ctypes, "get_last_error", lambda: 997)
    before = len(native._PENDING_IO)

    try:
        with pytest.raises(native.WindowsMetadataNativeError):
            calls.create_pipe_pair(
                direction="PARENT_WRITE_WORKER_READ", buffer_bytes=4096
            )

        assert len(native._PENDING_IO) == before + 1
        pending = native._PENDING_IO[-1]
        operation = pending.operation
        assert pending.owner is calls
        assert operation[0] == 41
        assert operation[1] == 43
        assert type(operation[2]) is OVERLAPPED
        assert len(operation[3]) == 1
        assert pending.close_requested is True
        assert calls._k32.close_calls == [42]

        calls._k32.wait_signaled = True
        monkeypatch.setattr(native.ctypes, "get_last_error", lambda: 995)
        calls.close_handle(41)

        assert calls._k32.close_calls == [42, 43, 41]
        assert len(native._PENDING_IO) == before
    finally:
        del native._PENDING_IO[before:]


def test_cancelled_overlapped_memory_and_pipe_handle_remain_owned_until_settled() -> (
    None
):
    calls = _low_level_calls()
    operation = (
        41,
        42,
        ctypes.c_int(),
        ctypes.create_string_buffer(8),
        "READ",
        8,
        False,
    )
    before = len(native._PENDING_IO)
    try:
        calls._cancel_or_quarantine(operation)
        with pytest.raises(native.WindowsMetadataNativeError):
            calls.close_handle(41)
        assert calls._k32.close_calls == []
        assert len(native._PENDING_IO) == before + 1
        assert native._PENDING_IO[-1].owner is calls
        assert native._PENDING_IO[-1].operation is operation

        calls._k32.pending = False
        calls._k32.wait_signaled = True
        calls.close_handle(41)
        assert calls._k32.close_calls == [42, 41]
        assert len(native._PENDING_IO) == before
    finally:
        del native._PENDING_IO[before:]


def test_broken_pipe_is_eof_only_after_complete_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _low_level_calls()
    operation = (
        41,
        42,
        ctypes.c_int(),
        ctypes.create_string_buffer(b"x", 1),
        "READ",
        1,
        False,
    )
    calls._k32.pending = True
    calls._k32.GetOverlappedResult = lambda *_args: False
    monkeypatch.setattr(native.ctypes, "get_last_error", lambda: 109)

    assert calls._complete_io(operation, allow_broken_pipe_eof=True) == (0, b"")
    with pytest.raises(native.WindowsMetadataNativeError):
        calls._complete_io(operation, allow_broken_pipe_eof=False)
    assert calls._k32.close_calls == [42, 42]


def test_worker_entry_has_no_default_operation_or_pipe_access() -> None:
    from trading_bot.portfolio_manager import windows_metadata_worker_entry as entry

    touched: list[str] = []
    args = {
        "--deadline-monotonic-ns": 1_000,
        "--request-handle": 11,
        "--reply-handle": 12,
        "--loopback-redirect-uri": "http://127.0.0.1:48765/robinhood/callback",
    }

    result = entry._run_worker(
        args,
        read_frame=lambda *_args: touched.append("read"),
        write_frame=lambda *_args: touched.append("write"),
    )

    assert result == 2
    assert touched == []


def test_late_parent_witness_does_not_invoke_injected_oauth_or_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = _prepare(tmp_path, monkeypatch)
    reservation = prepared.reservation
    assert reservation is not None
    claimed = custody._claim_pm2a_metadata_worker_attempt_from_parent_witness(
        attempt_id=reservation.attempt_id,
        expected_source_head=reservation.expected_source_head,
        expected_source_tree=reservation.expected_source_tree,
        source_certification_run_id=_RUN_ID,
        attempt_record_sha256=reservation.attempt_record_sha256,
    )
    assert claimed is not None
    _claimed_reservation, claim_digest = claimed
    witness = worker_contract._MetadataWorkerSourceWitness(
        attempt_id=reservation.attempt_id,
        expected_source_head=reservation.expected_source_head,
        expected_source_tree=reservation.expected_source_tree,
        source_certification_run_id=_RUN_ID,
        attempt_record_sha256=reservation.attempt_record_sha256,
        worker_claim_sha256=claim_digest,
        deadline_monotonic_ns=1_000,
        loopback_redirect_uri="http://127.0.0.1:48765/robinhood/callback",
        source_root=reservation.source.repository,
        runtime_fingerprint="d" * 64,
        entry_sha256="e" * 64,
        executable_sha256="f" * 64,
        parent_source_verified=True,
        _issuer=worker_contract._WORKER_WITNESS_ISSUER,
    )
    clock = _Clock(1_000)
    calls: list[str] = []

    monkeypatch.setattr(
        custody.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail(
            "worker must not re-prove source via Git"
        ),
    )
    monkeypatch.setattr(
        metadata,
        "pm2a_metadata_source_is_current",
        lambda *_args: pytest.fail("worker must trust the parent's source witness"),
    )

    outcome = metadata.run_pm2a_metadata_worker_operation(
        reservation,
        1_000,
        loopback_redirect_uri="http://127.0.0.1:48765/robinhood/callback",
        source_witness=witness,
        oauth_factory=lambda: calls.append("oauth"),
        session_opener=lambda *_args: calls.append("session"),
        monotonic_ns=clock,
    )

    assert outcome.status == "AMBIGUOUS"
    assert outcome.reason == "SUPERVISOR_DEADLINE_EXCEEDED"
    assert calls == []


def test_expired_deadline_still_runs_mandatory_termination_and_exit_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = _prepare(tmp_path, monkeypatch)
    reservation = prepared.reservation
    assert reservation is not None
    clock = _Clock(5_000)
    win32 = _FakeWin32()
    wait_timeouts: list[int] = []
    terminate_job_calls: list[int] = []
    win32.wait_process = lambda _h, *, timeout_ms: (
        wait_timeouts.append(timeout_ms) or True
    )
    win32.terminate_job = lambda handle: terminate_job_calls.append(handle)
    api = native.WindowsMetadataNativeApi(
        reservation=reservation,
        runtime_identity=_runtime(reservation),
        loopback_endpoint=LoopbackEndpoint("127.0.0.1", 48_765, "/robinhood/callback"),
        monotonic_ns=clock,
        win32=win32,
    )
    job = native._Job(10, configured=True)
    process = native.NativeProcess(500, 300, 301)
    worker = native._Worker(
        process=process,
        job=job,
        request_writer=200,
        reply_reader=202,
        reservation=reservation,
    )
    api._job = job
    api._worker = worker

    api.terminate_process(worker, deadline_monotonic_ns=1_000)
    api.terminate_job(job, deadline_monotonic_ns=1_000)
    code = api.wait_for_process_exit(worker, deadline_monotonic_ns=1_000)

    assert win32.terminate_calls == [300]
    assert terminate_job_calls == [10]
    assert wait_timeouts == [native._CLEANUP_WAIT_TIMEOUT_MS]
    assert code == 0
    assert worker.process_signaled is True
    assert worker.exit_code == 0
    assert api.close_worker(worker) is True
    assert sorted(win32.close_attempts) == [200, 202, 300, 301]


def test_close_worker_retains_process_handles_without_exit_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = _prepare(tmp_path, monkeypatch)
    reservation = prepared.reservation
    assert reservation is not None
    clock = _Clock(5_000)
    win32 = _FakeWin32()
    win32.wait_result = False
    api = native.WindowsMetadataNativeApi(
        reservation=reservation,
        runtime_identity=_runtime(reservation),
        loopback_endpoint=LoopbackEndpoint("127.0.0.1", 48_765, "/robinhood/callback"),
        monotonic_ns=clock,
        win32=win32,
    )
    job = native._Job(10, configured=True)
    process = native.NativeProcess(500, 300, 301)
    worker = native._Worker(
        process=process,
        job=job,
        request_writer=200,
        reply_reader=202,
        reservation=reservation,
    )
    api._job = job
    api._worker = worker

    before = len(native._RETAINED_NATIVE_HANDLES)
    try:
        assert api.wait_for_process_exit(worker, deadline_monotonic_ns=1_000) is None
        assert api.close_worker(worker) is False
        assert sorted(win32.close_attempts) == [200, 202]
        assert 300 not in win32.close_attempts
        assert 301 not in win32.close_attempts
        assert {
            (record.handle, record.kind)
            for record in native._RETAINED_NATIVE_HANDLES[before:]
        } == {
            (300, native._NativeResourceKind.PROCESS),
            (301, native._NativeResourceKind.PRIMARY_THREAD),
        }
    finally:
        del native._RETAINED_NATIVE_HANDLES[before:]


def test_reconcile_typed_process_handles_uses_process_identity_not_position() -> None:
    win32 = _FakeWin32()
    before = len(native._RETAINED_NATIVE_HANDLES)
    try:
        native._retain_native_process_handles(
            win32,
            process_handle=301,
            primary_thread_handle=300,
            process_id=500,
        )

        assert native.reconcile_retained_native_handles(wait_timeout_ms=10) == 0
        assert win32.terminate_calls == [301]
        assert sorted(win32.close_attempts) == [300, 301]
    finally:
        del native._RETAINED_NATIVE_HANDLES[before:]


def test_partial_process_without_process_handle_retains_thread_only() -> None:
    calls = object.__new__(native._CtypesWin32Calls)
    operations: list[tuple[str, int]] = []
    calls.terminate_process = lambda handle: operations.append(("terminate", handle))
    calls.wait_process = lambda handle, **_kwargs: operations.append(("wait", handle))
    calls.get_exit_code = lambda handle: operations.append(("exit", handle))
    calls.close_handle = lambda handle: operations.append(("close", handle))
    before = len(native._RETAINED_NATIVE_HANDLES)
    try:
        assert calls._cleanup_partial_createprocess_handles(None, 302, 502) is False

        records = native._RETAINED_NATIVE_HANDLES[before:]
        assert len(records) == 1
        assert records[0].handle == 302
        assert records[0].kind is native._NativeResourceKind.PRIMARY_THREAD
        assert records[0].process is not None
        assert records[0].process.process_handle is None
        assert native.reconcile_retained_native_handles(wait_timeout_ms=10) == 1
        assert operations == []
    finally:
        del native._RETAINED_NATIVE_HANDLES[before:]


def test_reconcile_generic_handles_close_only_and_preserve_concurrent_additions() -> (
    None
):
    class _AddingApi:
        def __init__(self) -> None:
            self.close_calls: list[int] = []

        def close_handle(self, handle: int) -> None:
            self.close_calls.append(handle)
            if handle == 410:
                native._retain_native_handle(self, 411, native._NativeResourceKind.PIPE)

    api = _AddingApi()
    before = len(native._RETAINED_NATIVE_HANDLES)
    try:
        native._retain_native_handle(api, 410, native._NativeResourceKind.PIPE)

        assert native.reconcile_retained_native_handles() == 1
        assert api.close_calls == [410]
        assert [
            (record.handle, record.kind)
            for record in native._RETAINED_NATIVE_HANDLES[before:]
        ] == [(411, native._NativeResourceKind.PIPE)]
        assert native.reconcile_retained_native_handles() == 0
        assert api.close_calls == [410, 411]
    finally:
        del native._RETAINED_NATIVE_HANDLES[before:]


def test_ordinary_close_failure_never_requests_process_termination() -> None:
    class _CloseFailure:
        def __init__(self) -> None:
            self.close_calls: list[int] = []
            self.terminate_calls: list[int] = []

        def close_handle(self, handle: int) -> None:
            self.close_calls.append(handle)
            raise OSError("ordinary CloseHandle failure")

        def terminate_process(self, handle: int) -> None:
            self.terminate_calls.append(handle)

        def wait_process(self, _handle: int, *, timeout_ms: int) -> bool:
            raise AssertionError("generic handles do not have process waits")

        def get_exit_code(self, _handle: int) -> int:
            raise AssertionError("generic handles do not have process exit codes")

    api = _CloseFailure()
    before = len(native._RETAINED_NATIVE_HANDLES)
    try:
        native._retain_native_handle(api, 415, native._NativeResourceKind.HANDLE)

        assert native.reconcile_retained_native_handles() == 1
        assert api.close_calls == [415]
        assert api.terminate_calls == []
    finally:
        del native._RETAINED_NATIVE_HANDLES[before:]


def test_direct_handle_close_failures_remain_registered_for_close_only_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(native, "_RETAINED_NATIVE_HANDLES", [])
    api = object.__new__(native._CtypesWin32Calls)
    monkeypatch.setattr(api, "_settle_quarantined_io", lambda: set())
    close_calls: list[int] = []

    failed_once: set[int] = {901, 902}

    def close_raw(handle: int) -> None:
        close_calls.append(handle)
        if handle in failed_once:
            failed_once.remove(handle)
            raise native.WindowsMetadataNativeError("CloseHandle failed")

    monkeypatch.setattr(api, "_close_raw_handle", close_raw)

    with pytest.raises(native.WindowsMetadataNativeError):
        api._close_event_handle(901)
    with pytest.raises(native.WindowsMetadataNativeError):
        api.close_handle(902)

    assert native.retained_unresolved_resource_counts() == (2, 0)
    assert all(
        record.kind is native._NativeResourceKind.HANDLE
        for record in native._RETAINED_NATIVE_HANDLES
    )
    assert native.reconcile_retained_native_handles() == 0
    assert close_calls == [901, 902, 901, 902]


def test_process_close_accounting_rejects_a_conflicting_handle_identity() -> None:
    win32 = _FakeWin32()
    before = len(native._RETAINED_NATIVE_HANDLES)
    try:
        native._retain_native_handle(win32, 300, native._NativeResourceKind.HANDLE)
        process = native._retain_native_process_handles(
            win32,
            process_handle=300,
            primary_thread_handle=301,
            process_id=500,
            exit_confirmed=True,
        )

        assert native._close_process_ownership(win32, process) is False
        assert win32.close_attempts == []
        assert native.unresolved_native_resource_count() == 2
    finally:
        del native._RETAINED_NATIVE_HANDLES[before:]


def test_uncertain_close_is_not_retried_after_interrupt() -> None:
    class _InterruptedClose:
        def __init__(self) -> None:
            self.close_calls: list[int] = []

        def close_handle(self, handle: int) -> None:
            self.close_calls.append(handle)
            raise KeyboardInterrupt

    api = _InterruptedClose()
    before = len(native._RETAINED_NATIVE_HANDLES)
    try:
        with pytest.raises(KeyboardInterrupt):
            native._close_unique(api, (416,), kind=native._NativeResourceKind.PIPE)
        assert native.reconcile_retained_native_handles() == 1
        assert api.close_calls == [416]
        assert native._RETAINED_NATIVE_HANDLES[before].release_uncertain is True
    finally:
        del native._RETAINED_NATIVE_HANDLES[before:]


def test_reconcile_keeps_pipe_handle_retained_while_io_owns_it() -> None:
    class _PendingOwner:
        def __init__(self) -> None:
            self.close_calls: list[int] = []

        def _settle_quarantined_io(self) -> None:
            return None

        def close_handle(self, handle: int) -> None:
            self.close_calls.append(handle)

    owner = _PendingOwner()
    pending = native._PendingNativeIO(
        owner, (420, 421, object(), b"buffer", "READ", 4, True), True
    )
    before_handles = len(native._RETAINED_NATIVE_HANDLES)
    with native._PENDING_IO_LOCK:
        native._PENDING_IO.append(pending)
    native._retain_native_handle(owner, 420, native._NativeResourceKind.PIPE)
    try:
        assert native.retained_unresolved_resource_counts() == (1, 1)
        assert native.reconcile_retained_native_handles() == 2
        assert owner.close_calls == []
    finally:
        with native._PENDING_IO_LOCK:
            if pending in native._PENDING_IO:
                native._PENDING_IO.remove(pending)
        del native._RETAINED_NATIVE_HANDLES[before_handles:]


def test_settle_quarantined_io_removes_first_record_before_interrupt_on_second() -> (
    None
):
    calls = _low_level_calls()
    calls._k32.pending = False
    calls._k32.wait_signaled = True

    def close_with_interrupt(handle) -> bool:
        value = calls._k32._value(handle)
        calls._k32.close_calls.append(value)
        if value == 503:
            raise KeyboardInterrupt
        return True

    calls._k32.CloseHandle = close_with_interrupt
    op1 = (501, 502, ctypes.c_int(), ctypes.create_string_buffer(4), "READ", 4, False)
    op2 = (503, 504, ctypes.c_int(), ctypes.create_string_buffer(4), "READ", 4, False)
    rec1 = native._PendingNativeIO(calls, op1, close_requested=True)
    rec2 = native._PendingNativeIO(calls, op2, close_requested=True)
    before = len(native._PENDING_IO)
    with native._PENDING_IO_LOCK:
        native._PENDING_IO.extend((rec1, rec2))
    try:
        with pytest.raises(KeyboardInterrupt):
            calls._settle_quarantined_io()
        assert calls._k32.close_calls == [502, 501, 504, 503]
        remaining = native._PENDING_IO[before:]
        assert remaining == [rec2]
        assert rec2.event_closed is True
        assert rec2.operation[1] == 0
        assert rec2.handle_release_uncertain is True
        # Subsequent settlement must never double-close 501, 502, 504, or 503.
        assert calls._settle_quarantined_io() == set()
        assert calls._k32.close_calls == [502, 501, 504, 503]
    finally:
        with native._PENDING_IO_LOCK:
            del native._PENDING_IO[before:]


@pytest.mark.parametrize("interrupt_at", ["CreateProcessW", "NativeProcess"])
def test_process_handles_survive_acquisition_and_handoff_interrupts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interrupt_at: str
) -> None:
    calls = native._CtypesWin32Calls.__new__(native._CtypesWin32Calls)
    import ctypes.wintypes

    calls._w = ctypes.wintypes
    deleted_attr_list: list[int] = []

    def init_attr_list(buf, _count, _flags, size_ptr):
        ctypes.cast(size_ptr, ctypes.POINTER(ctypes.c_size_t)).contents.value = 32
        return buf is not None

    def create_process_w(
        _app, _cmd, _pa, _ta, _inherit, _flags, _env, _cwd, _si, pi_ptr
    ):
        # Populate PROCESS_INFORMATION (hProcess, hThread, dwProcessId, dwThreadId)
        class _PI(ctypes.Structure):
            _fields_ = [
                ("hProcess", ctypes.wintypes.HANDLE),
                ("hThread", ctypes.wintypes.HANDLE),
                ("dwProcessId", ctypes.wintypes.DWORD),
                ("dwThreadId", ctypes.wintypes.DWORD),
            ]

        pi = ctypes.cast(pi_ptr, ctypes.POINTER(_PI)).contents
        pi.hProcess = 701
        pi.hThread = 702
        pi.dwProcessId = 777
        pi.dwThreadId = 778
        if interrupt_at == "CreateProcessW":
            raise KeyboardInterrupt
        return True

    calls._k32 = SimpleNamespace(
        InitializeProcThreadAttributeList=init_attr_list,
        UpdateProcThreadAttribute=lambda *_args: True,
        DeleteProcThreadAttributeList=lambda ptr: deleted_attr_list.append(1),
        CreateProcessW=create_process_w,
    )

    def interrupt_native_process(*_args, **_kwargs):
        raise KeyboardInterrupt

    if interrupt_at == "NativeProcess":
        monkeypatch.setattr(native, "NativeProcess", interrupt_native_process)
    before = len(native._RETAINED_NATIVE_HANDLES)
    try:
        with pytest.raises(KeyboardInterrupt):
            calls.create_suspended_process(
                application_name=str(tmp_path / "python.exe"),
                arguments=("-I",),
                environment={"SystemRoot": str(tmp_path)},
                current_directory=str(tmp_path),
                inherited_handles=(101, 102),
            )
        retained = native._RETAINED_NATIVE_HANDLES[before:]
        assert {(r.handle, r.kind, r.process.process_id) for r in retained} == {
            (701, native._NativeResourceKind.PROCESS, 777),
            (702, native._NativeResourceKind.PRIMARY_THREAD, 777),
        }
        assert (
            retained[0].process.termination_state
            is native._ProcessTerminationState.NOT_ATTEMPTED
        )
        assert deleted_attr_list == [1]
    finally:
        del native._RETAINED_NATIVE_HANDLES[before:]


def test_termination_state_lifecycle_and_safe_cleanup_continuation() -> None:
    # 1. Clean exception -> FAILED -> safe retry on same process -> REQUESTED -> closed
    class _RetryTerminateApi:
        def __init__(self) -> None:
            self.terminate_calls: list[int] = []
            self.close_calls: list[int] = []
            self.exited = False

        def terminate_process(self, handle: int) -> None:
            self.terminate_calls.append(handle)
            if len(self.terminate_calls) == 1:
                raise OSError("transient terminate failure")
            self.exited = True

        def wait_process(self, _handle: int, *, timeout_ms: int) -> bool:
            del timeout_ms
            return self.exited

        def get_exit_code(self, _handle: int) -> int:
            return 1 if self.exited else 259

        def close_handle(self, handle: int) -> None:
            self.close_calls.append(handle)

    api = _RetryTerminateApi()
    before = len(native._RETAINED_NATIVE_HANDLES)
    try:
        ownership = native._retain_native_process_handles(
            api, process_handle=801, primary_thread_handle=802, process_id=888
        )
        assert (
            ownership.termination_state is native._ProcessTerminationState.NOT_ATTEMPTED
        )
        assert native.reconcile_retained_native_handles(wait_timeout_ms=10) == 2
        assert ownership.termination_state is native._ProcessTerminationState.FAILED
        assert api.terminate_calls == [801]
        assert api.close_calls == []
        # Safe mandatory cleanup continuation retries on the same retained process
        assert native.reconcile_retained_native_handles(wait_timeout_ms=10) == 0
        assert ownership.termination_state is native._ProcessTerminationState.REQUESTED
        assert api.terminate_calls == [801, 801]
        assert sorted(api.close_calls) == [801, 802]
    finally:
        del native._RETAINED_NATIVE_HANDLES[before:]

    # 2. KeyboardInterrupt -> AMBIGUOUS -> no second terminate, wait/close completes
    class _InterruptTerminateApi:
        def __init__(self) -> None:
            self.terminate_calls: list[int] = []
            self.close_calls: list[int] = []

        def terminate_process(self, handle: int) -> None:
            self.terminate_calls.append(handle)
            raise KeyboardInterrupt

        def wait_process(self, _handle: int, *, timeout_ms: int) -> bool:
            del timeout_ms
            return True

        def get_exit_code(self, _handle: int) -> int:
            return 1

        def close_handle(self, handle: int) -> None:
            self.close_calls.append(handle)

    api2 = _InterruptTerminateApi()
    before = len(native._RETAINED_NATIVE_HANDLES)
    try:
        ownership2 = native._retain_native_process_handles(
            api2, process_handle=803, primary_thread_handle=804, process_id=889
        )
        with pytest.raises(KeyboardInterrupt):
            native.reconcile_retained_native_handles(wait_timeout_ms=10)
        assert ownership2.termination_state is native._ProcessTerminationState.AMBIGUOUS
        assert api2.terminate_calls == [803]
        # Subsequent reconciliation must not re-issue terminate_process
        assert native.reconcile_retained_native_handles(wait_timeout_ms=10) == 0
        assert api2.terminate_calls == [803]
        assert sorted(api2.close_calls) == [803, 804]
    finally:
        del native._RETAINED_NATIVE_HANDLES[before:]


def test_create_pipe_pair_assigns_unidirectional_access_for_both_directions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ctypes.wintypes

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", ctypes.wintypes.DWORD),
            ("OffsetHigh", ctypes.wintypes.DWORD),
            ("hEvent", ctypes.wintypes.HANDLE),
        ]

    calls = object.__new__(native._CtypesWin32Calls)
    calls._w = ctypes.wintypes
    calls._overlapped = OVERLAPPED
    recorded: list[tuple[str, int, int]] = []

    class _FakeAdvapi:
        def ConvertStringSecurityDescriptorToSecurityDescriptorW(
            self, _sddl, _rev, out_ptr, _size
        ):
            out_ptr._obj.value = 9001
            return 1

    class _FakeK32:
        def __init__(self) -> None:
            self._next = 100
            self.closed: list[int] = []

        def LocalFree(self, _ptr):
            return 0

        def CreateNamedPipeW(self, _name, open_mode, *_rest):
            h = self._next
            self._next += 1
            recorded.append(("server", open_mode & 0x3, h))
            return h

        def CreateFileW(self, _name, desired_access, *_rest):
            h = self._next
            self._next += 1
            recorded.append(("client", desired_access, h))
            return h

        def CreateEventW(self, *_args):
            h = self._next
            self._next += 1
            return h

        def ConnectNamedPipe(self, *_args):
            return 1

        def CloseHandle(self, handle):
            value = handle.value if hasattr(handle, "value") else int(handle)
            self.closed.append(value)
            return 1

    calls._advapi32 = _FakeAdvapi()
    calls._k32 = _FakeK32()
    monkeypatch.setattr(native.ctypes, "get_last_error", lambda: 0)

    req = calls.create_pipe_pair(
        direction="PARENT_WRITE_WORKER_READ", buffer_bytes=4096
    )
    rep = calls.create_pipe_pair(
        direction="WORKER_WRITE_PARENT_READ", buffer_bytes=4096
    )

    # Request pipe: server is INBOUND (0x1, reads), client is GENERIC_WRITE (writes).
    # Parent writes (client=101), worker reads (server=100).
    assert recorded[0] == ("server", 0x00000001, 100)
    assert recorded[1] == ("client", 0x40000000, 101)
    assert req == native.NativePipePair(parent_handle=101, worker_handle=100)

    # Reply pipe: server is INBOUND (0x1, reads), client is GENERIC_WRITE (writes).
    # Parent reads (server=103), worker writes (client=104).
    assert recorded[2] == ("server", 0x00000001, 103)
    assert recorded[3] == ("client", 0x40000000, 104)
    assert rep == native.NativePipePair(parent_handle=103, worker_handle=104)


def test_read_single_frame_process_exit_race_and_failure_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ctypes.wintypes

    from trading_bot.portfolio_manager.windows_metadata_worker import (
        MAX_REPLY_FRAME_BYTES,
    )

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", ctypes.wintypes.DWORD),
            ("OffsetHigh", ctypes.wintypes.DWORD),
            ("hEvent", ctypes.wintypes.HANDLE),
        ]

    class _FakePipeK32:
        def __init__(
            self,
            *,
            read_results: list[tuple[int, int]],
            wfmo_results: list[int],
            wfso_results: list[int],
            gor_results: list[tuple[int, int, bytes]],
        ) -> None:
            self.read_results = list(read_results)
            self.wfmo_results = list(wfmo_results)
            self.wfso_results = list(wfso_results)
            self.gor_results = list(gor_results)
            self.last_error = 0
            self.next_event = 500
            self.closed: list[int] = []
            self.cancel_calls = 0
            self._last_buf = None

        def CreateEventW(self, *_args):
            h = self.next_event
            self.next_event += 1
            return h

        def ReadFile(self, _h, buf, _size, _transferred, _ov):
            self._last_buf = buf
            ok, err = self.read_results.pop(0)
            self.last_error = err
            return ok

        def WaitForMultipleObjects(self, *_args):
            return self.wfmo_results.pop(0)

        def WaitForSingleObject(self, *_args):
            return self.wfso_results.pop(0)

        def GetOverlappedResult(self, _h, _ov, transferred_ptr, _wait):
            ok, err, payload = self.gor_results.pop(0)
            self.last_error = err
            if ok and payload and self._last_buf is not None:
                native.ctypes.memmove(self._last_buf, payload, len(payload))
                transferred_ptr._obj.value = len(payload)
            else:
                transferred_ptr._obj.value = 0
            return ok

        def CancelIoEx(self, *_args):
            self.cancel_calls += 1
            self.last_error = 0
            return 1

        def CloseHandle(self, handle):
            value = handle.value if hasattr(handle, "value") else int(handle)
            self.closed.append(value)
            return 1

    def _make_calls(k32: _FakePipeK32):
        calls = object.__new__(native._CtypesWin32Calls)
        calls._w = ctypes.wintypes
        calls._overlapped = OVERLAPPED
        calls._k32 = k32
        monkeypatch.setattr(native.ctypes, "get_last_error", lambda: k32.last_error)
        monkeypatch.setattr(
            native.ctypes,
            "set_last_error",
            lambda code: setattr(k32, "last_error", code),
        )
        return calls

    # 1. Process handle signals before I/O event, but I/O drains cleanly (frame + EOF).
    k32 = _FakePipeK32(
        read_results=[(0, 997), (0, 997)],
        wfmo_results=[1, 1],
        wfso_results=[0, 0],
        gor_results=[(1, 0, b'{"ok":true}\n'), (0, 109, b"")],
    )
    frame = _make_calls(k32).read_single_frame(
        10, 20, max_bytes=MAX_REPLY_FRAME_BYTES, timeout_ms=2000
    )
    assert frame == b'{"ok":true}\n'
    assert k32.cancel_calls == 0

    # 2. Process handle signals and pending I/O never settles -> cancelled & rejected.
    before_pending = len(native._PENDING_IO)
    k32_unsettled = _FakePipeK32(
        read_results=[(0, 997)],
        wfmo_results=[1],
        wfso_results=[0x102, 0],
        gor_results=[(0, 995, b"")],
    )
    with pytest.raises(native.WindowsMetadataNativeError) as exc_info:
        _make_calls(k32_unsettled).read_single_frame(
            10, 20, max_bytes=MAX_REPLY_FRAME_BYTES, timeout_ms=2000
        )
    assert exc_info.value.failure_stage == "PROCESS_EXIT_BEFORE_COMPLETE_REPLY"
    assert exc_info.value.failure_operation == "WaitForSingleObject"
    assert exc_info.value.wait_result == 0x102
    assert k32_unsettled.cancel_calls == 1
    assert len(native._PENDING_IO) == before_pending

    # 3. ReadFile initiation failure (ERROR_ACCESS_DENIED = 5).
    k32_init = _FakePipeK32(
        read_results=[(0, 5)],
        wfmo_results=[],
        wfso_results=[],
        gor_results=[],
    )
    with pytest.raises(native.WindowsMetadataNativeError) as exc_info:
        _make_calls(k32_init).read_single_frame(
            10, 20, max_bytes=MAX_REPLY_FRAME_BYTES, timeout_ms=2000
        )
    assert exc_info.value.failure_stage == "REPLY_READ_INIT_FAILED"
    assert exc_info.value.failure_operation == "ReadFile"
    assert exc_info.value.win32_error == 5

    # 4. WaitForMultipleObjects timeout (WAIT_TIMEOUT = 258).
    k32_wait = _FakePipeK32(
        read_results=[(0, 997)],
        wfmo_results=[0x102],
        wfso_results=[0],
        gor_results=[(0, 995, b"")],
    )
    with pytest.raises(native.WindowsMetadataNativeError) as exc_info:
        _make_calls(k32_wait).read_single_frame(
            10, 20, max_bytes=MAX_REPLY_FRAME_BYTES, timeout_ms=2000
        )
    assert exc_info.value.failure_stage == "REPLY_IO_WAIT_FAILED"
    assert exc_info.value.failure_operation == "WaitForMultipleObjects"
    assert exc_info.value.wait_result == 0x102

    # 5. Premature EOF (ERROR_BROKEN_PIPE = 109 before newline).
    k32_eof = _FakePipeK32(
        read_results=[(0, 997)],
        wfmo_results=[0],
        wfso_results=[],
        gor_results=[(0, 109, b"")],
    )
    with pytest.raises(native.WindowsMetadataNativeError) as exc_info:
        _make_calls(k32_eof).read_single_frame(
            10, 20, max_bytes=MAX_REPLY_FRAME_BYTES, timeout_ms=2000
        )
    assert exc_info.value.failure_stage == "PROCESS_EXIT_BEFORE_COMPLETE_REPLY"
    assert exc_info.value.failure_operation == "GetOverlappedResult"
    assert exc_info.value.win32_error == 109

    # 6. GetOverlappedResult ERROR_IO_INCOMPLETE (996) quarantines I/O.
    k32_inc = _FakePipeK32(
        read_results=[(0, 997)],
        wfmo_results=[0],
        wfso_results=[],
        gor_results=[(0, 996, b"")],
    )
    calls_inc = _make_calls(k32_inc)
    try:
        with pytest.raises(native.WindowsMetadataNativeError) as exc_info:
            calls_inc.read_single_frame(
                10, 20, max_bytes=MAX_REPLY_FRAME_BYTES, timeout_ms=2000
            )
        assert exc_info.value.failure_stage == "REPLY_COMPLETION_FAILED"
        assert exc_info.value.failure_operation == "GetOverlappedResult"
        assert exc_info.value.win32_error == 996
        assert len(native._PENDING_IO) == before_pending + 1
    finally:
        del native._PENDING_IO[before_pending:]

    # 7. Trailing bytes after newline rejected as REPLY_FRAME_VALIDATION_FAILED.
    k32_trail = _FakePipeK32(
        read_results=[(0, 997)],
        wfmo_results=[0],
        wfso_results=[],
        gor_results=[(1, 0, b'{"ok":true}\nextra')],
    )
    with pytest.raises(native.WindowsMetadataNativeError) as exc_info:
        _make_calls(k32_trail).read_single_frame(
            10, 20, max_bytes=MAX_REPLY_FRAME_BYTES, timeout_ms=2000
        )
    assert exc_info.value.failure_stage == "REPLY_FRAME_VALIDATION_FAILED"
    assert exc_info.value.failure_operation == "trailing_bytes_rejected"
