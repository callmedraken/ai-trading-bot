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
    WindowsMetadataNativeError,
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

    def __init__(
        self,
        *,
        wrong_reply: bool = False,
        unresolved_exit: bool = False,
        resume_error: type[BaseException] | None = None,
    ):
        self.calls: list[str] = []
        self.payload: bytes | None = None
        self.wrong_reply = wrong_reply
        self.unresolved_exit = unresolved_exit
        self.resume_error = resume_error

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
        if self.resume_error is not None:
            raise self.resume_error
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
        "prepare_pm_operational_native_synthetic_cold_source",
        lambda **_kwargs: SimpleNamespace(
            status=custody.PMOperationalNativeSyntheticPreparationStatus.READY,
            reason="READY",
            session=object(),
        ),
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
        assert outcome["worker_failure_reason"] is None
        assert {
            "cold_preparation_ms",
            "reservation_ms",
            "pre_job_validation_ms",
            "job_setup_ms",
            "process_creation_ms",
            "job_assignment_ms",
            "worker_claim_ms",
            "request_delivery_ms",
            "pre_release_validation_ms",
            "worker_release_ms",
            "listener_verification_ms",
            "handshake_ms",
            "reply_ms",
            "process_exit_ms",
            "cleanup_ms",
            "acceptance_total_before_persist_ms",
        } <= set(outcome["stage_timings_ms"])
        assert outcome["containment"]["listener_pid_matches_worker"] is True
        assert outcome["containment"]["process_exit_code"] == 0
        assert outcome["containment"]["loopback_closed_after_exit"] is True


