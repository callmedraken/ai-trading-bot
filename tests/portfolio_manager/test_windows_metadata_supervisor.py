from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from trading_bot.portfolio_manager import metadata_observation as metadata
from trading_bot.portfolio_manager import qualification_attempt as custody
from trading_bot.portfolio_manager import windows_metadata_supervisor as supervisor
from trading_bot.portfolio_manager import windows_metadata_worker_entry as worker_entry
from trading_bot.portfolio_manager.qualification_attempt import (
    PM2AMetadataAttemptOutcome,
    PM2AMetadataLoopbackCleanupStatus,
    PMAccountScopeAttemptOutcome,
    PMAccountScopeAttemptPreparation,
    PMAccountScopeAttemptReservation,
    PMAccountScopeCompletionReceipt,
    PMAccountScopePreparationStatus,
    PMAccountScopeResultStatus,
)
from trading_bot.portfolio_manager.windows_metadata_transport import LoopbackEndpoint
from trading_bot.portfolio_manager.windows_metadata_worker import (
    AccountScopeWorkerReply,
    MetadataWorkerReply,
    MetadataWorkerRequest,
    decode_account_scope_worker_request,
    decode_metadata_worker_request,
    execute_metadata_worker_request,
)

_HEAD = "a" * 40
_TREE = "b" * 40
_ATTEMPT_ID = "c" * 32
_SOURCE_RUN_ID = 46582202505
_SOURCE_PROOF = json.dumps(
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
        source_certification_run_id=_SOURCE_RUN_ID,
        retained_source_proof_json=_SOURCE_PROOF,
    )


