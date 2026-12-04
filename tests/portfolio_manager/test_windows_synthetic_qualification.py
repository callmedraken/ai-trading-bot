"""Fake-only containment and closed-wire checks; no native dispatch."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from trading_bot.portfolio_manager import qualification_attempt as custody
from trading_bot.portfolio_manager import (
    synthetic_native_qualification_protocol as wire,
)
from trading_bot.portfolio_manager import (
    windows_synthetic_qualification_supervisor as supervisor,
)
from trading_bot.portfolio_manager import (
    windows_synthetic_qualification_worker_entry as entry,
)
from trading_bot.portfolio_manager.qualification_attempt import (
    PM2AMetadataLoopbackCleanupStatus,
)
from trading_bot.portfolio_manager.windows_metadata_native import (
    NativeTcpRow,
    WindowsPythonRuntimeIdentity,
)

HEAD = "a" * 40
TREE = "b" * 40
ATTEMPT = "c" * 32
DIGEST = "d" * 64


def _request() -> wire.SyntheticNativeWorkerRequest:
    return wire.SyntheticNativeWorkerRequest(
        ATTEMPT,
        HEAD,
        TREE,
        42,
        DIGEST,
        DIGEST,
        DIGEST,
        DIGEST,
        DIGEST,
        DIGEST,
        60_000_000_100,
    )


def test_closed_wire_rejects_duplicate_wrong_and_oversized_frames() -> None:
    request = _request()
    frame = wire.encode_synthetic_native_request(request)
    assert wire.decode_synthetic_native_request(frame) == request
    with pytest.raises(wire.SyntheticNativeProtocolError):
        wire.decode_synthetic_native_request(frame[:-1])
    with pytest.raises(wire.SyntheticNativeProtocolError):
        wire.decode_synthetic_native_request(frame + b"x" * 4096)
    with pytest.raises(wire.SyntheticNativeProtocolError):
        wire.decode_synthetic_native_request(
            frame.replace(b'"schema":', b'"schema":0,"schema":', 1)
        )


def test_worker_claim_reads_only_bound_local_records(tmp_path: Path) -> None:
    record = {
        "schema": "arch152-pm-operational-native-synthetic-reservation/v1",
        "attempt_id": ATTEMPT,
        "expected_source_head": HEAD,
        "expected_source_tree": TREE,
        "consumption": "CONSUMED_ON_RESERVATION",
    }
    record_raw = (json.dumps(record, sort_keys=True) + "\n").encode("ascii")
    record_digest = hashlib.sha256(record_raw).hexdigest()
    claim = {
        "schema": "arch152-pm-operational-native-synthetic-worker-claim/v1",
        "attempt_id": ATTEMPT,
        "expected_source_head": HEAD,
        "expected_source_tree": TREE,
        "source_certification_run_id": 42,
        "attempt_record_sha256": record_digest,
        "runtime_fingerprint": DIGEST,
        "environment_sha256": DIGEST,
        "entry_sha256": DIGEST,
        "executable_sha256": DIGEST,
        "deadline_monotonic_ns": 1000,
        "loopback_address": "127.0.0.1",
        "loopback_port": 18765,
        "consumption": "CONSUMED_ON_CLAIM",
    }
    claim_raw = (json.dumps(claim, sort_keys=True) + "\n").encode("ascii")
    (tmp_path / "attempt.json").write_bytes(record_raw)
    (tmp_path / "worker-claim.json").write_bytes(claim_raw)
    kwargs = {
        "attempt_directory": str(tmp_path),
        "attempt_id": ATTEMPT,
        "expected_source_head": HEAD,
        "expected_source_tree": TREE,
        "source_certification_run_id": 42,
        "attempt_record_sha256": record_digest,
        "worker_claim_sha256": hashlib.sha256(claim_raw).hexdigest(),
        "runtime_fingerprint": DIGEST,
        "environment_sha256": DIGEST,
        "entry_sha256": DIGEST,
        "executable_sha256": DIGEST,
        "deadline_monotonic_ns": 1000,
    }
    assert entry._validate_worker_claim(**kwargs)
    assert not entry._validate_worker_claim(**{**kwargs, "attempt_id": "e" * 32})
    (tmp_path / "worker-claim.json").write_bytes(claim_raw + b" ")
    assert not entry._validate_worker_claim(**kwargs)
    with pytest.raises(wire.SyntheticNativeProtocolError):
        wire.decode_synthetic_native_reply(
            b'{"schema":"arch152-pm-operational-native-synthetic-reply/v1"}\n'
        )


class _FakeApi:
    synthetic_environment_sha256 = DIGEST
    synthetic_entry_sha256 = DIGEST
    synthetic_runtime_fingerprint = DIGEST
    pending_io_resolved = True
    loopback_endpoint = wire.SyntheticLoopbackEndpoint()

    def __init__(self, *, wrong_reply: bool = False, unresolved_exit: bool = False):
        self.calls: list[str] = []
        self.payload: bytes | None = None
        self.wrong_reply = wrong_reply
        self.unresolved_exit = unresolved_exit

    def create_job(self, **_kwargs):
        self.calls.append("job")
        return "job"

    def set_job_limits(self, _job, **kwargs):
        assert kwargs["active_process_limit"] == 1
        assert kwargs["kill_on_job_close"] is True
        self.calls.append("limits")
        return True

    def create_suspended_worker(self, **_kwargs):
        self.calls.append("suspended")
        return "worker"

    def worker_process_id(self, _worker):
        return 1234

    def assign_process_to_job(self, _job, _worker, **_kwargs):
        self.calls.append("assigned")
        return True

    def deliver_request(self, _worker, payload, **_kwargs):
        self.calls.append("delivered")
        self.payload = payload
        return True

    def resume_thread(self, _worker, **_kwargs):
        self.calls.append("resumed")
        return 1

    def verify_active_synthetic_listener(self, _worker, **_kwargs):
        self.calls.append("listener")
        return NativeTcpRow("127.0.0.1", 18765, 1234, 2)

    def connect_synthetic_listener(self, _worker, **_kwargs):
        self.calls.append("connected")
        return True

    def read_worker_reply(self, _worker, **_kwargs):
        self.calls.append("reply")
        assert self.payload is not None
        request = wire.decode_synthetic_native_request(self.payload)
        return wire.SyntheticNativeWorkerReply(
            "e" * 32 if self.wrong_reply else request.attempt_id,
            request.expected_source_head,
            request.expected_source_tree,
            request.source_certification_run_id,
            request.attempt_record_sha256,
            request.worker_claim_sha256,
            request.runtime_fingerprint,
            request.environment_sha256,
            1234,
            True,
        )

    def wait_for_process_exit(self, _worker, **_kwargs):
        self.calls.append("exit")
        return None if self.unresolved_exit else 0

    def verify_loopback_cleanup(self, _worker, **_kwargs):
        self.calls.append("closed")
        return PM2AMetadataLoopbackCleanupStatus.VERIFIED_CLOSED

    def terminate_job(self, _job, **_kwargs):
        self.calls.append("terminated")

    def terminate_process(self, _worker, **_kwargs):
        self.calls.append("terminated")

    def close_worker(self, _worker):
        self.calls.append("worker_closed")
        return True

    def close_job(self, _job):
        self.calls.append("job_closed")
        return True


@pytest.mark.parametrize(
    ("wrong_reply", "unresolved_exit", "expected"),
    [(False, False, "CLEAN"), (True, False, "AMBIGUOUS"), (False, True, "AMBIGUOUS")],
)
def test_supervisor_consumes_one_attempt_and_requires_full_witness(
    monkeypatch: pytest.MonkeyPatch,
    wrong_reply: bool,
    unresolved_exit: bool,
    expected: str,
) -> None:
    reservation = SimpleNamespace(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        attempt_record_sha256=DIGEST,
        source=SimpleNamespace(source_certification_run_id=42),
    )
    monkeypatch.setattr(
        supervisor,
        "prepare_pm_operational_native_synthetic_attempt",
        lambda **_kwargs: SimpleNamespace(reservation=reservation),
    )
    monkeypatch.setattr(
        supervisor,
        "pm_operational_native_synthetic_source_is_current",
        lambda _reservation: True,
    )
    monkeypatch.setattr(
        supervisor,
        "create_pm_operational_native_synthetic_worker_claim",
        lambda *_args, **_kwargs: (Path("claim.json"), DIGEST),
    )
    captured: list[dict[str, object]] = []

    def persist(_reservation, evidence, **_kwargs):
        captured.append(evidence)
        return evidence

    monkeypatch.setattr(
        supervisor, "persist_pm_operational_native_synthetic_outcome", persist
    )
    api = _FakeApi(wrong_reply=wrong_reply, unresolved_exit=unresolved_exit)
    runtime = WindowsPythonRuntimeIdentity(
        "python", "launcher", DIGEST, "3.14.0", "root", ("src",)
    )
    outcome = supervisor.supervise_synthetic_native_qualification(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        native_api_factory=lambda *_args: api,
        monotonic_ns=lambda: 100,
    )
    assert outcome["status"] == expected
    assert captured == [outcome]
    assert api.calls[:6] == [
        "job",
        "limits",
        "suspended",
        "assigned",
        "delivered",
        "resumed",
    ]
    assert api.calls.count("resumed") == 1
    assert api.calls[-2:] == ["worker_closed", "job_closed"]
    if expected == "CLEAN":
        assert custody._valid_synthetic_native_clean_evidence(outcome)
        assert outcome["containment"]["listener_pid_matches_worker"] is True
        assert outcome["containment"]["process_exit_code"] == 0
        assert outcome["containment"]["loopback_closed_after_exit"] is True


class _InjectedClock:
    def __init__(self, now: int = 1_000) -> None:
        self.now = now

    def __call__(self) -> int:
        return self.now


class _FakeWin32ForSynthetic:
    def __init__(
        self,
        clock: _InjectedClock,
        *,
        expire_at: str | None = None,
        ambiguous_assign: bool = False,
        fail_terminate: bool = False,
        fail_terminate_process: bool | None = None,
        fail_terminate_job: bool | None = None,
        fail_wait_process: bool = False,
        wait_result: bool = True,
        exit_code: int = 0,
    ) -> None:
        self.clock = clock
        self.expire_at = expire_at
        self.ambiguous_assign = ambiguous_assign
        self.fail_terminate_process = (
            fail_terminate if fail_terminate_process is None else fail_terminate_process
        )
        self.fail_terminate_job = (
            fail_terminate if fail_terminate_job is None else fail_terminate_job
        )
        self.fail_wait_process = fail_wait_process
        self.wait_result = wait_result
        self.exit_code = exit_code
        self.calls: list[str] = []
        self.closed_handles: list[int] = []
        self.terminate_process_handles: list[int] = []
        self.terminate_job_handles: list[int] = []
        self.resume_calls = 0
        self.deadline_ns = clock.now + supervisor.TOTAL_NS
        self.last_request_payload: bytes | None = None

    def _maybe_expire(self, point: str) -> None:
        if self.expire_at == point:
            self.clock.now = self.deadline_ns

    def create_job(self) -> int:
        self.calls.append("create_job")
        return 10

    def set_job_limits(self, _job_handle: int, *, active_process_limit: int) -> None:
        assert active_process_limit == 1
        self.calls.append("set_job_limits")

    def create_pipe_pair(self, *, direction: str, buffer_bytes: int):
        del buffer_bytes
        from trading_bot.portfolio_manager.windows_metadata_native import NativePipePair

        base = 200 if direction == "PARENT_WRITE_WORKER_READ" else 202
        return NativePipePair(base, base + 1)

    def set_handle_inheritable(self, _handle: int, *, inheritable: bool) -> None:
        del inheritable

    def create_suspended_process(self, **_kwargs):
        from trading_bot.portfolio_manager.windows_metadata_native import NativeProcess

        self.calls.append("create_suspended_process")
        return NativeProcess(500, 300, 301)

    def assign_process_to_job(self, _job_handle: int, _process_handle: int) -> bool:
        self.calls.append("assign_process_to_job")
        self._maybe_expire("during_assign")
        if self.ambiguous_assign:
            raise OSError("fake ambiguous assignment")
        return True

    def write_overlapped(self, _handle: int, payload: bytes, *, timeout_ms: int) -> int:
        del timeout_ms
        self.calls.append("write_overlapped")
        self.last_request_payload = payload
        self._maybe_expire("during_ipc")
        return len(payload)

    def read_single_frame(self, _handle, _process_handle, *, max_bytes, timeout_ms):
        del max_bytes, timeout_ms
        self.calls.append("read_single_frame")
        assert self.last_request_payload is not None
        req = wire.decode_synthetic_native_request(self.last_request_payload)
        reply = wire.SyntheticNativeWorkerReply(
            req.attempt_id,
            req.expected_source_head,
            req.expected_source_tree,
            req.source_certification_run_id,
            req.attempt_record_sha256,
            req.worker_claim_sha256,
            req.runtime_fingerprint,
            req.environment_sha256,
            500,
            True,
        )
        return wire.encode_synthetic_native_reply(reply)

    def resume_thread(self, _thread_handle: int) -> int:
        self.calls.append("resume_thread")
        self.resume_calls += 1
        return 1

    def terminate_process(self, process_handle: int) -> None:
        self.calls.append("terminate_process")
        self._maybe_expire("during_terminate")
        self.terminate_process_handles.append(process_handle)
        if self.fail_terminate_process:
            raise OSError("fake terminate_process failure")

    def terminate_job(self, job_handle: int) -> None:
        self.calls.append("terminate_job")
        self._maybe_expire("during_terminate")
        self.terminate_job_handles.append(job_handle)
        if self.fail_terminate_job:
            raise OSError("fake terminate_job failure")

    def wait_process(self, _process_handle: int, *, timeout_ms: int) -> bool:
        assert timeout_ms > 0
        self.calls.append("wait_process")
        self._maybe_expire("during_wait")
        if self.fail_wait_process:
            raise OSError("fake wait_process failure")
        return self.wait_result

    def get_exit_code(self, _process_handle: int) -> int:
        self.calls.append("get_exit_code")
        return self.exit_code

    def tcp_table_ipv4(self) -> tuple[NativeTcpRow, ...]:
        return ()

    def close_handle(self, handle: int) -> None:
        self.closed_handles.append(handle)


def _run_synthetic_with_native_api(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    expire_at: str | None = None,
    ambiguous_assign: bool = False,
    fail_terminate: bool = False,
    fail_terminate_process: bool | None = None,
    fail_terminate_job: bool | None = None,
    fail_wait_process: bool = False,
    wait_result: bool = True,
    exit_code: int = 0,
    expire_before_assign: bool = False,
    expire_before_resume: bool = False,
    expire_during_publish: bool = False,
):
    from trading_bot.portfolio_manager import windows_metadata_native as native

    clock = _InjectedClock(1_000)
    win32 = _FakeWin32ForSynthetic(
        clock,
        expire_at=expire_at,
        ambiguous_assign=ambiguous_assign,
        fail_terminate=fail_terminate,
        fail_terminate_process=fail_terminate_process,
        fail_terminate_job=fail_terminate_job,
        fail_wait_process=fail_wait_process,
        wait_result=wait_result,
        exit_code=exit_code,
    )
    entry_file = tmp_path / "synthetic_entry.py"
    entry_file.write_text("pass\n", encoding="ascii")
    attempt_dir = tmp_path / f"arch152-pm-operational-native-synthetic-{ATTEMPT}"
    attempt_dir.mkdir()
    source = custody._SourceIdentity(
        repository=str(tmp_path),
        branch="feature/robinhood-portfolio-manager-current",
        head=HEAD,
        tree=TREE,
        origin="https://github.com/callmedraken/ai-trading-bot.git",
        remote_feature_head=HEAD,
        remote_develop_head="e" * 40,
        feature_authority="PASS",
        prospective_develop_authority="PASS",
        source_certification_run_id=42,
        retained_source_proof_json="{}",
    )
    reservation = custody.PMOperationalNativeSyntheticReservation(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source=source,
        attempt_directory=attempt_dir,
        attempt_record_sha256=DIGEST,
    )
    monkeypatch.setattr(
        supervisor,
        "prepare_pm_operational_native_synthetic_attempt",
        lambda **_kwargs: SimpleNamespace(reservation=reservation),
    )
    monkeypatch.setattr(
        supervisor,
        "pm_operational_native_synthetic_source_is_current",
        lambda _r: True,
    )
    monkeypatch.setattr(
        native,
        "pm_operational_native_synthetic_source_is_current",
        lambda _r: True,
    )
    monkeypatch.setattr(
        native, "_private_entry_path", lambda _root, *, synthetic=False: entry_file
    )
    monkeypatch.setattr(
        native,
        "validate_pm_operational_native_synthetic_worker_claim",
        lambda **_kwargs: True,
    )
    monkeypatch.setattr(
        supervisor,
        "create_pm_operational_native_synthetic_worker_claim",
        lambda *_args, **_kwargs: (attempt_dir / "worker-claim.json", DIGEST),
    )
    captured: list[dict[str, object]] = []

    def persist(_reservation, evidence, *, deadline_monotonic_ns, monotonic_ns):
        if expire_during_publish:
            clock.now = deadline_monotonic_ns
        captured.append(evidence)
        expired = monotonic_ns() >= deadline_monotonic_ns
        return SimpleNamespace(
            status=custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS
            if expired or evidence["status"] != "CLEAN"
            else custody.PMOperationalNativeSyntheticResultStatus.CLEAN_ACCEPTED,
            acceptance=None if expired or evidence["status"] != "CLEAN" else object(),
            evidence=evidence,
        )

    monkeypatch.setattr(
        supervisor, "persist_pm_operational_native_synthetic_outcome", persist
    )

    class _WrappedNativeApi(native.WindowsSyntheticQualificationNativeApi):
        def worker_process_id(self, worker: object) -> int:
            pid = super().worker_process_id(worker)
            if expire_before_assign:
                clock.now = clock.now + supervisor.TOTAL_NS
            return pid

        def deliver_request(self, worker, payload, *, deadline_monotonic_ns):
            ok = super().deliver_request(
                worker, payload, deadline_monotonic_ns=deadline_monotonic_ns
            )
            if expire_before_resume:
                clock.now = deadline_monotonic_ns
            return ok

    runtime = WindowsPythonRuntimeIdentity(
        "python", "launcher", DIGEST, "3.14.0", str(tmp_path), (str(tmp_path / "src"),)
    )
    before_retained = len(native._RETAINED_NATIVE_HANDLES)
    try:
        result = supervisor.supervise_synthetic_native_qualification(
            attempt_id=ATTEMPT,
            expected_source_head=HEAD,
            expected_source_tree=TREE,
            source_certification_run_id=42,
            runtime=runtime,
            native_api_factory=lambda res, ident: _WrappedNativeApi(
                reservation=res,
                runtime_identity=ident,
                loopback_endpoint=wire.SyntheticLoopbackEndpoint(),
                monotonic_ns=clock,
                win32=win32,
            ),
            monotonic_ns=clock,
        )
        retained_after = list(native._RETAINED_NATIVE_HANDLES[before_retained:])
    finally:
        del native._RETAINED_NATIVE_HANDLES[before_retained:]
    return result, captured[0], win32, retained_after


def test_expired_before_job_assignment_terminates_unassigned_suspended_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, evidence, win32, retained = _run_synthetic_with_native_api(
        tmp_path, monkeypatch, expire_before_assign=True
    )
    assert (
        result.status
        is custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS
    )
    assert result.acceptance is None
    assert evidence["status"] == "AMBIGUOUS"
    assert win32.resume_calls == 0
    assert win32.terminate_process_handles == [300]
    assert "wait_process" in win32.calls
    assert evidence["containment"]["process_exit_witnessed"] is True
    assert evidence["containment"]["process_exit_before_deadline"] is False
    assert evidence["containment"]["worker_handles_closed"] is True
    assert evidence["completed_before_deadline"] is False
    assert 300 in win32.closed_handles
    assert retained == []


def test_ambiguous_assignment_conservatively_terminates_process_and_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, evidence, win32, _retained = _run_synthetic_with_native_api(
        tmp_path, monkeypatch, ambiguous_assign=True
    )
    assert (
        result.status
        is custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS
    )
    assert win32.resume_calls == 0
    assert win32.terminate_process_handles == [300]
    assert win32.terminate_job_handles == [10]
    assert evidence["containment"]["assigned_before_resume"] is False
    assert evidence["containment"]["process_exit_witnessed"] is True


@pytest.mark.parametrize(
    ("kwargs", "expect_terminate_job"),
    [
        ({"expire_before_resume": True}, True),
        ({"expire_at": "during_ipc"}, True),
        ({"expire_at": "during_terminate", "expire_before_resume": True}, True),
        ({"expire_at": "during_wait", "expire_before_resume": True}, True),
        ({"expire_during_publish": True, "expire_before_resume": True}, True),
    ],
)
def test_deadline_expiry_during_containment_phases_never_cleans_or_resumes_late(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kwargs: dict[str, object],
    expect_terminate_job: bool,
) -> None:
    result, evidence, win32, _retained = _run_synthetic_with_native_api(
        tmp_path, monkeypatch, **kwargs
    )
    assert (
        result.status
        is custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS
    )
    assert result.acceptance is None
    assert win32.resume_calls == 0
    if expect_terminate_job:
        assert win32.terminate_job_handles == [10]
    assert "wait_process" in win32.calls
    assert evidence["containment"]["process_exit_witnessed"] is True
    assert evidence["containment"]["process_exit_before_deadline"] is False
    assert evidence["completed_before_deadline"] is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {"expire_before_assign": True, "wait_result": False},
        {"expire_before_assign": True, "exit_code": 259},
        {"expire_before_assign": True, "fail_terminate": True, "wait_result": False},
    ],
)
def test_unverified_exit_or_failed_termination_retains_process_handles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kwargs: dict[str, object]
) -> None:
    result, evidence, win32, retained = _run_synthetic_with_native_api(
        tmp_path, monkeypatch, **kwargs
    )
    assert (
        result.status
        is custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS
    )
    assert result.acceptance is None
    assert win32.resume_calls == 0
    assert evidence["containment"]["process_exit_witnessed"] is False
    assert evidence["containment"]["worker_handles_closed"] is False
    assert 300 not in win32.closed_handles
    assert 301 not in win32.closed_handles
    assert any(owner is win32 and handles == (301, 300) for owner, handles in retained)


@pytest.mark.parametrize(
    (
        "fail_terminate_process",
        "fail_terminate_job",
        "fail_wait_process",
        "wait_result",
        "expect_exit_witnessed",
    ),
    [
        # 1. Ambiguous assign: terminate_process fails, terminate_job succeeds.
        (True, False, False, True, True),
        # 2. Ambiguous assign: terminate_process succeeds, terminate_job fails.
        (False, True, False, True, True),
        # 3. Ambiguous assign: both termination paths fail; wait still runs.
        (True, True, False, False, False),
        # 4. Termination raises while process independently exited.
        (True, True, False, True, True),
        # 5. Exit observation fails after applicable termination operations.
        (False, False, True, True, False),
    ],
)
def test_c1a_independent_cleanup_boundaries_never_suppress_sibling_operations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail_terminate_process: bool,
    fail_terminate_job: bool,
    fail_wait_process: bool,
    wait_result: bool,
    expect_exit_witnessed: bool,
) -> None:
    result, evidence, win32, retained = _run_synthetic_with_native_api(
        tmp_path,
        monkeypatch,
        ambiguous_assign=True,
        fail_terminate_process=fail_terminate_process,
        fail_terminate_job=fail_terminate_job,
        fail_wait_process=fail_wait_process,
        wait_result=wait_result,
    )
    assert (
        result.status
        is custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS
    )
    assert result.acceptance is None
    assert win32.terminate_process_handles == [300]
    assert win32.terminate_job_handles == [10]
    assert "wait_process" in win32.calls
    assert evidence["containment"]["process_exit_witnessed"] is expect_exit_witnessed
    if expect_exit_witnessed:
        assert evidence["containment"]["worker_handles_closed"] is True
        assert 300 in win32.closed_handles
    else:
        assert evidence["containment"]["worker_handles_closed"] is False
        assert 300 not in win32.closed_handles
        assert any(
            owner is win32 and handles == (301, 300) for owner, handles in retained
        )


def test_c1b_operator_lifecycle_and_unresolved_ownership_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import json

    from trading_bot.portfolio_manager import windows_metadata_native as native
    from trading_bot.portfolio_manager import (
        windows_synthetic_qualification_operator as operator,
    )

    runtime = WindowsPythonRuntimeIdentity(
        direct_executable=str(tmp_path / "python.exe"),
        launcher_executable=str(tmp_path / "python.exe"),
        executable_sha256="a" * 64,
        python_version="3.14.0",
        source_root=str(tmp_path),
        trusted_import_roots=(str(tmp_path / "src"),),
    )

    # 1. Clean accepted operator completion.
    out = io.StringIO()
    clean_result = custody.PMOperationalNativeSyntheticResult(
        custody.PMOperationalNativeSyntheticResultStatus.CLEAN_ACCEPTED,
        "SYNTHETIC_NATIVE_CONTAINMENT_QUALIFIED",
        tmp_path / "e.json",
        "a" * 64,
        tmp_path / "r.json",
        "b" * 64,
        object(),  # type: ignore[arg-type]
    )
    code = operator.run_operator(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        supervisor=lambda **_kw: clean_result,
        unresolved_count=lambda: 0,
        stream=out,
    )
    assert code == 0
    assert json.loads(out.getvalue().strip())["status"] == "CLEAN_ACCEPTED"

    # 2. Consumed blocked outcome with no outstanding resources.
    out = io.StringIO()
    blocked_result = custody.PMOperationalNativeSyntheticResult(
        custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_BLOCKED,
        "JOB_CREATE_FAILED",
        tmp_path / "e.json",
        "a" * 64,
        tmp_path / "r.json",
        "b" * 64,
        None,
    )
    code = operator.run_operator(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        supervisor=lambda **_kw: blocked_result,
        unresolved_count=lambda: 0,
        stream=out,
    )
    assert code == 2
    assert json.loads(out.getvalue().strip())["unresolved_ownership"] is False

    # 3. Consumed ambiguous outcome with verified cleanup (no hold needed).
    out = io.StringIO()
    ambig_clean = custody.PMOperationalNativeSyntheticResult(
        custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS,
        "WORKER_EXIT_LATE",
        tmp_path / "e.json",
        "a" * 64,
        tmp_path / "r.json",
        "b" * 64,
        None,
    )
    code = operator.run_operator(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        supervisor=lambda **_kw: ambig_clean,
        unresolved_count=lambda: 0,
        stream=out,
    )
    assert code == 2
    assert "UNRESOLVED_PROCESS_OWNERSHIP_HOLD" not in out.getvalue()

    # 4. Consumed ambiguous outcome with unresolved process ownership:
    #    reconcile_retained_native_handles retains handle until positive exit proof.
    monkeypatch.setattr(native, "_RETAINED_NATIVE_HANDLES", [])
    clock = _InjectedClock(1_000)
    win32 = _FakeWin32ForSynthetic(clock, wait_result=False, exit_code=259)
    native._retain_native_handles(win32, (301, 300))
    assert native.retained_unresolved_handle_count() == 1
    polls = 0

    def reconcile_then_exit() -> int:
        nonlocal polls
        polls += 1
        if polls >= 2:
            win32.wait_result = True
            win32.exit_code = 1
        return native.reconcile_retained_native_handles(wait_timeout_ms=10)

    out = io.StringIO()
    code = operator.run_operator(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        supervisor=lambda **_kw: ambig_clean,
        unresolved_count=native.retained_unresolved_handle_count,
        reconcile_unresolved=reconcile_then_exit,
        sleep_fn=lambda _s: None,
        stream=out,
    )
    assert code == 2
    assert polls == 2
    assert native.retained_unresolved_handle_count() == 0
    assert 300 in win32.closed_handles and 301 in win32.closed_handles
    assert "UNRESOLVED_PROCESS_OWNERSHIP_HOLD" in out.getvalue()
    assert "UNRESOLVED_PROCESS_OWNERSHIP_CLEARED" in out.getvalue()

    # 5. Failed evidence/receipt publication with unresolved ownership still holds.
    monkeypatch.setattr(native, "_RETAINED_NATIVE_HANDLES", [])
    win32_stuck = _FakeWin32ForSynthetic(clock, wait_result=False, exit_code=259)
    native._retain_native_handles(win32_stuck, (301, 300))
    out = io.StringIO()

    def raise_on_publish(**_kw):
        raise OSError("receipt write failed")

    code = operator.run_operator(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        supervisor=raise_on_publish,
        unresolved_count=native.retained_unresolved_handle_count,
        reconcile_unresolved=lambda: native.reconcile_retained_native_handles(
            wait_timeout_ms=10
        ),
        sleep_fn=lambda _s: None,
        max_hold_polls=2,
        stream=out,
    )
    assert code == 2
    assert native.retained_unresolved_handle_count() == 1
    assert 300 not in win32_stuck.closed_handles
    assert "UNRESOLVED_PROCESS_OWNERSHIP_HELD_ON_LIMIT" in out.getvalue()


def test_c1b_timely_clean_to_late_publication_transition_never_accepts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orig_tcp = _FakeWin32ForSynthetic.tcp_table_ipv4
    called_tcp = 0

    def tcp_with_listener(self):
        nonlocal called_tcp
        called_tcp += 1
        if called_tcp == 1:
            return (NativeTcpRow("127.0.0.1", 18765, 500, 2),)
        return orig_tcp(self)

    monkeypatch.setattr(_FakeWin32ForSynthetic, "tcp_table_ipv4", tcp_with_listener)
    result, evidence, _win32, _retained = _run_synthetic_with_native_api(
        tmp_path, monkeypatch, expire_during_publish=True
    )
    assert (
        result.status
        is custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS
    )
    assert result.acceptance is None
    assert evidence["completed_before_deadline"] is False
