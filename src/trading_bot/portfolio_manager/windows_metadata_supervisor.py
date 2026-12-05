"""Fake-verifiable parent ownership for one PM metadata worker attempt.

This module defines an injected native boundary only. It intentionally does not
implement Win32 calls, select a provider/OAuth factory, expose a CLI, or bind an
application path. A later Windows adapter and real composition require separate
review and host qualification.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Final, Protocol

from trading_bot.portfolio_manager import metadata_observation as metadata
from trading_bot.portfolio_manager.qualification_attempt import (
    _METADATA_OUTCOME_REASONS,
    PM2AMetadataAttemptOutcome,
    PM2AMetadataAttemptPreparation,
    PM2AMetadataAttemptReservation,
    PM2AMetadataContainmentFacts,
    PM2AMetadataJobAssignmentStatus,
    PM2AMetadataLoopbackCleanupStatus,
    PM2AMetadataParentCleanupStatus,
    PM2AMetadataPreparationStatus,
    PM2AMetadataProcessExitStatus,
    PM2AMetadataRequestDeliveryStatus,
    PM2AMetadataToolClassification,
    PM2AMetadataWorkerCreationStatus,
    _bounded_native_git_io,
    pm2a_metadata_source_is_current,
    pm2a_metadata_worker_claim_sha256,
    prepare_pm2a_metadata_attempt,
)
from trading_bot.portfolio_manager.windows_metadata_transport import LoopbackEndpoint
from trading_bot.portfolio_manager.windows_metadata_worker import (
    MetadataWorkerReply,
    MetadataWorkerRequest,
    encode_metadata_worker_request,
)
from trading_bot.robinhood_mcp.current_read_schema_qualification import (
    CurrentReadSchemaQualification,
    SchemaQualificationStatus,
)

PREPARATION_TOTAL_NS: Final = 120_000_000_000
SUPERVISOR_TOTAL_SECONDS: Final = 60.0
SUPERVISOR_TOTAL_NS: Final = 60_000_000_000
METADATA_REQUEST_SECONDS: Final = 10.0
METADATA_LIST_ATTEMPTS: Final = 20
JOB_ACTIVE_PROCESS_LIMIT: Final = 1


class MetadataWorkerNativeApi(Protocol):
    """Injected operations accept a budget; returns after it cannot pass cleanly.

    The interface cannot prove that an OS or filesystem call is interruptible.
    A real backend needs separate Windows host qualification before it can claim
    bounded native or provider termination.
    """

    @property
    def loopback_endpoint(self) -> LoopbackEndpoint | None: ...

    def create_job(self, *, deadline_monotonic_ns: int) -> object: ...

    def set_job_limits(
        self,
        job: object,
        *,
        active_process_limit: int,
        kill_on_job_close: bool,
        deadline_monotonic_ns: int,
    ) -> bool: ...

    def create_suspended_worker(
        self, *, deadline_monotonic_ns: int
    ) -> object | None: ...

    def assign_process_to_job(
        self, job: object, worker: object, *, deadline_monotonic_ns: int
    ) -> bool: ...

    def deliver_request(
        self, worker: object, payload: bytes, *, deadline_monotonic_ns: int
    ) -> bool: ...

    def resume_thread(self, worker: object, *, deadline_monotonic_ns: int) -> int: ...

    def read_worker_reply(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> MetadataWorkerReply | None: ...

    def verify_loopback_cleanup(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> PM2AMetadataLoopbackCleanupStatus: ...

    def terminate_process(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> None: ...

    def terminate_job(self, job: object, *, deadline_monotonic_ns: int) -> None: ...

    def wait_for_process_exit(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> int | None: ...

    def close_worker(self, worker: object) -> bool: ...

    def close_job(self, job: object) -> bool: ...


def supervise_pm2a_metadata_observation(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    native_api: MetadataWorkerNativeApi | None = None,
    native_api_factory: Callable[
        [PM2AMetadataAttemptReservation], MetadataWorkerNativeApi
    ]
    | None = None,
    monotonic_ns: Callable[[], int],
    authority_session: object | None = None,
) -> metadata.MetadataObservationResult:
    """Reserve once, release at most one assigned worker, and persist in parent.

    ``native_api`` / ``native_api_factory`` and the worker operation are
    intentionally not provided by this source. This keeps source implementation
    and fake tests disarmed until a separately reviewed native/provider
    composition exists.
    """
    if (
        not callable(monotonic_ns)
        or (native_api is None) == (native_api_factory is None)
        or (native_api is not None and not _has_native_api(native_api))
        or (native_api_factory is not None and not callable(native_api_factory))
    ):
        raise TypeError("metadata worker dependencies rejected")
    started_ns = _clock_value(monotonic_ns)
    if started_ns is None:
        raise ValueError("monotonic clock result rejected")
    deadline_ns = started_ns + SUPERVISOR_TOTAL_NS

    prepare_kwargs: dict[str, object] = {
        "attempt_id": attempt_id,
        "expected_source_head": expected_source_head,
        "expected_source_tree": expected_source_tree,
        "source_certification_run_id": source_certification_run_id,
        "deadline_monotonic_ns": deadline_ns,
        "monotonic_ns": monotonic_ns,
    }
    if authority_session is not None:
        prepare_kwargs["authority_session"] = authority_session
    prepared = prepare_pm2a_metadata_attempt(**prepare_kwargs)
    if prepared.reservation is None:
        return _preparation_result(prepared)
    reservation = prepared.reservation

    active_api: MetadataWorkerNativeApi | None = native_api
    state = _LifecycleState()
    job: object | None = None
    worker: object | None = None
    reply: MetadataWorkerReply | None = None
    status = "CONTAINMENT_BLOCKED"
    reason = "SUPERVISOR_DEADLINE_BEFORE_RELEASE"
    loopback = PM2AMetadataLoopbackCleanupStatus.NOT_STARTED
    process_exit_code: int | None = None
    process_exit_before_deadline: bool | None = None
    source_stable = False
    worker_creation_entered = False
    job_creation_entered = False
    resume_call_returned = False
    orphaned_job_outcome = False
    cleanup_termination_requested = False

    try:
        with _bounded_native_git_io(deadline_ns, monotonic_ns):
            source_stable = pm2a_metadata_source_is_current(reservation)
        if _remaining(monotonic_ns, deadline_ns) <= 0:
            status = "AMBIGUOUS"
            reason = "SUPERVISOR_DEADLINE_EXCEEDED"
        elif not source_stable:
            status = (
                metadata.MetadataObservationStatus.SOURCE_CHANGED_BEFORE_PROVIDER.value
            )
            reason = "SOURCE_CHANGED_BEFORE_PROVIDER"
        else:
            if active_api is None:
                assert native_api_factory is not None
                candidate_api = native_api_factory(reservation)
                if not _has_native_api(candidate_api):
                    raise TypeError("reservation-bound native metadata API rejected")
                active_api = candidate_api
            if _remaining(monotonic_ns, deadline_ns) <= 0:
                reason = "SUPERVISOR_DEADLINE_BEFORE_RELEASE"
            else:
                job_creation_entered = True
                job = active_api.create_job(deadline_monotonic_ns=deadline_ns)
                if job is None:
                    reason = "JOB_CONFIGURATION_FAILED"
                elif _remaining(monotonic_ns, deadline_ns) <= 0:
                    reason = "SUPERVISOR_DEADLINE_BEFORE_RELEASE"
                elif not active_api.set_job_limits(
                    job,
                    active_process_limit=JOB_ACTIVE_PROCESS_LIMIT,
                    kill_on_job_close=True,
                    deadline_monotonic_ns=deadline_ns,
                ):
                    reason = "JOB_CONFIGURATION_FAILED"
                elif _remaining(monotonic_ns, deadline_ns) <= 0:
                    reason = "SUPERVISOR_DEADLINE_BEFORE_RELEASE"
                else:
                    worker_creation_entered = True
                    worker = active_api.create_suspended_worker(
                        deadline_monotonic_ns=deadline_ns
                    )
                    if worker is None:
                        state.creation = PM2AMetadataWorkerCreationStatus.NOT_CREATED
                        reason = "WORKER_NOT_CREATED"
                    else:
                        state.creation = PM2AMetadataWorkerCreationStatus.SUSPENDED
                        if _remaining(monotonic_ns, deadline_ns) <= 0:
                            reason = "SUPERVISOR_DEADLINE_BEFORE_RELEASE"
                        else:
                            state.job_assignment = (
                                PM2AMetadataJobAssignmentStatus.UNKNOWN
                            )
                            assigned = active_api.assign_process_to_job(
                                job, worker, deadline_monotonic_ns=deadline_ns
                            )
                            state.job_assignment = (
                                PM2AMetadataJobAssignmentStatus.ASSIGNED
                                if assigned
                                else PM2AMetadataJobAssignmentStatus.FAILED
                            )
                            if not assigned:
                                reason = "JOB_ASSIGNMENT_FAILED"
                            elif _remaining(monotonic_ns, deadline_ns) <= 0:
                                reason = "SUPERVISOR_DEADLINE_BEFORE_RELEASE"
                            else:
                                endpoint = active_api.loopback_endpoint
                                request = MetadataWorkerRequest(
                                    attempt_id=reservation.attempt_id,
                                    expected_source_head=reservation.expected_source_head,
                                    expected_source_tree=reservation.expected_source_tree,
                                    source_certification_run_id=(
                                        reservation.source.source_certification_run_id
                                    ),
                                    attempt_record_sha256=(
                                        reservation.attempt_record_sha256
                                    ),
                                    deadline_monotonic_ns=deadline_ns,
                                    loopback_redirect_uri=(
                                        endpoint.redirect_uri
                                        if endpoint is not None
                                        else None
                                    ),
                                )
                                state.request_delivery = (
                                    PM2AMetadataRequestDeliveryStatus.UNKNOWN
                                )
                                delivered = active_api.deliver_request(
                                    worker,
                                    encode_metadata_worker_request(request),
                                    deadline_monotonic_ns=deadline_ns,
                                )
                                state.request_delivery = (
                                    PM2AMetadataRequestDeliveryStatus.DELIVERED
                                    if delivered
                                    else PM2AMetadataRequestDeliveryStatus.FAILED
                                )
                                if not delivered:
                                    reason = "REQUEST_NOT_DELIVERED"
                                elif not _check_source_current_bounded(
                                    reservation, deadline_ns, monotonic_ns
                                ):
                                    status = "CONTAINMENT_BLOCKED"
                                    reason = "SOURCE_CHANGED_BEFORE_RELEASE"
                                elif _remaining(monotonic_ns, deadline_ns) <= 0:
                                    reason = "SUPERVISOR_DEADLINE_BEFORE_RELEASE"
                                else:
                                    state.resume_attempts = 1
                                    resume_count = active_api.resume_thread(
                                        worker, deadline_monotonic_ns=deadline_ns
                                    )
                                    resume_call_returned = True
                                    if resume_count != 1:
                                        status = "AMBIGUOUS"
                                        reason = "WORKER_RESUME_OUTCOME_UNKNOWN"
                                    elif _remaining(monotonic_ns, deadline_ns) <= 0:
                                        status = "AMBIGUOUS"
                                        reason = "SUPERVISOR_DEADLINE_EXCEEDED"
                                    else:
                                        reply = active_api.read_worker_reply(
                                            worker,
                                            deadline_monotonic_ns=deadline_ns,
                                        )
                                        if reply is None:
                                            status = "AMBIGUOUS"
                                            reason = (
                                                "SUPERVISOR_DEADLINE_EXCEEDED"
                                                if _remaining(monotonic_ns, deadline_ns)
                                                <= 0
                                                else "WORKER_RESULT_INVALID"
                                            )
                                        elif not _valid_reply(
                                            reply,
                                            reservation,
                                            deadline_monotonic_ns=deadline_ns,
                                            monotonic_ns=monotonic_ns,
                                        ):
                                            reply = None
                                            status = "AMBIGUOUS"
                                            reason = "WORKER_RESULT_INVALID"
                                        else:
                                            status = reply.outcome.status
                                            reason = reply.outcome.reason
    except KeyboardInterrupt:
        status = "AMBIGUOUS"
        reason = "OBSERVATION_CANCELLED"
        if (
            worker is None
            and state.creation is PM2AMetadataWorkerCreationStatus.NOT_ATTEMPTED
        ):
            if worker_creation_entered:
                state.creation = PM2AMetadataWorkerCreationStatus.UNKNOWN
            elif job_creation_entered and job is None:
                orphaned_job_outcome = True
    except Exception:
        status = "AMBIGUOUS"
        if state.resume_attempts and not resume_call_returned:
            reason = "WORKER_RESUME_OUTCOME_UNKNOWN"
        elif state.job_assignment is PM2AMetadataJobAssignmentStatus.UNKNOWN:
            reason = "JOB_ASSIGNMENT_OUTCOME_UNKNOWN"
        elif state.request_delivery is PM2AMetadataRequestDeliveryStatus.UNKNOWN:
            reason = "REQUEST_DELIVERY_OUTCOME_UNKNOWN"
        elif state.creation is PM2AMetadataWorkerCreationStatus.UNKNOWN:
            reason = "WORKER_CREATION_OUTCOME_UNKNOWN"
        else:
            reason = "WORKER_RESULT_INVALID"
        if (
            worker is None
            and state.creation is PM2AMetadataWorkerCreationStatus.NOT_ATTEMPTED
        ):
            if worker_creation_entered:
                state.creation = PM2AMetadataWorkerCreationStatus.UNKNOWN
                reason = "WORKER_CREATION_OUTCOME_UNKNOWN"
                status = "AMBIGUOUS"
            elif job_creation_entered and job is None:
                orphaned_job_outcome = True
                reason = "JOB_CONFIGURATION_OUTCOME_UNKNOWN"
                status = "AMBIGUOUS"
            else:
                reason = "JOB_CONFIGURATION_FAILED"
                status = "CONTAINMENT_BLOCKED"

    process_was_released = state.resume_attempts > 0
    if active_api is not None and worker is not None:
        if process_exit_code is None and reply is None:
            poll_exit = getattr(active_api, "poll_process_exit", None)
            if callable(poll_exit):
                try:
                    observed = poll_exit(worker)
                    if type(observed) is int:
                        process_exit_code = observed
                except KeyboardInterrupt:
                    status = "AMBIGUOUS"
                    reason = "OBSERVATION_CANCELLED"
                except Exception:
                    pass
        if process_exit_code is None and (not process_was_released or reply is None):
            cleanup_termination_requested = True
            _term_ok, term_interrupted = _terminate_metadata_worker_independently(
                active_api,
                worker=worker,
                job=job,
                job_assignment=state.job_assignment,
                deadline_ns=deadline_ns,
            )
            if term_interrupted:
                status = "AMBIGUOUS"
                reason = "OBSERVATION_CANCELLED"
        if process_exit_code is None:
            process_exit_code, wait_interrupted = _wait_for_exit_safe(
                active_api, worker, deadline_ns, monotonic_ns
            )
            if wait_interrupted:
                status = "AMBIGUOUS"
                reason = "OBSERVATION_CANCELLED"
        if process_exit_code is None and reply is not None:
            cleanup_termination_requested = True
            _term_ok, term_interrupted = _terminate_metadata_worker_independently(
                active_api,
                worker=worker,
                job=job,
                job_assignment=state.job_assignment,
                deadline_ns=deadline_ns,
            )
            if term_interrupted:
                status = "AMBIGUOUS"
                reason = "OBSERVATION_CANCELLED"
            process_exit_code, wait_interrupted = _wait_for_exit_safe(
                active_api, worker, deadline_ns, monotonic_ns
            )
            if wait_interrupted:
                status = "AMBIGUOUS"
                reason = "OBSERVATION_CANCELLED"
        if process_exit_code is None:
            state.process_exit = PM2AMetadataProcessExitStatus.UNCONFIRMED
            process_exit_before_deadline = None
            if process_was_released:
                status = "AMBIGUOUS"
                reason = "WORKER_EXIT_UNCONFIRMED"
                loopback = PM2AMetadataLoopbackCleanupStatus.UNRESOLVED
        else:
            state.process_exit = (
                PM2AMetadataProcessExitStatus.EXITED_ZERO
                if process_exit_code == 0
                else PM2AMetadataProcessExitStatus.EXITED_NONZERO
            )
            exit_observed_ns = _clock_value(monotonic_ns)
            process_exit_before_deadline = (
                exit_observed_ns is not None and exit_observed_ns < deadline_ns
            )
            if not process_exit_before_deadline:
                status = "AMBIGUOUS"
                reason = "WORKER_EXIT_LATE"
                if process_was_released and reply is None:
                    loopback = PM2AMetadataLoopbackCleanupStatus.UNRESOLVED
            elif cleanup_termination_requested and reply is not None:
                status = "AMBIGUOUS"
                reason = "WORKER_EXIT_NONZERO"
            elif process_exit_code != 0:
                status = "AMBIGUOUS"
                reason = "WORKER_EXIT_NONZERO"
            if process_was_released:
                if (
                    process_exit_before_deadline is True
                    and _remaining(monotonic_ns, deadline_ns) > 0
                ):
                    try:
                        witness = active_api.verify_loopback_cleanup(
                            worker, deadline_monotonic_ns=deadline_ns
                        )
                    except KeyboardInterrupt:
                        status = "AMBIGUOUS"
                        reason = "OBSERVATION_CANCELLED"
                        witness = PM2AMetadataLoopbackCleanupStatus.UNRESOLVED
                    except Exception:
                        witness = PM2AMetadataLoopbackCleanupStatus.UNRESOLVED
                    no_listener_mode = active_api.loopback_endpoint is None
                    if (
                        type(witness) is PM2AMetadataLoopbackCleanupStatus
                        and witness is PM2AMetadataLoopbackCleanupStatus.VERIFIED_CLOSED
                        and not no_listener_mode
                    ):
                        loopback = PM2AMetadataLoopbackCleanupStatus.VERIFIED_CLOSED
                    elif (
                        type(witness) is PM2AMetadataLoopbackCleanupStatus
                        and witness is PM2AMetadataLoopbackCleanupStatus.NOT_REQUIRED
                        and no_listener_mode
                    ):
                        loopback = PM2AMetadataLoopbackCleanupStatus.NOT_REQUIRED
                    else:
                        loopback = PM2AMetadataLoopbackCleanupStatus.UNRESOLVED
                else:
                    loopback = PM2AMetadataLoopbackCleanupStatus.UNRESOLVED
                if reply is None and status != "AMBIGUOUS":
                    status = "AMBIGUOUS"
                    reason = "WORKER_RESULT_INVALID"
    elif state.creation is PM2AMetadataWorkerCreationStatus.UNKNOWN:
        state.process_exit = PM2AMetadataProcessExitStatus.UNCONFIRMED
        if status != "AMBIGUOUS":
            status = "AMBIGUOUS"
            reason = "WORKER_CREATION_OUTCOME_UNKNOWN"
    else:
        state.process_exit = PM2AMetadataProcessExitStatus.NOT_CREATED

    if state.creation is PM2AMetadataWorkerCreationStatus.SUSPENDED:
        if state.job_assignment is PM2AMetadataJobAssignmentStatus.NOT_ATTEMPTED:
            state.request_delivery = PM2AMetadataRequestDeliveryStatus.NOT_ATTEMPTED
    elif state.creation is PM2AMetadataWorkerCreationStatus.NOT_ATTEMPTED:
        state.process_exit = PM2AMetadataProcessExitStatus.NOT_CREATED

    parent_cleanup = PM2AMetadataParentCleanupStatus.NOT_STARTED
    if active_api is not None and worker is not None:
        try:
            worker_closed = active_api.close_worker(worker)
        except KeyboardInterrupt:
            status = "AMBIGUOUS"
            reason = "OBSERVATION_CANCELLED"
            worker_closed = False
        except Exception:
            worker_closed = False
        parent_cleanup = (
            PM2AMetadataParentCleanupStatus.COMPLETE
            if worker_closed
            else PM2AMetadataParentCleanupStatus.UNRESOLVED
        )
    if active_api is not None and job is not None:
        try:
            job_closed = active_api.close_job(job)
        except KeyboardInterrupt:
            status = "AMBIGUOUS"
            reason = "OBSERVATION_CANCELLED"
            job_closed = False
        except Exception:
            job_closed = False
        if not job_closed:
            parent_cleanup = PM2AMetadataParentCleanupStatus.UNRESOLVED
        elif parent_cleanup is PM2AMetadataParentCleanupStatus.NOT_STARTED:
            parent_cleanup = PM2AMetadataParentCleanupStatus.COMPLETE
    elif orphaned_job_outcome:
        parent_cleanup = PM2AMetadataParentCleanupStatus.UNRESOLVED
    if active_api is not None and hasattr(active_api, "pending_io_resolved"):
        try:
            pending_resolved = active_api.pending_io_resolved is True
        except (Exception, KeyboardInterrupt):
            pending_resolved = False
        if not pending_resolved:
            parent_cleanup = PM2AMetadataParentCleanupStatus.UNRESOLVED
    state.parent_cleanup = parent_cleanup

    if (
        loopback is PM2AMetadataLoopbackCleanupStatus.UNRESOLVED
        or state.process_exit is PM2AMetadataProcessExitStatus.UNCONFIRMED
        or state.parent_cleanup is PM2AMetadataParentCleanupStatus.UNRESOLVED
    ):
        if status != "AMBIGUOUS":
            status = "AMBIGUOUS"
            if loopback is PM2AMetadataLoopbackCleanupStatus.UNRESOLVED:
                reason = "LOOPBACK_CLEANUP_UNVERIFIED"
            elif state.process_exit is PM2AMetadataProcessExitStatus.UNCONFIRMED:
                reason = "WORKER_EXIT_UNCONFIRMED"
            else:
                reason = "PARENT_HANDLE_CLEANUP_UNRESOLVED"

    deadline_now = _clock_value(monotonic_ns)
    if deadline_now is None or deadline_now >= deadline_ns:
        if state.resume_attempts > 0:
            was_ambiguous = status == "AMBIGUOUS"
            status = "AMBIGUOUS"
            if not was_ambiguous:
                reason = "SUPERVISOR_DEADLINE_EXCEEDED"

    if reply is None:
        provider_complete = state.resume_attempts == 0
        counters = (0, 0, 0, 0, 0)
        schema = None
        classifications: tuple[PM2AMetadataToolClassification, ...] = ()
        try:
            with _bounded_native_git_io(deadline_ns, monotonic_ns):
                claim_digest = pm2a_metadata_worker_claim_sha256(reservation)
        except KeyboardInterrupt:
            status = "AMBIGUOUS"
            reason = "OBSERVATION_CANCELLED"
            claim_digest = None
        except Exception:
            claim_digest = None
    else:
        provider_complete = reply.outcome.provider_attempts_complete
        counters = (
            reply.outcome.oauth_factory_invocation_attempts,
            reply.outcome.session_context_attempts,
            reply.outcome.session_contexts_opened,
            reply.outcome.tools_list_call_attempts,
            reply.outcome.tools_list_pages_received,
        )
        schema = reply.outcome.schema_qualification
        classifications = reply.outcome.tool_classifications
        claim_digest = reply.worker_claim_sha256
    if not source_stable and process_was_released:
        if status != "AMBIGUOUS":
            status = "AMBIGUOUS"
            reason = "SOURCE_CHANGED_DURING_ATTEMPT"

    containment = PM2AMetadataContainmentFacts(
        worker_creation=state.creation,
        job_assignment=state.job_assignment,
        request_delivery=state.request_delivery,
        resume_attempts=state.resume_attempts,
        process_exit=state.process_exit,
        process_exit_before_deadline=process_exit_before_deadline,
        loopback_cleanup=loopback,
        parent_cleanup=state.parent_cleanup,
        worker_claim_sha256=claim_digest,
    )
    outcome = PM2AMetadataAttemptOutcome(
        status=status,
        reason=reason,
        source_stable=source_stable,
        oauth_factory_invocation_attempts=counters[0],
        session_context_attempts=counters[1],
        session_contexts_opened=counters[2],
        tools_list_call_attempts=counters[3],
        tools_list_pages_received=counters[4],
        total_deadline_seconds=SUPERVISOR_TOTAL_SECONDS,
        per_request_deadline_seconds=METADATA_REQUEST_SECONDS,
        schema_qualification=schema,
        tool_classifications=classifications,
        containment=containment,
        provider_attempts_complete=provider_complete,
    )
    return metadata.persist_pm2a_metadata_outcome(
        reservation,
        outcome,
        deadline_monotonic_ns=deadline_ns,
        monotonic_ns=monotonic_ns,
    )


class _LifecycleState:
    __slots__ = (
        "creation",
        "job_assignment",
        "request_delivery",
        "resume_attempts",
        "parent_cleanup",
        "process_exit",
    )

    def __init__(self) -> None:
        self.creation = PM2AMetadataWorkerCreationStatus.NOT_ATTEMPTED
        self.job_assignment = PM2AMetadataJobAssignmentStatus.NOT_ATTEMPTED
        self.request_delivery = PM2AMetadataRequestDeliveryStatus.NOT_ATTEMPTED
        self.resume_attempts = 0
        self.parent_cleanup = PM2AMetadataParentCleanupStatus.NOT_STARTED
        self.process_exit = PM2AMetadataProcessExitStatus.NOT_CREATED


def _remaining(monotonic_ns: Callable[[], int], deadline_ns: int) -> int:
    now = _clock_value(monotonic_ns)
    return -1 if now is None else deadline_ns - now


def _clock_value(monotonic_ns: Callable[[], int]) -> int | None:
    try:
        value = monotonic_ns()
    except Exception:
        return None
    return value if type(value) is int and value >= 0 else None


def _terminate_metadata_worker_independently(
    native_api: object,
    *,
    worker: object,
    job: object | None,
    job_assignment: PM2AMetadataJobAssignmentStatus,
    deadline_ns: int,
) -> tuple[bool, bool]:
    """Terminate worker/job independently across Exception and KeyboardInterrupt."""
    all_ok = True
    interrupted = False
    if job_assignment is PM2AMetadataJobAssignmentStatus.ASSIGNED and job is not None:
        job_ok = True
        try:
            native_api.terminate_job(job, deadline_monotonic_ns=deadline_ns)
        except KeyboardInterrupt:
            job_ok = False
            all_ok = False
            interrupted = True
        except Exception:
            job_ok = False
            all_ok = False
        if job_ok:
            return all_ok, interrupted
        try:
            native_api.terminate_process(worker, deadline_monotonic_ns=deadline_ns)
        except KeyboardInterrupt:
            all_ok = False
            interrupted = True
        except Exception:
            all_ok = False
        return all_ok, interrupted
    try:
        native_api.terminate_process(worker, deadline_monotonic_ns=deadline_ns)
    except KeyboardInterrupt:
        all_ok = False
        interrupted = True
    except Exception:
        all_ok = False
    if job_assignment is PM2AMetadataJobAssignmentStatus.UNKNOWN and job is not None:
        try:
            native_api.terminate_job(job, deadline_monotonic_ns=deadline_ns)
        except KeyboardInterrupt:
            all_ok = False
            interrupted = True
        except Exception:
            all_ok = False
    return all_ok, interrupted


def _wait_for_exit_safe(
    api: MetadataWorkerNativeApi,
    worker: object,
    deadline_ns: int,
    monotonic_ns: Callable[[], int],
) -> tuple[int | None, bool]:
    try:
        return _wait_for_exit(api, worker, deadline_ns, monotonic_ns), False
    except KeyboardInterrupt:
        return None, True


def _wait_for_exit(
    api: MetadataWorkerNativeApi,
    worker: object,
    deadline_ns: int,
    monotonic_ns: Callable[[], int],
) -> int | None:
    del monotonic_ns
    try:
        exit_code = api.wait_for_process_exit(worker, deadline_monotonic_ns=deadline_ns)
    except Exception:
        return None
    return exit_code if type(exit_code) is int else None


def _check_source_current_bounded(
    reservation: PM2AMetadataAttemptReservation,
    deadline_ns: int,
    monotonic_ns: Callable[[], int],
) -> bool:
    with _bounded_native_git_io(deadline_ns, monotonic_ns):
        return pm2a_metadata_source_is_current(reservation)


def _valid_reply(
    reply: MetadataWorkerReply,
    reservation: PM2AMetadataAttemptReservation,
    *,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> bool:
    if (
        type(reply) is not MetadataWorkerReply
        or reply.attempt_id != reservation.attempt_id
        or reply.attempt_record_sha256 != reservation.attempt_record_sha256
        or type(reply.worker_claim_sha256) is not str
        or re.fullmatch(r"[0-9a-f]{64}", reply.worker_claim_sha256) is None
        or type(reply.outcome) is not PM2AMetadataAttemptOutcome
        or type(reply.outcome.status) is not str
        or type(reply.outcome.reason) is not str
        or reply.outcome.containment is not None
        or reply.outcome.total_deadline_seconds != SUPERVISOR_TOTAL_SECONDS
        or reply.outcome.per_request_deadline_seconds != METADATA_REQUEST_SECONDS
        or type(reply.outcome.provider_attempts_complete) is not bool
        or any(
            type(value) is not int or value < 0
            for value in (
                reply.outcome.oauth_factory_invocation_attempts,
                reply.outcome.session_context_attempts,
                reply.outcome.session_contexts_opened,
                reply.outcome.tools_list_call_attempts,
                reply.outcome.tools_list_pages_received,
            )
        )
        or reply.outcome.oauth_factory_invocation_attempts > 1
        or reply.outcome.session_context_attempts > 1
        or reply.outcome.session_contexts_opened > 1
        or reply.outcome.session_contexts_opened
        > reply.outcome.session_context_attempts
        or reply.outcome.oauth_factory_invocation_attempts
        > reply.outcome.session_context_attempts
        or reply.outcome.tools_list_call_attempts > METADATA_LIST_ATTEMPTS
        or reply.outcome.tools_list_pages_received
        > reply.outcome.tools_list_call_attempts
        or (
            reply.outcome.tools_list_call_attempts > 0
            and reply.outcome.session_contexts_opened != 1
        )
        or (
            reply.outcome.status == "CAPTURED_FOR_REVIEW"
            and (
                type(reply.outcome.schema_qualification)
                is not CurrentReadSchemaQualification
                or reply.outcome.schema_qualification.status
                is not SchemaQualificationStatus.COMPLETE
                or not reply.outcome.provider_attempts_complete
                or reply.outcome.oauth_factory_invocation_attempts != 1
                or reply.outcome.session_context_attempts != 1
                or reply.outcome.session_contexts_opened != 1
                or reply.outcome.tools_list_call_attempts < 1
            )
        )
        or reply.outcome.status not in _METADATA_OUTCOME_REASONS
        or reply.outcome.reason
        not in _METADATA_OUTCOME_REASONS.get(reply.outcome.status, frozenset())
    ):
        return False
    if deadline_monotonic_ns is not None and monotonic_ns is not None:
        with _bounded_native_git_io(deadline_monotonic_ns, monotonic_ns):
            return (
                pm2a_metadata_worker_claim_sha256(reservation)
                == reply.worker_claim_sha256
            )
    return pm2a_metadata_worker_claim_sha256(reservation) == reply.worker_claim_sha256


def _has_native_api(value: object) -> bool:
    required = (
        "create_job",
        "set_job_limits",
        "create_suspended_worker",
        "assign_process_to_job",
        "deliver_request",
        "resume_thread",
        "read_worker_reply",
        "verify_loopback_cleanup",
        "terminate_process",
        "terminate_job",
        "wait_for_process_exit",
        "close_worker",
        "close_job",
    )
    try:
        endpoint = getattr(value, "loopback_endpoint", None)
    except Exception:
        return False
    return (endpoint is None or type(endpoint) is LoopbackEndpoint) and all(
        callable(getattr(value, name, None)) for name in required
    )


def _preparation_result(
    prepared: PM2AMetadataAttemptPreparation,
) -> metadata.MetadataObservationResult:
    status_by_preparation = {
        PM2AMetadataPreparationStatus.SOURCE_AUTHORITY_BLOCKED: (
            metadata.MetadataObservationStatus.SOURCE_AUTHORITY_BLOCKED
        ),
        PM2AMetadataPreparationStatus.ATTEMPT_ALREADY_CONSUMED: (
            metadata.MetadataObservationStatus.ATTEMPT_ALREADY_CONSUMED
        ),
        PM2AMetadataPreparationStatus.RESERVATION_FAILED: (
            metadata.MetadataObservationStatus.RESERVATION_FAILED
        ),
    }
    return metadata.MetadataObservationResult(
        status_by_preparation[prepared.status],
        prepared.reason,
        None,
        None,
    )