def _install_custody(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    events: list[str] = []
    monkeypatch.setattr(custody, "_resolve_attempt_root", lambda: tmp_path)
    monkeypatch.setattr(
        custody, "_capture_source_identity", lambda *_args, **_kwargs: _source()
    )
    monkeypatch.setattr(custody, "pm2a_metadata_source_is_current", lambda _r: True)
    monkeypatch.setattr(metadata, "pm2a_metadata_source_is_current", lambda _r: True)
    monkeypatch.setattr(supervisor, "pm2a_metadata_source_is_current", lambda _r: True)
    reserve = custody._reserve_profile_attempt

    def reserve_and_record(**kwargs):
        result = reserve(**kwargs)
        events.append("reservation_durable")
        return result

    monkeypatch.setattr(custody, "_reserve_profile_attempt", reserve_and_record)
    return events


def _outcome(
    status: str = "SCHEMA_INCOMPLETE",
    reason: str = "PROVIDER_SCHEMA_INCOMPLETE",
) -> PM2AMetadataAttemptOutcome:
    return PM2AMetadataAttemptOutcome(
        status=status,
        reason=reason,
        source_stable=True,
        oauth_factory_invocation_attempts=1,
        session_context_attempts=1,
        session_contexts_opened=1,
        tools_list_call_attempts=1,
        tools_list_pages_received=1,
        total_deadline_seconds=60.0,
        per_request_deadline_seconds=10.0,
        schema_qualification=None,
        tool_classifications=(),
    )


class _Clock:
    def __init__(self) -> None:
        self.now = 2_000_000_000

    def __call__(self) -> int:
        return self.now


class _FakeNativeApi:
    def __init__(
        self,
        events: list[str],
        clock: _Clock,
        *,
        loopback: PM2AMetadataLoopbackCleanupStatus = (
            PM2AMetadataLoopbackCleanupStatus.VERIFIED_CLOSED
        ),
        exit_mode: str = "early",
    ) -> None:
        self.events = events
        self.clock = clock
        self.loopback = loopback
        self.loopback_endpoint = LoopbackEndpoint(
            "127.0.0.1", 48765, "/robinhood/callback"
        )
        self.exit_mode = exit_mode
        self.worker = object()
        self.job = object()
        self.request: MetadataWorkerRequest | None = None
        self.operation_calls = 0
        self.termination_calls = 0
        self._operation_outcome = _outcome()

    def create_job(self, *, deadline_monotonic_ns: int) -> object:
        self.events.append("create_job")
        assert self.clock.now < deadline_monotonic_ns
        return self.job

    def set_job_limits(
        self,
        job: object,
        *,
        active_process_limit: int,
        kill_on_job_close: bool,
        deadline_monotonic_ns: int,
    ) -> bool:
        self.events.append("configure_job")
        assert job is self.job
        assert active_process_limit == 1
        assert kill_on_job_close is True
        assert self.clock.now < deadline_monotonic_ns
        return True

    def create_suspended_worker(self, *, deadline_monotonic_ns: int) -> object:
        self.events.append("create_suspended")
        assert self.clock.now < deadline_monotonic_ns
        return self.worker

    def assign_process_to_job(
        self, job: object, worker: object, *, deadline_monotonic_ns: int
    ) -> bool:
        self.events.append("assign_job")
        assert job is self.job and worker is self.worker
        assert self.clock.now < deadline_monotonic_ns
        return True

    def deliver_request(
        self, worker: object, payload: bytes, *, deadline_monotonic_ns: int
    ) -> bool:
        self.events.append("deliver_request")
        assert worker is self.worker
        assert self.clock.now < deadline_monotonic_ns
        self.request = decode_metadata_worker_request(payload)
        return True

    def resume_thread(self, worker: object, *, deadline_monotonic_ns: int) -> int:
        self.events.append("resume")
        assert worker is self.worker
        assert self.request is not None
        assert self.clock.now < deadline_monotonic_ns
        return 1

    def read_worker_reply(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> MetadataWorkerReply | None:
        self.events.append("worker_request_claim")
        assert worker is self.worker
        assert self.request is not None
        assert self.clock.now < deadline_monotonic_ns

        def operation(reservation, child_deadline: int):
            self.events.append("provider_operation_fake")
            self.operation_calls += 1
            assert child_deadline == deadline_monotonic_ns
            assert (reservation.attempt_directory / "attempt.json").is_file()
            assert (reservation.attempt_directory / "worker-claim.json").is_file()
            return self._operation_outcome

        return execute_metadata_worker_request(
            self.request,
            operation=operation,
            monotonic_ns=self.clock,
        )

    def verify_loopback_cleanup(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> PM2AMetadataLoopbackCleanupStatus:
        self.events.append("verify_loopback_cleanup")
        assert worker is self.worker
        assert self.clock.now < deadline_monotonic_ns
        return self.loopback

    def terminate_process(self, worker: object, *, deadline_monotonic_ns: int) -> None:
        del deadline_monotonic_ns
        self.events.append("terminate_process")
        assert worker is self.worker
        self.termination_calls += 1

    def terminate_job(self, job: object, *, deadline_monotonic_ns: int) -> None:
        del deadline_monotonic_ns
        self.events.append("terminate_job")
        assert job is self.job
        self.termination_calls += 1

    def wait_for_process_exit(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> int | None:
        self.events.append("wait_exit")
        assert worker is self.worker
        if self.exit_mode == "none":
            return None
        if self.exit_mode == "at_deadline":
            self.clock.now = deadline_monotonic_ns
        return 0

    def close_worker(self, worker: object) -> bool:
        self.events.append("close_worker")
        assert worker is self.worker
        if getattr(self, "close_late", False):
            self.clock.now += supervisor.SUPERVISOR_TOTAL_NS
        return True

    def close_job(self, job: object) -> bool:
        self.events.append("close_job")
        assert job is self.job
        return True


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    loopback: PM2AMetadataLoopbackCleanupStatus = (
        PM2AMetadataLoopbackCleanupStatus.VERIFIED_CLOSED
    ),
    exit_mode: str = "early",
    clock: _Clock | None = None,
):
    events = _install_custody(tmp_path, monkeypatch)
    clock = clock or _Clock()
    api = _FakeNativeApi(events, clock, loopback=loopback, exit_mode=exit_mode)
    result = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api,
        monotonic_ns=clock,
    )
    return result, events, api, clock


def test_supervisor_reserves_assigns_and_delivers_before_one_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, events, api, _clock = _run(tmp_path, monkeypatch)

    assert result.status is metadata.MetadataObservationStatus.SCHEMA_INCOMPLETE
    assert result.resume_qualified is False
    assert result.completion_receipt_file is not None
    assert result.completion_receipt_file.is_file()
    assert result.completion_receipt_sha256 is not None
    assert api.operation_calls == 1
    assert api.termination_calls == 0
    assert events.index("reservation_durable") < events.index("create_job")
    assert events.index("create_suspended") < events.index("assign_job")
    assert events.index("assign_job") < events.index("deliver_request")
    assert events.index("deliver_request") < events.index("resume")
    assert events.index("resume") < events.index("provider_operation_fake")
    assert events.index("wait_exit") < events.index("verify_loopback_cleanup")
    assert events.count("resume") == 1
    assert events[-2:] == ["close_worker", "close_job"]

    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["attempt_consumption"] == "CONSUMED_ON_RESERVATION"
    assert evidence["automatic_retry"] == "FORBIDDEN"
    assert evidence["provider_attempts"]["count_basis"] == "EXACT"
    assert evidence["worker_containment"]["worker_creation"] == "SUSPENDED"
    assert evidence["worker_containment"]["job_assignment"] == "ASSIGNED"
    assert evidence["worker_containment"]["request_delivery"] == "DELIVERED"
    assert evidence["worker_containment"]["resume_attempts"] == 1
    assert evidence["worker_containment"]["process_exit"] == "EXITED_ZERO"
    assert evidence["worker_containment"]["process_exit_before_deadline"] is True
    assert evidence["worker_containment"]["loopback_cleanup"] == "VERIFIED_CLOSED"
    assert evidence["worker_containment"]["browser_termination"] == "NOT_CLAIMED"
    assert evidence["worker_containment"]["supervisor_deadline_seconds"] == 60


def test_worker_cannot_claim_capture_without_complete_schema_facts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_custody(tmp_path, monkeypatch)
    prepared = custody.prepare_pm2a_metadata_attempt(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )
    reservation = prepared.reservation
    assert reservation is not None
    claim = custody.claim_pm2a_metadata_worker_attempt(
        attempt_id=reservation.attempt_id,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        attempt_record_sha256=reservation.attempt_record_sha256,
    )
    assert claim is not None
    _claimed_reservation, claim_digest = claim
    reply = MetadataWorkerReply(
        reservation.attempt_id,
        reservation.expected_source_head,
        reservation.expected_source_tree,
        _SOURCE_RUN_ID,
        reservation.attempt_record_sha256,
        claim_digest,
        _outcome("CAPTURED_FOR_REVIEW", "SCHEMAS_CAPTURED_FOR_REVIEW_ONLY"),
    )

    assert not supervisor._valid_reply(reply, reservation)


def test_deadline_after_durable_reservation_starts_no_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _install_custody(tmp_path, monkeypatch)
    clock = _Clock()
    prepare = custody.prepare_pm2a_metadata_attempt

    def prepare_then_expire(**kwargs):
        result = prepare(**kwargs)
        clock.now += supervisor.SUPERVISOR_TOTAL_NS
        return result

    monkeypatch.setattr(
        supervisor, "prepare_pm2a_metadata_attempt", prepare_then_expire
    )
    api = _FakeNativeApi(events, clock)

    result = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api,
        monotonic_ns=clock,
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert api.operation_calls == 0
    assert "create_suspended" not in events
    reservation_path = tmp_path / f"arch152-pm2a-metadata-attempt-{_ATTEMPT_ID}"
    assert (reservation_path / "attempt.json").is_file()
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["attempt_consumption"] == "CONSUMED_ON_RESERVATION"
    assert evidence["reason"] == "SUPERVISOR_DEADLINE_EXCEEDED"
    assert evidence["provider_attempts"]["count_basis"] == "EXACT"


def test_deadline_after_source_proof_before_directory_creation_is_unconsumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _install_custody(tmp_path, monkeypatch)
    clock = _Clock()

    def source_proof_expires(*_args, **_kwargs):
        clock.now += supervisor.SUPERVISOR_TOTAL_NS
        return _source()

    monkeypatch.setattr(custody, "_capture_source_identity", source_proof_expires)
    api = _FakeNativeApi(events, clock)

    result = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api,
        monotonic_ns=clock,
    )

    assert result.status is metadata.MetadataObservationStatus.RESERVATION_FAILED
    assert result.reason == "SUPERVISOR_DEADLINE_BEFORE_RESERVATION"
    assert api.operation_calls == 0
    assert events == []
    assert not (tmp_path / f"arch152-pm2a-metadata-attempt-{_ATTEMPT_ID}").exists()


def test_unconfirmed_exit_is_ambiguous_consumed_and_nonretryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, events, api, _clock = _run(tmp_path, monkeypatch, exit_mode="none")

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert api.termination_calls == 1
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["attempt_consumption"] == "CONSUMED_ON_RESERVATION"
    assert evidence["automatic_retry"] == "FORBIDDEN"
    assert evidence["provider_attempts"]["count_basis"] == "EXACT"
    assert evidence["worker_containment"]["process_exit"] == "UNCONFIRMED"
    assert evidence["worker_containment"]["loopback_cleanup"] == "UNRESOLVED"
    assert evidence["worker_containment"]["browser_termination"] == "NOT_CLAIMED"
    assert events.count("terminate_job") == 1


def test_suspended_worker_returning_at_deadline_is_never_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _install_custody(tmp_path, monkeypatch)
    clock = _Clock()

    class LateCreateApi(_FakeNativeApi):
        def create_suspended_worker(self, *, deadline_monotonic_ns: int) -> object:
            worker = super().create_suspended_worker(
                deadline_monotonic_ns=deadline_monotonic_ns
            )
            self.clock.now = deadline_monotonic_ns
            return worker

    api = LateCreateApi(events, clock)
    result = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api,
        monotonic_ns=clock,
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert "resume" not in events
    assert "terminate_process" in events
    assert "wait_exit" in events
    assert api.operation_calls == 0
    assert api.termination_calls == 1
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["attempt_consumption"] == "CONSUMED_ON_RESERVATION"
    assert evidence["provider_attempts"]["count_basis"] == "EXACT"
    assert evidence["reason"] == "WORKER_EXIT_LATE"
    assert evidence["worker_containment"]["resume_attempts"] == 0
    assert evidence["worker_containment"]["process_exit"] == "EXITED_ZERO"
    assert evidence["worker_containment"]["process_exit_before_deadline"] is False


def test_suspended_worker_at_deadline_with_unconfirmed_exit_is_unresolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _install_custody(tmp_path, monkeypatch)
    clock = _Clock()

    class LateUnresolvedApi(_FakeNativeApi):
        def create_suspended_worker(self, *, deadline_monotonic_ns: int) -> object:
            worker = super().create_suspended_worker(
                deadline_monotonic_ns=deadline_monotonic_ns
            )
            self.clock.now = deadline_monotonic_ns
            return worker

        def close_worker(self, worker: object) -> bool:
            self.events.append("close_worker_unresolved")
            assert worker is self.worker
            return False

    api = LateUnresolvedApi(events, clock, exit_mode="none")
    result = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api,
        monotonic_ns=clock,
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert "terminate_process" in events
    assert "wait_exit" in events
    assert "resume" not in events
    assert api.operation_calls == 0
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["worker_containment"]["process_exit"] == "UNCONFIRMED"
    assert evidence["worker_containment"]["parent_cleanup"] == "UNRESOLVED"


def test_ambiguous_job_assignment_terminates_process_and_job_conservatively(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _install_custody(tmp_path, monkeypatch)
    clock = _Clock()

    class AmbiguousAssignApi(_FakeNativeApi):
        def assign_process_to_job(
            self, job: object, worker: object, *, deadline_monotonic_ns: int
        ) -> bool:
            self.events.append("assign_job_raises")
            assert job is self.job and worker is self.worker
            raise OSError("fake ambiguous assignment")

    api = AmbiguousAssignApi(events, clock)
    result = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api,
        monotonic_ns=clock,
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert "resume" not in events
    assert "terminate_process" in events
    assert "terminate_job" in events
    assert api.operation_calls == 0
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["reason"] == "JOB_ASSIGNMENT_OUTCOME_UNKNOWN"
    assert evidence["worker_containment"]["job_assignment"] == "UNKNOWN"


def test_parent_cleanup_returning_at_deadline_downgrades_clean_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _install_custody(tmp_path, monkeypatch)
    clock = _Clock()
    api = _FakeNativeApi(events, clock)
    api.close_late = True
    result = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api,
        monotonic_ns=clock,
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["reason"] == "SUPERVISOR_DEADLINE_EXCEEDED"
    assert evidence["worker_containment"]["parent_cleanup"] == "COMPLETE"


def test_unknown_job_creation_is_consumed_ambiguous_and_never_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _install_custody(tmp_path, monkeypatch)
    clock = _Clock()

    class UnknownJobApi(_FakeNativeApi):
        def create_job(self, *, deadline_monotonic_ns: int) -> object:
            self.events.append("create_job_then_raise")
            assert self.clock.now < deadline_monotonic_ns
            raise OSError("fake job creation outcome unknown")

    api = UnknownJobApi(events, clock)
    result = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api,
        monotonic_ns=clock,
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert "create_suspended" not in events
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["attempt_consumption"] == "CONSUMED_ON_RESERVATION"
    assert evidence["reason"] == "JOB_CONFIGURATION_OUTCOME_UNKNOWN"
    assert evidence["worker_containment"]["parent_cleanup"] == "UNRESOLVED"


def test_failed_assignment_records_verified_suspended_worker_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _install_custody(tmp_path, monkeypatch)
    clock = _Clock()

    class AssignmentFailureApi(_FakeNativeApi):
        def assign_process_to_job(
            self, job: object, worker: object, *, deadline_monotonic_ns: int
        ) -> bool:
            super().assign_process_to_job(
                job, worker, deadline_monotonic_ns=deadline_monotonic_ns
            )
            return False

    api = AssignmentFailureApi(events, clock)
    result = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api,
        monotonic_ns=clock,
    )

    assert result.status is metadata.MetadataObservationStatus.CONTAINMENT_BLOCKED
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["reason"] == "JOB_ASSIGNMENT_FAILED"
    assert evidence["worker_containment"]["job_assignment"] == "FAILED"
    assert evidence["worker_containment"]["process_exit"] == "EXITED_ZERO"
    assert evidence["worker_containment"]["process_exit_before_deadline"] is True
    assert evidence["provider_attempts"]["count_basis"] == "EXACT"


def test_cleanup_unresolved_cannot_be_reported_as_clean_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _events, _api, _clock = _run(
        tmp_path,
        monkeypatch,
        loopback=PM2AMetadataLoopbackCleanupStatus.UNRESOLVED,
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["reason"] == "LOOPBACK_CLEANUP_UNVERIFIED"
    assert evidence["worker_containment"]["loopback_cleanup"] == "UNRESOLVED"


def test_process_exit_at_total_deadline_is_not_accepted_as_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _events, _api, _clock = _run(tmp_path, monkeypatch, exit_mode="at_deadline")

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["reason"] == "WORKER_EXIT_LATE"
    assert evidence["worker_containment"]["process_exit_before_deadline"] is False


def test_supervisor_rejects_a_second_worker_claim_for_consumed_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_custody(tmp_path, monkeypatch)
    prepared = custody.prepare_pm2a_metadata_attempt(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )
    reservation = prepared.reservation
    assert reservation is not None
    request = MetadataWorkerRequest(
        attempt_id=reservation.attempt_id,
        expected_source_head=reservation.expected_source_head,
        expected_source_tree=reservation.expected_source_tree,
        source_certification_run_id=_SOURCE_RUN_ID,
        attempt_record_sha256=reservation.attempt_record_sha256,
        deadline_monotonic_ns=9_000_000_000,
        loopback_redirect_uri="http://127.0.0.1:48765/robinhood/callback",
    )
    operation_calls: list[int] = []

    def operation(_reservation, _deadline):
        operation_calls.append(1)
        return _outcome()

    reply = execute_metadata_worker_request(
        request, operation=operation, monotonic_ns=lambda: 3_000_000_000
    )
    second = execute_metadata_worker_request(
        request, operation=operation, monotonic_ns=lambda: 3_000_000_000
    )

    assert reply is not None
    assert second is None
    assert operation_calls == [1]
    assert (reservation.attempt_directory / "worker-claim.json").is_file()


def test_pm2a_cold_source_session_reuses_warm_authority_inside_60s_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import current_source_authority

    real_is_current = custody.pm2a_metadata_source_is_current
    events = _install_custody(tmp_path, monkeypatch)
    clock = _Clock()
    cold_capture_calls: list[int] = []
    warm_revalidate_calls: list[int] = []

    def fake_capture(*_args, **_kwargs):
        cold_capture_calls.append(1)
        return _source()

    def fake_revalidate(session, **_kwargs):
        warm_revalidate_calls.append(1)
        return session.source

    monkeypatch.setattr(custody, "_capture_source_identity", fake_capture)
    monkeypatch.setattr(
        custody, "_revalidate_pm2a_metadata_authority_session", fake_revalidate
    )
    monkeypatch.setattr(
        current_source_authority,
        "_runtime_authority_identity",
        lambda _root: ("fake-runtime",),
    )
    # Restore real pm2a_metadata_source_is_current so it exercises session reuse.
    monkeypatch.setattr(custody, "pm2a_metadata_source_is_current", real_is_current)
    monkeypatch.setattr(supervisor, "pm2a_metadata_source_is_current", real_is_current)
    monkeypatch.setattr(metadata, "pm2a_metadata_source_is_current", real_is_current)
    monkeypatch.setattr(custody, "_valid_metadata_reservation", lambda _r, **_kw: True)

    cold = custody.prepare_pm2a_metadata_cold_source(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        preparation_deadline_monotonic_ns=clock.now + supervisor.PREPARATION_TOTAL_NS,
        monotonic_ns=clock,
    )
    assert cold.status is custody.PM2AMetadataPreparationStatus.READY
    assert cold.session is not None
    assert len(cold_capture_calls) == 1
    assert not (tmp_path / f"arch152-pm2a-metadata-attempt-{_ATTEMPT_ID}").exists()

    api = _FakeNativeApi(events, clock)
    cold_before_worker_reply: list[int] = []
    orig_read_reply = api.read_worker_reply

    def wrapped_read_reply(worker, *, deadline_monotonic_ns: int):
        cold_before_worker_reply.append(len(cold_capture_calls))
        return orig_read_reply(worker, deadline_monotonic_ns=deadline_monotonic_ns)

    api.read_worker_reply = wrapped_read_reply  # type: ignore[method-assign]
    result = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api,
        monotonic_ns=clock,
        authority_session=cold.session,
    )
    assert result.status is metadata.MetadataObservationStatus.SCHEMA_INCOMPLETE
    # Zero parent cold captures occurred inside the 60s window before worker reply.
    assert cold_before_worker_reply == [1]
    # Warm revalidation ran at reservation, pre-job, pre-release, and persistence.
    assert len(warm_revalidate_calls) >= 4


def test_account_scope_late_worker_reply_is_consumed_ambiguous_and_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source()
    reservation = PMAccountScopeAttemptReservation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        selected_account_fingerprint="e" * 64,
        source=source,
        attempt_directory=tmp_path,
        attempt_record_sha256="f" * 64,
    )
    captured = worker_entry._empty_account_scope_outcome(
        PMAccountScopeAttemptOutcome,
        status="CAPTURED_FOR_REVIEW",
        reason="ACCOUNT_SCOPE_OBSERVATION_COMPLETE",
        source_stable=True,
    )
    captured = replace(
        captured,
        schema_status="MATCHED",
        schema_pages=1,
        schema_tool_count=len(custody.READ_TOOLS),
        schema_counts_exact=True,
        account_selection_bound=True,
        raw_response_correlation_status="VERIFIED_FOR_RECEIVED_RESPONSES",
        position_feed_complete=True,
        order_feed_complete=True,
    )
    reply = AccountScopeWorkerReply(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        selected_account_fingerprint=reservation.selected_account_fingerprint,
        attempt_record_sha256=reservation.attempt_record_sha256,
        worker_claim_sha256="1" * 64,
        outcome=captured,
    )
    lifecycle = supervisor._LifecycleState()
    lifecycle.resume_attempts = 1
    lifecycle.creation = custody.PM2AMetadataWorkerCreationStatus.SUSPENDED
    lifecycle.job_assignment = custody.PM2AMetadataJobAssignmentStatus.ASSIGNED
    lifecycle.request_delivery = custody.PM2AMetadataRequestDeliveryStatus.DELIVERED
    lifecycle.process_exit = custody.PM2AMetadataProcessExitStatus.EXITED_ZERO
    lifecycle.parent_cleanup = custody.PM2AMetadataParentCleanupStatus.COMPLETE
    persisted: list[PMAccountScopeAttemptOutcome] = []

    monkeypatch.setattr(
        supervisor,
        "_check_source_current_bounded",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        supervisor,
        "_pm_account_scope_worker_claim_sha256_from_parent_witness",
        lambda _reservation: "1" * 64,
    )

    def persist(_reservation, outcome, **_kwargs):
        persisted.append(outcome)
        path = tmp_path / "evidence.json"
        return path, "2" * 64

    monkeypatch.setattr(supervisor, "write_pm_account_scope_evidence", persist)
    result = supervisor._persist_account_scope_parent_result(
        reservation=reservation,
        reply=reply,
        lifecycle_state=lifecycle,
        status="CAPTURED_FOR_REVIEW",
        reason="ACCOUNT_SCOPE_OBSERVATION_COMPLETE",
        source_stable_before_release=True,
        process_exit_code=0,
        process_exit_before_deadline=False,
        loopback=PM2AMetadataLoopbackCleanupStatus.NOT_REQUIRED,
        parent_cleanup=custody.PM2AMetadataParentCleanupStatus.COMPLETE,
        deadline_ns=2_000,
        monotonic_ns=lambda: 1_000,
    )

    assert result.status is PMAccountScopeResultStatus.AMBIGUOUS
    assert result.reason == "WORKER_EXIT_LATE"
    assert result.verified_receipt is None
    assert len(persisted) == 1
    assert persisted[0].position_feed_complete is False
    assert persisted[0].order_feed_complete is False


