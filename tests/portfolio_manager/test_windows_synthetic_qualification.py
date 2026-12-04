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
