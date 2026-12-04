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
        assert not calls._cleanup_partial_createprocess_handles(71, failed)
        assert closed == [71, failed]
        assert any(
            owner is calls and handles == (failed,)
            for owner, handles in native._RETAINED_NATIVE_HANDLES[before:]
        )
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
        owner, operation, close_requested = native._PENDING_IO[-1]
        assert owner is calls
        assert operation[0] == 41
        assert operation[1] == 43
        assert type(operation[2]) is OVERLAPPED
        assert len(operation[3]) == 1
        assert close_requested is True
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
        assert native._PENDING_IO[-1][0] is calls
        assert native._PENDING_IO[-1][1] is operation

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
        assert any(
            owner is win32 and handles == (301, 300)
            for owner, handles in native._RETAINED_NATIVE_HANDLES[before:]
        )
    finally:
        del native._RETAINED_NATIVE_HANDLES[before:]