def test_account_scope_public_supervisor_uses_shared_native_lifecycle_and_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source()
    selected_fingerprint = "e" * 64
    reservation = PMAccountScopeAttemptReservation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        selected_account_fingerprint=selected_fingerprint,
        source=source,
        attempt_directory=tmp_path,
        attempt_record_sha256="f" * 64,
    )
    outcome = worker_entry._empty_account_scope_outcome(
        PMAccountScopeAttemptOutcome,
        status="CAPTURED_FOR_REVIEW",
        reason="ACCOUNT_SCOPE_OBSERVATION_COMPLETE",
        source_stable=True,
    )
    outcome = replace(
        outcome,
        schema_status="MATCHED",
        schema_pages=1,
        schema_tool_count=len(custody.READ_TOOLS),
        tools_list_call_attempts=1,
        schema_counts_exact=True,
        account_selection_bound=True,
        raw_response_correlation_status="VERIFIED_FOR_RECEIVED_RESPONSES",
        account_call_attempts=1,
        account_responses=1,
        portfolio_call_attempts=1,
        portfolio_responses=1,
        position_call_attempts=1,
        position_responses=1,
        order_call_attempts=1,
        order_responses=1,
        quote_call_attempts=1,
        quote_responses=1,
        read_tool_call_count=5,
        read_tool_response_count=5,
        request_counts_exact=True,
        account_bound_call_count=3,
        account_count=1,
        eligible_account_count=1,
        position_pages=1,
        position_count=1,
        order_pages=1,
        order_count=0,
        quote_call_count=1,
        portfolio_values_available=True,
        quotes_fresh=True,
        portfolio_echo_observed=False,
        position_echo_observed=False,
        order_echo_observed=False,
        position_feed_complete=True,
        order_feed_complete=True,
    )
    claim_digest = "1" * 64
    reply = AccountScopeWorkerReply(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        selected_account_fingerprint=selected_fingerprint,
        attempt_record_sha256=reservation.attempt_record_sha256,
        worker_claim_sha256=claim_digest,
        outcome=outcome,
    )
    clock = _Clock()
    preparation = PMAccountScopeAttemptPreparation(
        PMAccountScopePreparationStatus.READY,
        "READY",
        reservation,
    )
    monkeypatch.setattr(
        supervisor,
        "prepare_pm_account_scope_attempt",
        lambda **_kwargs: preparation,
    )
    monkeypatch.setattr(
        supervisor, "pm_account_scope_source_is_current", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        supervisor,
        "_check_source_current_bounded",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        supervisor,
        "pm_account_scope_worker_claim_sha256",
        lambda *_args, **_kwargs: claim_digest,
    )
    monkeypatch.setattr(
        supervisor,
        "write_pm_account_scope_evidence",
        lambda *_args, **_kwargs: (tmp_path / "evidence.json", "2" * 64),
    )
    receipt = PMAccountScopeCompletionReceipt(
        attempt_id=_ATTEMPT_ID,
        evidence_sha256="2" * 64,
        receipt_sha256="3" * 64,
        accepted_monotonic_ns=clock.now,
        source_verified_monotonic_ns=clock.now,
        _issuer=custody._ACCOUNT_SCOPE_RECEIPT_ISSUER,
    )
    monkeypatch.setattr(
        supervisor,
        "write_pm_account_scope_completion_receipt",
        lambda *_args, **_kwargs: (
            tmp_path / "completion-receipt.json",
            "3" * 64,
            receipt,
        ),
    )

    class _AccountNativeApi:
        loopback_endpoint = None
        pending_io_resolved = True

        def __init__(self):
            self.request = None

        def create_job(self, *, deadline_monotonic_ns):
            assert clock.now < deadline_monotonic_ns
            return "job"

        def set_job_limits(
            self, job, *, active_process_limit, kill_on_job_close, deadline_monotonic_ns
        ):
            assert job == "job" and active_process_limit == 1 and kill_on_job_close
            return clock.now < deadline_monotonic_ns

        def create_suspended_worker(self, *, deadline_monotonic_ns):
            return "worker" if clock.now < deadline_monotonic_ns else None

        def assign_process_to_job(self, job, worker, *, deadline_monotonic_ns):
            return (
                job == "job"
                and worker == "worker"
                and clock.now < deadline_monotonic_ns
            )

        def deliver_request(self, worker, payload, *, deadline_monotonic_ns):
            assert worker == "worker" and clock.now < deadline_monotonic_ns
            self.request = decode_account_scope_worker_request(payload)
            return True

        def resume_thread(self, worker, *, deadline_monotonic_ns):
            assert worker == "worker" and clock.now < deadline_monotonic_ns
            return 1

        def read_worker_reply(self, worker, *, deadline_monotonic_ns):
            assert worker == "worker" and clock.now < deadline_monotonic_ns
            assert self.request is not None
            assert self.request.selected_account_fingerprint == selected_fingerprint
            return reply

        def verify_loopback_cleanup(self, worker, *, deadline_monotonic_ns):
            assert worker == "worker" and clock.now < deadline_monotonic_ns
            return PM2AMetadataLoopbackCleanupStatus.NOT_REQUIRED

        def terminate_process(self, worker, *, deadline_monotonic_ns):
            raise AssertionError("on-time completed worker needs no termination")

        def terminate_job(self, job, *, deadline_monotonic_ns):
            raise AssertionError("on-time completed worker needs no termination")

        def wait_for_process_exit(self, worker, *, deadline_monotonic_ns):
            return 0

        def close_worker(self, worker):
            return worker == "worker"

        def close_job(self, job):
            return job == "job"

    result = supervisor.supervise_pm_account_scope_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        selected_account_fingerprint=selected_fingerprint,
        native_api=_AccountNativeApi(),
        monotonic_ns=clock,
    )

    assert result.status is PMAccountScopeResultStatus.CAPTURED_FOR_REVIEW
    assert result.reason == "ACCOUNT_SCOPE_OBSERVATION_COMPLETE"
    assert result.verified_receipt is receipt