@pytest.mark.parametrize(
    ("resume_error", "expected_reason"),
    [
        (KeyboardInterrupt, "OPERATOR_INTERRUPT_DURING_NATIVE_ATTEMPT"),
        (RuntimeError, "NATIVE_OUTCOME_UNKNOWN"),
    ],
)
def test_supervisor_distinguishes_interrupt_and_still_runs_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    resume_error: type[BaseException],
    expected_reason: str,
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
        "prepare_pm_operational_native_synthetic_cold_source",
        lambda **_kwargs: SimpleNamespace(
            status=custody.PMOperationalNativeSyntheticPreparationStatus.READY,
            reason="READY",
            session=object(),
        ),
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
    api = _FakeApi(resume_error=resume_error)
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

    assert outcome["status"] == "AMBIGUOUS"
    assert outcome["reason"] == expected_reason
    assert outcome["containment"]["process_exit_witnessed"] is True
    assert api.calls[-2:] == ["worker_closed", "job_closed"]
    assert captured == [outcome]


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
    persist_real: bool = False,
    late_publish_boundary: str | None = None,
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
    source_proof = {
        "schema": "arch152-pm-par7-retained-source-proof/v1",
        "repository": "callmedraken/ai-trading-bot",
        "repository_id": 7,
        "artifact_id": 7003,
        "branch": "feature/robinhood-portfolio-manager-current",
        "run_id": 42,
        "run_attempt": 1,
        "checkpoint": "arch152-pm-parallel-portfolio-manager-completion",
        "profile": "full",
        "certified_head": HEAD,
        "certified_tree": TREE,
        "publication_range": {
            "base": "f" * 40,
            "head": HEAD,
            "tree": TREE,
            "branch": "feature/robinhood-portfolio-manager-current",
            "source": "GITHUB_PUSH",
            "changed_paths": ["src/example.py"],
        },
        "current_head": HEAD,
        "current_tree": TREE,
        "docs_only_descendants": [],
        "docs_only_path_digest": hashlib.sha256(b"[]").hexdigest(),
        # This fixture preserves the exact retained PAR7 v1 proof route.
        "active_coverage_evidence": {
            "proof_schema": "arch152-active-coverage-from-full/v1"
        },
    }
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
        retained_source_proof_json=json.dumps(
            source_proof, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ),
    )
    attempt_record = {
        "schema": "arch152-pm-operational-native-synthetic-reservation/v1",
        "attempt_id": ATTEMPT,
        "expected_source_head": HEAD,
        "expected_source_tree": TREE,
        "consumption": "CONSUMED_ON_RESERVATION",
        "source": custody._source_record(source, include_metadata_proof=True),
        "reserved_at_utc": "2026-12-04T00:00:00+00:00",
    }
    attempt_record_raw = (
        json.dumps(attempt_record, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("ascii")
    attempt_record_sha256 = hashlib.sha256(attempt_record_raw).hexdigest()
    (attempt_dir / "attempt.json").write_bytes(attempt_record_raw)
    if persist_real:
        monkeypatch.setattr(custody, "_resolve_attempt_root", lambda: tmp_path)
    reservation = custody.PMOperationalNativeSyntheticReservation(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source=source,
        attempt_directory=attempt_dir,
        attempt_record_sha256=attempt_record_sha256,
    )
    monkeypatch.setattr(
        supervisor,
        "prepare_pm_operational_native_synthetic_cold_source",
        lambda **_kwargs: SimpleNamespace(
            status=custody.PMOperationalNativeSyntheticPreparationStatus.READY,
            reason="READY",
            session=object(),
        ),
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

    def create_worker_claim(
        _reservation,
        *,
        runtime_fingerprint,
        environment_sha256,
        entry_sha256,
        executable_sha256,
        deadline_monotonic_ns,
    ):
        claim_material = {
            "schema": "arch152-pm-operational-native-synthetic-worker-claim/v1",
            "attempt_id": ATTEMPT,
            "expected_source_head": HEAD,
            "expected_source_tree": TREE,
            "source_certification_run_id": 42,
            "attempt_record_sha256": attempt_record_sha256,
            "runtime_fingerprint": runtime_fingerprint,
            "environment_sha256": environment_sha256,
            "entry_sha256": entry_sha256,
            "executable_sha256": executable_sha256,
            "deadline_monotonic_ns": deadline_monotonic_ns,
            "loopback_address": "127.0.0.1",
            "loopback_port": 18765,
            "consumption": "CONSUMED_ON_CLAIM",
        }
        claim_raw = (
            json.dumps(claim_material, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode("ascii")
        claim_path = attempt_dir / "worker-claim.json"
        claim_path.write_bytes(claim_raw)
        return claim_path, hashlib.sha256(claim_raw).hexdigest()

    monkeypatch.setattr(
        supervisor,
        "create_pm_operational_native_synthetic_worker_claim",
        create_worker_claim,
    )
    captured: list[dict[str, object]] = []

    if persist_real:
        original_write_once = custody._write_once

        def controlled_write_once(path, material):
            result = original_write_once(path, material)
            if late_publish_boundary == Path(path).name:
                clock.now = win32.deadline_ns
            return result

        monkeypatch.setattr(custody, "_write_once", controlled_write_once)
        monkeypatch.setattr(
            supervisor,
            "persist_pm_operational_native_synthetic_outcome",
            custody.persist_pm_operational_native_synthetic_outcome,
        )
    else:

        def persist(_reservation, evidence, *, deadline_monotonic_ns, monotonic_ns):
            if expire_during_publish:
                clock.now = deadline_monotonic_ns
            captured.append(evidence)
            expired = monotonic_ns() >= deadline_monotonic_ns
            return SimpleNamespace(
                status=custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS
                if expired or evidence["status"] != "CLEAN"
                else custody.PMOperationalNativeSyntheticResultStatus.CLEAN_ACCEPTED,
                acceptance=None
                if expired or evidence["status"] != "CLEAN"
                else object(),
                evidence=evidence,
            )

        monkeypatch.setattr(
            supervisor, "persist_pm_operational_native_synthetic_outcome", persist
        )

    class _WrappedNativeApi(native.WindowsSyntheticQualificationNativeApi):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.fake_loopback_handshake_complete = False

        def connect_synthetic_listener(self, worker, *, deadline_monotonic_ns):
            assert self.worker_process_id(worker) == 500
            assert self.loopback_endpoint.address == "127.0.0.1"
            assert self.loopback_endpoint.port == 18765
            self.fake_loopback_handshake_complete = True
            return True

        def read_worker_reply(self, worker, *, deadline_monotonic_ns):
            assert self.fake_loopback_handshake_complete
            return super().read_worker_reply(
                worker, deadline_monotonic_ns=deadline_monotonic_ns
            )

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
    if not captured:
        captured.append(json.loads(result.evidence_file.read_text(encoding="ascii")))
    return result, captured[0], win32, retained_after, reservation


def test_expired_before_job_assignment_terminates_unassigned_suspended_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, evidence, win32, retained, _reservation = _run_synthetic_with_native_api(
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
    result, evidence, win32, _retained, _reservation = _run_synthetic_with_native_api(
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
    result, evidence, win32, _retained, _reservation = _run_synthetic_with_native_api(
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
    from trading_bot.portfolio_manager import windows_metadata_native as native

    result, evidence, win32, retained, _reservation = _run_synthetic_with_native_api(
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
    assert {
        (record.handle, record.kind) for record in retained if record.api is win32
    } == {
        (300, native._NativeResourceKind.PROCESS),
        (301, native._NativeResourceKind.PRIMARY_THREAD),
    }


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
    from trading_bot.portfolio_manager import windows_metadata_native as native

    result, evidence, win32, retained, _reservation = _run_synthetic_with_native_api(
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
        assert {
            (record.handle, record.kind) for record in retained if record.api is win32
        } == {
            (300, native._NativeResourceKind.PROCESS),
            (301, native._NativeResourceKind.PRIMARY_THREAD),
        }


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
    assert json.loads(out.getvalue().strip())["unresolved_native_resources"] == 0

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
    assert "UNRESOLVED_NATIVE_OWNERSHIP_HOLD" not in out.getvalue()

    # 4. Consumed ambiguous outcome with unresolved process ownership:
    #    reconcile_retained_native_handles retains handle until positive exit proof.
    monkeypatch.setattr(native, "_RETAINED_NATIVE_HANDLES", [])
    clock = _InjectedClock(1_000)
    win32 = _FakeWin32ForSynthetic(clock, wait_result=False, exit_code=259)
    native._retain_native_process_handles(
        win32,
        process_handle=300,
        primary_thread_handle=301,
        process_id=500,
    )
    assert native.unresolved_native_resource_count() == 2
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
        unresolved_count=native.unresolved_native_resource_count,
        reconcile_unresolved=reconcile_then_exit,
        sleep_fn=lambda _s: None,
        stream=out,
    )
    assert code == 2
    assert polls == 2
    assert native.unresolved_native_resource_count() == 0
    assert 300 in win32.closed_handles and 301 in win32.closed_handles
    assert "UNRESOLVED_NATIVE_OWNERSHIP_HOLD" in out.getvalue()
    assert "UNRESOLVED_NATIVE_OWNERSHIP_CLEARED" in out.getvalue()

    # 5. Failed evidence/receipt publication with unresolved ownership still holds.
    monkeypatch.setattr(native, "_RETAINED_NATIVE_HANDLES", [])
    win32_stuck = _FakeWin32ForSynthetic(clock, wait_result=False, exit_code=259)
    native._retain_native_process_handles(
        win32_stuck,
        process_handle=300,
        primary_thread_handle=301,
        process_id=500,
    )
    out = io.StringIO()

    def raise_on_publish(**_kw):
        raise OSError("receipt write failed")

    polls = 0

    def interrupt_then_resolve() -> int:
        nonlocal polls
        polls += 1
        if polls == 1:
            raise KeyboardInterrupt
        win32_stuck.wait_result = True
        win32_stuck.exit_code = 1
        return native.reconcile_retained_native_handles(wait_timeout_ms=10)

    code = operator.run_operator(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        supervisor=raise_on_publish,
        unresolved_count=native.unresolved_native_resource_count,
        reconcile_unresolved=interrupt_then_resolve,
        sleep_fn=lambda _s: None,
        stream=out,
    )
    assert code == 2
    assert native.unresolved_native_resource_count() == 0
    assert polls == 2
    assert 300 in win32_stuck.closed_handles
    assert "UNRESOLVED_NATIVE_OWNERSHIP_STILL_HELD" in out.getvalue()


def test_operator_distinguishes_interrupt_and_holds_through_reporting_failures(
    tmp_path: Path,
) -> None:
    import io
    import json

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

    def raise_interrupt(**_kwargs):
        raise KeyboardInterrupt

    interrupted = io.StringIO()
    assert (
        operator.run_operator(
            attempt_id=ATTEMPT,
            expected_source_head=HEAD,
            expected_source_tree=TREE,
            source_certification_run_id=42,
            runtime=runtime,
            supervisor=raise_interrupt,
            unresolved_count=lambda: 0,
            stream=interrupted,
        )
        == 2
    )
    assert json.loads(interrupted.getvalue())["reason"] == (
        "OPERATOR_INTERRUPT_DURING_SUPERVISION"
    )

    failed = io.StringIO()
    assert (
        operator.run_operator(
            attempt_id=ATTEMPT,
            expected_source_head=HEAD,
            expected_source_tree=TREE,
            source_certification_run_id=42,
            runtime=runtime,
            supervisor=lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("failure")),
            unresolved_count=lambda: 0,
            stream=failed,
        )
        == 2
    )
    assert json.loads(failed.getvalue())["reason"] == (
        "OPERATOR_PUBLICATION_OR_SUPERVISION_FAILED"
    )

    class _BrokenStream:
        def write(self, _value: str) -> int:
            raise OSError("console output unavailable")

        def flush(self) -> None:
            raise OSError("console flush unavailable")

    unresolved = 1
    polls = 0

    def reconcile() -> int:
        nonlocal polls, unresolved
        polls += 1
        if polls == 1:
            raise OSError("temporary reconciliation failure")
        unresolved = 0
        return 0

    ambiguous = custody.PMOperationalNativeSyntheticResult(
        custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS,
        "NATIVE_OUTCOME_UNKNOWN",
        None,
        None,
        None,
        None,
        None,
    )
    assert (
        operator.run_operator(
            attempt_id=ATTEMPT,
            expected_source_head=HEAD,
            expected_source_tree=TREE,
            source_certification_run_id=42,
            runtime=runtime,
            supervisor=lambda **_kwargs: ambiguous,
            unresolved_count=lambda: unresolved,
            reconcile_unresolved=reconcile,
            sleep_fn=lambda _seconds: None,
            stream=_BrokenStream(),  # type: ignore[arg-type]
        )
        == 2
    )
    assert polls == 2
    assert unresolved == 0


@pytest.mark.parametrize(
    ("late_publish_boundary", "expected_receipt_status"),
    [
        (None, "CLEAN_ACCEPTED"),
        ("evidence.json", "CONSUMED_AMBIGUOUS"),
        ("completion-receipt.json", "CLEAN_ACCEPTED"),
    ],
)
def test_c2_timely_acceptance_and_late_persistence_are_distinguished(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    late_publish_boundary: str | None,
    expected_receipt_status: str,
) -> None:
    orig_tcp = _FakeWin32ForSynthetic.tcp_table_ipv4
    called_tcp = 0

    def tcp_with_listener(self):
        nonlocal called_tcp
        called_tcp += 1
        if called_tcp == 2:
            return (NativeTcpRow("127.0.0.1", 18765, 500, 2),)
        return orig_tcp(self)

    monkeypatch.setattr(_FakeWin32ForSynthetic, "tcp_table_ipv4", tcp_with_listener)
    result, evidence, win32, retained, reservation = _run_synthetic_with_native_api(
        tmp_path,
        monkeypatch,
        persist_real=True,
        late_publish_boundary=late_publish_boundary,
    )
    receipt = json.loads(result.receipt_file.read_text(encoding="ascii"))
    assert receipt["status"] == expected_receipt_status
    assert evidence["containment"]["process_exit_witnessed"] is True
    assert evidence["containment"]["process_exit_before_deadline"] is True
    assert evidence["containment"]["loopback_closed_after_exit"] is True
    assert evidence["completed_before_deadline"] is True
    assert retained == []
    assert 300 in win32.closed_handles and 301 in win32.closed_handles
    assert (
        custody.has_verified_pm_operational_native_synthetic_acceptance(
            reservation, None
        )
        is False
    )
    if late_publish_boundary is None:
        assert (
            result.status
            is custody.PMOperationalNativeSyntheticResultStatus.CLEAN_ACCEPTED
        )
        assert result.acceptance is not None
        assert (
            custody.has_verified_pm_operational_native_synthetic_acceptance(
                reservation, result.acceptance
            )
            is True
        )
    else:
        assert (
            result.status
            is custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS
        )
        assert result.acceptance is None
        assert receipt["parent_acceptance"] == "NOT_ASSERTED_ON_DISK"
        assert receipt["accepted_before_deadline"] is False


def test_cold_preparation_timeout_blocks_without_reservation_or_native_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _InjectedClock(1_000)
    monkeypatch.setattr(custody, "_resolve_attempt_root", lambda: tmp_path)
    native_called: list[bool] = []
    source_proof = {
        "schema": "arch152-pm-par7-retained-source-proof/v1",
        "repository": "callmedraken/ai-trading-bot",
        "repository_id": 7,
        "artifact_id": 7003,
        "branch": "feature/robinhood-portfolio-manager-current",
        "run_id": 42,
        "run_attempt": 1,
        "checkpoint": "arch152-pm-parallel-portfolio-manager-completion",
        "profile": "full",
        "certified_head": HEAD,
        "certified_tree": TREE,
        "publication_range": {
            "base": "f" * 40,
            "head": HEAD,
            "tree": TREE,
            "branch": "feature/robinhood-portfolio-manager-current",
            "source": "GITHUB_PUSH",
            "changed_paths": ["src/example.py"],
        },
        "current_head": HEAD,
        "current_tree": TREE,
        "docs_only_descendants": [],
        "docs_only_path_digest": hashlib.sha256(b"[]").hexdigest(),
    }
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
        retained_source_proof_json=json.dumps(
            source_proof, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ),
    )

    def slow_capture(*_args, **_kwargs):
        # Exceed 120s cold preparation bound
        clock.now += supervisor.PREPARATION_TOTAL_NS + 1
        return source

    monkeypatch.setattr(custody, "_capture_source_identity", slow_capture)
    from scripts import current_source_authority

    monkeypatch.setattr(
        current_source_authority,
        "_runtime_authority_identity",
        lambda _root: ("runtime-id",),
    )
    runtime = WindowsPythonRuntimeIdentity(
        "python", "launcher", DIGEST, "3.14.0", str(tmp_path), (str(tmp_path / "src"),)
    )
    result = supervisor.supervise_synthetic_native_qualification(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        native_api_factory=lambda *_args: native_called.append(True),  # type: ignore[arg-type,return-value]
        monotonic_ns=clock,
    )
    prep_status = custody.PMOperationalNativeSyntheticPreparationStatus
    assert result.status is prep_status.SOURCE_AUTHORITY_BLOCKED
    assert result.reason == "PREPARATION_DEADLINE_EXCEEDED"
    assert result.reservation is None
    assert native_called == []
    assert list(tmp_path.iterdir()) == []


def test_cold_preparation_separates_120s_prep_from_60s_acceptance_timer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _InjectedClock(1_000)
    observed_prep_deadlines: list[int] = []
    observed_accept_deadlines: list[int] = []

    def fake_cold_prep(**kwargs):
        observed_prep_deadlines.append(kwargs["preparation_deadline_monotonic_ns"])
        # Simulate 75s cold source proof (>60s acceptance timer, <120s prep timer)
        clock.now += 75_000_000_000
        return SimpleNamespace(
            status=custody.PMOperationalNativeSyntheticPreparationStatus.READY,
            reason="READY",
            session=object(),
        )

    def fake_reserve(**kwargs):
        observed_accept_deadlines.append(kwargs["deadline_monotonic_ns"])
        return custody.PMOperationalNativeSyntheticPreparation(
            custody.PMOperationalNativeSyntheticPreparationStatus.RESERVATION_FAILED,
            "STOP_AFTER_DEADLINE_CHECK",
            None,
        )

    monkeypatch.setattr(
        supervisor,
        "prepare_pm_operational_native_synthetic_cold_source",
        fake_cold_prep,
    )
    monkeypatch.setattr(
        supervisor, "prepare_pm_operational_native_synthetic_attempt", fake_reserve
    )
    runtime = WindowsPythonRuntimeIdentity(
        "python", "launcher", DIGEST, "3.14.0", "root", ("src",)
    )
    result = supervisor.supervise_synthetic_native_qualification(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        native_api_factory=lambda *_args: pytest.fail("should stop at reserve"),
        monotonic_ns=clock,
    )
    assert result.reason == "STOP_AFTER_DEADLINE_CHECK"
    assert observed_prep_deadlines == [1_000 + supervisor.PREPARATION_TOTAL_NS]
    assert observed_accept_deadlines == [1_000 + 75_000_000_000 + supervisor.TOTAL_NS]


def test_attempt_scoped_session_reuses_cold_proof_and_invalidates_on_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import checkpoint_runner as runner
    from scripts import current_source_authority

    clock = _InjectedClock(1_000)
    source_proof = {
        "schema": "arch152-pm-par7-retained-source-proof/v1",
        "repository": "callmedraken/ai-trading-bot",
        "repository_id": 7,
        "artifact_id": 7003,
        "branch": "feature/robinhood-portfolio-manager-current",
        "run_id": 42,
        "run_attempt": 1,
        "checkpoint": "arch152-pm-parallel-portfolio-manager-completion",
        "profile": "full",
        "certified_head": HEAD,
        "certified_tree": TREE,
        "publication_range": {
            "base": "f" * 40,
            "head": HEAD,
            "tree": TREE,
            "branch": "feature/robinhood-portfolio-manager-current",
            "source": "GITHUB_PUSH",
            "changed_paths": ["src/example.py"],
        },
        "current_head": HEAD,
        "current_tree": TREE,
        "docs_only_descendants": [],
        "docs_only_path_digest": hashlib.sha256(b"[]").hexdigest(),
        # Exercise metadata-only warm refresh for the retained historical v1 proof.
        "active_coverage_evidence": {
            "proof_schema": "arch152-active-coverage-from-full/v1",
            "active_coverage_artifact": {"id": 7003},
        },
    }
    repo_root = Path(current_source_authority.__file__).resolve().parents[1]
    source = custody._SourceIdentity(
        repository=str(repo_root),
        branch="feature/robinhood-portfolio-manager-current",
        head=HEAD,
        tree=TREE,
        origin="https://github.com/callmedraken/ai-trading-bot.git",
        remote_feature_head=HEAD,
        remote_develop_head="e" * 40,
        feature_authority="PASS",
        prospective_develop_authority="PASS",
        source_certification_run_id=42,
        retained_source_proof_json=json.dumps(
            source_proof, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ),
    )
    auth_session = current_source_authority.SourceAuthorityEvaluationSession()
    session = custody._SyntheticNativeAuthoritySession(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        source=source,
        authority_session=auth_session,
        runtime_authority_identity=("rt-v1",),
        acceptance_deadline_monotonic_ns=1_000 + 20_000_000_000,
        monotonic_ns=clock,
    )
    dirty = {"porcelain": ""}
    rt_id = {"value": ("rt-v1",)}
    eval_sessions: list[object] = []

    def fake_git_text(_root, *args):
        if args[:2] == ("rev-parse", "--show-toplevel"):
            return str(repo_root)
        if args == ("branch", "--show-current"):
            return "feature/robinhood-portfolio-manager-current"
        if args[:2] == ("rev-parse", "--verify"):
            return HEAD
        if args[:2] == ("show", "-s"):
            return TREE
        if args[0] == "status":
            return dirty["porcelain"]
        if args[:2] == ("remote", "get-url"):
            return "https://github.com/callmedraken/ai-trading-bot.git"
        if args[0] == "ls-remote":
            return (
                f"{HEAD}\trefs/heads/feature/robinhood-portfolio-manager-current\n"
                f"{'e' * 40}\trefs/heads/develop"
            )
        raise AssertionError(f"unexpected git call: {args}")

    monkeypatch.setattr(custody, "_git_text", fake_git_text)
    monkeypatch.setattr(custody, "_git_status", lambda *_args: 0)
    monkeypatch.setattr(
        custody,
        "_OPERATIONAL_NATIVE_SYNTHETIC_PROFILE",
        custody._AttemptProfile(
            custody._AttemptProfileName.OPERATIONAL_NATIVE_SYNTHETIC,
            repo_root,
            "feature/robinhood-portfolio-manager-current",
            "refs/heads/feature/robinhood-portfolio-manager-current",
            "arch152-pm-operational-native-synthetic-",
            "arch152-pm-operational-native-synthetic-reservation/v1",
            False,
        ),
    )
    from scripts import develop_reuse_successor as reuse

    metadata_refreshes: list[dict[str, object]] = []

    lookup_timeouts: list[float] = []

    def fake_hosted_lookup(_endpoint, *, timeout_seconds=30.0):
        lookup_timeouts.append(timeout_seconds)
        return {}

    monkeypatch.setattr(runner, "_github_ci_source_static_lookup", fake_hosted_lookup)

    def fake_metadata_refresh(lookup, **kwargs):
        metadata_refreshes.append(kwargs)
        lookup("repos/callmedraken/ai-trading-bot/actions/runs/42")

    monkeypatch.setattr(
        reuse,
        "refresh_retained_feature_full_metadata",
        fake_metadata_refresh,
    )
    monkeypatch.setattr(
        current_source_authority,
        "_runtime_authority_identity",
        lambda _root: rt_id["value"],
    )
    monkeypatch.setattr(
        runner,
        "_checkpoint_specs",
        lambda: {
            runner.ARCH152_PM1_NAME: SimpleNamespace(name=runner.ARCH152_PM1_NAME),
            runner.ARCH152_PM2D_B1_NAME: SimpleNamespace(
                name=runner.ARCH152_PM2D_B1_NAME
            ),
            runner.ARCH152_PM_PAR2_NAME: SimpleNamespace(
                name=runner.ARCH152_PM_PAR2_NAME
            ),
        },
    )

    def fake_evaluate(_root, *, publication_context, checkpoints=None, session=None):
        del checkpoints
        eval_sessions.append(session)
        return current_source_authority.AuthorityResult(
            publication_context, HEAD, TREE, ("ok",), ()
        )

    monkeypatch.setattr(
        current_source_authority, "evaluate_source_authority", fake_evaluate
    )

    # Fresh mutable metadata revalidation passes without re-downloading archives.
    assert custody._revalidate_synthetic_native_authority_session(session) == source
    assert len(metadata_refreshes) == 1
    assert metadata_refreshes[0]["evidence"] == source_proof["active_coverage_evidence"]
    assert lookup_timeouts == [20.0]
    assert len(eval_sessions) == 2
    assert all(item is auth_session for item in eval_sessions)

    # Drift in _runtime_authority_identity invalidates the session permanently
    rt_id["value"] = ("rt-v2",)
    with pytest.raises(custody._SourceChanged):
        custody._revalidate_synthetic_native_authority_session(session)
    assert session.invalidated_reason is not None

    # Even if runtime identity is restored, invalidated session remains closed
    rt_id["value"] = ("rt-v1",)
    with pytest.raises(custody._SourceChanged):
        custody._revalidate_synthetic_native_authority_session(session)


def test_bounded_native_git_io_uses_remaining_deadline_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    timeouts: list[float] = []
    now = [2_000_000_000]

    def fake_run(argv, **kwargs):
        timeouts.append(kwargs["timeout"])
        return custody.subprocess.CompletedProcess(argv, 0, "ok\n", "")

    monkeypatch.setattr(custody.subprocess, "run", fake_run)
    with custody._bounded_native_git_io(5_000_000_000, lambda: now[0]):
        assert custody._git_text(tmp_path, "status") == "ok"
    assert timeouts == [3.0]

    now[0] = 5_000_000_000
    with custody._bounded_native_git_io(5_000_000_000, lambda: now[0]):
        with pytest.raises(TimeoutError, match="deadline expired"):
            custody._git_text(tmp_path, "status")
    assert timeouts == [3.0]


def test_isolated_worker_sibling_import_succeeds_under_base_interpreter_I_S_B() -> None:
    """Import-only check under base Python -I -S -B without site-packages."""
    import subprocess
    import sys
    import sysconfig

    base_exe = Path(getattr(sys, "_base_executable", sys.executable)).resolve(
        strict=True
    )
    if not base_exe.is_file():
        pytest.skip("base interpreter unavailable")
    repo_root = Path(__file__).resolve().parents[2]
    src_root = (repo_root / "src").resolve(strict=True)
    stdlib = Path(sysconfig.get_path("stdlib")).resolve(strict=True)
    dlls = Path(sys.base_prefix, "DLLs")
    roots = [str(src_root), str(stdlib)]
    if dlls.is_dir() and dlls.resolve(strict=True) != stdlib:
        roots.append(str(dlls.resolve(strict=True)))
    entry_file = (
        src_root
        / "trading_bot"
        / "portfolio_manager"
        / "windows_synthetic_qualification_worker_entry.py"
    )
    script = (
        "import importlib.util, sys\n"
        f"sys.path[:] = {roots!r}\n"
        "spec = importlib.util.spec_from_file_location("
        f"'_iso_entry', {str(entry_file)!r})\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "sys.modules['_iso_entry'] = mod\n"
        "spec.loader.exec_module(mod)\n"
        f"p = mod._load_isolated_sibling_module({str(repo_root)!r}, "
        "'synthetic_native_qualification_protocol.py', '_iso_proto')\n"
        f"m = mod._load_isolated_sibling_module({str(repo_root)!r}, "
        "'windows_metadata_worker_entry.py', '_iso_ipc')\n"
        "assert p.LOOPBACK_ADDRESS == '127.0.0.1' and p.LOOPBACK_PORT == 18765\n"
        "assert callable(p.decode_synthetic_native_request)\n"
        "assert callable(p.encode_synthetic_native_reply)\n"
        "assert callable(m._read_single_frame) and callable(m._write_one_frame)\n"
        "assert 'trading_bot.portfolio_manager' not in sys.modules\n"
        "print('ISOLATED_OK')\n"
    )
    completed = subprocess.run(
        [str(base_exe), "-I", "-S", "-B", "-c", script],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "ISOLATED_OK"


def test_worker_failure_exit_code_classification_and_stage_codes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert wire.classify_synthetic_worker_exit_code(0) is None
    assert wire.classify_synthetic_worker_exit_code(None) is None
    assert (
        wire.classify_synthetic_worker_exit_code(
            wire.WORKER_EXIT_ARGUMENT_OR_RUNTIME_REJECTED
        )
        == "WORKER_ARGUMENT_OR_RUNTIME_REJECTED"
    )
    assert (
        wire.classify_synthetic_worker_exit_code(
            wire.WORKER_EXIT_ISOLATED_IMPORT_FAILED
        )
        == "WORKER_ISOLATED_IMPORT_FAILED"
    )
    assert (
        wire.classify_synthetic_worker_exit_code(
            wire.WORKER_EXIT_REQUEST_READ_OR_DECODE_FAILED
        )
        == "WORKER_REQUEST_READ_OR_DECODE_FAILED"
    )
    assert (
        wire.classify_synthetic_worker_exit_code(
            wire.WORKER_EXIT_REQUEST_BINDING_REJECTED
        )
        == "WORKER_REQUEST_BINDING_REJECTED"
    )
    assert (
        wire.classify_synthetic_worker_exit_code(wire.WORKER_EXIT_CLAIM_REJECTED)
        == "WORKER_CLAIM_REJECTED"
    )
    assert (
        wire.classify_synthetic_worker_exit_code(
            wire.WORKER_EXIT_LISTENER_BIND_OR_LISTEN_FAILED
        )
        == "WORKER_LISTENER_BIND_OR_LISTEN_FAILED"
    )
    assert (
        wire.classify_synthetic_worker_exit_code(wire.WORKER_EXIT_HANDSHAKE_FAILED)
        == "WORKER_HANDSHAKE_FAILED"
    )
    assert (
        wire.classify_synthetic_worker_exit_code(
            wire.WORKER_EXIT_REPLY_PUBLICATION_FAILED
        )
        == "WORKER_REPLY_PUBLICATION_FAILED"
    )
    assert (
        wire.classify_synthetic_worker_exit_code(wire.WORKER_EXIT_DEADLINE_EXPIRED)
        == "WORKER_DEADLINE_EXPIRED"
    )
    assert wire.classify_synthetic_worker_exit_code(99) == "WORKER_EXIT_UNCLASSIFIED"

    # 1. Argument/runtime rejection returns 10.
    assert entry.main(["--bad-arg"]) == wire.WORKER_EXIT_ARGUMENT_OR_RUNTIME_REJECTED

    # Helper to drive worker main past _parse/_validate_runtime with fakes.
    monkeypatch.setattr(entry.sys, "path", list(entry.sys.path))
    deadline = 5_000_000_000
    base_args = {
        "--request-handle": 100,
        "--reply-handle": 200,
        "--source-root": str(tmp_path),
        "--entry-sha256": DIGEST,
        "--executable-sha256": DIGEST,
        "--runtime-fingerprint": DIGEST,
        "--launcher-executable": "launcher",
        "--python-version": "3.14.3",
        "--deadline-monotonic-ns": deadline,
        "--loopback-redirect-uri": "http://127.0.0.1:18765/synthetic/qualification",
        "--trusted-import-roots": (str(tmp_path),),
        "--attempt-directory": str(tmp_path.resolve(strict=True)),
        "--environment-sha256": DIGEST,
    }
    monkeypatch.setattr(entry, "_parse", lambda _argv: dict(base_args))
    monkeypatch.setattr(entry, "_validate_runtime", lambda _args: (str(tmp_path),))
    monkeypatch.setattr(entry, "_canonical_directory", lambda v: str(v))
    monkeypatch.setattr(entry.time, "monotonic_ns", lambda: 1_000_000_000)

    # 2. Isolated import failure returns 11.
    def fail_import(*_a, **_kw):
        raise ImportError("missing sibling")

    monkeypatch.setattr(entry, "_load_isolated_sibling_module", fail_import)
    assert entry.main([]) == wire.WORKER_EXIT_ISOLATED_IMPORT_FAILED

    # Provide fake sibling modules for remaining stages.
    request_obj = wire.SyntheticNativeWorkerRequest(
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
        deadline,
    )
    valid_frame = wire.encode_synthetic_native_request(request_obj)
    read_behavior = {"fn": lambda *_a: valid_frame}
    write_behavior = {"fn": lambda *_a: None}
    fake_ipc = SimpleNamespace(
        _read_single_frame=lambda *a: read_behavior["fn"](*a),
        _write_one_frame=lambda *a: write_behavior["fn"](*a),
    )

    def load_fake(_root, filename, _name):
        if filename == "synthetic_native_qualification_protocol.py":
            return wire
        return fake_ipc

    monkeypatch.setattr(entry, "_load_isolated_sibling_module", load_fake)

    # 3. Request read/decode failure returns 12.
    read_behavior["fn"] = lambda *_a: b"not-a-valid-frame\n"
    assert entry.main([]) == wire.WORKER_EXIT_REQUEST_READ_OR_DECODE_FAILED

    # 4. Request binding rejection returns 13.
    wrong_req = wire.SyntheticNativeWorkerRequest(
        ATTEMPT,
        HEAD,
        TREE,
        42,
        DIGEST,
        DIGEST,
        "e" * 64,
        DIGEST,
        DIGEST,
        DIGEST,
        deadline,
    )
    read_behavior["fn"] = lambda *_a: wire.encode_synthetic_native_request(wrong_req)
    assert entry.main([]) == wire.WORKER_EXIT_REQUEST_BINDING_REJECTED

    # 5. Worker claim rejection returns 14.
    read_behavior["fn"] = lambda *_a: valid_frame
    monkeypatch.setattr(entry, "_validate_worker_claim", lambda **_kw: False)
    assert entry.main([]) == wire.WORKER_EXIT_CLAIM_REJECTED

    # 6. Listener bind failure returns 15.
    monkeypatch.setattr(entry, "_validate_worker_claim", lambda **_kw: True)

    class _BindFailSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def bind(self, _addr):
            raise OSError("address in use")

    monkeypatch.setattr(entry.socket, "socket", lambda *_a: _BindFailSocket())
    assert entry.main([]) == wire.WORKER_EXIT_LISTENER_BIND_OR_LISTEN_FAILED

    # 7. Handshake failure returns 16.
    class _BadHandshakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def settimeout(self, _t):
            pass

        def recv(self, _n):
            return b"WRONG" if not getattr(self, "_done", False) else b""

        def __init__(self):
            self._calls = 0

    class _BadHandshakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def bind(self, _addr):
            pass

        def listen(self, _backlog):
            pass

        def settimeout(self, _t):
            pass

        def accept(self):
            class _Conn:
                def __init__(self):
                    self._sent = False

                def __enter__(self):
                    return self

                def __exit__(self, *_a):
                    return False

                def settimeout(self, _t):
                    pass

                def recv(self, _n):
                    if not self._sent:
                        self._sent = True
                        return b"WRONG-HANDSHAKE"
                    return b""

            return _Conn(), ("127.0.0.1", 55555)

    monkeypatch.setattr(entry.socket, "socket", lambda *_a: _BadHandshakeSocket())
    assert entry.main([]) == wire.WORKER_EXIT_HANDSHAKE_FAILED

    # 8. Reply publication failure returns 17.
    class _GoodHandshakeSocket(_BadHandshakeSocket):
        def accept(self):
            class _Conn:
                def __init__(self):
                    self._sent = False

                def __enter__(self):
                    return self

                def __exit__(self, *_a):
                    return False

                def settimeout(self, _t):
                    pass

                def recv(self, _n):
                    if not self._sent:
                        self._sent = True
                        return entry._HANDSHAKE
                    return b""

            return _Conn(), ("127.0.0.1", 55555)

    monkeypatch.setattr(entry.socket, "socket", lambda *_a: _GoodHandshakeSocket())
    write_behavior["fn"] = lambda *_a: (_ for _ in ()).throw(OSError("pipe broken"))
    assert entry.main([]) == wire.WORKER_EXIT_REPLY_PUBLICATION_FAILED

    # 9. Deadline expiration returns 18.
    monkeypatch.setattr(entry.time, "monotonic_ns", lambda: deadline + 1)
    assert entry.main([]) == wire.WORKER_EXIT_DEADLINE_EXPIRED


def test_supervisor_detects_early_worker_exit_before_listener_and_records_timings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    attempt_dir = tmp_path / "attempt"
    attempt_dir.mkdir()
    reservation = custody.PMOperationalNativeSyntheticReservation(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        attempt_directory=attempt_dir,
        attempt_record_sha256=DIGEST,
        source=SimpleNamespace(source_certification_run_id=42),
    )
    monkeypatch.setattr(
        custody, "_valid_operational_native_synthetic_reservation", lambda _r: True
    )
    monkeypatch.setattr(
        supervisor,
        "prepare_pm_operational_native_synthetic_cold_source",
        lambda **_kwargs: SimpleNamespace(
            status=custody.PMOperationalNativeSyntheticPreparationStatus.READY,
            reason="READY",
            session=object(),
        ),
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
        lambda *_args, **_kwargs: (attempt_dir / "worker-claim.json", DIGEST),
    )

    class _EarlyExitApi(_FakeApi):
        def __init__(self) -> None:
            super().__init__()
            self.listener_polls = 0

        def verify_active_synthetic_listener(self, _worker, **_kwargs):
            self.listener_polls += 1
            self.calls.append("listener_poll")
            return None

        def poll_process_exit(self, _worker):
            self.calls.append("poll_exit")
            return wire.WORKER_EXIT_ISOLATED_IMPORT_FAILED

        def wait_for_process_exit(self, _worker, **_kwargs):
            self.calls.append("exit")
            return wire.WORKER_EXIT_ISOLATED_IMPORT_FAILED

    tick = [1_000_000]

    def clock() -> int:
        tick[0] += 5_000_000
        return tick[0]

    api = _EarlyExitApi()
    runtime = WindowsPythonRuntimeIdentity(
        "python", "launcher", DIGEST, "3.14.3", "root", ("src",)
    )
    result = supervisor.supervise_synthetic_native_qualification(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        native_api_factory=lambda *_args: api,
        monotonic_ns=clock,
    )
    assert isinstance(result, custody.PMOperationalNativeSyntheticResult)
    assert (
        result.status
        is custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS
    )
    assert result.reason == "WORKER_ISOLATED_IMPORT_FAILED"
    assert result.acceptance is None
    assert result.persistence_ms is not None and result.persistence_ms >= 0.0
    assert api.listener_polls == 1
    assert "connected" not in api.calls
    assert api.calls[-2:] == ["worker_closed", "job_closed"]

    evidence = json.loads((attempt_dir / "evidence.json").read_text(encoding="utf-8"))
    assert evidence["status"] == "AMBIGUOUS"
    assert evidence["reason"] == "WORKER_ISOLATED_IMPORT_FAILED"
    assert evidence["worker_failure_reason"] == "WORKER_ISOLATED_IMPORT_FAILED"
    assert evidence["containment"]["process_exit_code"] == 11
    assert evidence["containment"]["process_exit_before_deadline"] is True
    assert evidence["containment"]["listener_active_witnessed"] is False
    assert "cold_preparation_ms" in evidence["stage_timings_ms"]
    assert "listener_verification_ms" in evidence["stage_timings_ms"]
    assert "cleanup_ms" in evidence["stage_timings_ms"]


def test_supervisor_rejects_wrong_pid_listener_and_times_out_cleanly(
    monkeypatch: pytest.MonkeyPatch,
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
        "prepare_pm_operational_native_synthetic_cold_source",
        lambda **_kwargs: SimpleNamespace(
            status=custody.PMOperationalNativeSyntheticPreparationStatus.READY,
            reason="READY",
            session=object(),
        ),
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
    monkeypatch.setattr(
        supervisor,
        "persist_pm_operational_native_synthetic_outcome",
        lambda _res, ev, **_kw: ev,
    )

    class _NoListenerApi(_FakeApi):
        def verify_active_synthetic_listener(self, _worker, **_kwargs):
            self.calls.append("listener_none")
            return None

        def poll_process_exit(self, _worker):
            return None

    now = [0]

    def advancing_clock() -> int:
        # Advance rapidly once listener polling begins so timeout is deterministic.
        if "resumed" in api.calls:
            now[0] += 35_000_000_000
        else:
            now[0] += 1_000_000
        return now[0]

    api = _NoListenerApi()
    runtime = WindowsPythonRuntimeIdentity(
        "python", "launcher", DIGEST, "3.14.3", "root", ("src",)
    )
    evidence = supervisor.supervise_synthetic_native_qualification(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        native_api_factory=lambda *_args: api,
        monotonic_ns=advancing_clock,
    )
    assert evidence["status"] == "AMBIGUOUS"
    assert evidence["reason"] == "ACTIVE_LISTENER_UNVERIFIED"
    assert "connected" not in api.calls
    assert "terminated" in api.calls
    assert api.calls[-2:] == ["worker_closed", "job_closed"]


def test_native_api_poll_process_exit_is_nonblocking_and_rejects_still_active() -> None:
    from trading_bot.portfolio_manager import windows_metadata_native as native

    wait_timeouts: list[int] = []
    state = {"signaled": False, "code": 259}

    class _FakeWin32:
        def wait_process(self, _handle, *, timeout_ms: int) -> bool:
            wait_timeouts.append(timeout_ms)
            return state["signaled"]

        def get_exit_code(self, _handle) -> int:
            return state["code"]

    api = object.__new__(native.WindowsMetadataNativeApi)
    api._win32 = _FakeWin32()
    worker = native._Worker(
        process=SimpleNamespace(
            process_handle=11, primary_thread_handle=12, process_id=4321
        ),
        request_writer=None,
        reply_reader=None,
        job=None,
        reservation=None,
    )
    api._worker = worker

    assert api.poll_process_exit(worker) is None
    assert wait_timeouts == [0]
    state["signaled"] = True
    assert api.poll_process_exit(worker) is None
    assert wait_timeouts == [0, 0]
    state["code"] = wire.WORKER_EXIT_LISTENER_BIND_OR_LISTEN_FAILED
    assert (
        api.poll_process_exit(worker) == wire.WORKER_EXIT_LISTENER_BIND_OR_LISTEN_FAILED
    )
    assert worker.process_signaled is True
    assert worker.exit_code == wire.WORKER_EXIT_LISTENER_BIND_OR_LISTEN_FAILED

    # Wrong-PID TCP LISTEN row is rejected by verify_active_synthetic_listener.
    worker2 = native._Worker(
        process=SimpleNamespace(
            process_handle=21, primary_thread_handle=22, process_id=4321
        ),
        request_writer=None,
        reply_reader=None,
        job=None,
        reservation=None,
        resume_attempts=1,
    )
    api._worker = worker2
    api._worker_mode = "operational-synthetic"
    api._endpoint = wire.SyntheticLoopbackEndpoint()
    api._monotonic_ns = lambda: 100
    api._tcp_rows = lambda: (NativeTcpRow("127.0.0.1", 18765, 9999, 2),)
    assert (
        api.verify_active_synthetic_listener(worker2, deadline_monotonic_ns=1_000_000)
        is None
    )


@pytest.mark.parametrize(
    ("exc", "expected_stage", "expected_op", "expected_err", "expected_wait"),
    [
        (
            WindowsMetadataNativeError(
                "ReadFile failed with Win32 error 5",
                failure_stage="REPLY_READ_INIT_FAILED",
                failure_operation="ReadFile",
                win32_error=5,
            ),
            "REPLY_READ_INIT_FAILED",
            "ReadFile",
            5,
            None,
        ),
        (
            WindowsMetadataNativeError(
                "overlapped reply read unresolved",
                failure_stage="REPLY_IO_WAIT_FAILED",
                failure_operation="WaitForMultipleObjects",
                wait_result=258,
            ),
            "REPLY_IO_WAIT_FAILED",
            "WaitForMultipleObjects",
            None,
            258,
        ),
        (
            WindowsMetadataNativeError(
                "GetOverlappedResult failed with Win32 error 109",
                failure_stage="PROCESS_EXIT_BEFORE_COMPLETE_REPLY",
                failure_operation="GetOverlappedResult",
                win32_error=109,
            ),
            "PROCESS_EXIT_BEFORE_COMPLETE_REPLY",
            "GetOverlappedResult",
            109,
            None,
        ),
        (
            WindowsMetadataNativeError(
                "overlapped completion remains unresolved",
                failure_stage="REPLY_COMPLETION_FAILED",
                failure_operation="GetOverlappedResult",
                win32_error=996,
            ),
            "REPLY_COMPLETION_FAILED",
            "GetOverlappedResult",
            996,
            None,
        ),
        (
            WindowsMetadataNativeError(
                "reply trailing frame rejected",
                failure_stage="REPLY_FRAME_VALIDATION_FAILED",
                failure_operation="trailing_bytes_rejected",
            ),
            "REPLY_FRAME_VALIDATION_FAILED",
            "trailing_bytes_rejected",
            None,
            None,
        ),
        (
            wire.SyntheticNativeProtocolError("frame encoding rejected"),
            "REPLY_DECODE_FAILED",
            "decode_reply",
            None,
            None,
        ),
        (
            WindowsMetadataNativeError(
                "worker reply claim identity mismatch",
                failure_stage="REPLY_IDENTITY_MISMATCH",
                failure_operation="validate_reply_identity",
            ),
            "REPLY_IDENTITY_MISMATCH",
            "validate_reply_identity",
            None,
            None,
        ),
    ],
)
def test_supervisor_records_reply_failure_diagnostics_timing_and_termination_origin(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    exc: Exception,
    expected_stage: str,
    expected_op: str,
    expected_err: int | None,
    expected_wait: int | None,
) -> None:
    attempt_dir = tmp_path / f"arch152-pm-operational-native-synthetic-{ATTEMPT}"
    attempt_dir.mkdir()
    reservation = SimpleNamespace(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        attempt_record_sha256=DIGEST,
        attempt_directory=attempt_dir,
        source=SimpleNamespace(source_certification_run_id=42),
    )
    monkeypatch.setattr(
        supervisor,
        "prepare_pm_operational_native_synthetic_cold_source",
        lambda **_kw: SimpleNamespace(
            status=custody.PMOperationalNativeSyntheticPreparationStatus.READY,
            reason="READY",
            session=object(),
        ),
    )
    monkeypatch.setattr(
        supervisor,
        "prepare_pm_operational_native_synthetic_attempt",
        lambda **_kw: SimpleNamespace(reservation=reservation),
    )
    monkeypatch.setattr(
        supervisor,
        "pm_operational_native_synthetic_source_is_current",
        lambda _res: True,
    )
    monkeypatch.setattr(
        supervisor,
        "create_pm_operational_native_synthetic_worker_claim",
        lambda *_a, **_kw: (attempt_dir / "worker-claim.json", DIGEST),
    )
    captured: list[dict[str, object]] = []
    monkeypatch.setattr(
        supervisor,
        "persist_pm_operational_native_synthetic_outcome",
        lambda _res, ev, **_kw: (captured.append(ev), ev)[1],
    )

    class _ReplyFailApi(_FakeApi):
        def __init__(self, *, natural_exit: int | None) -> None:
            super().__init__()
            self._natural_exit = natural_exit

        def read_worker_reply(self, _worker, **_kwargs):
            self.calls.append("reply")
            raise exc

        def poll_process_exit(self, _worker):
            return self._natural_exit

        def wait_for_process_exit(self, _worker, **_kwargs):
            self.calls.append("wait_exit")
            return 1 if self._natural_exit is None else self._natural_exit

    runtime = WindowsPythonRuntimeIdentity(
        direct_executable=r"C:\Python314\python.exe",
        launcher_executable=r"C:\venv\Scripts\python.exe",
        executable_sha256=DIGEST,
        python_version="3.14.3",
        source_root=str(tmp_path),
        trusted_import_roots=(str(tmp_path / "src"),),
    )

    # Case A: Parent cleanup terminates worker (exit code 1) -> not worker failure.
    clock = _InjectedClock(1_000)
    api_cleanup = _ReplyFailApi(natural_exit=None)
    supervisor.supervise_synthetic_native_qualification(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        native_api_factory=lambda _res, _rt: api_cleanup,
        monotonic_ns=clock,
    )
    ev_a = captured.pop()
    assert custody._valid_synthetic_native_evidence(reservation, ev_a)
    assert ev_a["status"] == "AMBIGUOUS"
    assert ev_a["reason"] == expected_stage
    assert ev_a["failure_diagnostics"] == {
        "stage": expected_stage,
        "operation": expected_op,
        "win32_error": expected_err,
        "wait_result": expected_wait,
    }
    assert "reply_ms" in ev_a["stage_timings_ms"]
    assert ev_a["process_exit_origin"] == "PARENT_CLEANUP_TERMINATION"
    assert ev_a["containment"]["process_exit_code"] == 1
    assert ev_a["worker_failure_reason"] is None

    # Case B: Worker already exited naturally with code 17 -> natural exit classified.
    api_natural = _ReplyFailApi(natural_exit=wire.WORKER_EXIT_REPLY_PUBLICATION_FAILED)
    supervisor.supervise_synthetic_native_qualification(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        native_api_factory=lambda _res, _rt: api_natural,
        monotonic_ns=clock,
    )
    ev_b = captured.pop()
    assert custody._valid_synthetic_native_evidence(reservation, ev_b)
    assert ev_b["reason"] == expected_stage
    assert ev_b["process_exit_origin"] == "NATURAL_WORKER_EXIT"
    assert ev_b["containment"]["process_exit_code"] == 17
    assert ev_b["worker_failure_reason"] == "WORKER_REPLY_PUBLICATION_FAILED"
    assert "terminated" not in api_natural.calls


def test_operator_exposes_persistence_ms_in_sanitized_output(tmp_path: Path) -> None:
    import io

    from trading_bot.portfolio_manager import (
        windows_synthetic_qualification_operator as operator,
    )

    runtime = WindowsPythonRuntimeIdentity(
        direct_executable=r"C:\Python314\python.exe",
        launcher_executable=r"C:\venv\Scripts\python.exe",
        executable_sha256=DIGEST,
        python_version="3.14.3",
        source_root=str(tmp_path),
        trusted_import_roots=(str(tmp_path / "src"),),
    )
    out = io.StringIO()
    res = custody.PMOperationalNativeSyntheticResult(
        custody.PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS,
        "REPLY_READ_INIT_FAILED",
        tmp_path / "evidence.json",
        "a" * 64,
        tmp_path / "receipt.json",
        "b" * 64,
        None,
        persistence_ms=12.345,
    )
    code = operator.run_operator(
        attempt_id=ATTEMPT,
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        source_certification_run_id=42,
        runtime=runtime,
        supervisor=lambda **_kw: res,
        unresolved_count=lambda: 0,
        stream=out,
    )
    assert code == 2
    payload = json.loads(out.getvalue().strip())
    assert payload["reason"] == "REPLY_READ_INIT_FAILED"
    assert payload["persistence_ms"] == 12.345
    assert payload["unresolved_native_resources"] == 0
