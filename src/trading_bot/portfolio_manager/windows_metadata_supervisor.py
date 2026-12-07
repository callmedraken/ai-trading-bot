"""Fake-verifiable parent ownership for one PM metadata worker attempt.

This module defines an injected native boundary only. It intentionally does not
implement Win32 calls, select a provider/OAuth factory, expose a CLI, or bind an
application path. A later Windows adapter and real composition require separate
review and host qualification.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from typing import Final, Protocol

from trading_bot.portfolio_manager import metadata_observation as metadata
from trading_bot.portfolio_manager.qualification_attempt import (
    _ACCOUNT_SCOPE_OUTCOME_REASONS,
    _ACCOUNT_SCOPE_RECEIPT_ISSUER,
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
    PMAccountScopeAttemptOutcome,
    PMAccountScopeAttemptReservation,
    PMAccountScopeAttemptResult,
    PMAccountScopeCompletionReceipt,
    PMAccountScopePreparationStatus,
    PMAccountScopeResultStatus,
    _bounded_native_git_io,
    _pm_account_scope_worker_claim_sha256_from_parent_witness,
    pm2a_metadata_source_is_current,
    pm2a_metadata_worker_claim_sha256,
    pm_account_scope_source_is_current,
    pm_account_scope_worker_claim_sha256,
    prepare_pm2a_metadata_attempt,
    prepare_pm_account_scope_attempt,
    write_pm_account_scope_completion_receipt,
    write_pm_account_scope_evidence,
)
from trading_bot.portfolio_manager.windows_metadata_transport import LoopbackEndpoint
from trading_bot.portfolio_manager.windows_metadata_worker import (
    AccountScopeWorkerReply,
    AccountScopeWorkerRequest,
    MetadataWorkerReply,
    MetadataWorkerRequest,
    encode_account_scope_worker_reply,
    encode_account_scope_worker_request,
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
    """Run the metadata-only profile through shared native cleanup."""
    return _supervise_native_observation(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        native_api=native_api,
        native_api_factory=native_api_factory,
        monotonic_ns=monotonic_ns,
        authority_session=authority_session,
    )


def supervise_pm_account_scope_observation(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    selected_account_fingerprint: str,
    native_api: MetadataWorkerNativeApi | None = None,
    native_api_factory: Callable[
        [PMAccountScopeAttemptReservation], MetadataWorkerNativeApi
    ]
    | None = None,
    monotonic_ns: Callable[[], int],
    authority_session: object | None = None,
) -> PMAccountScopeAttemptResult:
    """Run account-scope through the same reservation and cleanup lifecycle."""
    return _supervise_native_observation(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        native_api=native_api,
        native_api_factory=native_api_factory,
        monotonic_ns=monotonic_ns,
        authority_session=authority_session,
        _account_scope_fingerprint=selected_account_fingerprint,
    )


def _supervise_native_observation(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    native_api: MetadataWorkerNativeApi | None = None,
    native_api_factory: Callable[[object], MetadataWorkerNativeApi] | None = None,
    monotonic_ns: Callable[[], int],
    authority_session: object | None = None,
    _account_scope_fingerprint: str | None = None,
) -> metadata.MetadataObservationResult | PMAccountScopeAttemptResult:
    """Reserve once, release at most one assigned worker, and persist in parent.

    ``native_api`` / ``native_api_factory`` and the worker operation are
    intentionally not provided by this source. This keeps source implementation
    and fake tests disarmed until a separately reviewed native/provider
    composition exists.
    """
    account_scope = _account_scope_fingerprint is not None
    if (
        not callable(monotonic_ns)
        or (native_api is None) == (native_api_factory is None)
        or (native_api is not None and not _has_native_api(native_api))
        or (
            account_scope
            and native_api is not None
            and native_api.loopback_endpoint is not None
        )
        or (native_api_factory is not None and not callable(native_api_factory))
        or (
            account_scope
            and (
                type(_account_scope_fingerprint) is not str
                or re.fullmatch(r"[0-9a-f]{64}", _account_scope_fingerprint) is None
            )
        )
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
    if account_scope:
        prepare_kwargs["selected_account_fingerprint"] = _account_scope_fingerprint
        prepared = prepare_pm_account_scope_attempt(**prepare_kwargs)
        if prepared.reservation is None:
            scope_status = {
                PMAccountScopePreparationStatus.SOURCE_AUTHORITY_BLOCKED: (
                    PMAccountScopeResultStatus.SOURCE_CHANGED_BEFORE_PROVIDER
                ),
                PMAccountScopePreparationStatus.ATTEMPT_ALREADY_CONSUMED: (
                    PMAccountScopeResultStatus.AMBIGUOUS
                ),
                PMAccountScopePreparationStatus.RESERVATION_FAILED: (
                    PMAccountScopeResultStatus.EVIDENCE_WRITE_FAILURE
                ),
            }[prepared.status]
            return PMAccountScopeAttemptResult(
                scope_status, prepared.reason, None, None, None, None, None
            )
    else:
        prepared = prepare_pm2a_metadata_attempt(**prepare_kwargs)
    if prepared.reservation is None:
        return _preparation_result(prepared)
    reservation = prepared.reservation

    active_api: MetadataWorkerNativeApi | None = native_api
    state = _LifecycleState()
    job: object | None = None
    worker: object | None = None
    reply: MetadataWorkerReply | AccountScopeWorkerReply | None = None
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
            source_stable = (
                pm_account_scope_source_is_current(reservation)
                if account_scope
                else pm2a_metadata_source_is_current(reservation)
            )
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
                if account_scope and candidate_api.loopback_endpoint is not None:
                    raise TypeError("account-scope profile forbids loopback listeners")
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
                                if account_scope:
                                    if endpoint is not None:
                                        raise TypeError(
                                            "account-scope loopback listener rejected"
                                        )
                                    request = AccountScopeWorkerRequest(
                                        attempt_id=reservation.attempt_id,
                                        expected_source_head=reservation.expected_source_head,
                                        expected_source_tree=reservation.expected_source_tree,
                                        source_certification_run_id=(
                                            reservation.source.source_certification_run_id
                                        ),
                                        selected_account_fingerprint=(
                                            reservation.selected_account_fingerprint
                                        ),
                                        attempt_record_sha256=(
                                            reservation.attempt_record_sha256
                                        ),
                                        deadline_monotonic_ns=deadline_ns,
                                    )
                                    encoded_request = (
                                        encode_account_scope_worker_request(request)
                                    )
                                else:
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
                                    encoded_request = encode_metadata_worker_request(
                                        request
                                    )
                                state.request_delivery = (
                                    PM2AMetadataRequestDeliveryStatus.UNKNOWN
                                )
                                delivered = active_api.deliver_request(
                                    worker,
                                    encoded_request,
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
                                    reservation,
                                    deadline_ns,
                                    monotonic_ns,
                                    account_scope=account_scope,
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
                                        elif not (
                                            _valid_account_scope_reply(
                                                reply,
                                                reservation,
                                                deadline_monotonic_ns=deadline_ns,
                                                monotonic_ns=monotonic_ns,
                                            )
                                            if account_scope
                                            else _valid_reply(
                                                reply,
                                                reservation,
                                                deadline_monotonic_ns=deadline_ns,
                                                monotonic_ns=monotonic_ns,
                                            )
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

    if account_scope:
        assert type(reservation) is PMAccountScopeAttemptReservation
        return _persist_account_scope_parent_result(
            reservation=reservation,
            reply=reply if type(reply) is AccountScopeWorkerReply else None,
            lifecycle_state=state,
            status=status,
            reason=reason,
            source_stable_before_release=source_stable,
            process_exit_code=process_exit_code,
            process_exit_before_deadline=process_exit_before_deadline,
            loopback=loopback,
            parent_cleanup=state.parent_cleanup,
            deadline_ns=deadline_ns,
            monotonic_ns=monotonic_ns,
        )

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


def _persist_account_scope_parent_result(
    *,
    reservation: PMAccountScopeAttemptReservation,
    reply: AccountScopeWorkerReply | None,
    lifecycle_state: _LifecycleState,
    status: str,
    reason: str,
    source_stable_before_release: bool,
    process_exit_code: int | None,
    process_exit_before_deadline: bool | None,
    loopback: PM2AMetadataLoopbackCleanupStatus,
    parent_cleanup: PM2AMetadataParentCleanupStatus,
    deadline_ns: int,
    monotonic_ns: Callable[[], int],
) -> PMAccountScopeAttemptResult:
    """Persist worker facts only after the shared lifecycle has been cleaned up."""
    claim_digest = (
        reply.worker_claim_sha256
        if reply is not None
        else _pm_account_scope_worker_claim_sha256_from_parent_witness(reservation)
    )
    remaining = _remaining(monotonic_ns, deadline_ns)
    source_stable_after_cleanup = False
    if remaining > 0:
        try:
            source_stable_after_cleanup = _check_source_current_bounded(
                reservation,
                deadline_ns,
                monotonic_ns,
                account_scope=True,
            )
        except (Exception, KeyboardInterrupt):
            source_stable_after_cleanup = False
    source_stable = source_stable_before_release and source_stable_after_cleanup
    now = _clock_value(monotonic_ns)
    if now is None or now >= deadline_ns:
        if lifecycle_state.resume_attempts > 0:
            status = "AMBIGUOUS"
            reason = (
                "WORKER_EXIT_LATE"
                if process_exit_before_deadline is False
                else "SUPERVISOR_DEADLINE_EXCEEDED"
            )
    elif not source_stable:
        status = (
            "SOURCE_CHANGED_DURING_ATTEMPT"
            if lifecycle_state.resume_attempts > 0
            else "SOURCE_CHANGED_BEFORE_PROVIDER"
        )
        reason = status

    if reply is None:
        base = PMAccountScopeAttemptOutcome(
            status=status,
            reason=reason,
            source_stable=source_stable,
            schema_status="INCOMPLETE"
            if lifecycle_state.resume_attempts > 0
            else "NOT_ATTEMPTED",
            schema_pages=0,
            schema_tool_count=0,
            tools_list_call_attempts=0,
            schema_counts_exact=False,
            account_selection_bound=False,
            raw_response_correlation_status="NOT_ESTABLISHED",
            account_call_attempts=0,
            account_responses=0,
            portfolio_call_attempts=0,
            portfolio_responses=0,
            position_call_attempts=0,
            position_responses=0,
            order_call_attempts=0,
            order_responses=0,
            quote_call_attempts=0,
            quote_responses=0,
            read_tool_call_count=0,
            read_tool_response_count=0,
            request_counts_exact=False,
            account_bound_call_count=0,
            account_count=0,
            eligible_account_count=0,
            position_pages=0,
            position_count=0,
            order_pages=0,
            order_count=0,
            quote_call_count=0,
            portfolio_values_available=None,
            quotes_fresh=None,
            portfolio_echo_observed=None,
            position_echo_observed=None,
            order_echo_observed=None,
            position_feed_complete=False,
            order_feed_complete=False,
        )
    else:
        base = reply.outcome

    if base.status == "CAPTURED_FOR_REVIEW" and (
        status != "CAPTURED_FOR_REVIEW"
        or process_exit_code != 0
        or process_exit_before_deadline is not True
        or lifecycle_state.parent_cleanup
        is not PM2AMetadataParentCleanupStatus.COMPLETE
        or loopback is not PM2AMetadataLoopbackCleanupStatus.NOT_REQUIRED
        or lifecycle_state.resume_attempts != 1
        or not source_stable
        or now is None
        or now >= deadline_ns
    ):
        status = "AMBIGUOUS"
        if process_exit_before_deadline is False:
            reason = "WORKER_EXIT_LATE"
        elif (
            lifecycle_state.parent_cleanup
            is not PM2AMetadataParentCleanupStatus.COMPLETE
        ):
            reason = "PARENT_HANDLE_CLEANUP_UNRESOLVED"
        elif loopback is not PM2AMetadataLoopbackCleanupStatus.NOT_REQUIRED:
            reason = "LOOPBACK_CLEANUP_UNVERIFIED"
        elif not source_stable:
            reason = "SOURCE_CHANGED_DURING_ATTEMPT"
        else:
            reason = "SUPERVISOR_DEADLINE_EXCEEDED"

    if (
        status not in _ACCOUNT_SCOPE_OUTCOME_REASONS
        or reason not in _ACCOUNT_SCOPE_OUTCOME_REASONS.get(status, frozenset())
    ):
        status = "AMBIGUOUS"
        reason = "WORKER_RESULT_INVALID"

    containment = PM2AMetadataContainmentFacts(
        worker_creation=lifecycle_state.creation,
        job_assignment=lifecycle_state.job_assignment,
        request_delivery=lifecycle_state.request_delivery,
        resume_attempts=lifecycle_state.resume_attempts,
        process_exit=lifecycle_state.process_exit,
        process_exit_before_deadline=process_exit_before_deadline,
        loopback_cleanup=loopback,
        parent_cleanup=parent_cleanup,
        worker_claim_sha256=claim_digest,
    )
    outcome = replace(
        base,
        status=status,
        reason=reason,
        source_stable=source_stable,
        containment=containment,
    )
    if status != "CAPTURED_FOR_REVIEW" and reply is not None:
        outcome = replace(
            outcome,
            position_feed_complete=False,
            order_feed_complete=False,
            quotes_fresh=None,
        )

    try:
        if status == "CAPTURED_FOR_REVIEW" or _remaining(monotonic_ns, deadline_ns) > 0:
            evidence_path, evidence_digest = write_pm_account_scope_evidence(
                reservation,
                outcome,
                worker_claim_sha256=claim_digest,
                deadline_monotonic_ns=deadline_ns,
                monotonic_ns=monotonic_ns,
            )
        else:
            evidence_path, evidence_digest = write_pm_account_scope_evidence(
                reservation,
                outcome,
                worker_claim_sha256=claim_digest,
                allow_late_failure_evidence=True,
            )
    except (Exception, KeyboardInterrupt):
        return PMAccountScopeAttemptResult(
            PMAccountScopeResultStatus.EVIDENCE_WRITE_FAILURE,
            "ACCOUNT_SCOPE_EVIDENCE_WRITE_FAILED",
            None,
            None,
            None,
            None,
            None,
        )

    if status != "CAPTURED_FOR_REVIEW":
        return PMAccountScopeAttemptResult(
            PMAccountScopeResultStatus(status),
            reason,
            evidence_path,
            evidence_digest,
            None,
            None,
            None,
            transport_diagnostics=outcome.transport_diagnostics,
        )

    accepted_ns = _clock_value(monotonic_ns)
    if (
        accepted_ns is None
        or accepted_ns >= deadline_ns
        or not _check_source_current_bounded(
            reservation,
            deadline_ns,
            monotonic_ns,
            account_scope=True,
        )
    ):
        return PMAccountScopeAttemptResult(
            PMAccountScopeResultStatus.AMBIGUOUS,
            "SUPERVISOR_DEADLINE_EXCEEDED",
            evidence_path,
            evidence_digest,
            None,
            None,
            None,
            transport_diagnostics=outcome.transport_diagnostics,
        )
    try:
        receipt_path, receipt_digest, receipt = (
            write_pm_account_scope_completion_receipt(
                reservation,
                evidence_sha256=evidence_digest,
                worker_claim_sha256=claim_digest,
                outcome=outcome,
                source_verified_after_worker=True,
                accepted_monotonic_ns=accepted_ns,
                deadline_monotonic_ns=deadline_ns,
                monotonic_ns=monotonic_ns,
            )
        )
    except (Exception, KeyboardInterrupt):
        return PMAccountScopeAttemptResult(
            PMAccountScopeResultStatus.AMBIGUOUS,
            "SUPERVISOR_DEADLINE_EXCEEDED",
            evidence_path,
            evidence_digest,
            None,
            None,
            None,
            transport_diagnostics=outcome.transport_diagnostics,
        )

    final_now = _clock_value(monotonic_ns)
    try:
        final_source_stable = (
            final_now is not None
            and final_now < deadline_ns
            and pm_account_scope_source_is_current(
                reservation,
                deadline_monotonic_ns=deadline_ns,
                monotonic_ns=monotonic_ns,
            )
        )
    except (Exception, KeyboardInterrupt):
        final_source_stable = False
    final_source_verified_ns = (
        _clock_value(monotonic_ns) if final_source_stable else None
    )
    if (
        type(receipt) is not PMAccountScopeCompletionReceipt
        or receipt._issuer is not _ACCOUNT_SCOPE_RECEIPT_ISSUER
        or receipt.attempt_id != reservation.attempt_id
        or receipt.evidence_sha256 != evidence_digest
        or receipt.receipt_sha256 != receipt_digest
        or receipt.accepted_monotonic_ns != accepted_ns
        or receipt.source_verified_monotonic_ns >= deadline_ns
        or final_source_verified_ns is None
        or final_source_verified_ns >= deadline_ns
        or final_source_verified_ns < receipt.source_verified_monotonic_ns
        or not final_source_stable
    ):
        return PMAccountScopeAttemptResult(
            PMAccountScopeResultStatus.AMBIGUOUS,
            "SUPERVISOR_DEADLINE_EXCEEDED",
            evidence_path,
            evidence_digest,
            receipt_path,
            receipt_digest,
            None,
            transport_diagnostics=outcome.transport_diagnostics,
        )
    return PMAccountScopeAttemptResult(
        PMAccountScopeResultStatus.CAPTURED_FOR_REVIEW,
        "ACCOUNT_SCOPE_OBSERVATION_COMPLETE",
        evidence_path,
        evidence_digest,
        receipt_path,
        receipt_digest,
        receipt,
        transport_diagnostics=outcome.transport_diagnostics,
    )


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
    reservation: PM2AMetadataAttemptReservation | PMAccountScopeAttemptReservation,
    deadline_ns: int,
    monotonic_ns: Callable[[], int],
    *,
    account_scope: bool = False,
) -> bool:
    with _bounded_native_git_io(deadline_ns, monotonic_ns):
        return (
            pm_account_scope_source_is_current(reservation)
            if account_scope
            else pm2a_metadata_source_is_current(reservation)
        )


def _valid_account_scope_reply(
    reply: object,
    reservation: PMAccountScopeAttemptReservation,
    *,
    deadline_monotonic_ns: int,
    monotonic_ns: Callable[[], int],
) -> bool:
    if (
        type(reply) is not AccountScopeWorkerReply
        or reply.attempt_id != reservation.attempt_id
        or reply.expected_source_head != reservation.expected_source_head
        or reply.expected_source_tree != reservation.expected_source_tree
        or reply.source_certification_run_id
        != reservation.source.source_certification_run_id
        or reply.selected_account_fingerprint
        != reservation.selected_account_fingerprint
        or reply.attempt_record_sha256 != reservation.attempt_record_sha256
        or type(reply.worker_claim_sha256) is not str
        or re.fullmatch(r"[0-9a-f]{64}", reply.worker_claim_sha256) is None
        or type(reply.outcome) is not PMAccountScopeAttemptOutcome
        or reply.outcome.containment is not None
        or reply.outcome.status not in _ACCOUNT_SCOPE_OUTCOME_REASONS
        or reply.outcome.reason
        not in _ACCOUNT_SCOPE_OUTCOME_REASONS.get(reply.outcome.status, frozenset())
    ):
        return False
    try:
        encode_account_scope_worker_reply(reply)
    except (TypeError, ValueError):
        return False
    with _bounded_native_git_io(deadline_monotonic_ns, monotonic_ns):
        return (
            pm_account_scope_worker_claim_sha256(
                reservation,
                deadline_monotonic_ns=deadline_monotonic_ns,
                monotonic_ns=monotonic_ns,
            )
            == reply.worker_claim_sha256
        )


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