def test_pm2a_cold_session_rejects_mismatched_attempt_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import current_source_authority

    _install_custody(tmp_path, monkeypatch)
    clock = _Clock()
    monkeypatch.setattr(
        current_source_authority,
        "_runtime_authority_identity",
        lambda _root: ("fake-runtime",),
    )
    cold = custody.prepare_pm2a_metadata_cold_source(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        preparation_deadline_monotonic_ns=clock.now + supervisor.PREPARATION_TOTAL_NS,
        monotonic_ns=clock,
    )
    assert cold.session is not None
    prepared = custody.prepare_pm2a_metadata_attempt(
        attempt_id="f" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        deadline_monotonic_ns=clock.now + supervisor.SUPERVISOR_TOTAL_NS,
        monotonic_ns=clock,
        authority_session=cold.session,
    )
    assert prepared.reservation is None
    assert (
        prepared.status
        is custody.PM2AMetadataPreparationStatus.SOURCE_AUTHORITY_BLOCKED
    )


def test_supervisor_polls_natural_exit_checks_pending_io_and_handles_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Natural exit observed via poll_process_exit avoids masking with terminate.
    events = _install_custody(tmp_path, monkeypatch)
    clock = _Clock()

    class _NaturalExitApi(_FakeNativeApi):
        def read_worker_reply(self, _worker, *, deadline_monotonic_ns: int):
            del deadline_monotonic_ns
            return None

        def poll_process_exit(self, _worker):
            return 2

    api = _NaturalExitApi(events, clock)
    result = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api,
        monotonic_ns=clock,
    )
    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert api.termination_calls == 0

    # 2. Unresolved pending_io_resolved marks parent cleanup unresolved and ambiguous.
    attempt_b = "1" * 32
    events_b = _install_custody(tmp_path, monkeypatch)
    api_b = _FakeNativeApi(events_b, clock)
    api_b.pending_io_resolved = False
    result_b = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=attempt_b,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api_b,
        monotonic_ns=clock,
    )
    assert result_b.status is metadata.MetadataObservationStatus.AMBIGUOUS
    ev_b = json.loads(result_b.evidence_file.read_text(encoding="ascii"))
    assert ev_b["worker_containment"]["parent_cleanup"] == "UNRESOLVED"

    # 3. KeyboardInterrupt during reply read still runs cleanup and persists AMBIGUOUS.
    attempt_c = "2" * 32
    events_c = _install_custody(tmp_path, monkeypatch)

    class _InterruptApi(_FakeNativeApi):
        def read_worker_reply(self, _worker, *, deadline_monotonic_ns: int):
            del deadline_monotonic_ns
            raise KeyboardInterrupt

    api_c = _InterruptApi(events_c, clock)
    result_c = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=attempt_c,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api_c,
        monotonic_ns=clock,
    )
    assert result_c.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert api_c.termination_calls == 1
    assert "close_worker" in events_c and "close_job" in events_c


def test_reservation_bound_factory_no_listener_mode_and_section6_interrupts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Reservation-bound native_api_factory in callback-free NOT_REQUIRED mode.
    events = _install_custody(tmp_path, monkeypatch)
    clock = _Clock()
    seen_reservations: list[object] = []

    class _NoListenerApi(_FakeNativeApi):
        def __init__(self, api_events: list[str], api_clock: _Clock) -> None:
            super().__init__(api_events, api_clock)
            self.loopback_endpoint = None

        def verify_loopback_cleanup(self, worker, *, deadline_monotonic_ns: int):
            del worker, deadline_monotonic_ns
            self.events.append("verify_loopback")
            return custody.PM2AMetadataLoopbackCleanupStatus.NOT_REQUIRED

    def _factory(reservation):
        seen_reservations.append(reservation)
        return _NoListenerApi(events, clock)

    result = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api_factory=_factory,
        monotonic_ns=clock,
    )
    assert len(seen_reservations) == 1
    assert result.status is metadata.MetadataObservationStatus.SCHEMA_INCOMPLETE
    ev = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert ev["worker_containment"]["loopback_cleanup"] == "NOT_REQUIRED"

    # 2. Interrupt during terminate_job falls back to terminate_process and closes.
    attempt_b = "3" * 32
    events_b = _install_custody(tmp_path, monkeypatch)

    class _TermInterruptApi(_FakeNativeApi):
        def read_worker_reply(self, _worker, *, deadline_monotonic_ns: int):
            del deadline_monotonic_ns
            return None

        def terminate_job(self, _job, *, deadline_monotonic_ns: int):
            del deadline_monotonic_ns
            self.events.append("terminate_job_interrupt")
            raise KeyboardInterrupt

    api_b = _TermInterruptApi(events_b, clock)
    res_b = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=attempt_b,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api_b,
        monotonic_ns=clock,
    )
    assert res_b.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert "terminate_job_interrupt" in events_b
    assert "terminate_process" in events_b
    assert "close_worker" in events_b and "close_job" in events_b

    # 3. Interrupt during close_worker still closes job handle and persists AMBIGUOUS.
    attempt_c = "4" * 32
    events_c = _install_custody(tmp_path, monkeypatch)

    class _CloseWorkerInterruptApi(_FakeNativeApi):
        def close_worker(self, _worker):
            self.events.append("close_worker_interrupt")
            raise KeyboardInterrupt

    api_c = _CloseWorkerInterruptApi(events_c, clock)
    res_c = supervisor.supervise_pm2a_metadata_observation(
        attempt_id=attempt_c,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        native_api=api_c,
        monotonic_ns=clock,
    )
    assert res_c.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert "close_job" in events_c
    ev_c = json.loads(res_c.evidence_file.read_text(encoding="ascii"))
    assert ev_c["worker_containment"]["parent_cleanup"] == "UNRESOLVED"


def test_real_pm2a_authority_session_revalidation_resets_contextvar_on_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    session = custody._PM2AMetadataAuthoritySession(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        source=_source(),
        authority_session=SimpleNamespace(invalidate=lambda _r: None),
        runtime_authority_identity=("rt",),
        acceptance_deadline_monotonic_ns=10_000,
        monotonic_ns=lambda: 1_000,
    )
    monkeypatch.setattr(
        custody,
        "_valid_retained_source_proof",
        lambda *_a, **_kw: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    assert custody._NATIVE_GIT_IO_DEADLINE.get() is None
    with pytest.raises(KeyboardInterrupt):
        custody._revalidate_pm2a_metadata_authority_session(session)
    # ContextVar MUST be cleanly reset even after KeyboardInterrupt.
    assert custody._NATIVE_GIT_IO_DEADLINE.get() is None

    # Expired acceptance deadline invalidates the session and raises _SourceChanged.
    session_exp = custody._PM2AMetadataAuthoritySession(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        source=_source(),
        authority_session=SimpleNamespace(invalidate=lambda _r: None),
        runtime_authority_identity=("rt",),
        acceptance_deadline_monotonic_ns=500,
        monotonic_ns=lambda: 1_000,
    )
    with pytest.raises(custody._SourceChanged):
        custody._revalidate_pm2a_metadata_authority_session(session_exp)
    assert session_exp.invalidated_reason == "acceptance deadline expired"
